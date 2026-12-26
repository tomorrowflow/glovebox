# 01: GLB-4.01 `Operator-run:` probe: the Contacts permission of a LaunchAgent, and the three new writes

**Spec:** [`docs/prd/contacts-sync.md`](../../prd/contacts-sync.md) (GLB-4.00), "Runtime and permission" and "The narrow change to the no-update contract". Writes to Contacts: a test container only.

**What to build:** The operator learns, before anything is built on it, whether a job that launchd starts in their login on the mini can read Contacts and keeps that permission, and whether the three new changes to an existing card work on the real framework. The probe of GLB-3.01 gains a part that runs as a LaunchAgent and a part that tries the new writes on fictional cards in the test container. The operator runs both and enters the answers here, as fixed words, yes or no, and counts.

**Depends on:** None (can start immediately once the spec is merged).

**Status:** ready-for-agent

**Builds:** two additions to the probe of GLB-3.01 (`scripts/contacts_probe.py`), printing fixed words, yes or no, and counts as it does today. (a) A template `deploy/launchd/glovebox.contacts-probe.plist` and a probe command that, started by launchd in `frogger`'s GUI session, requests access, counts the containers and their cards by identifier (no field of a card) and writes its lines to a mode-`0600` file. (b) Probe steps in the test container, on fictional cards the probe makes and can prove it made: append a number to an existing card; add the marker's date to an existing card; write and read back a related name with the hint's label, and remove it again; save a card with no name into a group; take one card out of a group; each of the three updates once on a card to which the operator added a note, a photo and a postal address by hand, and once on a card the operator merged from two by hand (a merged card is what D2 keeps writable, and error 134092 was seen after a merge).

**Answers:** does macOS show a dialog for the agent, and for which program (the operator reports a fixed word: `python`, `terminal`, `other`, `none`); the status before and after; whether the next start, 15 minutes later, reads without a dialog; whether the grant holds after a logout and login, after a reboot with automatic login and nobody at the screen, with the screen locked, and after the virtualenv is rebuilt at another commit; whether the agent's card count equals Terminal's; for each update whether it saved, whether the read-back shows the change and only the change (counts of the fetched fields before and after), the framework's error number if it failed, and the operator's sight that the note, the photo and the postal address are as they were; whether a card without a name is saved and how Contacts and the phone show it.

**Proof:** unit tests of what the probe prints and of the new steps over the fake backend; lint and type check. Every automated proof runs on the factory nodes with the commands of `AGENTS.md`, over fakes and the fictional cast, and never touches Contacts.

**Acceptance:**

- [ ] The suite, lint and type check pass.
- [ ] `Operator-run:` on the mini, the LaunchAgent part: the probe's agent is installed in `frogger`'s GUI session, and the operator reports the answers about the dialog, the status, the next start, the logout and login, the reboot with automatic login, the locked screen, the rebuilt virtualenv and the card count.
- [ ] `Operator-run:` on the mini, the write part, in the test container only: each new write on a fictional card, on a card with a hand-added note, photo and postal address, and on a card merged by hand, with the answers above for each.
- [ ] The answers are entered in this file as a table: fixed words, yes or no, and counts, never a name, a number or an identifier.
- [ ] No write to iCloud in this ticket.
- [ ] **If the permission part fails, tickets 02 to 05 do not start** and the runtime is grilled again. If an update of a card with a note, or of a merged card, fails, ticket 03 does not start and the handover is grilled again.
