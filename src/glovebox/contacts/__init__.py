"""The address book as the commands read it (GLB-3.02, `docs/prd/contacts-source-of-truth.md`).

A `Book` hands over plain cards; the label of a card and the gate keys of its numbers and
addresses are derived here, once, whatever the book is. The vCard reader is the one book that
ships. Nothing in this package is imported by the gate (`server.py`, the source registry and the
read path).
"""
