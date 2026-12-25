"""`glovebox label suggest`: the people from the live book, the reconciliation's counts first, and
the ties a store gives written with a confirmed person (GLB-3.06).

The other suggest tests run over the same fake book (`tests/suggest_world.py`); these are the
tests of the live book's own parts. The book is the `FakeBook` of the fictional cast, which has
no call that writes, and the stores are the synthetic `chat.db`, `wacli.db` and `session.db` of
`tests/suggest_fixtures.py`. Nothing touches Contacts.
"""

import io
import json
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from glovebox import cli
from glovebox.access import GATE_ORIGIN, Access
from glovebox.cli import CONFIG_REQUIRED
from glovebox.contacts.book import FILE_REFUSED, YES_REFUSED, Refusal
from glovebox.contacts.card import Card
from glovebox.suggest import command
from tests.conftest import clean_environment
from tests.fake_book import FakeBook
from tests.fake_framework import FakeContainer, FakeFramework, factory_of
from tests.reconcile_world import World as ReconcileWorld
from tests.suggest_fixtures import NOW_AT, Session, converse
from tests.suggest_world import Terminal, World, make_world

BOB = "+4915550101"
BOB_JID = "4915550101@s.whatsapp.net"
LID = "98765432101234@lid"
CARA = "+4915550102"
HIDDEN_LID = "98765432109999@lid"
BOB_CARD = Card(given_name="Bob", family_name="Sample", numbers=(BOB,))
CARA_CARD = Card(given_name="Cara", family_name="Stone", numbers=(CARA,))
END_OF_COUNTS = "numbers in national form: "


@pytest.fixture
def world(tmp_path: Path) -> World:
    return make_world(tmp_path)


def lid_chat(world: World, lid: str = LID) -> None:
    """A WhatsApp chat under a LID: three days written to and one answered."""
    for age in (0, 1, 2):
        world.wacli.message(lid, age=age, sent=True)
    world.wacli.message(lid, age=3, sent=False)


def link(world: World, lid: str, number: str) -> None:
    """The session's LID map says `lid` is the phone `number` (digits)."""
    Session(world.tmp_path / "session.db").link(lid.removesuffix("@lid"), number)


def run(world: World, book: FakeBook, *, typed: str = "", terminal: bool = True) -> tuple[int, str]:
    """`label suggest` over `book`, on a terminal or not."""
    out = Terminal() if terminal else io.StringIO()
    stdin = Terminal(typed) if terminal else io.StringIO(typed)
    status = command.run(
        world.config,
        top=command.DEFAULT_TOP,
        region=None,
        now=NOW_AT,
        out=out,
        stdin=stdin,
        live=book,
    )
    return status, out.getvalue()


def counts_of(output: str) -> str:
    """The counts the command printed first, up to the line about numbers in national form."""
    return output.partition(END_OF_COUNTS)[0] + END_OF_COUNTS


def reconcile(world: World) -> ReconcileWorld:
    return ReconcileWorld(world.db, Access(world.db))


def gate_state(db: Path) -> list[tuple[object, ...]]:
    """Every row of the tables a reconciliation or a label could change."""
    with closing(sqlite3.connect(db)) as database:
        return [
            *database.execute("select identity, label, origin from contact_labels order by 1"),
            *database.execute("select identity, card_identity from contact_ties order by 1, 2"),
            *database.execute("select * from reconciliation"),
        ]


def run_cli(
    world: World,
    *args: str,
    book: FakeBook | None = None,
    framework: FakeFramework | None = None,
    constructed: list[str] | None = None,
) -> tuple[int, str, str]:
    """The command line as the operator types it: status, stdout and stderr."""
    out, err = io.StringIO(), io.StringIO()
    status = cli.run(
        ["label", "suggest", "--config", str(world.config), *args],
        clean_environment(world.db),
        out,
        err,
        Terminal(""),
        book=book,
        framework=None if framework is None else factory_of(framework, constructed),
        now=NOW_AT,
    )
    return status, out.getvalue(), err.getvalue()


# -- the people come from the live book, and the counts come first


def test_the_counts_of_the_reconciliation_come_first_and_name_no_one(world: World) -> None:
    converse(world.messages, "ella@example.test", sent=[0, 1, 2], received=[3])
    Access(world.db).set_contact_label(BOB, "Bob Sample")  # labeled by hand: its origin is gate
    book = FakeBook(Card(given_name="Robert", family_name="Sample", numbers=(BOB,)))

    status, output = run(world, book, terminal=False)

    assert status == 0
    counts = counts_of(output)
    assert output.startswith(counts)
    assert counts.splitlines()[:2] == [
        "contacts: iCloud (CardDAV, default container), 1 cards read, region none",
        "labels in the gate: 1 identities, last reconciled never",
    ]
    assert "for people on a card (1 cards, 1 identities; 0 more follow their card):" in counts
    assert "Robert" not in counts and "Bob Sample" not in counts and BOB not in counts
    assert f"`glovebox label import --config {world.config}`" in output
    assert book.reads == 1


def test_no_hint_to_run_label_import_where_the_plan_has_nothing_to_change(world: World) -> None:
    status, output = run(world, FakeBook(BOB_CARD), terminal=False)

    assert status == 0
    assert "label import" not in output


def test_the_run_leaves_the_gate_as_it_was_when_nothing_is_confirmed(world: World) -> None:
    lid_chat(world)
    link(world, LID, "4915550101")
    book = FakeBook(BOB_CARD)
    before = gate_state(world.db)

    unanswered, _ = run(world, book, terminal=False)  # the bulk question gets no answer
    declined, output = run(world, book, typed="n\n")

    assert (unanswered, declined) == (1, 1)
    assert "nothing written" in output
    assert gate_state(world.db) == before
    assert Access(world.db).last_reconciliation() is None


def test_nothing_is_said_of_an_address_book_file_to_delete(world: World) -> None:
    _, output = run(world, FakeBook(BOB_CARD), terminal=False)

    assert "to delete the address book you exported" not in output
    assert ".vcf" not in output


# -- --yes, a file and a refused book


def test_the_command_line_refuses_yes_and_a_file_before_anything_is_read(world: World) -> None:
    book = FakeBook(BOB_CARD)
    before = gate_state(world.db)

    yes = run_cli(world, "--yes", book=book)
    named = run_cli(world, "contacts-export.txt", book=book)
    both = run_cli(world, "--yes", "contacts-export.txt", book=book)

    assert yes == (1, "", f"glovebox: {YES_REFUSED}\n")
    assert named == (1, "", f"glovebox: {FILE_REFUSED}\n")
    assert both == yes  # the same fixed lines as before, `--yes` first
    assert book.reads == 0
    assert gate_state(world.db) == before


def run_cli_without_config(
    world: World, *args: str, book: FakeBook | None = None
) -> tuple[int, str, str]:
    """`label suggest` typed with no `--config`: status, stdout and stderr."""
    out, err = io.StringIO(), io.StringIO()
    status = cli.run(
        ["label", "suggest", *args],
        clean_environment(world.db),
        out,
        err,
        Terminal(""),
        book=book,
        now=NOW_AT,
    )
    return status, out.getvalue(), err.getvalue()


def test_yes_and_a_file_are_refused_with_their_fixed_lines_even_without_a_config(
    world: World,
) -> None:
    book = FakeBook(BOB_CARD)
    before = gate_state(world.db)

    yes = run_cli_without_config(world, "--yes", book=book)
    named = run_cli_without_config(world, "contacts-export.txt", book=book)
    both = run_cli_without_config(world, "--yes", "contacts-export.txt", book=book)

    assert yes == (1, "", f"glovebox: {YES_REFUSED}\n")
    assert named == (1, "", f"glovebox: {FILE_REFUSED}\n")
    assert both == yes
    assert book.reads == 0
    assert gate_state(world.db) == before


def test_a_plain_run_without_a_config_still_needs_one_and_reads_nothing(world: World) -> None:
    book = FakeBook(BOB_CARD)

    status, out, err = run_cli_without_config(world, book=book)

    assert (status, out) == (1, "")
    assert err == f"glovebox: {CONFIG_REQUIRED}\n"
    assert book.reads == 0


def test_the_flag_that_chose_the_live_book_is_gone(world: World) -> None:
    with pytest.raises(SystemExit):
        run_cli(world, "--contacts", book=FakeBook(BOB_CARD))


def test_a_book_that_is_not_the_whole_book_proposes_nothing_and_says_why(world: World) -> None:
    lid_chat(world)
    book = FakeBook(BOB_CARD, refuses=Refusal.PERMISSION_DENIED)
    before = gate_state(world.db)

    status, out, err = run_cli(world, book=book)

    assert (status, out) == (1, "")
    assert err == f"glovebox: {Refusal.PERMISSION_DENIED.value}\n"
    assert gate_state(world.db) == before


def test_without_a_pin_nothing_is_read(world: World) -> None:
    status, out, err = run_cli(world)

    assert (status, out) == (1, "")
    assert err == f"glovebox: {Refusal.NO_PIN.value}\n"


def test_a_test_config_over_the_service_database_is_refused_before_anything_is_read(
    world: World, tmp_path: Path
) -> None:
    Access(world.db).add_account("mine", "imessage", "/chat.db")
    document = json.loads(world.config.read_text())
    document["contacts"] = {"container": "SENTINEL-MINE", "test": True}
    world.config.write_text(json.dumps(document), encoding="utf-8")
    framework = FakeFramework(FakeContainer("SENTINEL-MINE", "local", cards=[BOB_CARD]))
    constructed: list[str] = []
    before = world.db.read_bytes()

    status, out, err = run_cli(world, framework=framework, constructed=constructed)

    assert (status, out) == (1, "")
    assert err == f"glovebox: {Refusal.TEST_GATE_LIVE.value}\n"
    assert constructed == [] and world.db.read_bytes() == before


def test_the_region_of_the_config_is_the_default_of_the_run(world: World) -> None:
    document = json.loads(world.config.read_text())
    document["contacts"] = {"container": "SENTINEL-MINE", "test": True, "default_region": "DE"}
    world.config.write_text(json.dumps(document), encoding="utf-8")
    framework = FakeFramework(
        FakeContainer(
            "SENTINEL-MINE", "local", cards=[Card(given_name="Dora", numbers=("01512 34",))]
        )
    )

    status, out, err = run_cli(world, framework=framework)

    assert (status, err) == (0, "")
    assert "region DE" in out


# -- ties


def test_a_confirmed_person_is_written_with_the_ties_of_the_ids_found_beside_the_number(
    world: World,
) -> None:
    lid_chat(world)
    link(world, LID, "4915550101")

    status, output = run(world, FakeBook(BOB_CARD), typed="y\n")

    assert status == 0
    assert "1\tBob Sample\t" in output and f"ties: {LID} to {BOB}" in output
    assert "wrote 2 label(s)" in output and "wrote 1 tie(s)" in output
    access = Access(world.db)
    assert access.contact_ties() == [(LID, BOB)]
    assert access.contact_label_origins() == [
        (BOB, "Bob Sample", GATE_ORIGIN),
        (LID, "Bob Sample", GATE_ORIGIN),
    ]
    assert access.last_reconciliation() is None  # a label suggest is no reconciliation


def test_a_tie_is_written_only_with_the_confirmation_of_its_persons_line(world: World) -> None:
    lid_chat(world)
    link(world, LID, "4915550101")

    declined, _ = run(world, FakeBook(BOB_CARD), typed="n\n")

    assert declined == 1
    assert Access(world.db).contact_ties() == []
    assert Access(world.db).contact_labels() == []


def test_a_rename_in_contacts_reaches_the_lid_through_its_tie(world: World) -> None:
    lid_chat(world)
    link(world, LID, "4915550101")
    book = FakeBook(BOB_CARD)
    run(world, book, typed="y\n")
    book.replace(Card(given_name="Robert", family_name="Sample", numbers=(BOB,)))

    result = reconcile(world).run(book, typed="y\n")

    assert result.status == 0
    assert "(tie)" in result.out
    labels = reconcile(world).labels()
    assert labels == {BOB: ("Robert Sample", "contacts"), LID: ("Robert Sample", "contacts")}


def test_an_id_with_no_number_is_labeled_in_the_gate_alone_and_never_tied(world: World) -> None:
    lid_chat(world, HIDDEN_LID)  # no map joins it to a number, and it is on no card
    book = FakeBook(BOB_CARD)

    status, output = run(world, book, typed="Hidden Person\n")

    assert status == 0
    assert f"u1 {HIDDEN_LID}" in output and "wrote 1 label(s)" in output
    assert "wrote 0 tie(s)" in output
    access = Access(world.db)
    assert access.contact_label_origins() == [(HIDDEN_LID, "Hidden Person", GATE_ORIGIN)]
    assert access.contact_ties() == []
    assert "1 in the gate only" in reconcile(world).run(book, terminal=False).out


def test_a_person_on_no_card_gets_a_label_in_the_gate_only_and_its_ties_to_the_number(
    world: World,
) -> None:
    converse(world.messages, BOB, sent=[0, 1, 2], received=[3])
    lid_chat(world)
    link(world, LID, "4915550101")
    book = FakeBook(CARA_CARD)

    status, output = run(world, book, typed="Bob Sample\n")

    assert status == 0
    assert f"ties: {LID} to {BOB}" in output
    access = Access(world.db)
    assert access.contact_label_origins() == [
        (BOB, "Bob Sample", GATE_ORIGIN),
        (LID, "Bob Sample", GATE_ORIGIN),
    ]
    assert access.contact_ties() == [(LID, BOB)]
    assert book.reads == 1


def test_a_tie_that_a_store_newly_gives_is_listed_on_its_persons_line_and_written_with_it(
    world: World,
) -> None:
    # The LID was labeled by hand before the cutover, so it has no tie. The person is within
    # `--top`: the tie is on the plan's row and written with the bulk answer.
    lid_chat(world)
    link(world, LID, "4915550101")
    Access(world.db).set_contact_label(LID, "Bobby")

    status, output = run(world, FakeBook(BOB_CARD), typed="y\n")

    assert status == 0
    assert f"ties: {LID} to {BOB}" in output
    access = Access(world.db)
    assert access.contact_ties() == [(LID, BOB)]
    assert dict(access.contact_labels()) == {BOB: "Bob Sample", LID: "Bobby"}  # not relabeled


def test_a_newly_given_tie_of_a_person_with_nothing_left_to_label_is_asked_on_its_own_line(
    world: World,
) -> None:
    lid_chat(world)
    link(world, LID, "4915550101")
    for identity in (BOB, LID):
        Access(world.db).set_contact_label(identity, "Bob Sample")
    book = FakeBook(BOB_CARD)

    declined, output = run(world, book, typed="n\n")

    assert declined == 1
    assert "labeled IDs that a store now ties to a card (1):" in output
    assert f"{LID} to {BOB}" in output
    assert "t1 Bob Sample, 1 ID: record the tie(s)? [y/N] " in output
    assert Access(world.db).contact_ties() == []

    status, output = run(world, book, typed="y\n")

    assert status == 0
    assert "wrote 1 tie(s)" in output and "wrote 0 label(s)" not in output
    assert Access(world.db).contact_ties() == [(LID, BOB)]

    status, output = run(world, book, typed="")  # once recorded it is listed no more
    assert "labeled IDs that a store now ties" not in output


def a_person_to_label_and_a_tie_to_record(world: World) -> FakeBook:
    """Bob, whose LID was labeled by hand and is now tied to his number by the map (a tie line
    to record), and Cara, a number on no card (a label line to answer)."""
    lid_chat(world)
    link(world, LID, "4915550101")
    for identity in (BOB, LID):
        Access(world.db).set_contact_label(identity, "Bob Sample")
    converse(world.messages, CARA, sent=[0, 1, 2], received=[3])
    return FakeBook(BOB_CARD)


def test_q_at_a_label_question_stops_the_tie_questions_too(world: World) -> None:
    book = a_person_to_label_and_a_tie_to_record(world)

    status, output = run(world, book, typed="q\ny\n")

    assert status == 1
    assert f"u1 {CARA}: label?" in output
    assert "record the tie(s)?" not in output  # the `y` that follows is never read as an answer
    assert Access(world.db).contact_ties() == []
    assert dict(Access(world.db).contact_labels()) == {BOB: "Bob Sample", LID: "Bob Sample"}


def test_q_keeps_what_was_confirmed_before_it_and_writes_no_tie_after_it(world: World) -> None:
    book = a_person_to_label_and_a_tie_to_record(world)
    dora = "+4915550104"
    converse(world.messages, dora, sent=[0, 1, 2], received=[3])
    book.replace(BOB_CARD, Card(given_name="Dora", family_name="Quinn", numbers=(dora,)))

    status, output = run(world, book, typed="y\nq\ny\n")

    assert status == 0
    assert "wrote 1 label(s)" in output and "wrote 0 tie(s)" in output
    assert "record the tie(s)?" not in output
    assert dict(Access(world.db).contact_labels())[dora] == "Dora Quinn"
    assert CARA not in dict(Access(world.db).contact_labels())
    assert Access(world.db).contact_ties() == []


def test_a_label_question_that_is_skipped_does_not_stop_the_tie_questions(world: World) -> None:
    book = a_person_to_label_and_a_tie_to_record(world)

    status, output = run(world, book, typed="\ny\n")  # Enter skips Cara, `y` records the tie

    assert status == 0
    assert "t1 Bob Sample, 1 ID: record the tie(s)? [y/N] " in output
    assert Access(world.db).contact_ties() == [(LID, BOB)]


def test_the_end_of_the_input_at_a_label_question_asks_no_tie_question(world: World) -> None:
    book = a_person_to_label_and_a_tie_to_record(world)

    status, output = run(world, book, typed="")

    assert status == 1
    assert "record the tie(s)?" not in output
    assert Access(world.db).contact_ties() == []


def test_q_between_label_questions_leaves_the_later_ones_unasked(world: World) -> None:
    book = a_person_to_label_and_a_tie_to_record(world)
    eve = "+4915550105"
    converse(world.messages, eve, sent=[0, 1, 2], received=[3])

    status, output = run(world, book, typed="Cara Stone\nq\nEve Late\ny\n")

    assert status == 0
    assert f"u2 {eve}: label?" in output and "u3 " not in output
    assert "record the tie(s)?" not in output
    labels = dict(Access(world.db).contact_labels())
    assert labels[CARA] == "Cara Stone" and eve not in labels
    assert Access(world.db).contact_ties() == []


def test_the_end_of_the_input_at_the_bulk_question_asks_no_label_and_no_tie_question(
    world: World,
) -> None:
    # Dora is the bulk question's, Eve a number on no card (a label question), and Bob's LID
    # a tie to record: after the end of the input at the bulk question none of the rest is asked.
    lid_chat(world)
    link(world, LID, "4915550101")
    for identity in (BOB, LID):
        Access(world.db).set_contact_label(identity, "Bob Sample")
    dora, eve = "+4915550104", "+4915550105"
    for number in (dora, eve):
        converse(world.messages, number, sent=[0, 1, 2], received=[3])
    book = FakeBook(BOB_CARD, Card(given_name="Dora", family_name="Quinn", numbers=(dora,)))
    before = gate_state(world.db)

    status, output = run(world, book, typed="")

    assert status == 1
    assert "write 1 label(s) for 1 contact(s)? [y/N] " in output
    assert "label?" not in output and "record the tie(s)?" not in output
    assert f"u1  imessage {eve}" in output  # the line is listed: it is only not asked
    assert output.endswith("nothing written\n")
    assert gate_state(world.db) == before


def test_a_newly_given_tie_is_listed_on_a_pipe_and_never_written_there(world: World) -> None:
    lid_chat(world)
    link(world, LID, "4915550101")
    for identity in (BOB, LID):
        Access(world.db).set_contact_label(identity, "Bob Sample")

    status, output = run(world, FakeBook(BOB_CARD), terminal=False)

    assert status == 0
    assert "labeled IDs that a store now ties to a card (1):" in output
    assert "no question is asked" in output
    assert Access(world.db).contact_ties() == []


def test_an_id_that_a_store_now_ties_to_a_second_card_is_tied_twice_and_follows_neither(
    world: World,
) -> None:
    lid_chat(world)
    link(world, LID, "4915550101")
    book = FakeBook(BOB_CARD, CARA_CARD)
    run(world, book, typed="y\n")
    assert Access(world.db).contact_ties() == [(LID, BOB)]
    # The contact changed their number: the map now says another card's.
    with closing(sqlite3.connect(world.tmp_path / "session.db")) as database, database:
        database.execute("update whatsmeow_lid_map set pn = '4915550102'")

    status, output = run(world, book, typed="y\n")

    assert status == 0
    assert f"ties: {LID} to {CARA}" in output
    assert Access(world.db).contact_ties() == [(LID, BOB), (LID, CARA)]
    assert dict(Access(world.db).contact_labels())[LID] == "Bob Sample"  # the label it had
    kept = reconcile(world).run(book, terminal=False).out
    assert "1 tied to two cards" in kept
    # A rename of either card now leaves the LID as it is, and says so.
    book.replace(Card(given_name="Roberta", family_name="Sample", numbers=(BOB,)), CARA_CARD)
    reconcile(world).run(book, typed="y\n")
    assert reconcile(world).labels()[LID][0] == "Bob Sample"


def test_a_number_that_two_cards_hold_gets_no_tie_for_the_id_joined_to_it(world: World) -> None:
    lid_chat(world)
    link(world, LID, "4915550101")
    twin = Card(given_name="Bobby", family_name="Twin", numbers=(BOB,))

    status, output = run(world, FakeBook(BOB_CARD, twin), terminal=False)

    assert status == 0
    assert "duplicate identities dropped: 1" in output
    assert "ties:" not in output
    assert Access(world.db).contact_ties() == []


def test_a_label_that_lands_while_the_questions_are_asked_is_kept_and_so_is_its_tie_left_out(
    world: World,
) -> None:
    lid_chat(world)
    link(world, LID, "4915550101")

    class Meanwhile(Terminal):
        """A terminal whose operator labels the LID from another shell as the question is read."""

        def readline(self, size: int = -1, /) -> str:  # type: ignore[override]
            Access(world.db).set_contact_label(LID, "Boss")
            return super().readline(size)

    out = Terminal()
    status = command.run(
        world.config,
        top=100,
        region=None,
        now=NOW_AT,
        out=out,
        stdin=Meanwhile("y\n"),
        live=FakeBook(BOB_CARD),
    )

    assert status == 0
    assert "1 already labeled meanwhile, left as they are" in out.getvalue()
    assert "wrote 0 tie(s)" in out.getvalue()
    access = Access(world.db)
    assert dict(access.contact_labels()) == {BOB: "Bob Sample", LID: "Boss"}
    assert access.contact_ties() == []


# -- the safeguards of GLB-2.04 hold over the live book (the others are in the modules that run
# over the same fake book: typed-only mail senders, provider names discarded)


def test_a_name_a_messenger_holds_is_offered_by_its_key_on_a_terminal_and_never_on_a_pipe(
    world: World,
) -> None:
    for age in (0, 1, 2):
        world.wacli.message(BOB_JID, age=age, sent=True)
    world.wacli.message(BOB_JID, age=3, sent=False)
    world.wacli.contact(BOB_JID, push_name="Bobby")
    book = FakeBook(CARA_CARD)

    _, piped = run(world, book, terminal=False)
    status, typed = run(world, book, typed="!a\n")

    assert "Bobby" not in piped and "a name is held (shown on a terminal only)" in piped
    assert status == 0 and "!a) Bobby" in typed
    assert dict(Access(world.db).contact_labels()) == {BOB_JID: "Bobby"}
    assert Access(world.db).contact_ties() == []  # a number's own chat has nothing to tie


def test_the_counts_carry_no_name_a_card_holds(world: World) -> None:
    secret = "SENTINEL-CARD-NAME-4471"
    Access(world.db).set_contact_label(CARA, "Old Name")
    book = FakeBook(Card(given_name=secret, family_name="Renamed", numbers=(CARA,)))

    _, output = run(world, book, terminal=False)

    assert "for people on a card (1 cards, 1 identities;" in output
    assert secret not in counts_of(output)
