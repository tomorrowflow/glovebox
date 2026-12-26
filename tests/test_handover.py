"""The plan of the handover (GLB-4.03) over the plain records of a read: which cards are adopted
(the rule of the reconciliation, by a label on an identity only that card holds, or by a tie),
which of them are to be marked, which of them the plan only counts, the duplicates sets a marked
card is in, and that the plan off a terminal is counts and nothing else. Every name, address and
number is fictional.
"""

from dataclasses import replace

from glovebox.contacts.card import Card
from glovebox.contacts.framework_api import GroupRecord, StoredCard
from glovebox.contacts.group_book import GroupRead
from glovebox.contacts.handover import HandoverPlan, lines_of, plan_handover
from tests.hostile import CORPUS
from tests.reconcile_world import BOB, BOB_LID, CARA, DAVE, ELLA, person

HERE, ELSEWHERE = "container-here", "container-elsewhere"


def read(
    *cards: Card,
    elsewhere: tuple[Card, ...] = (),
    groups: dict[str, tuple[str, ...]] | None = None,
) -> GroupRead:
    """A read of `cards` in the pinned container and `elsewhere` in another one, with the groups
    of a reserved name (a name to the identifiers of the cards it holds)."""
    stored = [StoredCard(f"here-{n}", HERE, card) for n, card in enumerate(cards)]
    stored += [StoredCard(f"away-{n}", ELSEWHERE, card) for n, card in enumerate(elsewhere)]
    found = groups or {}
    return GroupRead(
        "the test container (local)",
        HERE,
        tuple(stored),
        tuple(GroupRecord(f"g-{name}", name) for name in found),
        {f"g-{name}": frozenset(members) for name, members in found.items()},
    )


def plan_of(
    *cards: Card,
    labeled: tuple[str, ...] = (),
    ties: tuple[tuple[str, str], ...] = (),
    **more: object,
) -> HandoverPlan:
    return plan_handover(read(*cards, **more), labeled, ties, "49", "DE")  # type: ignore[arg-type]


def test_a_card_that_holds_an_identity_the_gate_labels_is_adopted_and_offered_a_mark() -> None:
    found = plan_of(person("Bob", numbers=(BOB,)), person("Cara", numbers=(CARA,)), labeled=(BOB,))

    assert [card.identifier for card in found.to_mark] == ["here-0"]
    assert (found.adopted_marked, found.adopted_unmarked, found.elsewhere) == (0, 1, 0)


def test_an_identity_that_two_cards_hold_adopts_neither() -> None:
    found = plan_of(
        person("Bob", numbers=(BOB,)), person("Bobby", numbers=("+49 155 50101",)), labeled=(BOB,)
    )

    assert found.to_mark == () and found.adopted == 0


def test_a_messenger_identity_tied_to_one_card_adopts_it_and_one_tied_to_two_adopts_neither() -> (
    None
):
    bob, cara = person("Bob", numbers=(BOB,)), person("Cara", numbers=(CARA,))

    one = plan_of(bob, cara, labeled=(BOB_LID,), ties=((BOB_LID, BOB),))
    two = plan_of(bob, cara, labeled=(BOB_LID,), ties=((BOB_LID, BOB), (BOB_LID, CARA)))

    assert [card.identifier for card in one.to_mark] == ["here-0"]
    assert two.to_mark == ()


def test_a_name_adopts_nothing() -> None:
    found = plan_of(person("Bob", "Sample", numbers=(CARA,)), labeled=(BOB,))

    assert found.adopted == 0 and found.gate_only == 1


def test_a_card_that_carries_the_mark_is_counted_as_adopted_and_never_offered() -> None:
    found = plan_of(replace(person("Bob", numbers=(BOB,)), marked=True), labeled=(BOB,))

    assert found.to_mark == () and (found.adopted_marked, found.adopted_unmarked) == (1, 0)
    assert found.empty


def test_an_adopted_card_of_another_container_is_counted_and_never_offered() -> None:
    found = plan_of(
        person("Bob", numbers=(BOB,)),
        elsewhere=(person("Cara", numbers=(CARA,)),),
        labeled=(BOB, CARA),
    )

    assert [card.identifier for card in found.to_mark] == ["here-0"]
    assert (found.elsewhere, found.adopted_unmarked) == (1, 2)


def test_a_card_that_could_not_be_read_is_in_no_list() -> None:
    found = plan_of(
        Card(problem="a field of the card could not be read"),
        person("Bob", numbers=(BOB,)),
        labeled=(BOB,),
    )

    assert found.unreadable == 1 and [card.identifier for card in found.to_mark] == ["here-1"]


def test_a_set_with_a_marked_card_is_offered_and_one_with_none_is_not() -> None:
    made = replace(person("Gina", emails=(DAVE,)), marked=True)
    own = person("Gina", emails=(DAVE,))
    other = person("Ella", emails=(ELLA,))
    twin = person("Ella", emails=(ELLA,))

    found = plan_of(made, own, other, twin)

    assert [each.number for each in found.sets] == [1]
    assert found.offered == found.sets and found.ungrouped == 0


def test_a_set_that_a_group_holds_two_of_its_cards_in_is_not_offered_again() -> None:
    made = replace(person("Gina", emails=(DAVE,)), marked=True)
    own = person("Gina", emails=(DAVE,))

    held = plan_of(made, own, groups={"Glovebox: duplicates 7": ("here-0", "here-1")})
    one = plan_of(made, own, groups={"Glovebox: duplicates 7": ("here-0",)})

    assert len(held.sets) == 1 and held.offered == ()
    assert held.empty and held.taken == ("Glovebox: duplicates 7",)
    assert one.offered == one.sets


def test_the_lines_off_a_terminal_hold_counts_and_no_name() -> None:
    cards = [
        Card(given_name=text, family_name=text, numbers=(f"+49155503{n:02d}",), emails=(text,))
        for n, text in enumerate(CORPUS.values())
    ]
    labeled = tuple(f"+49155503{n:02d}" for n in range(len(cards)))

    found = plan_handover(read(*cards), labeled, (), "49", "DE")

    piped = "\n".join(lines_of(found, names=False))
    typed = "\n".join(lines_of(found, names=True))
    assert found.to_mark and all(card.name not in piped for card in found.to_mark if card.name)
    assert piped.count("\n") == 6 and "to mark:" not in piped
    assert "to mark:" in typed


def test_the_words_of_the_plan_say_no_default_region_where_there_is_none() -> None:
    found = plan_handover(read(person("Bob", numbers=("0155 50101",))), (BOB,), (), None, None)

    lines = lines_of(found, names=False)

    assert lines[0] == "contacts: the test container (local), 1 cards read, no default region"
    assert "numbers in national form, not joined (no default_region): 1" in lines
