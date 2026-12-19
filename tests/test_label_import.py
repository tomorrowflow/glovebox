"""Importing contact labels from an exported vCard address book (GLB-1.47).

The operator runs `glovebox label import FILE.vcf` on the gate host: the command shows what it
would write, and writes only when the operator confirms. These tests drive the command line as
the operator does and read the result back with `label list`. All names, addresses and numbers
are fictional.
"""

import sqlite3
from pathlib import Path

import pytest

from glovebox.access import Access, AccessError
from glovebox.label_import import write_label_identities, write_labels
from tests.conftest import operator
from tests.test_labels import JURGEN, labelled

# A fictional address book as iCloud's "Export vCard" writes it: one file, both versions, lines
# folded at 75 octets, commas escaped, groups on properties, a photo that is read past.
ADDRESS_BOOK = [
    "BEGIN:VCARD",
    "VERSION:3.0",
    "N:Aaltonen;Ella;;;",
    "FN:Ella Aal",
    " tonen",
    "EMAIL;type=INTERNET;type=HOME;type=pref:Ella@Example.test",
    "EMAIL;type=INTERNET;type=WORK:ella.work@example.test",
    "TEL;type=CELL;type=VOICE;type=pref:+49 170 1234567",
    "TEL;type=HOME:+49 (0) 30 1234567",
    "PHOTO;ENCODING=b;TYPE=JPEG:/9j/4AAQSkZJRgABAQ",
    " AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA",
    "END:VCARD",
    "BEGIN:VCARD",
    "VERSION:4.0",
    f"FN:{JURGEN} Müller",
    "item1.EMAIL;TYPE=work:juergen@example.test",
    "TEL;VALUE=uri;TYPE=cell:tel:+49-170-7654321;ext=12",
    "END:VCARD",
    "BEGIN:VCARD",
    "VERSION:3.0",
    "FN:Meyer\\, Anna",
    "EMAIL:anna@example.test",
    "END:VCARD",
    "BEGIN:VCARD",
    "VERSION:4.0",
    "N:Berg;Tom;;;",
    "EMAIL:tom@example.test",
    "TEL:0170 5551234",
    "END:VCARD",
    "BEGIN:VCARD",
    "VERSION:3.0",
    "FN:Nina Kurz",
    "TEL:030 123456",
    "END:VCARD",
    "BEGIN:VCARD",
    "VERSION:3.0",
    "FN:Otto Quiet",
    "NOTE:no way to reach him",
    "END:VCARD",
]


def card_file(tmp_path: Path, *lines: str) -> Path:
    path = tmp_path / "contacts.vcf"
    path.write_text("\r\n".join(lines) + "\r\n", encoding="utf-8")
    return path


def test_the_plan_is_shown_first_and_nothing_is_written_until_the_operator_confirms(
    tmp_path: Path,
) -> None:
    db = tmp_path / "glovebox.db"
    contacts = card_file(
        tmp_path,
        "BEGIN:VCARD",
        "VERSION:3.0",
        "FN:Ella Aaltonen",
        "EMAIL:Ella@Example.test",
        "END:VCARD",
    )

    declined = operator(db, "label", "import", str(contacts), stdin="n\n")
    assert declined.returncode == 1
    assert declined.stdout.splitlines()[0] == "ella@example.test\tElla Aaltonen\tnew"
    assert operator(db, "label", "list").stdout == ""

    confirmed = operator(db, "label", "import", str(contacts), stdin="y\n")
    assert confirmed.returncode == 0, confirmed.stderr
    assert confirmed.stdout.splitlines()[0] == "ella@example.test\tElla Aaltonen\tnew"
    assert operator(db, "label", "list").stdout == "ella@example.test\tElla Aaltonen\n"


def test_a_multi_card_address_book_is_planned_card_by_card_and_written_on_confirmation(
    tmp_path: Path,
) -> None:
    db = tmp_path / "glovebox.db"
    labelled(db, "label", "add", "--contact", "ella.work@example.test", "--label", "Boss")
    labelled(db, "label", "add", "--contact", "juergen@example.test", "--label", f"{JURGEN} Müller")
    labelled(db, "label", "add", "--contact", "someone@example.test", "--label", "Someone")
    contacts = card_file(tmp_path, *ADDRESS_BOOK)

    shown = operator(db, "label", "import", str(contacts), stdin="y\n")

    assert shown.returncode == 0, shown.stderr
    assert shown.stdout.splitlines() == [
        "+491701234567\tElla Aaltonen\tnew",
        "+491707654321\tJürgen Müller\tnew",
        "+49301234567\tElla Aaltonen\tnew",
        "ella.work@example.test\tElla Aaltonen\trelabel (Boss → Ella Aaltonen)",
        "ella@example.test\tElla Aaltonen\tnew",
        f"juergen@example.test\t{JURGEN} Müller\tsame",
        "tom@example.test\tTom Berg\tnew",
        "",
        "skipped:",
        '  card 3 "Meyer, Anna": the name is not a valid label (a label is 1 to 40 letters, '
        "digits, spaces, '.', '_', '-' or \"'\", and does not start or end with a space); "
        "label the contact with `label add`",
        '  card 4 "Tom Berg": the number does not start with + and a country code, '
        "and none is guessed: 0170 5551234",
        '  card 5 "Nina Kurz": the number does not start with + and a country code, '
        "and none is guessed: 030 123456",
        '  card 6 "Otto Quiet": no usable address or number',
        "write 6 label(s)? [y/N] wrote 6 label(s)",
    ]
    assert operator(db, "label", "list").stdout.splitlines() == [
        "+491701234567\tElla Aaltonen",
        "+491707654321\tJürgen Müller",
        "+49301234567\tElla Aaltonen",
        "ella.work@example.test\tElla Aaltonen",
        "ella@example.test\tElla Aaltonen",
        f"juergen@example.test\t{JURGEN} Müller",
        "someone@example.test\tSomeone",  # a label the file does not mention is never removed
        "tom@example.test\tTom Berg",
    ]


def test_yes_writes_without_asking_and_no_answer_writes_nothing(tmp_path: Path) -> None:
    db = tmp_path / "glovebox.db"
    contacts = card_file(
        tmp_path, "BEGIN:VCARD", "VERSION:4.0", "FN:Ella", "EMAIL:ella@example.test", "END:VCARD"
    )

    for typed in ("", "\n", "no\n", "yes please\n"):
        refused = operator(db, "label", "import", str(contacts), stdin=typed)
        assert refused.returncode == 1, typed
        assert refused.stdout.endswith("write 1 label(s)? [y/N] nothing written\n"), typed
    assert operator(db, "label", "list").stdout == ""

    assert operator(db, "label", "import", str(contacts), "--yes").stdout.splitlines() == [
        "ella@example.test\tElla\tnew",
        "wrote 1 label(s)",
    ]
    assert operator(db, "label", "list").stdout == "ella@example.test\tElla\n"
    again = operator(db, "label", "import", str(contacts), "--yes")
    assert again.returncode == 0
    assert again.stdout.splitlines() == ["ella@example.test\tElla\tsame", "nothing to write"]


def test_a_card_that_cannot_be_read_with_confidence_is_skipped_and_the_rest_is_read(
    tmp_path: Path,
) -> None:
    db = tmp_path / "glovebox.db"
    contacts = card_file(
        tmp_path,
        "BEGIN:VCARD",
        "VERSION:2.1",
        "FN:Old Format",
        "EMAIL:old@example.test",
        "END:VCARD",
        "BEGIN:VCARD",
        "FN:No Version",
        "EMAIL:none@example.test",
        "END:VCARD",
        "BEGIN:VCARD",
        "VERSION:3.0",
        "FN:Cut Off",
        "EMAIL:cut@example.te",  # the file ends here: this may be half an address
    )

    result = operator(db, "label", "import", str(contacts), stdin="")

    assert result.stdout.splitlines() == [
        "",
        "skipped:",
        "  card 1: the vCard version is not 3.0 or 4.0",
        "  card 2: the vCard version is not 3.0 or 4.0",
        "  card 3: the card has no END:VCARD line",
        "nothing to write",
    ]
    assert operator(db, "label", "list").stdout == ""


def test_an_address_or_number_in_cards_with_different_names_is_labeled_for_none_of_them(
    tmp_path: Path,
) -> None:
    db = tmp_path / "glovebox.db"
    contacts = card_file(
        tmp_path,
        "BEGIN:VCARD", "VERSION:3.0", "FN:Mom", "TEL:+49 30 1234567", "EMAIL:home@example.test",
        "EMAIL:mom@example.test", "END:VCARD",
        "BEGIN:VCARD", "VERSION:3.0", "FN:Dad", "TEL:+49301234567", "EMAIL:home@example.test",
        "EMAIL:dad@example.test", "END:VCARD",
        "BEGIN:VCARD", "VERSION:3.0", "FN:Mom", "EMAIL:MOM@example.test", "END:VCARD",
    )  # fmt: skip

    result = operator(db, "label", "import", str(contacts), "--yes")

    assert result.stdout.splitlines() == [
        "dad@example.test\tDad\tnew",
        "mom@example.test\tMom\tnew",
        "",
        "skipped:",
        '  card 1 "Mom": +49301234567 is also in a card with another name',
        '  card 2 "Dad": +49301234567 is also in a card with another name',
        '  card 1 "Mom": home@example.test is also in a card with another name',
        '  card 2 "Dad": home@example.test is also in a card with another name',
        "wrote 2 label(s)",
    ]


def test_values_that_are_no_address_or_number_are_skipped_with_the_value_shown_safely(
    tmp_path: Path,
) -> None:
    db = tmp_path / "glovebox.db"
    contacts = card_file(
        tmp_path,
        "BEGIN:VCARD",
        "VERSION:3.0",
        "FN:Ella",
        "EMAIL:not an address",
        "EMAIL:mailto:ella@example.test",
        "TEL:call me\x1b[31m",
        "TEL:+12",
        "TEL:+0049301234567",
        "END:VCARD",
        "BEGIN:VCARD",
        "VERSION:3.0",
        "FN:Evil\x1b[2J",
        "EMAIL:evil@example.test",
        "END:VCARD",
    )

    result = operator(db, "label", "import", str(contacts), "--yes")

    assert "\x1b" not in result.stdout
    assert result.stdout.splitlines()[:2] == ["ella@example.test\tElla\tnew", ""]
    skipped = result.stdout.splitlines()[3:-1]
    assert skipped == [
        '  card 1 "Ella": not a usable email address: not an address',
        '  card 1 "Ella": not a usable phone number: call me\\x1b[31m',
        '  card 1 "Ella": not a usable phone number: +12',
        '  card 1 "Ella": not a usable phone number: +0049301234567',
        '  card 2 "Evil\\x1b[2J": the name is not a valid label (a label is 1 to 40 letters, '
        "digits, spaces, '.', '_', '-' or \"'\", and does not start or end with a space); "
        "label the contact with `label add`",
    ]


def test_a_name_longer_than_a_label_is_skipped_and_forty_characters_are_kept(
    tmp_path: Path,
) -> None:
    db = tmp_path / "glovebox.db"
    contacts = card_file(
        tmp_path,
        "BEGIN:VCARD", "VERSION:3.0", f"FN:{'a' * 41}", "EMAIL:long@example.test", "END:VCARD",
        "BEGIN:VCARD", "VERSION:3.0", f"FN:{'b' * 40}", "EMAIL:fits@example.test", "END:VCARD",
    )  # fmt: skip

    operator(db, "label", "import", str(contacts), "--yes")

    assert operator(db, "label", "list").stdout == f"fits@example.test\t{'b' * 40}\n"


def test_a_file_that_is_no_address_book_is_refused_and_nothing_is_written(tmp_path: Path) -> None:
    db = tmp_path / "glovebox.db"
    text = tmp_path / "notes.txt"
    text.write_text("FN:Ella\nEMAIL:ella@example.test\n", encoding="utf-8")
    binary = tmp_path / "photo.jpg"
    binary.write_bytes(b"\xff\xd8\xff\xe0")

    for path in (text, binary, tmp_path / "missing.vcf"):
        result = operator(db, "label", "import", str(path), "--yes")
        assert result.returncode == 1, path
        assert result.stdout == "", path
        assert result.stderr.startswith("glovebox: "), path
    assert operator(db, "label", "list").stdout == ""


def test_a_byte_order_mark_and_old_line_endings_do_not_hide_a_card(tmp_path: Path) -> None:
    db = tmp_path / "glovebox.db"
    contacts = tmp_path / "contacts.vcf"
    contacts.write_bytes(
        b"\xef\xbb\xbfBEGIN:VCARD\rVERSION:3.0\rFN:Ella\rEMAIL:ella@example.test\rEND:VCARD\r"
    )

    operator(db, "label", "import", str(contacts), "--yes")

    assert operator(db, "label", "list").stdout == "ella@example.test\tElla\n"


def test_a_batch_with_one_refused_label_writes_none_of_it(tmp_path: Path) -> None:
    db = tmp_path / "glovebox.db"
    access = Access(db)

    with pytest.raises(AccessError):
        access.set_contact_labels([("ella@example.test", "Ella"), ("tom@example.test", "")])

    with sqlite3.connect(db) as database:
        assert database.execute("select count(*) from contact_labels").fetchone() == (0,)


def test_a_selection_is_written_under_its_labels_and_no_other_label_is_touched(
    tmp_path: Path,
) -> None:
    db = tmp_path / "glovebox.db"
    labelled(db, "label", "add", "--contact", "old@example.test", "--label", "Old")
    selection = [
        ("Ella Fitz", ("ella@example.test", "+491701234567")),
        ("Tom Berg", ("tom@example.test",)),
    ]

    assert write_labels(Access(db), selection) == 3

    assert operator(db, "label", "list").stdout.splitlines() == [
        "+491701234567\tElla Fitz",
        "ella@example.test\tElla Fitz",
        "old@example.test\tOld",
        "tom@example.test\tTom Berg",
    ]


def test_an_insert_only_write_keeps_a_label_that_exists_and_counts_what_it_wrote(
    tmp_path: Path,
) -> None:
    db = tmp_path / "glovebox.db"
    labelled(db, "label", "add", "--contact", "ella@example.test", "--label", "Boss")
    selection = [("Ella Fitz", ("ella@example.test", "tom@example.test"))]

    assert write_labels(Access(db), selection, insert_only=True) == 1

    assert operator(db, "label", "list").stdout.splitlines() == [
        "ella@example.test\tBoss",
        "tom@example.test\tElla Fitz",
    ]
    # `label import` still relabels: it writes without `insert_only`.
    assert write_labels(Access(db), selection) == 2
    assert operator(db, "label", "list").stdout.splitlines() == [
        "ella@example.test\tElla Fitz",
        "tom@example.test\tElla Fitz",
    ]


def test_the_write_names_the_identities_it_inserted_and_not_the_ones_that_kept_a_label(
    tmp_path: Path,
) -> None:
    db = tmp_path / "glovebox.db"
    labelled(db, "label", "add", "--contact", "ella@example.test", "--label", "Ella Fitz")
    # The same label text as the stored one: only the transaction knows what it inserted.
    selection = [("Ella Fitz", ("ELLA@example.test", "tom@example.test"))]

    assert write_label_identities(Access(db), selection, insert_only=True) == ["tom@example.test"]
    assert write_label_identities(Access(db), selection, insert_only=True) == []
    assert write_labels(Access(db), selection) == 2


def test_a_name_that_breaks_the_label_rule_is_reported_and_never_trimmed_or_written(
    tmp_path: Path,
) -> None:
    db = tmp_path / "glovebox.db"
    contacts = card_file(
        tmp_path,
        "BEGIN:VCARD", "VERSION:3.0", "FN:  Ella  Fitz ", "EMAIL:edges@example.test", "END:VCARD",
        "BEGIN:VCARD", "VERSION:3.0", "FN:Ella\\nFitz", "EMAIL:newline@example.test", "END:VCARD",
        "BEGIN:VCARD", "VERSION:3.0", "N:Fitz; Ella ;;;", "EMAIL:parts@example.test", "END:VCARD",
        "BEGIN:VCARD", "VERSION:3.0", "FN: ", "EMAIL:blank@example.test", "END:VCARD",
        "BEGIN:VCARD", "VERSION:3.0", "FN: ", "N:Fitz;Ella;;;", "EMAIL:fallback@example.test",
        "END:VCARD",
        "BEGIN:VCARD", "VERSION:3.0", "N:Fitz;;;;", "EMAIL:family@example.test", "END:VCARD",
        "BEGIN:VCARD", "VERSION:3.0", "FN:Ella  Fitz", "EMAIL:double@example.test", "END:VCARD",
        "BEGIN:VCARD", "VERSION:3.0", "N:;;;;", "EMAIL:nameless@example.test", "END:VCARD",
    )  # fmt: skip

    result = operator(db, "label", "import", str(contacts), "--yes")

    assert operator(db, "label", "list").stdout.splitlines() == [
        "double@example.test\tElla  Fitz",
        "fallback@example.test\tElla Fitz",
        "family@example.test\tFitz",
    ]
    not_a_label = ": the name is not a valid label"
    skipped = [
        line.split(not_a_label)[0] if not_a_label in line else line
        for line in result.stdout.splitlines()
        if line.startswith("  card")
    ]
    assert skipped == [
        '  card 1 "  Ella  Fitz "',
        '  card 2 "Ella\\nFitz"',
        '  card 3 " Ella  Fitz"',
        "  card 4: the card has no name",
        "  card 8: the card has no name",
    ]


def test_a_malformed_address_is_reported_and_never_labeled(tmp_path: Path) -> None:
    db = tmp_path / "glovebox.db"
    malformed = [
        "@example.test",
        "ella@",
        "@",
        "ella@@example.test",
        "ella@example@test",
        "ella@.example.test",
        "ella@example..test",
        "ella@example.test.",
        ".ella@example.test",
        "ella.@example.test",
        "ella..fitz@example.test",
        "ella fitz@example.test",
        '""@example.test',
        "<@example.test>",
        "Ella <ella@>",
        "ella@exa mple.test",
        "ella@[192.0.2.999]",
        "ella@[192.0.2]",
        "ella@[192.0.2.1.5]",
        "ella@[192.000.2.1]",
        "ella@[IPv6:invalid]",
        "ella@[IPv6:2001:db8::1::2]",
        "ella@[IPv6:2001:db8::g]",
        "ella@[IPv6:fe80::1%eth0]",
        "ella@[IPv6:192.0.2.1]",
        "ella@[2001:db8::1]",
        "ella@[]",
        "ella@[IPv6:]",
        "ella@[IPv6:1:2:3:4:5:6:7:8:9]",
        "ella@[192.0.2.01]",
        "ella@[x]",
        "ella@[tag:content]",
        "ella@[192.0.2.1",
        "ella@192.0.2.1]",
    ]
    contacts = card_file(
        tmp_path,
        "BEGIN:VCARD",
        "VERSION:3.0",
        "FN:Ella",
        *(f"EMAIL:{address}" for address in malformed),
        "END:VCARD",
    )

    result = operator(db, "label", "import", str(contacts), "--yes")

    reported = [line for line in result.stdout.splitlines() if line.startswith("  card")]
    assert [line.split("not a usable email address: ")[1] for line in reported] == malformed
    assert operator(db, "label", "list").stdout == ""


def test_a_valid_address_keeps_the_key_that_label_add_gives_it(tmp_path: Path) -> None:
    db = tmp_path / "glovebox.db"
    contacts = card_file(
        tmp_path,
        "BEGIN:VCARD",
        "VERSION:3.0",
        "FN:Ella",
        "EMAIL:ELLA.Fitz+news@Example.TEST",
        'EMAIL:"a\\\\ b"@example.test',
        "EMAIL:Ella Fitz <fitz@example.test>",
        "EMAIL:ella@localhost",
        "EMAIL:o'neil@example.test",
        "EMAIL:ella@[192.0.2.1]",
        "EMAIL:ella@[IPv6:2001:db8::1]",
        "EMAIL:ella@[IPV6:2001:DB8::2]",
        "EMAIL:ella@[IPv6:::ffff:192.0.2.1]",
        "EMAIL:ella@[IPv6:1:2:3:4:5:6:7:8]",
        'EMAIL:"a b"@[192.0.2.1]',
        "EMAIL:mailto:mailto@example.test?subject=Hi%20there&cc=x@example.test",
        "END:VCARD",
    )
    operator(db, "label", "import", str(contacts), "--yes")
    imported = operator(db, "label", "list").stdout.splitlines()

    for typed in (
        "ELLA.Fitz+news@Example.TEST",
        '"a\\ b"@example.test',
        "Ella Fitz <fitz@example.test>",
        "ella@localhost",
        "o'neil@example.test",
        "ella@[192.0.2.1]",
        "ella@[IPv6:2001:db8::1]",
        "ella@[IPV6:2001:DB8::2]",
        "ella@[IPv6:::ffff:192.0.2.1]",
        "ella@[IPv6:1:2:3:4:5:6:7:8]",
        '"a b"@[192.0.2.1]',
        "mailto@example.test",
    ):
        labelled(db, "label", "add", "--contact", typed, "--label", "Ella")

    assert len(imported) == 12
    assert operator(db, "label", "list").stdout.splitlines() == imported


def test_a_number_written_with_00_is_skipped_not_converted(tmp_path: Path) -> None:
    db = tmp_path / "glovebox.db"
    contacts = card_file(
        tmp_path,
        "BEGIN:VCARD", "VERSION:3.0", "FN:Ella", "TEL:0049 170 1234567", "END:VCARD",
    )  # fmt: skip

    result = operator(db, "label", "import", str(contacts), "--yes")

    assert '  card 1 "Ella": the number does not start with + and a country code' in result.stdout
    assert operator(db, "label", "list").stdout == ""
