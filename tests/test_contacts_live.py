"""The live reader (GLB-3.05, `docs/prd/contacts-source-of-truth.md`, "Permission, and recovery",
"Containers, and the isolation of tests" and "A read that is not the whole book"): every
permission status and every container case, proved over a fake framework and the fictional cast.
No test touches Contacts. The fixed line of a refusal holds no card, no container and no
identifier, and a refusal reads no card.
"""

from pathlib import Path

import pytest

from glovebox.contacts.book import BookRead, BookRefused, Refusal
from glovebox.contacts.card import Card
from glovebox.contacts.config import ContactsConfig
from glovebox.contacts.guard import MAX_TEST_CARDS
from glovebox.contacts.live import open_live_book
from tests.fake_framework import ERROR_TEXT, FakeContainer, FakeFramework, factory_of
from tests.reconcile_world import make_world

CLOUD = "SENTINEL-CONTAINER-cloud"
MINE = "SENTINEL-CONTAINER-mine"
BOB = Card(given_name="Bob", family_name="Sample", numbers=("+15550101",))
CAROL = Card(given_name="Carol", family_name="Placeholder", emails=("carol@example.test",))
DAVE = Card(given_name="Dave", family_name="Fixture", numbers=("+15550103",))


def cloud(*cards: Card) -> FakeContainer:
    return FakeContainer(CLOUD, "carddav", is_default=True, cards=list(cards))


def mine(*cards: Card) -> FakeContainer:
    return FakeContainer(MINE, "local", cards=list(cards))


def config(
    container: str = CLOUD, *, test: bool = False, gate_db: Path | None = None
) -> ContactsConfig:
    return ContactsConfig(
        gate_db=gate_db, container=container, test=test, default_region=None, marker="date_field"
    )


def refusal_of(framework: FakeFramework | None, settings: ContactsConfig) -> Refusal:
    with pytest.raises(BookRefused) as refused:
        open_live_book(settings, factory_of(framework)).read()
    return next(r for r in Refusal if r.value == str(refused.value))


# -- a whole read of the book


def test_a_whole_read_is_every_card_of_every_container_and_their_number() -> None:
    framework = FakeFramework(cloud(BOB, CAROL), mine(DAVE))

    read = open_live_book(config(), factory_of(framework)).read()

    assert isinstance(read, BookRead)
    assert read.cards == (BOB, CAROL, DAVE)
    assert read.containers == 2
    assert framework.read_calls() == ["all_cards"]


def test_the_container_is_named_in_fixed_words_and_never_by_its_identifier_or_a_card() -> None:
    framework = FakeFramework(cloud(BOB), mine(DAVE))

    assert open_live_book(config(), factory_of(framework)).read().container == (
        "the default CardDAV container"
    )
    assert open_live_book(config(MINE), factory_of(framework)).read().container == (
        "the local container"
    )


def test_every_read_asks_again_and_nothing_is_kept() -> None:
    account = cloud(BOB)
    framework = FakeFramework(account)
    book = open_live_book(config(), factory_of(framework))

    first = book.read()
    account.cards = [CAROL]
    second = book.read()

    assert first.cards == (BOB,) and second.cards == (CAROL,)
    assert framework.calls.count("containers") == 2


def test_the_marker_form_of_the_config_reaches_the_adapter() -> None:
    forms: list[str] = []
    framework = FakeFramework(cloud(BOB))
    settings = ContactsConfig(None, CLOUD, False, None, "note")

    open_live_book(settings, factory_of(framework, forms)).read()

    assert forms == ["note"]


# -- the permission states


def test_the_first_read_asks_macos_and_goes_on_when_the_operator_allows_it() -> None:
    framework = FakeFramework(
        cloud(BOB), status="not_determined", status_after_request="authorized"
    )

    read = open_live_book(config(), factory_of(framework)).read()

    assert read.cards == (BOB,)
    assert framework.calls.index("request_access") < framework.calls.index("all_cards")


@pytest.mark.parametrize(
    ("status", "after", "reason", "asks"),
    [
        ("not_determined", None, Refusal.PERMISSION_UNANSWERED, True),
        ("not_determined", "not_determined", Refusal.PERMISSION_UNANSWERED, True),
        ("not_determined", "denied", Refusal.PERMISSION_DENIED, True),
        ("denied", None, Refusal.PERMISSION_DENIED, False),
        ("restricted", None, Refusal.PERMISSION_RESTRICTED, False),
        ("limited", None, Refusal.PERMISSION_LIMITED, False),
        ("not_determined", "limited", Refusal.PERMISSION_LIMITED, True),
        ("some_new_status", None, Refusal.PERMISSION_UNKNOWN, False),
    ],
)
def test_any_status_but_full_access_is_one_fixed_line_and_reads_no_card(
    status: str, after: str | None, reason: Refusal, asks: bool
) -> None:
    framework = FakeFramework(cloud(BOB), status=status, status_after_request=after)

    assert refusal_of(framework, config()) is reason

    assert framework.read_calls() == []
    assert "containers" not in framework.calls
    assert ("request_access" in framework.calls) is asks


def test_the_permission_lines_say_how_to_recover() -> None:
    assert "System Settings, Privacy & Security, Contacts" in Refusal.PERMISSION_DENIED.value
    assert "tccutil reset AddressBook com.apple.Terminal" in Refusal.PERMISSION_DENIED.value
    assert "tccutil reset AddressBook com.apple.Terminal" in Refusal.PERMISSION_UNANSWERED.value
    assert "not over SSH" in Refusal.PERMISSION_UNANSWERED.value


def test_a_mac_without_the_framework_is_one_fixed_line() -> None:
    assert refusal_of(None, config()) is Refusal.NO_READER


# -- the pin


def test_no_pin_reads_nothing_and_does_not_even_load_the_framework() -> None:
    loaded: list[str] = []

    with pytest.raises(BookRefused) as refused:
        open_live_book(config(""), factory_of(FakeFramework(cloud(BOB)), loaded)).read()

    assert str(refused.value) == Refusal.NO_PIN.value
    assert loaded == []


def test_a_pin_that_matches_no_container_is_never_read_as_every_card_deleted() -> None:
    framework = FakeFramework(cloud(BOB))

    assert refusal_of(framework, config("SENTINEL-CONTAINER-gone")) is Refusal.CONTAINER_MISSING
    assert framework.read_calls() == []


def test_a_pin_that_matches_two_containers_reads_nothing() -> None:
    framework = FakeFramework(cloud(BOB), cloud(CAROL))

    assert refusal_of(framework, config()) is Refusal.CONTAINER_AMBIGUOUS
    assert framework.read_calls() == []


def test_no_account_at_all_is_the_missing_container() -> None:
    assert refusal_of(FakeFramework(), config()) is Refusal.CONTAINER_MISSING


# -- the test container


def test_a_test_container_confines_the_read_to_it_and_no_other_card_is_fetched() -> None:
    framework = FakeFramework(cloud(BOB, CAROL), mine(DAVE))

    read = open_live_book(config(MINE, test=True), factory_of(framework)).read()

    assert read.cards == (DAVE,)
    assert read.containers == 1
    assert read.container == "the test container (local)"
    assert framework.read_calls() == [f"container_cards:{MINE}"]


def test_the_default_container_cannot_be_marked_a_test_container() -> None:
    framework = FakeFramework(cloud(BOB), mine(DAVE))

    assert refusal_of(framework, config(CLOUD, test=True)) is Refusal.TEST_CONTAINER_DEFAULT
    assert framework.read_calls() == []


def test_a_small_default_container_is_still_the_default() -> None:
    framework = FakeFramework(FakeContainer(CLOUD, "carddav", is_default=True))

    assert refusal_of(framework, config(CLOUD, test=True)) is Refusal.TEST_CONTAINER_DEFAULT


def test_a_test_container_holds_at_most_fifty_cards() -> None:
    full = FakeContainer(MINE, "local", cards=[DAVE], counted=MAX_TEST_CARDS)
    over = FakeContainer(MINE, "local", cards=[DAVE], counted=MAX_TEST_CARDS + 1)

    assert open_live_book(config(MINE, test=True), factory_of(FakeFramework(full))).read()
    framework = FakeFramework(over)
    assert refusal_of(framework, config(MINE, test=True)) is Refusal.TEST_CONTAINER_LARGE
    assert framework.read_calls() == []


@pytest.mark.parametrize("pin", ["SENTINEL-CONTAINER-gone", ""])
def test_a_test_config_with_no_matching_container_reads_nothing(pin: str) -> None:
    framework = FakeFramework(cloud(BOB), mine(DAVE))
    expected = Refusal.NO_PIN if pin == "" else Refusal.CONTAINER_MISSING

    assert refusal_of(framework, config(pin, test=True)) is expected
    assert framework.read_calls() == []


# -- the gate's database in a test config


def a_gate_with(tmp_path: Path, *kinds: str) -> Path:
    world = make_world(tmp_path)
    for number, kind in enumerate(kinds):
        credentials = tmp_path / "credentials"
        credentials.write_text("user\npassword\n")
        credentials.chmod(0o600)
        world.access.add_account(f"account{number}", kind, "https://example.test", credentials)
    return world.db


@pytest.mark.parametrize(
    "kind",
    ["imessage", "whatsapp", "signal", "o365_mail", "imap", "mailbox_org_calendar", "caldav"],
)
def test_a_test_config_refuses_a_gate_database_with_an_account_of_a_live_kind(
    tmp_path: Path, kind: str
) -> None:
    gate = a_gate_with(tmp_path, "fixture_mail", kind)
    loaded: list[str] = []

    with pytest.raises(BookRefused) as refused:
        open_live_book(
            config(MINE, test=True, gate_db=gate), factory_of(FakeFramework(mine(DAVE)), loaded)
        ).read()

    assert str(refused.value) == Refusal.TEST_GATE_LIVE.value
    assert loaded == []


def test_a_test_config_takes_a_gate_database_of_fixture_accounts_or_none(tmp_path: Path) -> None:
    framework = FakeFramework(mine(DAVE))
    fixtures = a_gate_with(tmp_path, "fixture_mail", "fixture_messenger", "fixture_calendar")

    for gate in (fixtures, tmp_path / "not-made-yet.db"):
        read = open_live_book(config(MINE, test=True, gate_db=gate), factory_of(framework)).read()
        assert read.cards == (DAVE,)


def test_a_gate_database_made_empty_is_a_scratch_one(tmp_path: Path) -> None:
    empty = tmp_path / "scratch.db"
    empty.touch()

    read = open_live_book(
        config(MINE, test=True, gate_db=empty), factory_of(FakeFramework(mine(DAVE)))
    ).read()

    assert read.cards == (DAVE,) and empty.stat().st_size == 0


def test_a_gate_database_that_cannot_be_read_is_refused_in_a_test_config(tmp_path: Path) -> None:
    not_a_database = tmp_path / "gate.db"
    not_a_database.write_text("this is not an SQLite file " * 20)

    with pytest.raises(BookRefused) as refused:
        open_live_book(
            config(MINE, test=True, gate_db=not_a_database), factory_of(FakeFramework(mine()))
        )

    assert str(refused.value) == Refusal.TEST_GATE_UNREADABLE.value


def test_a_gate_database_of_live_accounts_is_the_production_config_s_own(tmp_path: Path) -> None:
    gate = a_gate_with(tmp_path, "imessage")
    framework = FakeFramework(cloud(BOB))

    read = open_live_book(config(CLOUD, gate_db=gate), factory_of(framework)).read()

    assert read.cards == (BOB,)


def test_looking_at_the_gate_database_changes_nothing_in_it(tmp_path: Path) -> None:
    gate = a_gate_with(tmp_path, "fixture_mail")
    before = gate.read_bytes()

    open_live_book(config(MINE, test=True, gate_db=gate), factory_of(FakeFramework(mine())))

    assert gate.read_bytes() == before
    assert not list(tmp_path.glob("*.db-*"))


# -- a read that fails


@pytest.mark.parametrize("call", ["containers", "all_cards"])
def test_an_enumeration_that_fails_proposes_nothing_and_says_nothing_of_the_failure(
    call: str,
) -> None:
    framework = FakeFramework(cloud(BOB), fails=[call])

    with pytest.raises(BookRefused) as refused:
        open_live_book(config(), factory_of(framework)).read()

    assert str(refused.value) == Refusal.ENUMERATION.value
    assert ERROR_TEXT not in str(refused.value)


def test_a_test_container_whose_cards_fail_to_read_proposes_nothing() -> None:
    framework = FakeFramework(mine(DAVE), fails=["container_cards"])

    assert refusal_of(framework, config(MINE, test=True)) is Refusal.ENUMERATION


# -- the fixed lines


def test_no_refusal_names_a_card_a_container_or_an_identifier() -> None:
    for reason in Refusal:
        for word in (CLOUD, MINE, "Bob", "Sample", "carol@", "+1555", ERROR_TEXT):
            assert word not in reason.value
