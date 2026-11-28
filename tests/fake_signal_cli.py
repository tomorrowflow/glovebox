"""A stand-in for `signal-cli`, for the bridge tests.

Run as `python fake_signal_cli.py DIR ARGS...`. It records its arguments in DIR/argv.json. For
`link` it ends at once. For `jsonRpc` it records everything written to its input in
DIR/stdin.log, prints each line of DIR/out.jsonl to stdout and of DIR/err.txt to stderr (and
any line appended later), and ends when its input closes, as the real one does, or when
DIR/exit holds an exit status.
"""

import json
import os
import sys
import threading
import time
from pathlib import Path
from typing import TextIO


def record_input(log: Path) -> None:
    for line in sys.stdin:
        with log.open("a") as handle:
            handle.write(line)
    os._exit(0)


def relay(path: Path, offset: int, stream: TextIO) -> int:
    """Whatever was appended to `path` since `offset`, written to `stream`."""
    if not path.exists():
        return offset
    data = path.read_bytes()
    if len(data) > offset:
        stream.write(data[offset:].decode())
        stream.flush()
    return max(offset, len(data))


def main() -> int:
    directory = Path(sys.argv[1])
    (directory / "argv.json").write_text(json.dumps(sys.argv[2:]))
    if "link" in sys.argv[2:]:
        return 0
    threading.Thread(target=record_input, args=(directory / "stdin.log",), daemon=True).start()
    out_offset = err_offset = 0
    while True:
        status = directory / "exit"
        if status.exists():
            return int(status.read_text() or "0")
        out_offset = relay(directory / "out.jsonl", out_offset, sys.stdout)
        err_offset = relay(directory / "err.txt", err_offset, sys.stderr)
        time.sleep(0.05)


if __name__ == "__main__":
    sys.exit(main())
