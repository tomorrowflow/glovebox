"""A fake `Backend` for the Contacts probe (GLB-3.01): an in-memory contact store that does what
the probe asks of the framework, with switches for the outcomes the probe is there to find.

The switches follow what Apple documents of the framework: a note needs an entitlement an ad hoc
process lacks (`CNContactNoteKey`), a save request is applied whole or not at all, a member of a
group the request never adds is refused, deleting a group removes the group.
"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace

from glovebox.contacts.guard import ContainerRecord
from glovebox.contacts.probe_model import (
    HINT_LABEL,
    HINT_NAME,
    AccessAnswer,
    AddCard,
    AddGroup,
    AddMember,
    AddRelation,
    AppendDate,
    AppendPhone,
    BackendFailure,
    CardKeys,
    CardRecord,
    DateField,
    DeleteCard,
    DeleteGroup,
    Failure,
    FieldCounts,
    GroupRecord,
    Operation,
    RelationField,
    RemoveMember,
    RemoveRelations,
    SaveOutcome,
    SaveRequest,
)

UNAUTHORIZED = Failure("unauthorized_keys", 102)
MISSING = Failure("record_does_not_exist", 200)
NOTE_REFUSED = Failure("other", 134092)


@dataclass
class StoredCard:
    identifier: str
    given: str
    family: str
    note: str = ""
    dates: tuple[DateField, ...] = ()
    organization: str = ""
    department: str = ""
    phones: int = 0
    emails: int = 0
    relations: list[RelationField] = field(default_factory=list)
    postal_addresses: int = 0
    images: int = 0
    link: str | None = None  # cards with the same link are one unified card
    numbers: tuple[str, ...] = ()  # the values, which `CardKeys(contacts=True)` reads (GLB-4.04)
    addresses: tuple[str, ...] = ()


@dataclass
class StoredGroup:
    identifier: str
    name: str
    members: set[str] = field(default_factory=set)


@dataclass
class StoredContainer:
    identifier: str
    kind: str
    is_default: bool = False
    cards: dict[str, StoredCard] = field(default_factory=dict)
    groups: dict[str, StoredGroup] = field(default_factory=dict)


class FakeBackend:
    def __init__(
        self,
        *,
        status: str = "authorized",
        status_after_request: str = "authorized",
        request_returns: bool = True,
        note_policy: str = "works",  # works, save_error, dropped, fetch_error
        date_policy: str = "works",  # works, save_error, label_lost
        atomic: bool = True,
        refuses_unsaved_parts: bool = True,
        group_delete_removes_cards: bool = False,
        update_policy: str = "works",  # works, refused_with_note, drops_postal, drops_image, noop
        nameless_policy: str = "works",  # works, save_error
    ) -> None:
        self.update_policy = update_policy
        self.nameless_policy = nameless_policy
        self.status = status
        self.status_after_request = status_after_request
        self.request_returns = request_returns
        self.note_policy = note_policy
        self.date_policy = date_policy
        self.atomic = atomic
        self.refuses_unsaved_parts = refuses_unsaved_parts
        self.group_delete_removes_cards = group_delete_removes_cards
        self.containers_by_id: dict[str, StoredContainer] = {}
        self.saves: list[SaveRequest] = []
        self.card_reads: list[str] = []
        self.access_requests = 0
        self.after_save: Callable[[], None] | None = None  # the book changes under the probe
        self.crash_on_save: str | None = None  # a framework call that raises with this text
        self.unified_failure: Failure | None = None  # a unified read the framework refuses
        self.crash_on_containers: str | None = None
        self.containers_failure: Failure | None = None
        self._serial = 0

    # -- setting up

    def add_container(self, identifier: str, kind: str, *, default: bool = False) -> None:
        self.containers_by_id[identifier] = StoredContainer(identifier, kind, default)

    def seed(
        self,
        container: str,
        given: str,
        family: str,
        note: str = "",
        *,
        dates: tuple[DateField, ...] = (),
        organization: str = "",
        numbers: tuple[str, ...] = (),
        addresses: tuple[str, ...] = (),
    ) -> str:
        identifier = self._next("seed")
        self.containers_by_id[container].cards[identifier] = StoredCard(
            identifier,
            given,
            family,
            note,
            dates,
            organization,
            numbers=numbers,
            addresses=addresses,
        )
        return identifier

    def seed_group(self, container: str, name: str, members: Sequence[str] = ()) -> str:
        identifier = self._next("seedgroup")
        self.containers_by_id[container].groups[identifier] = StoredGroup(
            identifier, name, set(members)
        )
        return identifier

    def merge(self, container: str, given: str, family: str, *, into_one: bool) -> None:
        """What the operator does by hand: the cards of a name become one card, or linked cards.
        Merged into one, the first card's fields stay and the others' dates are added."""
        cards = [
            card
            for card in self.containers_by_id[container].cards.values()
            if (card.given, card.family) == (given, family)
        ]
        if not into_one:
            for card in cards:
                card.link = "linked"
            return
        first, *rest = cards
        for other in rest:
            first.dates = first.dates + other.dates
            first.phones += other.phones
            first.emails += other.emails
            first.note = "\n".join(part for part in (first.note, other.note) if part)
            del self.containers_by_id[container].cards[other.identifier]

    def hand_edit(
        self, container: str, identifier: str, *, note: str, postal: int, image: int
    ) -> None:
        """What the operator does by hand in Contacts: a note, a postal address and a photo."""
        card = self.containers_by_id[container].cards[identifier]
        card.note, card.postal_addresses, card.images = note, postal, image

    def card(self, container: str, identifier: str) -> StoredCard:
        return self.containers_by_id[container].cards[identifier]

    def drop_marker(self, container: str) -> None:
        """What a merge may do: lose the marker."""
        for card in self.containers_by_id[container].cards.values():
            card.note, card.dates = "", ()

    def card_count(self, container: str) -> int:
        return len(self.containers_by_id[container].cards)

    def group_names(self, container: str) -> list[str]:
        return [group.name for group in self.containers_by_id[container].groups.values()]

    # -- the Backend interface

    def authorization_status(self) -> str:
        return self.status

    def request_access(self, timeout: float) -> AccessAnswer:
        self.access_requests += 1
        if not self.request_returns:
            return AccessAnswer(False, False)
        self.status = self.status_after_request
        return AccessAnswer(True, self.status == "authorized")

    def containers(self) -> Sequence[ContainerRecord]:
        if self.crash_on_containers is not None:
            raise RuntimeError(self.crash_on_containers)
        if self.containers_failure is not None:
            raise BackendFailure(self.containers_failure)
        return [
            ContainerRecord(c.identifier, c.kind, len(c.cards), len(c.groups), c.is_default)
            for c in self.containers_by_id.values()
        ]

    def cards(self, container: str, *, unified: bool, keys: CardKeys) -> Sequence[CardRecord]:
        self.card_reads.append(container)
        if unified and self.unified_failure is not None:
            raise BackendFailure(self.unified_failure)
        if keys.note and self.note_policy == "fetch_error":
            raise BackendFailure(UNAUTHORIZED)
        stored = list(self.containers_by_id[container].cards.values())
        if unified:
            seen: set[str] = set()
            kept = []
            for card in stored:
                if card.link is None or card.link not in seen:
                    kept.append(card)
                    seen.add(card.link or card.identifier)
            stored = kept
        return [self._record(card, keys) for card in stored]

    def groups(self, container: str) -> Sequence[GroupRecord]:
        return [
            GroupRecord(g.identifier, g.name, tuple(sorted(g.members)))
            for g in self.containers_by_id[container].groups.values()
        ]

    def containers_of_card(self, identifier: str) -> Sequence[str]:
        return [c.identifier for c in self.containers_by_id.values() if identifier in c.cards]

    def field_counts(self, container: str, identifier: str) -> FieldCounts | None:
        card = self.containers_by_id[container].cards.get(identifier)
        if card is None:
            return None
        return FieldCounts(
            phones=card.phones,
            emails=card.emails,
            dates=len(card.dates),
            relations=len(card.relations),
            hints=sum(found.label == HINT_LABEL for found in card.relations),
            hints_named=sum(
                found.label == HINT_LABEL and found.name == HINT_NAME for found in card.relations
            ),
            postal_addresses=card.postal_addresses,
            images=card.images,
        )

    def save(self, request: SaveRequest) -> SaveOutcome:
        self.saves.append(request)
        if self.crash_on_save is not None:
            raise RuntimeError(self.crash_on_save)
        outcome = self._apply(request)
        if self.after_save is not None:
            self.after_save()
        return outcome

    def _apply(self, request: SaveRequest) -> SaveOutcome:
        container = self.containers_by_id[request.container]
        cards: list[StoredCard] = []
        groups: list[StoredGroup] = []
        members: list[tuple[str, str]] = []
        failure: Failure | None = None
        for operation in request.operations:
            if isinstance(operation, AddCard):
                if operation.note and self.note_policy == "save_error":
                    failure = UNAUTHORIZED
                    continue
                if operation.dates and self.date_policy == "save_error":
                    failure = Failure("validation_type_mismatch", 301)
                    continue
                dates = operation.dates
                if dates and self.date_policy == "label_lost":
                    dates = tuple(replace(d, label="other") for d in dates)
                note = "" if self.note_policy == "dropped" else (operation.note or "")
                if not (operation.given or operation.family or operation.organization):
                    if self.nameless_policy == "save_error":
                        failure = Failure("validation_multiple", 300)
                        continue
                cards.append(
                    StoredCard(
                        self._next("card"),
                        operation.given,
                        operation.family,
                        note,
                        dates,
                        operation.organization or "",
                        operation.department or "",
                        int(operation.phone is not None),
                        int(operation.email is not None),
                        list(operation.relations),
                    )
                )
            elif isinstance(operation, AddGroup):
                groups.append(StoredGroup(self._next("group"), operation.name))
            elif isinstance(operation, AddMember):
                if operation.card is not None and operation.card >= len(cards):
                    continue  # the card of this member was refused above, and failed the save
                if operation.card is None or operation.group is None:
                    if self.refuses_unsaved_parts:
                        failure = MISSING
                    continue
                members.append(
                    (cards[operation.card].identifier, groups[operation.group].identifier)
                )
        deletions = [o for o in request.operations if isinstance(o, DeleteCard | DeleteGroup)]
        if failure is None:
            failure = self._check_updates(container, request)
        if failure is not None and self.atomic:
            return SaveOutcome(False, failure)
        for card in cards:
            container.cards[card.identifier] = card
        for group in groups:
            container.groups[group.identifier] = group
        for card_id, group_id in members:
            container.groups[group_id].members.add(card_id)
        for operation in request.operations:
            self._apply_update(container, operation)
        for deletion in deletions:
            if isinstance(deletion, DeleteGroup):
                group = container.groups.pop(deletion.identifier)
                if self.group_delete_removes_cards:
                    for card_id in group.members:
                        container.cards.pop(card_id, None)
            elif isinstance(deletion, DeleteCard):
                container.cards.pop(deletion.identifier, None)
                for group in container.groups.values():
                    group.members.discard(deletion.identifier)
        return SaveOutcome(failure is None, failure)

    def _check_updates(self, container: StoredContainer, request: SaveRequest) -> Failure | None:
        """What the framework refuses: a card that is not there, and, by the policy, an update of
        a card that holds a note (what error 134092 was seen on)."""
        for operation in request.operations:
            if isinstance(operation, RemoveMember):
                if operation.card not in container.cards or operation.group not in container.groups:
                    return MISSING
            elif isinstance(operation, AppendPhone | AppendDate | AddRelation | RemoveRelations):
                card = container.cards.get(operation.identifier)
                if card is None:
                    return MISSING
                if self.update_policy == "refused_with_note" and card.note:
                    return NOTE_REFUSED
        return None

    def _apply_update(self, container: StoredContainer, operation: Operation) -> None:
        if isinstance(operation, RemoveMember):
            container.groups[operation.group].members.discard(operation.card)
            return
        if not isinstance(operation, AppendPhone | AppendDate | AddRelation | RemoveRelations):
            return
        card = container.cards[operation.identifier]
        if self.update_policy == "noop":
            return
        if isinstance(operation, AppendPhone):
            card.phones += 1
        elif isinstance(operation, AppendDate):
            card.dates = (*card.dates, operation.field)
        elif isinstance(operation, AddRelation):
            relation = operation.relation
            if self.update_policy == "drops_hint_name":
                relation = RelationField(relation.label, "")
            card.relations.append(relation)
        else:
            card.relations = [r for r in card.relations if r.label != operation.label]
        if self.update_policy == "drops_postal":
            card.postal_addresses = 0
        if self.update_policy == "drops_image":
            card.images = 0

    # -- helpers

    def _next(self, kind: str) -> str:
        self._serial += 1
        return f"{kind}-{self._serial}"

    def _record(self, card: StoredCard, keys: CardKeys) -> CardRecord:
        return CardRecord(
            card.identifier,
            card.given,
            card.family,
            card.note if keys.note else None,
            card.dates if keys.dates else (),
            card.organization,
            card.department,
            card.numbers if keys.contacts else (),
            card.addresses if keys.contacts else (),
        )
