"""The write probe: the changes to a card that exists, and two group changes (GLB-4.01).

The sync of `docs/prd/contacts-sync.md` needs exactly three changes to a card that exists (append
a number, append the marker's date, remove the hint) and four more things this module tries on
the real framework before anything is built on them: write and read back the hint, save a card
with no name into a group, take one card out of a group. Every step runs through the probe's
`Writer`, so the guard is checked on a fresh listing before each save and a card or group is
changed only if the probe can prove it made it (`find_owned`).

Each update is one save, with a read of the counts of the card's fields before and after
(`Backend.field_counts`): what it prints is whether it saved, the fetched field's count before
and after, whether every other count is as it was, and the framework's error code on a failure.
The note, the photo and the postal address of a card the operator edited by hand are counted too
(the photo and the postal address) or looked at by the operator (the note, which the framework
does not hand over without an entitlement).
"""

from datetime import date

from glovebox.contacts.marker import MARKER_WORDS
from glovebox.contacts.probe import (
    DATE_KEYS,
    Run,
    Writer,
    step,
    two_cards_in_a_group,
)
from glovebox.contacts.probe_model import (
    HINT_LABEL,
    HINT_NAME,
    AddCard,
    AddGroup,
    AddMember,
    AddRelation,
    AppendDate,
    AppendPhone,
    DateField,
    Operation,
    RelationField,
    RemoveMember,
    RemoveRelations,
    Report,
    date_markers,
)

# What a card the probe makes already holds, so that "only the change" is a count that can differ:
# a number, an address, a date and a related name of the operator's own.
OTHER_DATE = "probe date"
OTHER_RELATION = RelationField("probe relation", "Probe Other")
# A number from the reserved fictional range of `fixtures/cast.json`.
EXTRA_NUMBER = "+15550190"
# The label of a date added to a card that already carries the marker.
PROBE_DATE_LABEL = "Glovebox probe"

# Which person of the fictional cast each step uses (`probe.py` has the others).
HAND_PERSON = 0
PLAIN_PERSON = 1
NAMELESS_PHONE_PERSON = 3


def _update(
    writer: Writer,
    report: Report,
    name: str,
    identifier: str,
    operation: Operation,
    *,
    fetched: str,
    expected: dict[str, int],
) -> bool:
    """One save that changes a card, read before and after. True if it saved and the counts
    changed as `expected` says and in no other way."""
    expected = {field: change for field, change in expected.items() if change}
    backend, container = writer.backend, writer.container
    before = backend.field_counts(container, identifier)
    if before is None:
        report.line(f"{name}_card_found", False)
        return False
    outcome = writer.save([operation])
    report.line(f"{name}_save", outcome.ok)
    if not outcome.ok:
        report.failure(f"{name}_save", outcome.failure)
    after = backend.field_counts(container, identifier)
    if after is None:
        report.line(f"{name}_readback", "card_missing")
        return False
    change = after.minus(before)
    report.line(f"{name}_{fetched}_before", getattr(before, fetched))
    report.line(f"{name}_{fetched}_after", getattr(after, fetched))
    report.line(f"{name}_others_unchanged", all(field in expected for field in change))
    if change == expected:
        result = "change_only"
    elif not change:
        result = "no_change"
    elif any(field not in expected for field in change):
        result = "other_fields_changed"
    else:
        result = "wrong_change"
    report.line(f"{name}_readback", result)
    return outcome.ok and change == expected


def probe_updates(
    writer: Writer, report: Report, identifier: str, prefix: str, today: date
) -> bool:
    """The three updates of the sync on one card: a number, the marker's date, the hint written,
    read back and removed. A card the framework refuses leaves its failure as a line each."""
    card = next((c for c in writer.raw_cards(DATE_KEYS) if c.identifier == identifier), None)
    marked = card is not None and date_markers(card) > 0
    label = PROBE_DATE_LABEL if marked else MARKER_WORDS
    report.line(f"{prefix}_marker_already_there", marked)
    results = [
        step(
            report,
            f"{prefix}_number",
            lambda: _update(
                writer,
                report,
                f"{prefix}_number",
                identifier,
                AppendPhone(identifier, EXTRA_NUMBER),
                fetched="phones",
                expected={"phones": 1},
            ),
        ),
        step(
            report,
            f"{prefix}_date",
            lambda: _update(
                writer,
                report,
                f"{prefix}_date",
                identifier,
                AppendDate(identifier, DateField(label, today.year, today.month, today.day)),
                fetched="dates",
                expected={"dates": 1},
            ),
        ),
        step(report, f"{prefix}_hint", lambda: _probe_hint(writer, report, identifier, prefix)),
    ]
    return all(results)


def _probe_hint(writer: Writer, report: Report, identifier: str, prefix: str) -> bool:
    """Write the hint, read it back by its label, remove it, and see that the card is as it was
    and that the other related name stayed."""
    original = writer.backend.field_counts(writer.container, identifier)
    written = _update(
        writer,
        report,
        f"{prefix}_hint_write",
        identifier,
        AddRelation(identifier, RelationField(HINT_LABEL, HINT_NAME)),
        fetched="relations",
        expected={"relations": 1, "hints": 1, "hints_named": 1},
    )
    present = writer.backend.field_counts(writer.container, identifier)
    if present is None or present.hints == 0:
        report.line(f"{prefix}_hint_remove", "not_needed")
        return False
    removed = _update(
        writer,
        report,
        f"{prefix}_hint_remove",
        identifier,
        RemoveRelations(identifier, HINT_LABEL),
        fetched="relations",
        expected={
            "relations": -present.hints,
            "hints": -present.hints,
            "hints_named": -present.hints_named,
        },
    )
    final = writer.backend.field_counts(writer.container, identifier)
    report.line(f"{prefix}_hint_card_as_before", final == original)
    return written and removed and final == original


def probe_plain_updates(run: Run) -> bool:
    """The updates on a fictional card the probe makes."""
    saved = run.save([stocked_card(run, PLAIN_PERSON)])
    run.report.line("plain_card_save", saved.outcome.ok)
    if not saved.outcome.ok or len(saved.cards) != 1:
        run.report.failure("plain_card_save", saved.outcome.failure)
        return False
    return probe_updates(run.writer, run.report, saved.cards[0], "plain", run.today)


def probe_nameless(run: Run) -> bool:
    """Save a card with no name into a group, and say how it reads back. True if the card and the
    group are there with the card as a member."""
    report = run.report
    phone = run.cast[NAMELESS_PHONE_PERSON].phone
    saved = run.save([run.nameless_card(phone=phone), AddGroup(run.group_name(2)), AddMember(0, 0)])
    report.line("nameless_save", saved.outcome.ok)
    if not saved.outcome.ok:
        report.failure("nameless_save", saved.outcome.failure)
        return False
    report.line("nameless_card_found", len(saved.cards) == 1)
    report.line("nameless_group_found", len(saved.groups) == 1)
    if len(saved.cards) != 1 or len(saved.groups) != 1:
        return False
    card_id, group_id = saved.cards[0], saved.groups[0]
    card = next((c for c in run.writer.raw_cards() if c.identifier == card_id), None)
    report.line("nameless_name_empty", card is not None and not (card.given or card.family))
    counts = run.backend.field_counts(run.container, card_id)
    report.line("nameless_phone_kept", counts is not None and counts.phones == 1)
    group = next((g for g in run.backend.groups(run.container) if g.identifier == group_id), None)
    members = group.member_ids if group else ()
    report.line("nameless_members_after_save", len(members))
    return members == (card_id,)


def probe_leave_group(run: Run) -> bool:
    """Take one of two cards out of a group: the group keeps the other, and no card is lost."""
    report, container = run.report, run.container
    saved = two_cards_in_a_group(run, run.group_name(1))
    report.line("leave_setup_save", saved.outcome.ok)
    if not saved.outcome.ok:
        report.failure("leave_setup", saved.outcome.failure)
        return False
    if len(saved.cards) != 2 or len(saved.groups) != 1:
        return False
    leaving, staying = saved.cards
    group_id = saved.groups[0]

    def members() -> tuple[str, ...]:
        found = next((g for g in run.backend.groups(container) if g.identifier == group_id), None)
        return found.member_ids if found else ()

    report.line("leave_members_before", len(members()))
    cards_before = len(run.writer.raw_cards())
    outcome = run.writer.save([RemoveMember(leaving, group_id)])
    report.line("leave_save", outcome.ok)
    if not outcome.ok:
        report.failure("leave_save", outcome.failure)
    after = members()
    report.line("leave_members_after", len(after))
    report.line("leave_card_left_the_group", leaving not in after)
    report.line("leave_other_card_stayed", staying in after)
    report.line("leave_cards_kept", len(run.writer.raw_cards()) == cards_before)
    return outcome.ok and after == (staying,)


def stocked_card(run: Run, index: int) -> AddCard:
    """A fictional card that holds a number, an address, a date and a related name already, so
    that an update can be seen to leave them. The hand-edited card is one of these."""
    person = run.cast[index]
    other_date = DateField(OTHER_DATE, run.today.year, run.today.month, run.today.day)
    return run.card(
        index,
        phone=person.phone,
        email=person.email,
        dates=(other_date,),
        relations=(OTHER_RELATION,),
    )
