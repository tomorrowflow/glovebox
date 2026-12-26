# 05: GLB-4.05 The LaunchAgent: the switch to the 15-minute sync

**Spec:** [`docs/prd/contacts-sync.md`](../../prd/contacts-sync.md) (GLB-4.00), "Runtime and permission" and "Notices, and what the operator can see".

**What to build:** The address book leads without a command. A LaunchAgent in the operator's login on the mini starts the sync every 15 minutes, also after a reboot with nobody at the screen; a card renamed on the phone is the label the gate serves soon after; and the operator is told through OpenClaw, in counts, when changes are held, a read is incomplete, the permission is lost or the sync has stopped. The operator installs it and can take it out again.

**Depends on:** 01, 02, 03, 04.

**Status:** ready-for-agent

**Builds:** `deploy/launchd/glovebox.prod.contacts-sync.plist`, which passes `--scheduled`; the runbook section in `docs/environments.md` (install, the grant, what to check after a deployment and after a Homebrew upgrade, how to stop it, `contacts status --unscheduled` as the end of the way back, and what the OpenClaw automation must ask and say, which the operator sets up); the time limit of a run; the guide's part "Contacts" rewritten around the sync, with the terminal commands as the way to release a hold; `CONTEXT.md` ("Sidecar", "Contacts sync"); the ADR addendum marked shipped.

**Proof:** a test that the template is well formed and names no secret, the interval and the command; a run that outlasts the limit ends as `blocked`; a second run against a held lock ends without a write. Every automated proof runs on the factory nodes with the commands of `AGENTS.md`, over fakes and the fictional cast, and never touches Contacts.

**Acceptance:**

- [ ] The suite, lint and type check pass.
- [ ] `Operator-run:` after a mode-`0600` backup of the gate's database: the agent installed in `frogger`'s session, three runs in the log 15 minutes apart, a reboot and a run after it with nobody at the screen, and `contacts status` `ok`.
- [ ] `Operator-run:` a card renamed on the phone and its label served by the gate within 30 minutes.
- [ ] `Operator-run:` the operator's OpenClaw automation set up, and its notice seen once for a provoked `permission_lost` (the grant switched off and on again).
- [ ] `Operator-run:` the agent's `bootout` with `contacts status --unscheduled` tried once as the way back.
- [ ] The operator's reports are counts and yes or no, never a name, a number or an identifier.
