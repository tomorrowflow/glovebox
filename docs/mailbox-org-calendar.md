# Source: mailbox.org calendar

The same reader serves any CalDAV server under the kind `caldav` (Synology, Nextcloud, ...): see `docs/caldav.md`. Everything below about the reader holds for both kinds.

The `mailbox_org_calendar` source serves the operator's mailbox.org calendar to the calendar tools (`get_availability`, `list_events`, `list_overlaps`): busy and free windows, overlaps and upcoming event times for the 90-day look-ahead, never changing the calendar (ADR 0003, ticket 15). It is implemented and tested against a CalDAV server stand-in (`tests/caldav_standin.py`). **It has not been run against a real mailbox.org account: that is the operator's acceptance run below, and until it passes the source is not delivered** (ADR 0003: a stand-in never counts as delivering a source). The stand-in exists only in the test suite; the throwaway and test stacks' `mailbox-calendar` stand-in serves a JSON fixture document, which only the `fixture_calendar` kind reads, so that stack does not exercise this source.

## The access method, and why

mailbox.org serves calendars over CalDAV. The gate logs in with HTTP Basic authentication over TLS, finds the account's calendars with `PROPFIND`, and reads their events with `REPORT` (`calendar-query`, limited to the look-ahead). There is no other API for the calendar to prefer.

| Option | Verdict |
|---|---|
| **iCalendar** ([collective/icalendar](https://github.com/collective/icalendar), BSD-2) with **recurring-ical-events** ([niccokunzmann/python-recurring-ical-events](https://github.com/niccokunzmann/python-recurring-ical-events), LGPL-3.0-or-later, used unmodified as a library) | Chosen for what is hard and hostile: parsing iCalendar text and expanding recurring events (`RRULE`, `RDATE`, `EXDATE`, moved and cancelled occurrences by `RECURRENCE-ID`, `VTIMEZONE`s and `X-WR-TIMEZONE`). Both are maintained (7.3.2 and 3.8.2, the newest on PyPI when checked on 28 Nov 2026) and pure Python; they pull in only `python-dateutil`, `six`, `tzdata` and `x-wr-timezone` (which needs `click`, already installed). recurring-ical-events has no type information; mypy ignores its import. |
| `caldav` ([python-caldav/caldav](https://github.com/python-caldav/caldav), 3.7.0) | The usual CalDAV client, and the library the ticket most plausibly means. Not adopted: it brings an HTTP stack of its own (`niquests` with HTTP/3 support), DNS service discovery (`dnspython`), `lxml` and YAML configuration, and it does its own redirect and discovery handling with the login in hand. This gate wants every request it sends to be one of two, sent where the operator said and nowhere else, within a deadline, and a client library whose objects can also create, save and delete events is the wrong thing to hold the login. It does use the same two libraries chosen above for the parsing. |
| Other iCalendar parsers (`vobject`, `ics`) | Not evaluated in depth: they parse, but expansion of recurring events with time zones is the part to take from a maintained library, and the pair above does it. |

The CalDAV exchange itself is a small part of `src/glovebox/davcalendar.py` (`http.client` and the standard XML parser; no redirect is followed, the server must stay on the origin of the source, the login goes only over TLS or to this host, the answer is limited to 8 MiB and one calendar object to 1 MiB, and one read is under a single clock of `GLOVEBOX_MAILBOX_READ_DEADLINE_SECONDS`, the setting the mailbox.org mail source uses too). That clock covers the whole exchange, every request of it: when it runs out the socket is shut down whatever the server is doing (a TLS handshake, headers sent a byte at a time, a body that stops), and a read that ends after it is an outage, never a smaller success. The one step it cannot interrupt is the operating system's name lookup, which is bounded by the resolver's own timeout (a TCP connect is bounded by the time left); the read is still refused if it ends late.

The provider facts below could **not** be checked from the session that built this source (web access was unavailable), so they are from the maintainers' knowledge of mailbox.org's help pages and must be checked again at setup: mailbox.org's CalDAV server is `https://dav.mailbox.org/`, the user name is the account's primary email address, and an app password (the "applications" passwords of mailbox.org's security settings) can be generated for external programs. Whether an app password can be limited to calendars, and whether any read-only credential or share exists, is the open question for the acceptance run (step 4 below).

## What an event is

- Every **calendar of events** of the account is read (a calendar that says it holds only tasks is not). The account's calendars are found from the source: if the source is a calendar, that one; else the calendar home it names or its `calendar-home-set`; else the calendar home of the principal the source names as `current-user-principal`. A source that yields no calendar at all is an outage, not an empty calendar. Every calendar the account lists counts, shared and subscribed ones included: a busy event in any of them makes the operator busy, so check the list in the acceptance run.
- Of each event the gate keeps its **start and end** (UTC, minute precision), whether it is **all-day**, and a **busy status**. The server sends each event whole, so its text reaches the gate's process, but titles, descriptions, locations, organizers, URLs, attachments, comments, categories and every other value are never taken out of the event, stored, logged or served (ADR 0004). A UID is read only to give the event its handle; of the attendees only the participation status of the one that is the operator (the attendee whose address is the account's user name) is read.
- The busy status is as for every calendar source (`busy_status_of` in `src/glovebox/calendars.py`): `free` if the event is `CANCELLED`, `TRANSPARENT`, or declined by the operator; `tentative` if it is `TENTATIVE`, or the operator is `TENTATIVE` or has not answered (`NEEDS-ACTION`, or an invitation with no answer); `unknown` for any value outside those vocabularies; otherwise `busy`. An invitation to an alias of the user name is not recognized as the operator's, so its participation is not read and the event counts as busy.
- **Time zones.** A timed event keeps the instant its start and end name. An all-day event spans local midnights in a zone the gate must pick, in this order: the calendar object's `X-WR-TIMEZONE`, the calendar's own `calendar-timezone` property (read from the server), else UTC. An all-day event can therefore be an hour or two off if the server names neither: this is one of the things to confirm in the acceptance run.
- **Recurring events** are expanded by the library into single occurrences inside the look-ahead, each with its own handle: `RRULE`, `RDATE`, `EXDATE`, and moved or cancelled occurrences are applied, and a series keeps its wall-clock time across a daylight-saving change. A series the gate will not expand, because its rule steps by less than a day, has a part that makes several occurrences of one day (`BYHOUR`, `BYMINUTE`, `BYSECOND`) or needs more than 20,000 occurrences to be worked out (a daily series from the year 1800 with no end; a rule's `COUNT` or `UNTIL` shortens that, and a series that has ended is cheap however long ago it began), is not guessed at: the account's availability is `unknown` from the start of the look-ahead and never `free`.
- A timed event with no length holds no time and is dropped; an all-day event that ends on its start day is that one day; an event that ends before it starts, has no UID or start, cannot be parsed, or a calendar object over 1 MiB is **skipped and counted** (`skipped_items`) and the account is `incomplete`. At most 2,000 events are kept (the earliest first); time from the first one dropped on is `unknown`.
- The look-ahead is re-read at every tool call, like every source; an event created, moved or removed in mailbox.org shows at the next read, a moved or unchanged event keeping its handle.

## Read-only enforcement: gateway-only

Every account entry reports `read_only_enforcement`. For the mailbox.org calendar it is **`gateway`**: a CalDAV login can also write, and no read-only credential for it is known (see above), so what holds the line is the gate (ADR 0003):

- The gate has no write tool and exposes no operation that creates, changes, answers or deletes an event.
- The only requests the gate sends are `PROPFIND` and `REPORT` (`READ_METHODS` in `src/glovebox/davcalendar.py`, and the one function that sends a request refuses any other method). A test runs the gate against the CalDAV stand-in through every calendar tool and several failures and asserts that every request it received was one of those two, authenticated, for a calendar of events inside the look-ahead, and that the stand-in's calendar did not change; another test shows that the same stand-in does record a `PUT`, a `DELETE` and a `PROPPATCH`.
- An app password limited to calendars (if mailbox.org offers one) keeps the password from reading mail, but does not stop a CalDAV client from changing the calendar: it is still **`gateway`**, never `provider`. If a read-only credential exists (for example a second mailbox.org user that has the calendar shared read-only, or a read-only app password), use it and change the kind to `provider` (`READ_ONLY_ENFORCEMENT` in `src/glovebox/sources.py`) after the acceptance run has confirmed it cannot write.

## Setting up the account (operator-only)

Do this on the gateway host as the gateway's own user, with `GLOVEBOX_DB` set as for any account (`docs/environments.md`, "Production").

1. In mailbox.org, generate a dedicated, individually revocable **app password** for the gate and, if the settings let you choose what it may be used for, limit it to the **calendar** (CalDAV). Use it instead of the account's main password.
2. Put the login in a credentials file that only the gateway's user may read, for example `~/.config/glovebox/mailbox-calendar.credentials`, with `chmod 600`: two lines, the user name (the account's primary email address) on the first and the app password on the second, and nothing else. It may be the same file as the mailbox.org mail account's if the same app password serves both:

   ```
   operator@mailbox.org
   the-app-password
   ```

   A file readable by group or others is refused by `account add` and by the service at every read (ADR 0004). There is no encryption of the file; the host's user separation is the protection.
3. Add the account:

   ```sh
   glovebox account add calendar --kind mailbox_org_calendar --source https://dav.mailbox.org \
     --credentials ~/.config/glovebox/mailbox-calendar.credentials
   glovebox token issue --account calendar --label <agent>
   ```

   `account add` refuses a missing credentials file, a file of any other shape (a user name with a colon in it cannot be sent in HTTP Basic), a source that is not `https://HOST[:PORT][/PATH]` (a plain `http://` source is accepted only for this host, which is how the test stand-in is reached, so the login is never sent in clear across a network) and a source with credentials, a query or a fragment in it. The server's certificate is verified, and a redirect is never followed: the source must be the address that answers, not one that points elsewhere.
4. If discovery from the root finds no calendar, give the address of the calendar home (or of one calendar) as the source instead, as shown in mailbox.org's own CalDAV setup guide for a calendar client, and add the account again.
5. Check: `glovebox account list` shows `ok` as the credentials status, and an agent's `list_accounts` shows the account with status `current` after its first read.

A wrong password, or a server that refuses the login, makes the account `blocked`. A server that cannot be reached, answers wrongly, redirects, stalls or sends malformed XML makes it `stale`. Nothing the server says is kept: error text is dropped. An unreachable server never looks like an empty calendar: reads return the fixed `source_unavailable` error with the account's status and last successful sync time.

## The test tier

`tests/test_mailbox_org_calendar.py` drives the gate with a real MCP client against the CalDAV stand-in over a real socket: the mapping above (statuses, time zones, all-day events, a series across a daylight-saving change, moved and cancelled occurrences, series the gate will not expand), new, moved and removed events showing up at the next read, no request but `PROPFIND` and `REPORT`, the outage, refusal, stall and malformed-data behavior of ticket 08 (including a redirect, a server that points to another server, an answer that is too large, a server that stays silent, one that trickles its body or its headers a byte at a time, one that answers late and then stops, and a TLS handshake that crawls after an earlier request used most of the budget, each ended within 1.5 seconds of a 2-second deadline, with the stale status and recovery checked, and a self-signed certificate that is refused until it is trusted), the account-setup refusals, and a hostile corpus in every text property, UID, URL, attachment, attendee and organizer value, extension token, calendar name and server error, checked in every response channel, the log and the stored files.

## Acceptance on the real account (operator-only)

Run once at merge, **in an isolated gate: a scratch database, another port, and a checkout of your own**, with the real account. If the account cannot be set up, record the source as `blocked` with the reason; the ticket then closes as blocked, not as delivered.

1. Add the account as above and issue a token. Through an agent connection (or `scripts/` of your own), call `list_accounts`, then `get_availability` for the coming week: confirm the account is `current` and that the busy and free windows match your real calendar, with the time zones right, an all-day event on its own day, a recurring event on each of its days, and a declined or cancelled one free.
2. Create an event in mailbox.org and call `list_events` again: it appears at once, with the times you gave.
3. Confirm that **nothing in the calendar changed** through the gate's use (no event created, changed, answered or removed; mailbox.org's own log may show only `PROPFIND` and `REPORT` requests, if it offers one).
4. Confirm that the account's `read_only_enforcement` is the one this document says (`gateway`), and look in mailbox.org's settings for what an app password may be limited to and whether a read-only credential or share exists: if it does, record it and make a follow-up ticket to use it and report `provider`.
5. Cut the connection to mailbox.org (for example block `dav.mailbox.org` on port 443 at the host's firewall), call `list_events`, and confirm the fixed `source_unavailable` error with the account's status `stale` and its last sync time. Restore the connection and confirm normal results again, with no operator action.
