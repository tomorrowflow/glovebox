"""The hint on a candidate card (GLB-4.04, `docs/prd/contacts-sync.md`, "The hint").

The name a sender chose for themselves is shown on a candidate card, in a related name labeled
`HINT_LABEL` that is neither the name nor the note, and nowhere else: not the gate's database, not
the output or the log of a run, not a record, a file, an argument or an environment. This module is
the one rule that says which text may go there. The text is taken in Unicode normal form C and must
pass the label rule unchanged (1 to 40 letters, digits, spaces and `-_.'`); a name that fails is
**not written at all**, never trimmed, cut or escaped. At most one hint is on a card: where both
columns hold a valid name, the `push_name`.

The hint is attacker-writable text. The label rule makes it safe for the gate, which it never
reaches; on the card it is what a stranger chose to be called, shown beside the number, and the
label always comes from the name the operator types, never from the hint (`card_label` reads the
given name, the family name and the organization, and no code path reads a related name as a name).
"""

from glovebox.formats import is_label
from glovebox.labels import normalized_label


def hint_of(push_name: object, business_name: object) -> str | None:
    """The one hint for a contact's `push_name` and `business_name` as the store holds them, or
    None where neither is text that passes the label rule unchanged. The `push_name` comes first."""
    for raw in (push_name, business_name):
        if isinstance(raw, str) and raw:
            text = normalized_label(raw)
            if is_label(text):
                return text
    return None
