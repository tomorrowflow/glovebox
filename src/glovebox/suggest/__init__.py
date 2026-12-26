"""`glovebox label suggest`: propose the contacts the operator actually talks to (GLB-1.54).

An offline sidecar of the operator's command line, with no part in the gate: it stays out of
`server.py`, the source registry and the gate's read path, and nothing runs it on a schedule. It
reads the metadata of the operator's own message sources directly (who, which direction, when;
never a message's text), ranks the people of Contacts by it, shows the plan on the
operator's terminal and, only after the operator confirms, adds operator labels (with the ties of
messenger-only IDs) in one transaction of the gate's database. Events live in memory for the run
and are never written anywhere; labels are only ever added (ADR 0001, addendum).
"""
