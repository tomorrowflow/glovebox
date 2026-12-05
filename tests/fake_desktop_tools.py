"""Stand-ins for the two programs the Signal Desktop source runs: `security` and `sqlcipher`.

Both are small Python scripts that the tests put first on `PATH` (`tests/signal_desktop_fixtures.py`
writes them). Each logs what it was called with, as one JSON line, to the file named by
`FAKE_TOOLS_LOG` (nothing is logged without it).

`sqlcipher` reads its script on stdin, as the real CLI does, and logs the facts a test checks about
the call: its argv, whether the key it was given occurs in its environment, and whether the folder
of the database holds the sentinel in clear. It then runs the script with the real `sqlcipher` if
one is on `FAKE_TOOLS_REAL_PATH`, else against a stand-in for SQLCipher: the database file is an
SQLite image encrypted with AES-256-CTR under the key of `PRAGMA key = "x'<hex>'"`, so that it holds
no text in clear and a wrong key reads as "file is not a database". Only what the source and the
fixture use is supported: `PRAGMA key`, `.bail`, `.mode csv`, `.headers off` and plain statements.
"""

import csv
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

KEY_PRAGMA = re.compile(r"""PRAGMA\s+key\s*=\s*"x'([0-9a-fA-F]+)'"\s*;""")
SQLITE_MAGIC = b"SQLite format 3\0"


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


def _crypt(key: bytes, data: bytes) -> bytes:
    stream = Cipher(algorithms.AES(key), modes.CTR(bytes(16))).encryptor()
    return stream.update(data) + stream.finalize()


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
    if real is not None:
        done = subprocess.run(
            [real, *sys.argv[1:]], input=script, capture_output=True, text=True, check=False
        )
        sys.stdout.write(done.stdout)
        sys.stderr.write(done.stderr)
        sys.exit(done.returncode)
    _fake(script, database, key_hex)


def _fake(script: str, database: Path, key_hex: str | None) -> None:
    if key_hex is None or len(key_hex) != 64:
        sys.stderr.write("Error: file is not a database\n")
        sys.exit(1)
    key = bytes.fromhex(key_hex)
    image = database.read_bytes() if database.exists() else b""
    connection = sqlite3.connect(":memory:", isolation_level=None)
    plain = _crypt(key, image)
    if image:
        if not plain.startswith(SQLITE_MAGIC):
            sys.stderr.write("Error: file is not a database\n")
            sys.exit(1)
        connection.deserialize(plain)
    writer = csv.writer(sys.stdout, lineterminator="\n")
    statement = ""
    for line in script.splitlines():
        if not statement and (line.startswith(".") or KEY_PRAGMA.fullmatch(line.strip())):
            continue  # `.bail on`, `.mode csv`, `.headers off`, `PRAGMA key`: the one behavior
        statement += line + "\n"
        if sqlite3.complete_statement(statement):
            try:
                rows = connection.execute(statement).fetchall()
            except sqlite3.Error as error:
                sys.stderr.write(f"Error: {error}\n")
                sys.exit(1)
            writer.writerows(rows)
            statement = ""
    after = bytes(connection.serialize())
    if after != plain:
        database.write_bytes(_crypt(key, after))
