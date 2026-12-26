# 03: GLB-4.03 The handover: `glovebox contacts handover`

**Spec:** [`docs/prd/contacts-sync.md`](../../prd/contacts-sync.md) (GLB-4.00), "The handover" and "The narrow change to the no-update contract". Writes to Contacts.

**What to build:** The operator hands their own adopted cards over to Glovebox once, on the terminal and by their answer: `glovebox contacts handover` shows a plan, puts the marked cards that share a number or address with another card into duplicates groups for the operator to merge, and adds the marker to the adopted cards of the pinned container, so that the sync may later add numbers and addresses to them. It never runs by itself, and it changes nothing of a card but that one date.

**Depends on:** 01, 02.

**Status:** ready-for-agent

**Builds:** `CardUpdater` with the one operation `add the marker`, its PyObjC implementation and its fake; the handover's plan, questions and writes; the duplicates groups made without removing any; the count of the same label on several marked cards.

**Proof:** over the fakes: only adopted cards of the pinned container are marked; a marked card is not marked twice; a card of another container is counted; a save that fails, does part or answers yes and does nothing, at each point, and the run after it; the read-back decides; nothing off a terminal; names never in a pipe; the updater's source names the dates key and no other, no name setter and no delete; a fake framework module that refuses a property that was not fetched; a set that has its group is not offered one again; a second run after a whole first one offers nothing, and one after an interrupted first one offers what is left. Every automated proof runs on the factory nodes with the commands of `AGENTS.md`, over fakes and the fictional cast, and never touches Contacts.

**Acceptance:**

- [ ] The suite, lint and type check pass.
- [ ] `Operator-run:` in the test container, with a scratch gate, after a mode-`0600` backup of the gate's database: two adopted fictional cards marked, one pair grouped and merged by hand, the merged card still marked, the card count changed only by the merge, a hand-added note, photo and postal address unchanged by sight.
- [ ] **`Operator-run:` the first iCloud write**, after the gate backup and a Contacts archive: the plan's counts, `p` for the first five cards and a look at them in Contacts and on the phone, then the rest, and the counts of a second run.
- [ ] The operator's reports are counts and yes or no, never a name, a number or an identifier.
