"""The questions of `glovebox label suggest` about one line of the plan at a time (GLB-2.01,
GLB-2.02).

One question per line of a section that the bulk question does not cover. The operator types the
label, or takes a name the line offers: a name of a card of their own address book (`y` for the one
card of a person who was not proposed, a key for each card that shares an identity), or a name a
messenger holds for the contact of that line (GLB-2.04, `suggest/names.py`): a letter for one from
the operator's phone contacts, `!` and a letter for one the contact chose, which already passed the
label rule. A key is that line's only. An answer of one character is a command where the line
offers it (`q` everywhere), and every such character is a valid label too, so a label that is one
character is typed with `=` in front (`=q`); anything else is a label. A typed label is read in
Unicode normal form C and must pass the label rule, or the line is asked again.

Whatever is read here lives in memory until the write, which the caller makes once, after the
last question; nothing is written, logged or kept in a history file (the line is read from the
input stream, never through a line editor with a history).
"""

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from enum import Enum
from typing import NamedTuple, TextIO

from glovebox.formats import LABEL_RULE, is_label
from glovebox.labels import normalized_label

STOP = "q"
ESCAPE = "="


class Reply(Enum):
    """An answer that is a command and no label."""

    SKIP = "skip"
    STOP = "stop"


@dataclass(frozen=True)
class Question:
    tag: str  # the line's name in the plan: `u1`
    identities: tuple[str, ...]  # what a label would be written under
    subject: str  # what the question names after the tag: an ID, a person
    # A key the line accepts -> the label it stands for: a name of the operator's own address
    # book, or one a messenger holds for this line's contact, valid as a label either way. The
    # key of a name the contact chose is `!` and a letter, which is no part of a label.
    offers: Mapping[str, str] = field(default_factory=dict)


class Asked(NamedTuple):
    labels: list[
        tuple[str, tuple[str, ...]]
    ]  # what was typed, each with the identities of its line
    stopped: bool  # `q`, or the end of the input: the caller asks nothing more


def ask(
    questions: Sequence[Question],
    named_elsewhere: Callable[[str], int],
    out: TextIO,
    stdin: TextIO,
) -> Asked:
    """The labels the operator typed, each with the identities of its line, in the order of the
    lines. `named_elsewhere(label)` is how many other contacts already have the label (in the
    gate, or in the bulk answer), and the labels typed here are counted on top of it. Asking
    stops at `q` or where the input ends, and `stopped` says so, so that the caller asks no
    other question after it."""
    chosen: list[tuple[str, tuple[str, ...]]] = []
    for question in questions:
        label = _answer(question, out, stdin)
        if label is Reply.SKIP:
            continue
        if label is Reply.STOP:
            return Asked(chosen, stopped=True)
        others = named_elsewhere(label) + sum(1 for typed, _ in chosen if typed == label)
        chosen.append((label, question.identities))
        count = len(question.identities)
        print(f"  {label}: {count} identit{'y' if count == 1 else 'ies'}", file=out)
        if others:
            noun = "contact" if others == 1 else "contacts"
            print(f"  note: also the label of {others} other {noun}", file=out)
    return Asked(chosen, stopped=False)


def _answer(question: Question, out: TextIO, stdin: TextIO) -> Reply | str:
    """What the operator answered for the line: a command, or the label they typed."""
    keys = [f"{key} = {label}" for key, label in question.offers.items()]
    typing = "type another" if question.offers else "type a label"
    prompt = f"label? [{' / '.join([*keys, typing, 'Enter = skip', f'{STOP} = stop asking'])}] "
    while True:
        out.write(f"{question.tag} {question.subject}: {prompt}")
        out.flush()
        line = stdin.readline()
        if not line:
            return Reply.STOP
        answer = line.rstrip("\r\n")
        if not answer:
            return Reply.SKIP
        if answer == STOP:
            return Reply.STOP
        if answer in question.offers:
            return question.offers[answer]
        label = normalized_label(answer.removeprefix(ESCAPE))
        if is_label(label):
            return label
        print(f"  not a label: {LABEL_RULE}", file=out)
