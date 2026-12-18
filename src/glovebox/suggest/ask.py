"""The questions of `glovebox label suggest` about one line of the plan at a time (GLB-2.01).

One question per line of a section that the bulk question does not cover. The operator types the
label: nothing a messenger holds is offered or copied. An answer of one character is a command
where the line offers it (`q` here), and every such character is a valid label too, so a label
that is one character is typed with `=` in front (`=q`); anything else is a label. A typed label
is read in Unicode normal form C and must pass the label rule, or the line is asked again.

Whatever is read here lives in memory until the write, which the caller makes once, after the
last question; nothing is written, logged or kept in a history file (the line is read from the
input stream, never through a line editor with a history).
"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from enum import Enum
from typing import TextIO

from glovebox.formats import LABEL_RULE, is_label
from glovebox.label_import import shown
from glovebox.labels import normalized_label

STOP = "q"
ESCAPE = "="
PROMPT = f"label? [type a label / Enter = skip / {STOP} = stop asking] "
SHOWN_IDENTITIES = 1


class Reply(Enum):
    """An answer that is a command and no label."""

    SKIP = "skip"
    STOP = "stop"


class InputEnded(Exception):
    """The input ended before the operator answered: they have not confirmed anything more."""


@dataclass(frozen=True)
class Question:
    tag: str  # the line's name in the plan: `u1`
    identities: tuple[str, ...]  # what a label would be written under


def ask(
    questions: Sequence[Question],
    named_elsewhere: Callable[[str], int],
    out: TextIO,
    stdin: TextIO,
) -> list[tuple[str, tuple[str, ...]]]:
    """The labels the operator typed, each with the identities of its line, in the order of the
    lines. `named_elsewhere(label)` is how many other contacts already have the label (in the
    gate, or in the bulk answer), and the labels typed here are counted on top of it. Asking
    stops at `q`; `InputEnded` if the input does."""
    chosen: list[tuple[str, tuple[str, ...]]] = []
    for question in questions:
        label = _answer(question, out, stdin)
        if label is Reply.SKIP:
            continue
        if label is Reply.STOP:
            break
        others = named_elsewhere(label) + sum(1 for typed, _ in chosen if typed == label)
        chosen.append((label, question.identities))
        count = len(question.identities)
        print(f"  {label}: {count} identit{'y' if count == 1 else 'ies'}", file=out)
        if others:
            noun = "contact" if others == 1 else "contacts"
            print(f"  note: also the label of {others} other {noun}", file=out)
    return chosen


def _answer(question: Question, out: TextIO, stdin: TextIO) -> Reply | str:
    """What the operator answered for the line: a command, or the label they typed."""
    first = shown(question.identities[0])
    more = len(question.identities) - SHOWN_IDENTITIES
    heading = f"{question.tag} {first}" + (f" (+{more} more)" if more > 0 else "")
    while True:
        out.write(f"{heading}: {PROMPT}")
        out.flush()
        line = stdin.readline()
        if not line:
            raise InputEnded
        answer = line.rstrip("\r\n")
        if not answer:
            return Reply.SKIP
        if answer == STOP:
            return Reply.STOP
        label = normalized_label(answer.removeprefix(ESCAPE))
        if is_label(label):
            return label
        print(f"  not a label: {LABEL_RULE}", file=out)
