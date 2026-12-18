"""`glovebox label suggest`: proposing the contacts the operator talks to (GLB-1.54).

The operator runs the command on the Mac, reads the plan and confirms it. These tests drive the
command line as the operator does, over a synthetic vCard and synthetic `chat.db` and `wacli.db`
files, and read the written labels back with `label list`. The clock is the pinned
`tests.conftest.NOW` (2026-01-10 12:00 UTC); a message "N days ago" is on the morning of the day
N days before it. All names, addresses and numbers are fictional.
"""

import io
import shlex
import subprocess
from pathlib import Path

from glovebox.suggest import command, imessage, whatsapp
from glovebox.suggest.config import SourceConfig
from tests.conftest import operator
from tests.suggest_fixtures import (
    NOW_AT,
    SENTINEL,
    Messages,
    Wacli,
    address_book,
    at_age,
    card,
    converse,
    sidecar_config,
)

ELLA = "ella@example.test"
TOM = "tom@example.test"
ANNA = "anna@example.test"


def suggest(
    db: Path, contacts: Path, config: Path, *args: str, stdin: str | None = None
) -> subprocess.CompletedProcess[str]:
    return operator(
        db, "label", "suggest", str(contacts), "--config", str(config), *args, stdin=stdin
    )


def plan_rows(result: subprocess.CompletedProcess[str]) -> list[list[str]]:
    """The ranked lines of the plan, split into their columns."""
    return [line.split("\t") for line in result.stdout.splitlines() if line[:1].isdigit()]


def setup(tmp_path: Path) -> tuple[Path, Messages, Path]:
    """A gate database, a Messages database, and the sidecar config that names both."""
    db = tmp_path / "glovebox.db"
    operator(db, "label", "list")  # makes the gate's database
    messages = Messages(tmp_path / "chat.db")
    config = sidecar_config(tmp_path, db, {"kind": "imessage", "path": str(messages.path)})
    return db, messages, config


def test_people_are_ranked_by_the_decayed_count_of_the_days_they_were_written_to(
    tmp_path: Path,
) -> None:
    db, messages, config = setup(tmp_path)
    # Ella: contact days today, a year ago and two years ago: 1 + 0.5 + 0.25.
    converse(messages, ELLA, sent=[0, 365, 730], received=[3])
    # Tom: three days around a year ago: 0.5 + 0.4993 + 0.4986.
    converse(messages, TOM, sent=[365, 366, 367], received=[365])
    # Anna: today (written on twice, still one day), a year ago and a day older: 1 + 0.5 + 0.4993.
    converse(messages, ANNA, sent=[0, 0, 365, 366], received=[1])
    contacts = address_book(
        tmp_path,
        card("Tom Berg", emails=(TOM,)),
        card("Ella Aaltonen", emails=(ELLA,)),
        card("Anna Meyer", emails=(ANNA,)),
    )

    result = suggest(db, contacts, config, stdin="n\n")

    assert [(row[0], row[1], row[2], row[3]) for row in plan_rows(result)] == [
        ("1", "Anna Meyer", "2.00", "3 contact days"),
        ("2", "Ella Aaltonen", "1.75", "3 contact days"),
        ("3", "Tom Berg", "1.50", "3 contact days"),
    ]


def test_nothing_is_written_until_the_operator_confirms(tmp_path: Path) -> None:
    db, messages, config = setup(tmp_path)
    converse(messages, ELLA, sent=[0, 1, 2], received=[3])
    contacts = address_book(tmp_path, card("Ella Aaltonen", emails=(ELLA,)))

    declined = suggest(db, contacts, config, stdin="n\n")
    silent = suggest(db, contacts, config, stdin="")

    assert (declined.returncode, silent.returncode) == (1, 1)
    assert "nothing written" in declined.stdout
    assert operator(db, "label", "list").stdout == ""

    confirmed = suggest(db, contacts, config, stdin="y\n")

    assert confirmed.returncode == 0, confirmed.stderr
    assert operator(db, "label", "list").stdout == f"{ELLA}\tElla Aaltonen\n"


def test_yes_writes_after_the_plan_is_shown(tmp_path: Path) -> None:
    db, messages, config = setup(tmp_path)
    converse(messages, ELLA, sent=[0, 1, 2], received=[3])
    contacts = address_book(tmp_path, card("Ella Aaltonen", emails=(ELLA,)))

    result = suggest(db, contacts, config, "--yes")

    assert result.returncode == 0, result.stderr
    assert plan_rows(result)[0][1] == "Ella Aaltonen"
    assert operator(db, "label", "list").stdout == f"{ELLA}\tElla Aaltonen\n"


def test_a_person_needs_three_contact_days_and_a_message_back(tmp_path: Path) -> None:
    db, messages, config = setup(tmp_path)
    converse(messages, ELLA, sent=[0, 0, 0, 1, 1], received=[2])  # two days, however many messages
    converse(messages, TOM, sent=[0, 1, 2, 3], received=[])  # never wrote back
    converse(messages, ANNA, sent=[0, 1, 2], received=[1500])  # wrote back, outside the window
    contacts = address_book(
        tmp_path,
        card("Ella Aaltonen", emails=(ELLA,)),
        card("Tom Berg", emails=(TOM,)),
        card("Anna Meyer", emails=(ANNA,)),
    )

    result = suggest(db, contacts, config, "--yes")

    assert plan_rows(result) == []
    assert "nothing to write" in result.stdout
    assert operator(db, "label", "list").stdout == ""


def test_the_config_is_refused_unless_only_the_operator_may_read_it(tmp_path: Path) -> None:
    db = tmp_path / "glovebox.db"
    messages = Messages(tmp_path / "chat.db")
    converse(messages, ELLA, sent=[0, 1, 2], received=[3])
    contacts = address_book(tmp_path, card("Ella Aaltonen", emails=(ELLA,)))
    source = {"kind": "imessage", "path": str(messages.path)}

    for mode in (0o644, 0o640, 0o660, 0o400):
        config = sidecar_config(tmp_path, db, source, mode=mode)
        result = suggest(db, contacts, config, "--yes")
        assert result.returncode == 1, oct(mode)
        assert "0600" in result.stderr
        assert result.stdout == ""


def test_a_config_that_names_no_usable_source_is_refused(tmp_path: Path) -> None:
    db = tmp_path / "glovebox.db"
    contacts = address_book(tmp_path, card("Ella Aaltonen", emails=(ELLA,)))

    for sources in ([], [{"kind": "carrier_pigeon", "path": "x"}], [{"kind": "imessage"}]):
        config = sidecar_config(tmp_path, db, *sources)
        result = suggest(db, contacts, config, "--yes")
        assert result.returncode == 1, sources
        assert result.stdout == ""


def test_a_group_chat_never_counts(tmp_path: Path) -> None:
    db, messages, config = setup(tmp_path)
    converse(messages, TOM, sent=[0, 1], received=[2])  # two days in the chat of the two of them
    for age in (3, 4, 5):  # three more in a chat with Ella as well
        messages.message(TOM, ELLA, age=age, sent=True)
    messages.message(TOM, ELLA, age=6, sent=False)
    contacts = address_book(tmp_path, card("Tom Berg", emails=(TOM,)))

    result = suggest(db, contacts, config, "--yes")

    assert plan_rows(result) == []
    assert operator(db, "label", "list").stdout == ""


def test_a_reaction_is_no_message_to_the_person(tmp_path: Path) -> None:
    db, messages, config = setup(tmp_path)
    converse(messages, TOM, sent=[0, 1], received=[2])
    messages.message(TOM, age=3, sent=True, reaction=2001)
    contacts = address_book(tmp_path, card("Tom Berg", emails=(TOM,)))

    assert plan_rows(suggest(db, contacts, config, "--yes")) == []


def test_an_identity_on_two_cards_is_dropped_from_both(tmp_path: Path) -> None:
    db, messages, config = setup(tmp_path)
    landline = "+49 30 1234567"
    converse(messages, "+4930" + "1234567", sent=[0, 1, 2], received=[3])  # the shared landline
    converse(messages, "+491701111111", sent=[4, 5, 6], received=[7])
    converse(messages, "+491702222222", sent=[4], received=[7])
    contacts = address_book(
        tmp_path,
        card("Mom Meyer", numbers=(landline, "+49 170 1111111")),
        card("Dad Meyer", numbers=(landline, "+49 170 2222222")),
    )

    result = suggest(db, contacts, config, "--yes")

    # The landline's days count for neither, and it is labeled for neither.
    assert [(row[1], row[3], row[5]) for row in plan_rows(result)] == [
        ("Mom Meyer", "3 contact days", "1 identities")
    ]
    assert "duplicate identities dropped: 1" in result.stdout
    assert operator(db, "label", "list").stdout == "+491701111111\tMom Meyer\n"


def test_an_identity_that_has_a_label_is_left_alone_and_counted(tmp_path: Path) -> None:
    db, messages, config = setup(tmp_path)
    operator(db, "label", "add", "--contact", ELLA, "--label", "Boss")
    operator(db, "label", "add", "--contact", TOM, "--label", "Tom")
    converse(messages, ELLA, sent=[0, 1], received=[2])
    converse(messages, "+491701111111", sent=[3], received=[4])
    converse(messages, TOM, sent=[0, 1, 2], received=[3])
    contacts = address_book(
        tmp_path,
        card("Ella Aaltonen", emails=(ELLA,), numbers=("+49 170 1111111",)),
        card("Tom Berg", emails=(TOM,)),
    )

    result = suggest(db, contacts, config, "--yes")

    # Ella's days on her labeled address still count, but only her number is new. Tom has
    # nothing new at all, so he is shown as already labeled and not as a proposal.
    assert [(row[1], row[3], row[5]) for row in plan_rows(result)] == [
        ("Ella Aaltonen", "3 contact days", "1 identities")
    ]
    assert "already labeled, not proposed:\n  Tom Berg\t" in result.stdout
    assert "already labeled: 2 identities" in result.stdout
    assert operator(db, "label", "list").stdout.splitlines() == [
        "+491701111111\tElla Aaltonen",
        f"{ELLA}\tBoss",
        f"{TOM}\tTom",
    ]


def test_a_number_in_national_form_is_matched_only_with_a_default_region(
    tmp_path: Path,
) -> None:
    db, messages, config = setup(tmp_path)
    converse(messages, "+491701111111", sent=[0, 1, 2], received=[3])
    converse(messages, "+49301234567", sent=[0, 1, 2], received=[3])
    converse(messages, "+491703333333", sent=[0, 1, 2], received=[3])
    contacts = address_book(
        tmp_path,
        card("Ella Aaltonen", numbers=("0170 1111111",)),
        card("Kurt Klein", numbers=("030 (1234) 567",)),
        card("Anna Meyer", numbers=("0049 170 3333333",)),
    )

    without = suggest(db, contacts, config, stdin="n\n")
    with_region = suggest(db, contacts, config, "--default-region", "de", "--yes")

    assert plan_rows(without) == []
    assert [(row[1], row[6]) for row in plan_rows(with_region)] == [
        ("Anna Meyer", "rewritten: +491703333333"),
        ("Ella Aaltonen", "rewritten: +491701111111"),
        ("Kurt Klein", "rewritten: +49301234567"),
    ]
    assert operator(db, "label", "list").stdout.splitlines() == [
        "+491701111111\tElla Aaltonen",
        "+491703333333\tAnna Meyer",
        "+49301234567\tKurt Klein",
    ]


def test_a_rewritten_number_is_labeled_only_where_it_matched_a_message(tmp_path: Path) -> None:
    db, messages, config = setup(tmp_path)
    converse(messages, ELLA, sent=[0, 1, 2], received=[3])  # nothing under her rewritten number
    contacts = address_book(
        tmp_path, card("Ella Aaltonen", emails=(ELLA,), numbers=("0170 1111111",))
    )

    result = suggest(db, contacts, config, "--default-region", "DE", "--yes")

    assert [(row[1], row[5], row[6:]) for row in plan_rows(result)] == [
        ("Ella Aaltonen", "1 identities", [])
    ]
    assert operator(db, "label", "list").stdout == f"{ELLA}\tElla Aaltonen\n"


def test_a_card_that_cannot_be_read_is_counted_as_skipped(tmp_path: Path) -> None:
    db, messages, config = setup(tmp_path)
    contacts = address_book(
        tmp_path,
        card("Ella Aaltonen", emails=(ELLA,)),
        ["BEGIN:VCARD", "VERSION:2.1", "FN:Old Format", f"EMAIL:{TOM}", "END:VCARD"],
    )

    result = suggest(db, contacts, config, "--yes")

    assert "cards skipped (unreadable, or the name is not a valid label): 1" in result.stdout


def test_an_unknown_default_region_is_refused(tmp_path: Path) -> None:
    db, messages, config = setup(tmp_path)
    contacts = address_book(tmp_path, card("Ella Aaltonen", numbers=("0170 1111111",)))

    result = suggest(db, contacts, config, "--default-region", "ZZ", "--yes")

    assert result.returncode == 1
    assert "DE" in result.stderr


def test_a_whatsapp_id_is_derived_from_a_number_only_if_it_occurs_in_wacli(
    tmp_path: Path,
) -> None:
    db, messages, config = setup(tmp_path)
    wacli = Wacli(tmp_path / "wacli.db")
    config = sidecar_config(
        tmp_path,
        db,
        {"kind": "imessage", "path": str(messages.path)},
        {"kind": "whatsapp", "path": str(wacli.path)},
    )
    ella_jid, tom_jid = "491701111111@s.whatsapp.net", "491702222222@s.whatsapp.net"
    converse(messages, "+491701111111", sent=[0, 1], received=[2])
    wacli.message(ella_jid, age=3, sent=True)  # her third contact day, on another channel
    wacli.message(ella_jid, age=4, sent=False)
    converse(messages, "+491702222222", sent=[0, 1, 2], received=[3])  # Tom is not on WhatsApp
    contacts = address_book(
        tmp_path,
        card("Ella Aaltonen", numbers=("+49 170 1111111",)),
        card("Tom Berg", numbers=("+49 170 2222222",)),
    )

    result = suggest(db, contacts, config, "--yes")

    assert [row[1:] for row in plan_rows(result)] == [
        ["Tom Berg", "2.99", "3 contact days", "imessage", "1 identities"],
        [
            "Ella Aaltonen",
            "2.99",
            "3 contact days",
            "imessage,whatsapp",
            "2 identities",
            f"whatsapp: {ella_jid}",
        ],
    ]
    assert tom_jid not in operator(db, "label", "list").stdout
    assert operator(db, "label", "list").stdout.splitlines() == [
        "+491701111111\tElla Aaltonen",
        "+491702222222\tTom Berg",
        f"{ella_jid}\tElla Aaltonen",
    ]


def test_whatsapp_groups_never_count_and_a_chat_under_a_lid_is_an_identity_of_its_own(
    tmp_path: Path,
) -> None:
    db = tmp_path / "glovebox.db"
    operator(db, "label", "list")
    wacli = Wacli(tmp_path / "wacli.db")
    config = sidecar_config(tmp_path, db, {"kind": "whatsapp", "path": str(wacli.path)})
    jid = "491701111111@s.whatsapp.net"
    for age in (0, 1):
        wacli.message(jid, age=age, sent=True)
    wacli.message(jid, age=2, sent=False)
    for age in (2, 3, 4):  # three more days, but in a group, and under an ID of no number
        wacli.message("120363000000000001@g.us", age=age, sent=True)
        wacli.message("98765432101234@lid", age=age, sent=True)
    wacli.message("98765432101234@lid", age=5, sent=False)
    contacts = address_book(tmp_path, card("Ella Aaltonen", numbers=("+49 170 1111111",)))

    result = suggest(db, contacts, config, "--yes")

    assert plan_rows(result) == []
    assert "unmatched messenger IDs: 1" in result.stdout
    # Three in Ella's chat and four in the LID chat; the group's give none.
    assert "source 1 (whatsapp): 7 events dated" in result.stdout
    assert "LID map unavailable (session.db not found beside wacli.db)" in result.stdout


def test_top_limits_the_plan_to_the_best_and_shows_the_score_at_the_cut_line(
    tmp_path: Path,
) -> None:
    db, messages, config = setup(tmp_path)
    people = {"Ana": 0, "Bea": 10, "Cleo": 20, "Dora": 30}  # the older, the lower the score
    for name, age in people.items():
        converse(
            messages, f"{name.lower()}@example.test", sent=[age, age + 1, age + 2], received=[0]
        )
    contacts = address_book(
        tmp_path, *[card(name, emails=(f"{name.lower()}@example.test",)) for name in people]
    )

    result = suggest(db, contacts, config, "--top", "2", "--yes")

    assert [(row[0], row[1], row[2]) for row in plan_rows(result)] == [
        ("1", "Ana", "2.99"),
        ("2", "Bea", "2.94"),
    ]
    assert "cut line: rank 2 scores 2.94; 2 more are eligible, the next scores 2.88" in (
        result.stdout
    )
    assert operator(db, "label", "list").stdout.splitlines() == [
        "ana@example.test\tAna",
        "bea@example.test\tBea",
    ]


def test_top_is_capped_at_250_and_must_be_positive(tmp_path: Path) -> None:
    db, messages, config = setup(tmp_path)
    names = [f"Person {number}" for number in range(260)]
    for number in range(260):
        converse(messages, f"p{number}@example.test", sent=[0, 1, 2], received=[3])
    contacts = address_book(
        tmp_path,
        *[card(name, emails=(f"p{number}@example.test",)) for number, name in enumerate(names)],
    )

    result = suggest(db, contacts, config, "--top", "300", "--yes")

    assert "--top is capped at 250" in result.stdout
    assert len(plan_rows(result)) == 250
    assert "10 more are eligible" in result.stdout
    assert len(operator(db, "label", "list").stdout.splitlines()) == 250
    assert suggest(db, contacts, config, "--top", "0", "--yes").returncode == 1


def test_no_message_text_is_ever_selected(tmp_path: Path) -> None:
    db, messages, config = setup(tmp_path)
    wacli = Wacli(tmp_path / "wacli.db")
    both = sidecar_config(
        tmp_path,
        db,
        {"kind": "imessage", "path": str(messages.path)},
        {"kind": "whatsapp", "path": str(wacli.path)},
    )
    converse(messages, "+491701111111", sent=[0, 1, 2], received=[3])
    for age in (0, 1, 2):
        wacli.message("491701111111@s.whatsapp.net", age=age, sent=True)
    wacli.message("491701111111@s.whatsapp.net", age=3, sent=False)
    wacli.contact("491701111111@s.whatsapp.net")
    contacts = address_book(tmp_path, card("Ella Aaltonen", numbers=("+49 170 1111111",)))
    since = at_age(2000)
    sources = (
        (imessage.read_events, SourceConfig("imessage", {"path": str(messages.path)})),
        (whatsapp.read_events, SourceConfig("whatsapp", {"path": str(wacli.path)})),
    )

    result = suggest(db, contacts, both, "--yes")
    assert result.returncode == 0, result.stderr
    assert SENTINEL not in result.stdout + result.stderr
    for read, source in sources:
        events = read(source, since).events
        assert len(events) == 4 and SENTINEL not in repr(events)

    # The same run over databases that have no column a message's text could be read from.
    messages.without_content_columns()
    wacli.without_content_columns()
    for read, source in sources:
        assert len(read(source, since).events) == 4
    assert suggest(db, contacts, both, "--yes").returncode == 0


def test_the_gate_database_is_not_touched_until_the_operator_confirms(tmp_path: Path) -> None:
    db, messages, config = setup(tmp_path)
    converse(messages, ELLA, sent=[0, 1, 2], received=[3])
    contacts = address_book(tmp_path, card("Ella Aaltonen", emails=(ELLA,)))
    before = db.read_bytes()

    suggest(db, contacts, config, stdin="n\n")

    assert db.read_bytes() == before


def test_the_summary_counts_and_the_cleanup_line_follow_the_plan(tmp_path: Path) -> None:
    db, messages, config = setup(tmp_path)
    converse(messages, ELLA, sent=[0, 1, 2], received=[3])
    contacts = address_book(
        tmp_path,
        card("Ella Aaltonen", emails=(ELLA,)),
        card("Tom Berg", emails=(TOM,)),
        card("Meyer, Anna", emails=(ANNA,)),
    )

    result = suggest(db, contacts, config, "--yes")

    lines = result.stdout.splitlines()
    assert "cards read: 3" in lines
    assert "cards matched: 1" in lines
    assert "cards skipped (unreadable, or the name is not a valid label): 1" in lines
    assert "already labeled: 0 identities" in lines
    assert "duplicate identities dropped: 0" in lines
    assert "unmatched messenger IDs: 0" in lines
    assert any(
        line.startswith(
            "source 1 (imessage): 4 events dated 2026-01-07 to 2026-01-10, "
            "scanned 2023-01-11 to 2026-01-10, read in "
        )
        for line in lines
    )
    assert "wrote 1 label(s)" in lines
    assert lines[-1] == f"to delete the address book you exported: rm {contacts}"


def test_a_quoted_home_path_with_spaces_is_expanded_for_reading_and_for_the_cleanup_line(
    tmp_path: Path,
) -> None:
    db, messages, config = setup(tmp_path)
    converse(messages, ELLA, sent=[0, 1, 2], received=[3])
    home = tmp_path / "home"
    folder = home / "Documents" / "glovebox sidecar"
    folder.mkdir(parents=True)
    book = folder / "iCloud Contacts.vcf"
    book.write_text("\r\n".join(card("Ella Aaltonen", emails=(ELLA,))) + "\r\n", encoding="utf-8")
    typed = Path("~/Documents/glovebox sidecar/iCloud Contacts.vcf")  # the shell leaves `~` alone

    result = operator(
        db, "label", "suggest", str(typed), "--config", str(config), "--yes", HOME=str(home)
    )

    assert result.returncode == 0, result.stderr
    assert operator(db, "label", "list").stdout == f"{ELLA}\tElla Aaltonen\n"
    assert result.stdout.splitlines()[-1] == (
        f"to delete the address book you exported: rm {shlex.quote(str(book))}"
    )
    assert book.is_file()


def test_each_configured_source_is_named_by_its_place_and_reports_the_period_it_scanned(
    tmp_path: Path,
) -> None:
    db, messages, _ = setup(tmp_path)
    converse(messages, ELLA, sent=[0, 1, 2], received=[3])
    empty = Messages(tmp_path / "other-chat.db")
    config = sidecar_config(
        tmp_path,
        db,
        {"kind": "imessage", "path": str(messages.path)},
        {"kind": "imessage", "path": str(empty.path)},
    )
    contacts = address_book(tmp_path, card("Ella Aaltonen", emails=(ELLA,)))

    result = suggest(db, contacts, config, "--yes")

    lines = [line for line in result.stdout.splitlines() if line.startswith("source ")]
    assert [line.split(" read in ")[0] for line in lines] == [
        "source 1 (imessage): 4 events dated 2026-01-07 to 2026-01-10, "
        "scanned 2023-01-11 to 2026-01-10,",
        "source 2 (imessage): 0 events, scanned 2023-01-11 to 2026-01-10,",
    ]
    assert str(tmp_path) not in "".join(lines)


def test_a_number_known_only_to_whatsapp_is_kept_as_the_rewrite_its_id_confirms(
    tmp_path: Path,
) -> None:
    db = tmp_path / "glovebox.db"
    operator(db, "label", "list")
    wacli = Wacli(tmp_path / "wacli.db")
    config = sidecar_config(tmp_path, db, {"kind": "whatsapp", "path": str(wacli.path)})
    jid = "491701111111@s.whatsapp.net"
    for age in (0, 1, 2):
        wacli.message(jid, age=age, sent=True)
    wacli.message(jid, age=3, sent=False)
    contacts = address_book(
        tmp_path,
        card("Ella Aaltonen", numbers=("0170 1111111",)),
        card("Tom Berg", numbers=("0170 2222222",)),  # not on WhatsApp: the guess stays out
    )

    result = suggest(db, contacts, config, "--default-region", "DE", "--yes")

    assert [row[1:2] + row[5:] for row in plan_rows(result)] == [
        ["Ella Aaltonen", "2 identities", "rewritten: +491701111111", f"whatsapp: {jid}"]
    ]
    assert operator(db, "label", "list").stdout.splitlines() == [
        "+491701111111\tElla Aaltonen",
        f"{jid}\tElla Aaltonen",
    ]


def test_a_whatsapp_id_that_only_an_older_record_holds_is_derived_without_adding_days(
    tmp_path: Path,
) -> None:
    db, messages, _ = setup(tmp_path)
    wacli = Wacli(tmp_path / "wacli.db")
    config = sidecar_config(
        tmp_path,
        db,
        {"kind": "imessage", "path": str(messages.path)},
        {"kind": "whatsapp", "path": str(wacli.path)},
    )
    jid = "491701111111@s.whatsapp.net"
    for age in (2000, 2001, 2002):  # before the 3-year window: they score nothing
        wacli.message(jid, age=age, sent=True)
    converse(messages, "+491701111111", sent=[0, 1], received=[2])
    contacts = address_book(tmp_path, card("Ella Aaltonen", numbers=("+49 170 1111111",)))

    result = suggest(db, contacts, config, "--yes")

    assert plan_rows(result) == []  # two contact days only: the old WhatsApp days are no help
    converse(messages, "+491701111111", sent=[3], received=[])

    result = suggest(db, contacts, config, "--yes")

    assert [row[1:] for row in plan_rows(result)] == [
        [
            "Ella Aaltonen",
            "2.99",
            "3 contact days",
            "imessage",
            "2 identities",
            f"whatsapp: {jid}",
        ]
    ]


class TerminalWhereAnotherCommandLabels(io.StringIO):
    """The operator's terminal: when the question is shown, and so the plan is open, another
    operator command labels a contact."""

    def __init__(self, db: Path, contact: str, label: str) -> None:
        super().__init__()
        self._command = (db, contact, label)

    def write(self, text: str, /) -> int:
        if text.endswith("[y/N] "):
            db, contact, label = self._command
            operator(db, "label", "add", "--contact", contact, "--label", label)
        return super().write(text)


def test_a_label_added_while_the_plan_is_open_is_kept_and_not_counted_as_written(
    tmp_path: Path,
) -> None:
    db, messages, config = setup(tmp_path)
    converse(messages, ELLA, sent=[0, 1, 2], received=[3])
    converse(messages, TOM, sent=[0, 1, 2], received=[3])
    contacts = address_book(
        tmp_path, card("Ella Aaltonen", emails=(ELLA,)), card("Tom Berg", emails=(TOM,))
    )
    out = TerminalWhereAnotherCommandLabels(db, ELLA, "Boss")

    status = command.run(
        contacts,
        config,
        top=100,
        region=None,
        yes=False,
        now=NOW_AT,
        out=out,
        stdin=io.StringIO("y\n"),
    )

    assert status == 0
    assert operator(db, "label", "list").stdout.splitlines() == [
        f"{ELLA}\tBoss",
        f"{TOM}\tTom Berg",
    ]
    assert "[y/N] wrote 1 label(s)\n1 already labeled meanwhile, left as they are\n" in (
        out.getvalue()
    )
