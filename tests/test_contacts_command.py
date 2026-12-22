"""`glovebox contacts check` and `glovebox label import --contacts --config` over the live reader
(GLB-3.05), through the command line and a fake framework: what each prints, what it refuses
before it touches anything, and that nothing is written to Contacts (the framework has no call
that writes) or to a database the config did not name. Every name, address and number is
fictional; the sentinel container identifiers and card names must never leave the terminal.
"""

import json
import re
from pathlib import Path

import pytest

from glovebox.contacts.book import Refusal
from glovebox.contacts.card import Card
from tests.fake_framework import FakeContainer, FakeFramework, factory_of
from tests.reconcile_world import (
    BOB,
    Terminal,
    World,
    make_world,
    person,
)

CLOUD = "SENTINEL-CONTAINER-cloud"
MINE = "SENTINEL-CONTAINER-mine"
ROBERT = person("Robert", "Sample", numbers=(BOB,))
FIXED_LINE = re.compile(r"[a-z]+( [a-z0-9]+)*( [0-9]+)?: [A-Za-z0-9 ,()]+\Z")


@pytest.fixture
def world(tmp_path: Path) -> World:
    return make_world(tmp_path)


def config_file(tmp_path: Path, contacts: dict[str, object] | None, gate_db: Path | None) -> Path:
    document: dict[str, object] = {}
    if gate_db is not None:
        document["gate_db"] = str(gate_db)
    if contacts is not None:
        document["contacts"] = contacts
    path = tmp_path / "sidecar.json"
    path.write_text(json.dumps(document), encoding="utf-8")
    path.chmod(0o600)
    return path


def book(*cards: Card) -> FakeFramework:
    """The operator's iCloud (the default, large) and a local test container, as in the spec."""
    return FakeFramework(
        FakeContainer(
            CLOUD, "carddav", is_default=True, cards=[*cards, Card(given_name="SENTINEL-Gina")]
        ),
        FakeContainer(MINE, "local", cards=[Card(given_name="SENTINEL-Dave")], groups=1),
    )


def scratch(tmp_path: Path) -> World:
    (tmp_path / "scratch").mkdir()
    return make_world(tmp_path / "scratch")


# -- contacts check


def test_check_prints_the_permission_and_per_container_counts_and_fixed_words(
    world: World,
) -> None:
    framework = book(ROBERT)

    result = world.cli(["contacts", "check"], framework=factory_of(framework))

    assert result.status == 0 and result.err == ""
    assert result.out.splitlines() == [
        "permission: full access",
        "containers: 2",
        "container 1: CardDAV, cards 2, groups 0, default",
        "container 2: local, cards 1, groups 1, not default",
        "pin: none",
    ]
    assert all(FIXED_LINE.fullmatch(line) for line in result.out.splitlines())
    assert framework.read_calls() == []
    for word in (CLOUD, MINE, "SENTINEL", "Robert"):
        assert word not in result.out


def test_check_shows_identifiers_only_with_ids_and_only_on_a_terminal(world: World) -> None:
    framework = book(ROBERT)

    on_terminal = world.cli(
        ["contacts", "check", "--ids"],
        framework=factory_of(framework),
        stdin=Terminal(),
        out=Terminal(),
    )
    piped = world.cli(["contacts", "check", "--ids"], framework=factory_of(book()))

    assert f"container 1 id: {CLOUD}" in on_terminal.out
    assert f"container 2 id: {MINE}" in on_terminal.out
    assert piped.status == 1 and piped.out == ""
    assert piped.err == "glovebox: --ids shows identifiers on a terminal only\n"


def test_check_asks_macos_when_it_never_was_asked(world: World) -> None:
    framework = FakeFramework(
        FakeContainer(MINE), status="not_determined", status_after_request="authorized"
    )

    result = world.cli(["contacts", "check"], framework=factory_of(framework))

    assert result.status == 0 and "request_access" in framework.calls


@pytest.mark.parametrize(
    ("status", "word", "reason"),
    [
        ("denied", "denied", Refusal.PERMISSION_DENIED),
        ("restricted", "restricted", Refusal.PERMISSION_RESTRICTED),
        ("limited", "limited", Refusal.PERMISSION_LIMITED),
        ("not_determined", "not determined", Refusal.PERMISSION_UNANSWERED),
        ("something_new", "unknown", Refusal.PERMISSION_UNKNOWN),
    ],
)
def test_check_without_full_access_says_so_once_and_lists_nothing(
    world: World, status: str, word: str, reason: Refusal
) -> None:
    framework = FakeFramework(FakeContainer(MINE), status=status)

    result = world.cli(["contacts", "check"], framework=factory_of(framework))

    assert result.status == 1
    assert result.out == f"permission: {word}\n"
    assert result.err == f"glovebox: {reason.value}\n"
    assert "containers" not in framework.calls


def test_check_on_a_mac_without_the_framework_is_one_fixed_line(world: World) -> None:
    result = world.cli(["contacts", "check"], framework=factory_of(None))

    assert result.status == 1 and result.out == ""
    assert result.err == f"glovebox: {Refusal.NO_READER.value}\n"


def test_check_with_a_failing_listing_is_one_fixed_line(world: World) -> None:
    framework = FakeFramework(FakeContainer(MINE), fails=["containers"])

    result = world.cli(["contacts", "check"], framework=factory_of(framework))

    assert result.status == 1
    assert result.err == f"glovebox: {Refusal.ENUMERATION.value}\n"


def test_check_with_a_config_says_which_container_is_pinned(world: World, tmp_path: Path) -> None:
    path = config_file(tmp_path, {"container": MINE, "test": True}, None)

    result = world.cli(
        ["contacts", "check", "--config", str(path)], framework=factory_of(book(ROBERT))
    )

    assert result.status == 0
    assert result.out.splitlines()[-1] == "pin: container 2, test"
    assert MINE not in result.out


def test_check_says_when_the_pin_matches_no_container(world: World, tmp_path: Path) -> None:
    path = config_file(tmp_path, {"container": "SENTINEL-CONTAINER-gone"}, None)

    result = world.cli(
        ["contacts", "check", "--config", str(path)], framework=factory_of(book(ROBERT))
    )

    assert result.status == 1
    assert result.out.splitlines()[-1] == "pin: refused"
    assert result.err == f"glovebox: {Refusal.CONTAINER_MISSING.value}\n"


def test_check_refuses_a_test_config_that_pins_nothing(world: World, tmp_path: Path) -> None:
    path = config_file(tmp_path, {"test": True}, None)

    result = world.cli(
        ["contacts", "check", "--config", str(path)], framework=factory_of(book(ROBERT))
    )

    assert result.status == 1
    assert result.out.splitlines()[-1] == "pin: refused"
    assert result.err == f"glovebox: {Refusal.NO_PIN.value}\n"


def test_check_refuses_the_default_container_as_a_test_container(
    world: World, tmp_path: Path
) -> None:
    path = config_file(tmp_path, {"container": CLOUD, "test": True}, None)

    result = world.cli(
        ["contacts", "check", "--config", str(path)], framework=factory_of(book(ROBERT))
    )

    assert result.status == 1
    assert result.err == f"glovebox: {Refusal.TEST_CONTAINER_DEFAULT.value}\n"


def test_check_of_a_test_config_with_a_live_gate_database_touches_nothing(
    world: World, tmp_path: Path
) -> None:
    world.access.add_account("mine", "imessage", "/chat.db")
    before = world.db.read_bytes()
    path = config_file(tmp_path, {"container": MINE, "test": True}, world.db)
    constructed: list[str] = []

    result = world.cli(
        ["contacts", "check", "--config", str(path)],
        framework=factory_of(book(ROBERT), constructed),
    )

    assert result.status == 1 and result.out == ""
    assert result.err == f"glovebox: {Refusal.TEST_GATE_LIVE.value}\n"
    assert constructed == [] and world.db.read_bytes() == before


def test_check_opens_no_database_and_writes_nothing(world: World, tmp_path: Path) -> None:
    path = config_file(tmp_path, {"container": MINE, "test": True}, tmp_path / "never.db")

    world.cli(["contacts", "check", "--config", str(path)], framework=factory_of(book(ROBERT)))

    assert not (tmp_path / "never.db").exists()


# -- label import --contacts --config


def a_scratch_with_bob(tmp_path: Path) -> tuple[World, Path]:
    cast = scratch(tmp_path)
    cast.label(BOB, "Bob Sample")
    path = config_file(tmp_path, {"container": MINE, "test": True}, cast.db)
    return cast, path


def test_a_test_container_run_reads_only_it_and_asks_nothing_it_may_not(
    world: World, tmp_path: Path
) -> None:
    cast, path = a_scratch_with_bob(tmp_path)
    framework = FakeFramework(
        FakeContainer(CLOUD, "carddav", is_default=True, cards=[ROBERT]),
        FakeContainer(MINE, "local", cards=[ROBERT]),
    )

    result = world.cli(
        ["label", "import", "--contacts", "--config", str(path)],
        framework=factory_of(framework),
        stdin=Terminal("n\n"),
        out=Terminal(),
    )

    assert result.status == 1
    assert "contacts: the test container (local), 1 cards read, region none" in result.out
    assert "rename  Bob Sample → Robert Sample" in result.out
    assert framework.read_calls() == [f"container_cards:{MINE}"]
    assert cast.labels() == {BOB: ("Bob Sample", "gate")}
    assert cast.access.last_reconciliation() is None


def test_the_run_uses_the_database_of_the_config_and_never_the_environments(
    world: World, tmp_path: Path
) -> None:
    world.label("+4915550199", "Service Label")
    service_before = world.db.read_bytes()
    cast, path = a_scratch_with_bob(tmp_path)
    framework = FakeFramework(FakeContainer(MINE, "local", cards=[ROBERT]))

    result = world.cli(
        ["label", "import", "--contacts", "--config", str(path)],
        framework=factory_of(framework),
        stdin=Terminal("y\nn\n"),
        out=Terminal(),
    )

    assert result.status == 0, result.err
    assert cast.labels() == {BOB: ("Robert Sample", "contacts")}
    assert world.db.read_bytes() == service_before


def test_a_pipe_gets_counts_and_no_name_and_changes_nothing(world: World, tmp_path: Path) -> None:
    cast, path = a_scratch_with_bob(tmp_path)
    framework = FakeFramework(FakeContainer(MINE, "local", cards=[ROBERT]))

    result = world.cli(
        ["label", "import", "--contacts", "--config", str(path)], framework=factory_of(framework)
    )

    assert result.status == 0
    assert "Robert" not in result.out and "Bob" not in result.out and BOB not in result.out
    assert "for people on a card (1 cards, 1 identities; 0 more follow their card):" in result.out
    assert cast.labels() == {BOB: ("Bob Sample", "gate")}


def test_a_production_config_reads_the_whole_book_with_the_default_region_of_the_config(
    world: World, tmp_path: Path
) -> None:
    cast = scratch(tmp_path)
    path = config_file(tmp_path, {"container": CLOUD, "default_region": "DE"}, cast.db)
    framework = book(ROBERT)

    result = world.cli(
        ["label", "import", "--contacts", "--config", str(path)], framework=factory_of(framework)
    )
    flag = world.cli(
        ["label", "import", "--contacts", "--config", str(path), "--default-region", "AT"],
        framework=factory_of(framework),
    )

    assert framework.read_calls() == ["all_cards", "all_cards"]
    assert "contacts: the default CardDAV container, 3 cards read, region DE" in result.out
    assert "region AT" in flag.out


def test_a_test_config_with_a_live_gate_database_is_refused_before_anything_opens(
    world: World, tmp_path: Path
) -> None:
    world.access.add_account("mine", "imessage", "/chat.db")
    world.label(BOB, "Bob Sample")
    before = world.db.read_bytes()
    path = config_file(tmp_path, {"container": MINE, "test": True}, world.db)
    constructed: list[str] = []

    result = world.cli(
        ["label", "import", "--contacts", "--config", str(path)],
        framework=factory_of(book(ROBERT), constructed),
        stdin=Terminal("y\n"),
        out=Terminal(),
    )

    assert result.status == 1 and result.out == ""
    assert result.err == f"glovebox: {Refusal.TEST_GATE_LIVE.value}\n"
    assert constructed == [] and world.db.read_bytes() == before


def test_without_a_config_the_live_reader_has_no_pin_and_reads_nothing(world: World) -> None:
    world.label(BOB, "Bob Sample")
    constructed: list[str] = []

    result = world.cli(
        ["label", "import", "--contacts"], framework=factory_of(book(ROBERT), constructed)
    )

    assert result.status == 1 and result.out == ""
    assert result.err == f"glovebox: {Refusal.NO_PIN.value}\n"
    assert constructed == [] and world.labels() == {BOB: ("Bob Sample", "gate")}


def test_without_the_framework_the_command_says_so_and_writes_nothing(
    world: World, tmp_path: Path
) -> None:
    cast, path = a_scratch_with_bob(tmp_path)

    result = world.cli(
        ["label", "import", "--contacts", "--config", str(path)], framework=factory_of(None)
    )

    assert result.status == 1 and result.out == ""
    assert result.err == f"glovebox: {Refusal.NO_READER.value}\n"
    assert cast.labels() == {BOB: ("Bob Sample", "gate")}


def test_a_denied_permission_proposes_nothing_and_writes_nothing(
    world: World, tmp_path: Path
) -> None:
    cast, path = a_scratch_with_bob(tmp_path)
    framework = FakeFramework(FakeContainer(MINE, "local", cards=[ROBERT]), status="denied")

    result = world.cli(
        ["label", "import", "--contacts", "--config", str(path)],
        framework=factory_of(framework),
        stdin=Terminal("y\n"),
        out=Terminal(),
    )

    assert result.status == 1 and result.out == ""
    assert result.err == f"glovebox: {Refusal.PERMISSION_DENIED.value}\n"
    assert cast.labels() == {BOB: ("Bob Sample", "gate")}


def test_the_config_must_name_the_gate_database(world: World, tmp_path: Path) -> None:
    path = config_file(tmp_path, {"container": MINE, "test": True}, None)

    result = world.cli(
        ["label", "import", "--contacts", "--config", str(path)],
        framework=factory_of(book(ROBERT)),
    )

    assert result.status == 1 and result.out == ""
    assert "needs `gate_db`" in result.err


def test_yes_is_still_refused_before_the_config_is_read(world: World, tmp_path: Path) -> None:
    result = world.cli(
        ["label", "import", "--contacts", "--yes", "--config", str(tmp_path / "missing.json")],
        framework=factory_of(book(ROBERT)),
    )

    assert result.status == 1
    assert "--yes is not accepted with --contacts" in result.err


def test_the_config_flag_is_for_the_reconciliation_only(world: World, tmp_path: Path) -> None:
    result = world.cli(["label", "import", "x.vcf", "--config", str(tmp_path / "c.json")])

    assert result.status == 1
    assert "for --contacts" in result.err
