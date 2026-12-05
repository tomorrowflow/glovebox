"""Recording stand-ins for the two programs the Signal Desktop source runs: `security` and
`sqlcipher`.

Both are small Python scripts that the tests put first on `PATH` (`tests/signal_desktop_fixtures.py`
writes them). Each logs what it was called with, as one JSON line, to the file named by
`FAKE_TOOLS_LOG` (nothing is logged without it).

`security` prints the password the fixture holds, in place of the login Keychain.

`sqlcipher` is a recorder, not a substitute: it reads its script on stdin, logs the facts a test
checks about the call (its argv, whether the key it was given occurs in its environment, the mode of
the database's folder and whether that folder holds the sentinel in clear), and hands the script to
the real `sqlcipher` CLI found on `FAKE_TOOLS_REAL_PATH`. With no real CLI it fails with status 127;
the tests that reach it are skipped when `sqlcipher` is not installed.
"""

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

KEY_PRAGMA = re.compile(r"""PRAGMA\s+key\s*=\s*"x'([0-9a-fA-F]+)'"\s*;""")
NOT_FOUND = 127


def log(entry: dict[str, object]) -> None:
    where = os.environ.get("FAKE_TOOLS_LOG")
    if where:
        with open(where, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(entry) + "\n")


def security_main() -> None:
    """`security find-generic-password -s ITEM -w`: prints the password the fixture holds."""
    log({"tool": "security", "argv": sys.argv[1:]})
    password = Path(os.environ["FAKE_TOOLS_PASSWORD_FILE"])
    if not password.exists():
        sys.stderr.write("security: The specified item could not be found in the keychain.\n")
        sys.exit(44)
    sys.stdout.write(password.read_text(encoding="utf-8") + "\n")


def sqlcipher_main() -> None:
    script = sys.stdin.read()
    database = Path(sys.argv[-1])
    found = KEY_PRAGMA.search(script)
    key_hex = found.group(1).lower() if found else None
    folder = database.parent
    contents = b"".join(path.read_bytes() for path in folder.iterdir() if path.is_file())
    sentinel = os.environ.get("FAKE_TOOLS_SENTINEL", "").encode()
    log(
        {
            "tool": "sqlcipher",
            "argv": sys.argv[1:],
            "key_in_environment": key_hex is not None
            and any(key_hex in value.lower() for value in os.environ.values()),
            "folder": str(folder),
            "folder_mode": oct(folder.stat().st_mode & 0o777),
            "sentinel_in_folder": bool(sentinel) and sentinel in contents,
        }
    )
    real = shutil.which("sqlcipher", path=os.environ.get("FAKE_TOOLS_REAL_PATH", ""))
    if real is None:
        sys.stderr.write("sqlcipher: not installed\n")
        sys.exit(NOT_FOUND)
    done = subprocess.run(
        [real, *sys.argv[1:]], input=script, capture_output=True, text=True, check=False
    )
    sys.stdout.write(done.stdout)
    sys.stderr.write(done.stderr)
    sys.exit(done.returncode)
