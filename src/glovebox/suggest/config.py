"""The sidecar's configuration file: the operator's own JSON, and the only place the sources of
a run are named (the sidecar never reads the gate's `accounts` table).

    {"gate_db": "~/glovebox.db", "window_years": 3,
     "sources": [{"kind": "imessage", "path": "~/Library/Messages/chat.db"},
                 {"kind": "whatsapp", "path": "~/.wacli/wacli.db"}]}

The file is refused unless its mode is 0600, read from the opened file as
`credentials.read_credentials` does.
"""

import json
import os
import stat
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from glovebox.suggest.events import SuggestError

MAX_CONFIG_BYTES = 64 * 1024
DEFAULT_WINDOW_YEARS = 3
MAX_WINDOW_YEARS = 20


@dataclass(frozen=True)
class SourceConfig:
    kind: str
    options: Mapping[str, object]

    def path(self, key: str = "path") -> Path:
        """The file or folder named by `key`, with a leading `~` expanded."""
        value = self.options.get(key)
        if not isinstance(value, str) or not value:
            raise SuggestError(f"a {self.kind} source needs a `{key}`")
        return Path(os.path.expanduser(value))

    def name(self) -> str | None:
        """What the operator calls the source in the plan, if they gave it a `name`."""
        value = self.options.get("name")
        if value is not None and (not isinstance(value, str) or not value):
            raise SuggestError(f"the `name` of a {self.kind} source is a text")
        return value


@dataclass(frozen=True)
class SuggestConfig:
    gate_db: Path
    window_years: float
    sources: tuple[SourceConfig, ...]


def load_config(path: Path) -> SuggestConfig:
    """The configuration in `path`, if it is a regular file with mode 0600 and holds what a run
    needs. Nothing is read before the mode is checked."""
    return _config_of(read_document(path))


def read_document(path: Path) -> object:
    """The JSON of the sidecar's config file `path`, if it is a regular file with mode 0600.
    Nothing is read before the mode is checked. What it holds is the caller's to check."""
    try:
        descriptor = os.open(path, os.O_RDONLY)
    except OSError:
        raise SuggestError("the config file cannot be opened") from None
    with os.fdopen(descriptor, "rb") as handle:
        status = os.fstat(handle.fileno())
        if not stat.S_ISREG(status.st_mode):
            raise SuggestError("the config file is not a regular file")
        if stat.S_IMODE(status.st_mode) != 0o600:
            raise SuggestError("the config file must have mode 0600: chmod 600 it")
        data = handle.read(MAX_CONFIG_BYTES + 1)
    if len(data) > MAX_CONFIG_BYTES:
        raise SuggestError("the config file is too large")
    try:
        return json.loads(data)
    except ValueError:
        raise SuggestError("the config file is not valid JSON") from None


def _config_of(document: object) -> SuggestConfig:
    if not isinstance(document, dict):
        raise SuggestError("the config file is a JSON object")
    gate_db = document.get("gate_db")
    if not isinstance(gate_db, str) or not gate_db:
        raise SuggestError("the config file needs `gate_db`, the path of the gate's database")
    years = document.get("window_years", DEFAULT_WINDOW_YEARS)
    if (
        not isinstance(years, int | float)
        or isinstance(years, bool)
        or not 0 < years <= MAX_WINDOW_YEARS
    ):
        raise SuggestError(f"`window_years` is a number from above 0 to {MAX_WINDOW_YEARS}")
    listed = document.get("sources")
    if not isinstance(listed, list) or not listed:
        raise SuggestError("the config file needs `sources`, a list of at least one source")
    sources = []
    for entry in listed:
        kind = entry.get("kind") if isinstance(entry, dict) else None
        if not isinstance(kind, str):
            raise SuggestError("every source needs a `kind`")
        sources.append(SourceConfig(kind, entry))
    return SuggestConfig(Path(os.path.expanduser(gate_db)), years, tuple(sources))
