"""The address book as the commands read it, and the Contacts probe
(`docs/prd/contacts-source-of-truth.md`).

GLB-3.02: a live book hands over plain cards; the label of a card and the gate keys of its
numbers and addresses are derived here, once, whatever the book is. Contacts is the one book that
ships (GLB-3.05). Nothing in this package is imported by the gate (`server.py`, the source
registry and the read path).

GLB-3.01: `guard.py` is the test-container guard and `probe*.py` the operator-run probe of the
Contacts framework. The framework is imported in `probe_framework.py` only, and nothing but the
probe script loads it.
"""
