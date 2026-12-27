"""Hard links, and what each does (GLB-4.04, `docs/prd/contacts-sync.md`, "Hard links" and "What a
hard link does").

A **hard link** is a fact a store recorded that two identities are one account or one chat. It is
the only ground on which the sync joins anything, and never a name. The list is closed, and each
kind is read by a reader that has a test over a synthetic store:

- a tie the gate holds (`contact_ties`: a messenger-only identity and the card identity it was
  found beside);
- a WhatsApp LID joined to a number by a row of `whatsmeow_lid_map`;
- the IDs of one one-to-one chat: the sender IDs of its received messages;
- a number an ID spells (`15550101@s.whatsapp.net` and its device IDs spell `+15550101`).

The iMessage thread that joins a number and an address is **not built**: no reader records one, and
the operator's report of the Messages schema that would settle it has not been made, so the spec's
settled fallback holds (`docs/imessage.md`): the sync adds numbers and never a mail address.

Everything here is a pure function of its arguments: no Contacts, no database. Let `I` be a
messenger-only identity (a LID, a service ID, any handle no card can hold) and `K` the number a
store ties it to (`Fact`). The cases of the spec's table are decided by `plan_links`:

1. `K` is on exactly one adopted card and `I` has no label: `I` gets the card's label and the tie
   is recorded (a write to the gate alone);
2. `I` belongs to one writable card (by a tie to one of its identities) and `K` is on no card:
   `K` is added to that card, then labeled with the card's label and tied;
3. the same, and `K` has a label of another text: nothing is written (counted as a clash);
4. the same, and the card is adopted but not marked, or is in another container: nothing is written
   to Contacts (counted as `not writable`);
5. `I` belongs to one card and `K` is on another: no label changes, the second tie is recorded and
   the two cards are a conflict, for a duplicates group (and so is an `I` the gate has tied to two
   cards already, which makes the group again if the operator deleted it while the conflict stands);
6. `K` was added before: a record of any state but `intended` says so and it is never added again;
7. `K` is on no card and two identities, each tied to a different writable card, are both tied to
   it (GLB-4.06): `K` is added to neither card and no record is made for it, the number is counted
   once as competing, and the cards are a conflict, for a duplicates group. Nothing is decided
   between them; the operator merging the cards, or a store changing its record, ends it. The
   other additions of the run are not affected.

An identity that two stores tie to different numbers, or that a store records for more than one
chat, joins nothing (`Links` has already taken it out). **A card is only ever found by its
identities**, and each case is about the cards of the book as stored, so that a card of another
container never counts as a place to write.
"""

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass

from glovebox.contacts.card import card_label
from glovebox.contacts.framework_api import StoredCard
from glovebox.contacts.plan import find_adoption, join_key
from glovebox.formats import is_label
from glovebox.suggest.events import Links
from glovebox.written_record import INTENDED, Written


@dataclass(frozen=True)
class Fact:
    """A store's own record that `identity` (messenger-only) is the number `number`."""

    identity: str
    number: str


@dataclass(frozen=True)
class Link:
    """One identity `identity` that gets the label `label` (the card's) and is tied to `number`.
    For an addition `card` is the stored identifier of the card `number` is added to, and the
    label goes to `number` too; for the first case `card` is None. `anchors` are the card
    identities that tie `identity` to that card: what chose it, which the write must find still
    on that card, and on no other, when it reads the book afresh. `tied` are all the card
    identities the gate ties `identity` to, those on no card when the plan was made included: the
    write must find none of them on another card either, or the person is ambiguous now."""

    identity: str
    number: str
    label: str
    card: str | None = None
    anchors: tuple[str, ...] = ()
    tied: tuple[str, ...] = ()


@dataclass(frozen=True)
class LinkPlan:
    labeled: tuple[Link, ...]  # case 1: label the ID, record the tie
    additions: tuple[Link, ...]  # case 2: add the number to the card, then label and tie
    settled: tuple[Link, ...]  # the number is on the card already and its record says intended
    second_ties: tuple[tuple[str, str], ...]  # case 5: the tie to record
    conflicts: tuple[frozenset[str], ...]  # case 5 and case 7: the stored cards a link joins
    clashes: int  # case 3
    not_writable: int  # case 4
    competing: int = 0  # case 7: the numbers that links of different cards ask for
    joins: tuple[tuple[str, str], ...] = ()  # case 7: an identity and a card identity of another


def facts_of(links: Links) -> tuple[Fact, ...]:
    """What the stores tie an ID to, in order: the LID map and the other IDs of one chat (`Links`
    has them settled), apart from an identity that a store records for more than one chat. A
    number needs none, and one that a number spells is joined by its spelling."""
    return tuple(
        Fact(identity, number)
        for identity, number in sorted(links.numbers.items())
        if join_key(identity) is None and identity not in links.ambiguous
    )


def plan_links(
    cards: Sequence[StoredCard],
    pinned: str,
    labels: Mapping[str, tuple[str, str]],
    ties: Collection[tuple[str, str]],
    facts: Sequence[Fact],
    written: Written,
    country_code: str | None,
) -> LinkPlan:
    """The cases of "What a hard link does" for `facts`, over `cards` (every card of every
    container as stored, the pinned container's among them), the gate's `labels` (identity to its
    text and origin), its `ties` and the written record."""
    readable = [stored for stored in cards if stored.card.problem is None]
    adoption = find_adoption(
        [stored.card for stored in readable], labels.keys(), sorted(ties), country_code
    )
    adopted = set(adoption.adopted)
    labeled: list[Link] = []
    additions: list[Link] = []
    settled: list[Link] = []
    second: list[tuple[str, str]] = []
    conflicts: list[frozenset[str]] = []
    clashes = not_writable = 0
    done: set[tuple[str, str]] = set()
    for fact in facts:
        identity, number = fact.identity, fact.number
        if (identity, number) in done or join_key(identity) is not None or identity == number:
            continue
        done.add((identity, number))
        owners = adoption.owners.get(number, set())
        belongs = adoption.tied_cards(identity)
        if len(belongs) == 1:
            [place] = belongs
            label = _label_of(readable[place])
            held = labels.get(number)
            entry = written.entry(number)
            if not owners:
                if label is None or (entry is not None and entry.state != INTENDED):
                    continue
                if held is not None and held[0] != label:
                    clashes += 1
                elif readable[place].container != pinned or not readable[place].card.marked:
                    not_writable += 1
                else:
                    anchors = tuple(
                        sorted(
                            key
                            for key in adoption.tied[identity]
                            if place in adoption.owners.get(key, ())
                        )
                    )
                    additions.append(
                        Link(
                            identity,
                            number,
                            label,
                            readable[place].identifier,
                            anchors,
                            tuple(sorted(adoption.tied[identity])),
                        )
                    )
            elif owners == {place}:
                if (
                    label is not None
                    and entry is not None
                    and entry.state == INTENDED
                    and (held is None or held[0] == label)
                ):
                    settled.append(Link(identity, number, label, readable[place].identifier))
            else:
                if (identity, number) not in ties:
                    second.append((identity, number))
                conflicts.append(frozenset(readable[p].identifier for p in owners | {place}))
        elif belongs:
            # Tied to two cards already (the second tie is recorded): still a conflict, so that a
            # group the operator deleted while it stands is made again.
            conflicts.append(frozenset(readable[p].identifier for p in belongs))
        elif identity not in labels and len(owners) == 1:
            [place] = owners
            label = _label_of(readable[place])
            if place in adopted and label is not None:
                labeled.append(Link(identity, number, label))
    additions, rivals = _without_competing(additions)
    conflicts += [frozenset(cards) for cards, _ in rivals]
    return LinkPlan(
        tuple(labeled),
        tuple(additions),
        tuple(settled),
        tuple(second),
        tuple(conflicts),
        clashes,
        not_writable,
        len(rivals),
        tuple(sorted({join for _, joins in rivals for join in joins})),
    )


def _without_competing(
    additions: Sequence[Link],
) -> tuple[list[Link], list[tuple[set[str], list[tuple[str, str]]]]]:
    """`additions` without those for a number that the links of more than one card ask for, and
    for each such number the cards that ask and, for the grouping, each of its identities with a
    card identity (an anchor) of another card that asks: where it is added is not decided here."""
    asking: dict[str, list[Link]] = {}
    for link in additions:
        asking.setdefault(link.number, []).append(link)
    rivals: list[tuple[set[str], list[tuple[str, str]]]] = []
    competing: set[str] = set()
    for number, links in asking.items():
        cards = {link.card for link in links if link.card is not None}
        if len(cards) < 2:
            continue
        competing.add(number)
        joins = [
            (link.identity, other.anchors[0])
            for link in links
            for other in links
            if other.card != link.card and other.anchors
        ]
        rivals.append((cards, joins))
    return [link for link in additions if link.number not in competing], rivals


def _label_of(stored: StoredCard) -> str | None:
    """The card's label where it passes the label rule: a name that does not is never trimmed."""
    label = card_label(stored.card)
    return label if label is not None and is_label(label) else None
