"""The sets of duplicate cards (GLB-3.08), over the plain records of a read: what joins two cards
(a number, an address, a messenger identity the gate ties to both), that a chain is one set and a
card is in one set only, that a set of more than five cards is a shared identity with no group, that
only the cards of the pinned container are grouped, how the sets are numbered, and that the plan
off a terminal is counts and nothing else. Every name, address and number is fictional.
"""

from glovebox.contacts.card import Card
from glovebox.contacts.duplicates import (
    MAX_SET,
    SAME_ADDRESS,
    SAME_MESSENGER,
    SAME_NUMBER,
    DuplicatesPlan,
    Fate,
    find_duplicates,
    lines_of,
)
from glovebox.contacts.framework_api import GroupRecord, StoredCard
from glovebox.contacts.group_book import GroupRead
from tests.hostile import CORPUS
from tests.reconcile_world import (
    BOB,
    BOB_LID,
    CARA,
    DAVE,
    DAVE_PHONE,
    ELLA,
    LANDLINE,
    person,
)

HERE, ELSEWHERE = "container-here", "container-elsewhere"


def read(*cards: Card, elsewhere: tuple[Card, ...] = (), earlier: int = 0) -> GroupRead:
    """A read of `cards` in the pinned container and `elsewhere` in another one."""
    stored = [StoredCard(f"here-{n}", HERE, card) for n, card in enumerate(cards)]
    stored += [StoredCard(f"away-{n}", ELSEWHERE, card) for n, card in enumerate(elsewhere)]
    groups = tuple(GroupRecord(f"g{n}", f"Glovebox: duplicates {n + 1}") for n in range(earlier))
    return GroupRead("the test container (local)", HERE, tuple(stored), groups)


def names(found: DuplicatesPlan) -> list[list[str]]:
    return [[member.name for member in each.members] for each in found.sets]


def sets_of(
    *cards: Card,
    ties: tuple[tuple[str, str], ...] = (),
    labeled: tuple[str, ...] = (),
    region: str | None = "49",
    earlier: int = 0,
) -> DuplicatesPlan:
    return find_duplicates(read(*cards, earlier=earlier), labeled, ties, region)


ROBERT = person("Robert", "Sample", numbers=(BOB,))
BOBBY = person("Bobby", "Sample", numbers=("+49 155 50101",))
ELLA_ONE = person("Ella", "Aaltonen", emails=(ELLA,))
ELLA_TWO = person("Ella", "Alto", emails=("Ella@Example.TEST",))
CARA_CARD = person("Cara", "Placeholder", numbers=(CARA,))


def test_two_cards_that_share_a_number_are_one_set_whatever_the_spelling() -> None:
    found = sets_of(ROBERT, BOBBY, CARA_CARD)

    assert names(found) == [["Robert Sample", "Bobby Sample"]]
    [each] = found.sets
    assert [(c.reason, c.members) for c in each.connections] == [(SAME_NUMBER, (0, 1))]
    assert each.fate is Fate.GROUP


def test_a_number_in_national_form_joins_where_the_region_is_known_and_is_counted_where_not() -> (
    None
):
    national = person("Rob", "Sample", numbers=("0155 50101",))

    with_region = sets_of(ROBERT, national, region="49")
    without = sets_of(ROBERT, national, region=None)

    assert names(with_region) == [["Robert Sample", "Rob Sample"]]
    assert without.sets == () and without.national == 1


def test_two_cards_that_share_a_mail_address_are_one_set_by_its_canonical_spelling() -> None:
    found = sets_of(ELLA_ONE, ELLA_TWO)

    [each] = found.sets
    assert [c.reason for c in each.connections] == [SAME_ADDRESS]


def test_a_messenger_identity_the_gate_ties_to_both_joins_them_and_one_tie_alone_does_not() -> None:
    first = person("Robert", "Sample", numbers=(BOB,))
    second = person("Roberto", "Sample", numbers=(DAVE_PHONE,))
    ties = ((BOB_LID, BOB), (BOB_LID, DAVE_PHONE))

    joined = sets_of(first, second, ties=ties, labeled=(BOB_LID,))
    one_tie = sets_of(first, second, ties=ties[:1], labeled=(BOB_LID,))
    unlabeled = sets_of(first, second, ties=ties, labeled=())

    [each] = joined.sets
    assert [(c.reason, c.members) for c in each.connections] == [(SAME_MESSENGER, (0, 1))]
    assert one_tie.sets == () and unlabeled.sets == ()


def test_a_chain_is_one_set_and_a_card_is_in_one_set_only() -> None:
    first = person("Ann", "One", numbers=(BOB,))
    second = person("Ann", "Two", numbers=(BOB,), emails=(ELLA,))
    third = person("Ann", "Three", emails=(ELLA,))
    other = person("Cara", "Placeholder", numbers=(CARA,), emails=(DAVE,))
    other_too = person("Cara", "Two", emails=(DAVE,))

    found = sets_of(first, second, third, other, other_too)

    assert names(found) == [["Ann One", "Ann Two", "Ann Three"], ["Cara Placeholder", "Cara Two"]]
    chain = found.sets[0]
    assert [(c.reason, c.members) for c in chain.connections] == [
        (SAME_NUMBER, (0, 1)),
        (SAME_ADDRESS, (1, 2)),
    ]
    members = [member.identifier for each in found.sets for member in each.members]
    assert len(members) == len(set(members)) == found.cards_in_sets == 5


def test_a_set_of_more_than_five_cards_is_a_shared_identity_and_gets_no_group() -> None:
    sharing = [person(f"Member{n}", numbers=(LANDLINE,)) for n in range(MAX_SET + 1)]

    over = sets_of(*sharing)
    at_the_limit = sets_of(*sharing[:MAX_SET])

    assert [each.fate for each in over.sets] == [Fate.SHARED] and over.groupable == ()
    shown_set = lines_of(over, names=True)
    assert "set 1: 6 cards, shared identity: too many cards, no group" in shown_set
    assert any(line.startswith("  same number: Member0, Member1") for line in shown_set)
    assert [each.fate for each in at_the_limit.sets] == [Fate.GROUP]
    assert len(at_the_limit.groupable[0].group.members) == MAX_SET


def test_a_group_holds_the_pinned_cards_and_a_set_with_fewer_than_two_there_is_listed() -> None:
    found = find_duplicates(
        read(ROBERT, BOBBY, ELLA_ONE, elsewhere=(ELLA_TWO, person("Robby", numbers=(BOB,)))),
        (),
        (),
        "49",
    )

    first, second = found.sets
    assert first.fate is Fate.GROUP and len(first.members) == 3
    assert first.group.members == ("here-0", "here-1")
    assert second.fate is Fate.ELSEWHERE and second.group.members == ("here-2",)
    assert found.groupable == (first,)


def test_the_sets_are_numbered_by_their_first_card_and_a_skipped_set_leaves_a_gap() -> None:
    shared = [person(f"Member{n}", numbers=(LANDLINE,)) for n in range(MAX_SET + 1)]

    found = sets_of(*shared, ROBERT, BOBBY)

    assert [(each.number, each.fate) for each in found.sets] == [
        (1, Fate.SHARED),
        (2, Fate.GROUP),
    ]
    assert [each.group.name for each in found.groupable] == ["Glovebox: duplicates 2"]


def test_a_card_that_could_not_be_read_is_in_no_set_and_is_counted() -> None:
    broken = Card(problem="a field of the card could not be read")

    found = sets_of(ROBERT, broken, BOBBY)

    assert names(found) == [["Robert Sample", "Bobby Sample"]] and found.unreadable == 1


def test_a_name_is_never_a_reason_to_join_two_cards() -> None:
    assert sets_of(person("Robert", "Sample"), person("Robert", "Sample")).sets == ()


def test_off_a_terminal_the_plan_is_three_counts_and_no_name() -> None:
    nameless = Card(numbers=(CARA,))
    found = sets_of(ROBERT, BOBBY, nameless, Card(numbers=(CARA,)), earlier=2)

    assert lines_of(found, names=False) == ["sets: 2", "cards in sets: 4", "earlier groups: 2"]
    on_terminal = "\n".join(lines_of(found, names=True))
    assert "Robert Sample" in on_terminal and "(no name)" in on_terminal
    assert not [value for value in (BOB, CARA, "49155") if value in on_terminal]


def test_the_terminal_plan_shows_each_reason_and_never_a_number_an_address_or_an_id() -> None:
    found = sets_of(ROBERT, BOBBY, ELLA_ONE, ELLA_TWO)

    text = "\n".join(lines_of(found, names=True))

    assert "set 1: 2 cards, can be grouped" in text and "same number: Robert Sample, Bobby" in text
    assert "same address: Ella Aaltonen, Ella Alto" in text
    assert not [each for each in (BOB, ELLA.split("@")[0], "here-0") if each in text]


def test_a_hostile_name_is_shown_printable_and_cut() -> None:
    card = person(CORPUS["marker"] + "\x1b[31m\u202e", numbers=(BOB,))

    text = "\n".join(lines_of(sets_of(card, ROBERT), names=True))

    assert "\x1b" not in text and "\u202e" not in text
