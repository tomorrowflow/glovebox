"""The reconciliation plan: what a run would change in the gate, computed from the cards of a
read and the labels the gate holds (GLB-3.04, `docs/prd/contacts-source-of-truth.md`, "The
reconciliation plan").

Everything here is a pure function of its arguments: no Contacts, no database, no terminal. The
plan is about the **adopted** cards, those with an identity that has a label in the gate. A card
is joined to a gate key by its identities alone and never by a name: an identity on two cards
belongs to neither, a messenger-only identity follows the card its tie names, and a card whose
name is no valid label is never trimmed or rewritten. A line is one card, or one identity where
it has no card.
"""

import re
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass

from glovebox.access import CONTACTS_ORIGIN, GATE_ORIGIN, LabelChange, Reconciled
from glovebox.contacts.book import BookRead
from glovebox.contacts.card import Card, card_label, card_name
from glovebox.contacts.identities import card_identities
from glovebox.formats import is_label, minute
from glovebox.label_import import E164, number_text, shown
from glovebox.labels import PHONE_NUMBER, is_mailbox

# A WhatsApp ID of a number, or of one of its devices: a spelling of the number, never a key of
# a card (`15550101@s.whatsapp.net`, `15550101:12@s.whatsapp.net`).
WHATSAPP_NUMBER = re.compile(r"([0-9]+)(?::[0-9]+)?@s\.whatsapp\.net")
# The domains of messenger IDs that look like an address: no card holds one.
MESSENGER_DOMAINS = frozenset({"s.whatsapp.net", "lid", "c.us", "hid"})

NEW, RENAME, REMOVE, NEW_CARD, MARKED = "new", "rename", "remove", "new card", "marked"
FEWER_CONTAINERS = "the read has fewer containers than the last reconciliation saw"
FEWER_CARDS = "the read has more than a tenth fewer cards than the last reconciliation saw"
UNREADABLE = "a card could not be read"
NO_REGION = "the book has numbers in national form and no --default-region is given"

Stored = tuple[str, str]  # a label and its origin


def join_key(identity: str) -> str | None:
    """The card identity a gate identity belongs to by its spelling: an E.164 number, a mail
    address, or the number a WhatsApp ID spells. None for a messenger-only identity (a LID, a
    Signal service ID, any other handle): only a tie joins that one to a card."""
    if E164.fullmatch(identity):
        return identity
    if (jid := WHATSAPP_NUMBER.fullmatch(identity)) is not None:
        number = f"+{jid.group(1)}"
        return number if E164.fullmatch(number) else None
    if is_mailbox(identity) and identity.rpartition("@")[2] not in MESSENGER_DOMAINS:
        return identity
    return None


@dataclass(frozen=True)
class Line:
    """One line of the plan: a card (`card`, its place in the read), or one identity where it
    has none. `identities` are the ones it writes or removes and `tied` the messenger-only ones
    among them, which follow the card by a tie. A line of a kind the operator may confirm
    carries the `changes` that confirming it writes to the gate: for a `new card` line, the ones
    that are written once its card is made and read back, never before."""

    mark: str
    kind: str
    label: str  # the label it would become; for a removal, the label it had
    previous: tuple[str, ...]
    identities: tuple[str, ...]
    tied: tuple[str, ...]
    changes: tuple[LabelChange, ...]
    card: int | None


@dataclass(frozen=True)
class Shared:
    """An identity on two or more cards: it belongs to none of them and keeps its label."""

    names: tuple[str, ...]  # the cards' names, for the terminal


@dataclass(frozen=True)
class Plan:
    container: str
    cards_read: int
    containers: int
    region: str | None
    labeled: int
    last: Reconciled | None
    new: tuple[Line, ...]
    renames: tuple[Line, ...]
    follows: tuple[LabelChange, ...]
    removals: tuple[Line, ...]
    new_cards: tuple[Line, ...]
    marked: tuple[Line, ...]
    withheld: str | None  # why removals are not proposed (an incomplete read), if they are not
    withheld_count: int
    shared: tuple[Shared, ...]
    tied_to_two: tuple[Shared, ...]
    bad_names: tuple[str, ...]  # a card whose name is no valid label, for the terminal
    gate_only: int
    national: int
    # The gate's labeled identities that a card this read could parse holds now, or that a tie
    # joins to such a card: seen, whether or not the read was the whole book (GLB-4.02).
    present: tuple[str, ...]

    @property
    def bulk(self) -> tuple[Line, ...]:
        return self.new + self.renames

    @property
    def empty(self) -> bool:
        """Nothing for the operator to answer."""
        return not (
            self.new
            or self.renames
            or self.follows
            or self.removals
            or self.new_cards
            or self.marked
        )


@dataclass(frozen=True)
class Adoption:
    """Which of `cards` are adopted, and what joins the gate's labeled identities to them: the
    one rule of the reconciliation (here) and of the handover (`contacts/handover.py`). A card
    is adopted when an identity that only it holds has a label, or a messenger-only identity of
    the gate is tied to it alone; an identity on two cards belongs to neither."""

    on_card: list[dict[str, bool]]  # per card: its card identities, rewritten or not
    owners: dict[str, set[int]]  # card identity -> the cards that hold it
    rows: dict[str, list[str]]  # card identity -> the gate identities that spell it
    messenger_only: list[str]
    tied: dict[str, set[str]]  # messenger-only identity -> the card identities it is tied to
    followers: dict[int, list[str]]  # card -> the messenger-only identities that follow it
    tied_to_two: list[Shared]
    adopted: list[int]

    def tied_cards(self, identity: str) -> set[int]:
        return set().union(*(self.owners.get(key, set()) for key in self.tied.get(identity, ())))

    def owned(self, place: int) -> list[str]:
        return [key for key in self.on_card[place] if self.owners[key] == {place}]


def find_adoption(
    cards: Sequence[Card],
    stored: Collection[str],
    ties: Sequence[tuple[str, str]],
    country_code: str | None,
) -> Adoption:
    """`cards` (all readable) against the identities the gate labeled (`stored`) and its `ties`."""
    on_card: list[dict[str, bool]] = []
    owners: dict[str, set[int]] = {}
    for place, card in enumerate(cards):
        found = {
            found.value: found.rewritten
            for found in card_identities(card, country_code)
            if join_key(found.value) == found.value
        }
        on_card.append(found)
        for key in found:
            owners.setdefault(key, set()).add(place)

    rows: dict[str, list[str]] = {}
    messenger_only: list[str] = []
    for identity in sorted(stored):
        spelled = join_key(identity)
        if spelled is None:
            messenger_only.append(identity)
        else:
            rows.setdefault(spelled, []).append(identity)
    tied: dict[str, set[str]] = {}
    for identity, card_identity in ties:
        if identity in stored:
            tied.setdefault(identity, set()).add(join_key(card_identity) or card_identity)

    found_adoption = Adoption(on_card, owners, rows, messenger_only, tied, {}, [], [])
    for identity in messenger_only:
        places = found_adoption.tied_cards(identity)
        if len(places) == 1:
            found_adoption.followers.setdefault(next(iter(places)), []).append(identity)
        elif places:
            found_adoption.tied_to_two.append(
                Shared(tuple(card_name(cards[place]) or "" for place in sorted(places)))
            )
    found_adoption.adopted.extend(
        place
        for place in range(len(cards))
        if any(rows.get(key) for key in found_adoption.owned(place))
        or place in found_adoption.followers
    )
    return found_adoption


def plan_reconciliation(
    read: BookRead,
    stored: Mapping[str, Stored],
    ties: Sequence[tuple[str, str]],
    last: Reconciled | None,
    *,
    region: str | None,
    country_code: str | None,
    fewer_cards: bool = False,
) -> Plan:
    """What reconciling the gate's labels (`stored`, identity to label and origin) and `ties`
    with the cards of `read` would change. `last` is the last confirmed reconciliation: a read
    that has fewer containers, or more than a tenth fewer cards, proposes no removal unless
    `fewer_cards`."""
    cards = [card for card in read.cards if card.problem is None]
    adoption = find_adoption(cards, stored, ties, country_code)
    on_card, owners, rows = adoption.on_card, adoption.owners, adoption.rows
    messenger_only, tied, followers = adoption.messenger_only, adoption.tied, adoption.followers
    tied_cards, owned = adoption.tied_cards, adoption.owned
    tied_to_two, adopted = adoption.tied_to_two, adoption.adopted

    new: list[Line] = []
    renames: list[Line] = []
    follows: list[LabelChange] = []
    marked: list[Line] = []
    bad_names: list[str] = []
    national = sum(on_card[place][key] for place in adopted for key in owned(place))
    for place, card in enumerate(cards):
        is_adopted = place in adopted
        if not is_adopted and not card.marked:
            continue
        label = card_label(card)
        if label is None or not is_label(label):
            bad_names.append(card_name(card) or "")
            continue
        if not is_adopted:
            unlabeled = tuple(key for key in owned(place) if not on_card[place][key])
            if unlabeled:
                changes = _additions(unlabeled, label)
                marked.append(
                    Line(_mark("m", marked), MARKED, label, (), unlabeled, (), changes, place)
                )
            continue
        added: list[str] = []
        changed: list[str] = []  # the identities whose label is not the card's
        for key in owned(place):
            if key not in stored and not on_card[place][key]:
                added.append(key)
            for identity in rows.get(key, []):
                _decide(identity, stored[identity], label, changed, follows)
        for identity in followers.get(place, []):
            _decide(identity, stored[identity], label, changed, follows)
        if added:
            line = Line(
                _mark("n", new), NEW, label, (), tuple(added), (), _additions(added, label), place
            )
            new.append(line)
        if changed:
            identities = tuple(changed)
            old = tuple(sorted({stored[identity][0] for identity in changed}))
            changes = tuple(_taken(identity, stored[identity], label) for identity in changed)
            mine = tuple(
                identity for identity in identities if identity in followers.get(place, [])
            )
            line = Line(_mark("r", renames), RENAME, label, old, identities, mine, changes, place)
            renames.append(line)

    withheld = _withheld_reason(read, last, fewer_cards, country_code)
    allowed = withheld is None
    removals: list[Line] = []
    new_cards: list[Line] = []
    claimed: set[str] = set()
    withheld_count = 0
    for key in sorted(rows):
        if owners.get(key):
            continue
        # One number or address can hold labels of both origins: a removal takes the labels
        # Contacts wrote and no other, and the ones the gate wrote are offered a card.
        members = rows[key]
        from_contacts = [identity for identity in members if stored[identity][1] == CONTACTS_ORIGIN]
        from_gate = [identity for identity in members if stored[identity][1] == GATE_ORIGIN]
        if from_gate:
            label = stored[key if key in from_gate else from_gate[0]][0]
            mark = _mark("c", new_cards)
            # What follows once the card is there and read back (GLB-3.07): the labels the gate
            # wrote for this number or address, and the IDs tied to it alone, take the origin
            # Contacts. These are not shown on the line, as the follows are counted.
            following = [
                identity
                for identity in messenger_only
                if tied.get(identity) == {key}
                and not tied_cards(identity)
                and stored[identity] == (label, GATE_ORIGIN)
            ]
            after = tuple(
                _taken(identity, stored[identity], label)
                for identity in [*from_gate, *following]
                if stored[identity][0] == label
            )
            new_cards.append(Line(mark, NEW_CARD, label, (), (key,), (), after, None))
        if not from_contacts:
            continue
        if not allowed:
            withheld_count += 1
        else:
            with_it = [
                identity
                for identity in messenger_only
                if key in tied.get(identity, ())
                and stored[identity][1] == CONTACTS_ORIGIN
                and not tied_cards(identity)
                and identity not in claimed
            ]
            claimed.update(with_it)
            going = from_contacts + with_it
            changes = tuple(_taken(identity, stored[identity], None) for identity in going)
            label = stored[from_contacts[0]][0]
            mark = _mark("x", removals)
            removals.append(
                Line(mark, REMOVE, label, (), tuple(going), tuple(with_it), changes, None)
            )

    shared = tuple(
        Shared(tuple(card_name(cards[place]) or "" for place in sorted(places)))
        for key, places in sorted(owners.items())
        if len(places) > 1 and rows.get(key)
    )
    gate_only = sum(1 for identity in messenger_only if not tied_cards(identity)) - len(claimed)

    def on_a_card(identity: str) -> bool:
        """A card holds the identity, or a tie joins it to a card that does."""
        spelled = join_key(identity)
        return bool(spelled is not None and owners.get(spelled)) or bool(tied_cards(identity))

    return Plan(
        container=read.container,
        cards_read=len(read.cards),
        containers=read.containers,
        region=region,
        labeled=len(stored),
        last=last,
        new=tuple(new),
        renames=tuple(renames),
        follows=tuple(follows),
        removals=tuple(removals),
        new_cards=tuple(new_cards),
        marked=tuple(marked),
        withheld=withheld,
        withheld_count=withheld_count,
        shared=shared,
        tied_to_two=tuple(tied_to_two),
        bad_names=tuple(bad_names),
        gate_only=gate_only,
        national=national,
        present=tuple(identity for identity in sorted(stored) if on_a_card(identity)),
    )


def _mark(letter: str, lines: Sequence[Line]) -> str:
    """The mark of the next line of a section: `n1`, `r2`, ..., which the operator can name."""
    return f"{letter}{len(lines) + 1}"


def _additions(keys: Sequence[str], label: str) -> tuple[LabelChange, ...]:
    """The lines that label each of `keys` (which has no label) with `label`, from Contacts."""
    return tuple(LabelChange(key, None, label, CONTACTS_ORIGIN) for key in keys)


def _decide(
    identity: str,
    held: Stored,
    label: str,
    changed: list[str],
    follows: list[LabelChange],
) -> None:
    """A labeled identity of an adopted card either has another label than the card's (a
    rename), or has it with the origin `gate` (it follows its card), or is settled."""
    text, origin = held
    if text != label:
        changed.append(identity)
    elif origin == GATE_ORIGIN:
        follows.append(_taken(identity, held, label))


def _taken(identity: str, held: Stored, label: str | None) -> LabelChange:
    """The line that takes over a label the gate holds (`held`: its text and its origin, which
    the write checks again) for Contacts: `label` is its new text, None to remove it."""
    return LabelChange(identity, held[0], label, CONTACTS_ORIGIN, held[1])


def needs_region(text: str) -> bool:
    """A number in national form: it is joined only where the default region is known."""
    number = number_text(text)
    return PHONE_NUMBER.fullmatch(number) is not None and not number.startswith("+")


def _withheld_reason(
    read: BookRead, last: Reconciled | None, fewer_cards: bool, country_code: str | None
) -> str | None:
    """Why no removal may be proposed, or None: a removal is the one change that a bad read
    could make wrongly. A card that could not be read, or a number in national form with no
    region to join it by, hides an identity, and a read with fewer containers than the last
    confirmed reconciliation saw, or with more than a tenth fewer cards, may be a part of the
    book; `fewer_cards` lifts only the last two."""
    if any(card.problem is not None for card in read.cards):
        return UNREADABLE
    if country_code is None and any(
        needs_region(number) for card in read.cards for number in card.numbers
    ):
        return NO_REGION
    if last is None or fewer_cards:
        return None
    if read.containers < last.containers:
        return FEWER_CONTAINERS
    if (last.cards - len(read.cards)) * 10 > last.cards:
        return FEWER_CARDS
    return None


def lines_of(plan: Plan, *, names: bool) -> list[str]:
    """The plan as the operator reads it. Without `names` (not a terminal) it is counts alone:
    the first two lines, one count for each section and the last two lines, so that no name,
    number, address or ID of a card leaves the terminal."""
    region = plan.region or "none"
    last = "never" if plan.last is None else f"{minute(plan.last.at)} with {plan.last.cards} cards"
    cards = len({line.card for line in plan.bulk})
    identities = sum(len(line.identities) for line in plan.bulk)
    lines = [
        f"contacts: {shown(plan.container)}, {plan.cards_read} cards read, region {region}",
        f"labels in the gate: {plan.labeled} identities, last reconciled {last}",
        "",
        f"for people on a card ({cards} cards, {identities} identities;"
        f" {len(plan.follows)} more follow their card):",
    ]
    lines += _section(plan.bulk, names)
    lines.append(f"removals ({len(plan.removals)}):")
    if plan.withheld is not None:
        hint = (
            "; run again with --fewer-cards if that many cards were deleted"
            if plan.withheld in (FEWER_CONTAINERS, FEWER_CARDS)
            else ""
        )
        lines.append(
            f"  removals are not proposed: {plan.withheld} ({plan.withheld_count} withheld){hint}"
        )
    lines += _section(plan.removals, names)
    lines.append(f'new cards in "Glovebox" ({len(plan.new_cards)}):')
    lines += _section(plan.new_cards, names)
    lines.append(f"added by Glovebox, no label ({len(plan.marked)})")
    lines += _section(plan.marked, names)
    if names and plan.marked:
        lines.append(
            "  a card of a run that was lost has the number or address only: an ID and its tie"
            " confirmed in that run come back in the next `glovebox label suggest`"
        )
    lines.append(
        f"kept as stored: {len(plan.shared)} shared between cards, {len(plan.tied_to_two)} tied"
        f" to two cards, {len(plan.bad_names)} card names that are no valid label,"
        f" {plan.gate_only} in the gate only"
    )
    if names:
        for kind, each in [("shared", s) for s in plan.shared] + [
            ("tied to two cards", t) for t in plan.tied_to_two
        ]:
            lines.append(f"  {kind}: {', '.join(shown(name) for name in each.names)}")
        if plan.shared or plan.tied_to_two:
            lines.append("  `glovebox contacts duplicates` groups such cards for you to merge")
        lines += [f"  no valid label: {shown(name)}" for name in plan.bad_names]
    lines.append(f"numbers in national form: {plan.national}")
    return lines


def line_text(line: Line) -> str:
    """One line as the operator reads and is asked about it: its mark, its kind, the label and
    the identities it concerns. A name is shown as `label_import.shown` cuts it."""
    name = shown(line.label)
    if line.kind == RENAME:
        name = f"{', '.join(shown(text) for text in line.previous)} → {name}"
    ids = ", ".join(
        shown(identity) + (" (tie)" if identity in line.tied else "")
        for identity in line.identities
    )
    tail = "  on no card" if line.kind in (REMOVE, NEW_CARD) else ""
    kind = "added by Glovebox, no label" if line.kind == MARKED else line.kind
    return f"{line.mark:<3} {kind}  {name}  {ids}{tail}"


def _section(lines: Sequence[Line], names: bool) -> list[str]:
    return [f"  {line_text(line)}" for line in lines] if names else []
