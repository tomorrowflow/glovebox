# Source: CalDAV calendar (Synology, Nextcloud, any CalDAV server)

The `caldav` source kind serves a calendar on any CalDAV server to the calendar tools (`get_availability`, `list_events`, `list_overlaps`), for the 90-day look-ahead, never changing the calendar (ADR 0003). It is the reader of the `mailbox_org_calendar` kind under a neutral name: one implementation, `CalDavCalendarSource` in `src/glovebox/davcalendar.py`, and the two kinds differ only in the name an account goes by (the `source_kind` an agent sees). What the reader reads, how it maps events, its limits and its failure behavior are described in `docs/mailbox-org-calendar.md`; this page is what is particular to other servers. Use `mailbox_org_calendar` for mailbox.org and `caldav` for everything else.

The operator's trial of 2026-11-30 read a Synology Calendar (DSM CalDAV) with the reader as it was, under the `mailbox_org_calendar` name. That is not acceptance: the operator's acceptance run on the real Synology calendar, under this kind, is in the last section and has not yet been made.

## The rules, the same as for mailbox.org

- The source is `https://` only; a plain `http://` source is accepted only for this host (loopback), where the tests' stand-in is reached. The certificate is verified against the system's trust store, and a redirect is never followed. The login goes only to the origin of the source.
- Only `PROPFIND` and `REPORT` are ever sent (`READ_METHODS`); no code path builds a request that creates, changes, answers or deletes an event.
- One read is cut off after `GLOVEBOX_MAILBOX_READ_DEADLINE_SECONDS` (default 120), covering every request of it; a read that ends late is an outage (`stale`), never a smaller success.
- The login is HTTP Basic, from a credentials file with mode `0600`: the user name on the first line, the password on the second, nothing else (a user name with a colon in it cannot be sent in Basic). A file open to group or others is refused by `account add` and by the service.
- **What the reader receives, and what the gate keeps.** The server sends each event whole: the `calendar-query` asks for the complete calendar object (`calendar-data`), so titles, descriptions, locations, attendees and organizers reach the gate's process; the gate does not ask the server to trim them, and a server need not honour a trim. The gate parses the object and takes only the event's start and end, its all-day flag, its busy status, its UID (for the handle registry) and the operator's own participation status. Everything else is dropped in memory: it is not stored, not logged and never served to an agent (ADR 0004; the hostile-corpus tests check every response, the log and the stored files). So the protection is the gate's, not the provider's, and the login gives the gate's process access to all of the calendar's text. The hostile-corpus guarantees of the mailbox.org reader hold unchanged, and the same test suite runs for both kinds.

## Read-only enforcement

`read_only_enforcement` is **`gateway`**: a CalDAV login can write, and the gate cannot tell from the server that this one cannot, so what holds the line is the gate's own code (ADR 0003), as for mailbox.org.

The recommended login is nevertheless one the **server** keeps from writing, so that the guarantee does not rest on the gate alone: a user that has the calendar shared **view-only** (Synology Calendar's "view only" share; a Nextcloud calendar shared read-only with a dedicated user). The gate then reads the shared calendar as that user. This is advice, not something the gate checks: it still reports `gateway`. A follow-up may report `provider` once the gate can prove from the server that the login cannot write; until then it does not.

## Address form

The source is the server's CalDAV address; the gate finds the principal, the calendar home and the calendars from it (`PROPFIND`), and accepts the address of the calendar home or of one calendar too. A source that yields no calendar is an outage, never an empty calendar.

| Server | Source |
|---|---|
| Synology (DSM, Calendar package) | `https://NAS-NAME:5001/caldav.php/` (the trailing `/caldav.php/` is part of the address; `5001` is DSM's default HTTPS port) |
| Nextcloud | `https://cloud.example.net/remote.php/dav` |
| Radicale and others | the server's CalDAV root, or its calendar home |

The calendar home and the principal must stay on the origin of the source: the gate refuses to follow the login to another host. A service that answers discovery with a principal on one host and a calendar home on another (iCloud does: `caldav.icloud.com` and `pNN-caldav.icloud.com`) is read by giving the calendar home itself as the source.

## Synology

1. In DSM, make a user for the gate. It must **not** use two-factor authentication (Basic authentication has no second step) and must have the **Calendar** application permission (Control Panel, User & Group, Permissions).
2. Share the calendar to this user **view only** (Synology Calendar: the calendar's Share settings, the user with the "view only" permission). Prefer this to the operator's own login, which can write.
3. **DSM's account protection** (Control Panel, Security, Account) blocks a client after failed logins. A wrong password in the credentials file therefore locks the gate's user out of the NAS, and with it every other client of that user, not only the gate; the account then shows `blocked` or `stale` until the lock is lifted in DSM. Set the file right the first time and do not retry a rejected password in a loop.
4. The credentials file, mode `0600`:

   ```
   gate-reader
   the-dsm-password
   ```

5. Add the account and issue a token:

   ```sh
   glovebox account add nas-calendar --kind caldav --source https://nas.example.net:5001/caldav.php/ \
     --credentials ~/.config/glovebox/nas-calendar.credentials
   glovebox token issue --account nas-calendar --label <agent>
   ```

   The NAS's certificate must be one the gate's host trusts (a public certificate for the NAS's name, e.g. Let's Encrypt in DSM, or a private certificate authority installed in the host's trust store). The name in the source must be the certificate's name, because the certificate is verified against it.
6. Check: `glovebox account list` shows `ok`, and an agent's `list_accounts` shows `current` after the first read.

### macOS: Local Network Privacy

A gate that runs on macOS as a LaunchAgent, or otherwise detached from a login session, is subject to macOS's **Local Network Privacy**: a process without the Local Network permission gets `errno 65` (`No route to host`) for addresses on the local network, though the same command works in a Terminal. Python run in the background has no way to be shown the permission prompt, so the account would read `stale` permanently (the error is a connection failure, which is an outage by design, and its text is not kept).

On the Mac mini this was solved by reaching the NAS **over Tailscale** instead of the LAN: Tailscale addresses are not local-network addresses to macOS. TLS verification is kept by mapping the certificate's name to the NAS's Tailscale address in `/etc/hosts`:

```
100.64.0.10   nas.example.net
```

where `nas.example.net` is the name the NAS's certificate carries and `100.64.0.10` the NAS's Tailscale address (`tailscale ip` on the NAS). The source stays `https://nas.example.net:5001/caldav.php/`, so the certificate is checked against the name it is issued for and the login is sent only to that name. Do not switch the source to the bare Tailscale address: the certificate would not match it, and do not turn verification off. If the account reads `stale` on a Mac and works from a Terminal, test this first, before anything about the NAS.

## Nextcloud

1. Make a user for the gate and share the calendar to it read-only (Calendar app, the calendar's share settings, the user without "can edit"). If the server enforces two-factor authentication for the user, use an **app password** (Settings, Security, Devices & sessions) as the password: it is individually revocable.
2. The credentials file holds the user name and the password or app password on two lines.
3. Add the account:

   ```sh
   glovebox account add cloud-calendar --kind caldav --source https://cloud.example.net/remote.php/dav \
     --credentials ~/.config/glovebox/cloud-calendar.credentials
   ```

   Nextcloud lists a shared calendar in the sharee's calendar home next to the sharee's own, so no further address is needed; if discovery from `/remote.php/dav` finds nothing, give the sharee's calendar home, `https://cloud.example.net/remote.php/dav/calendars/USER/`.

## Moving an account between the two kinds

The kind is part of the account, so `mailbox_org_calendar` and `caldav` are not renamed in place: `glovebox account remove` the old account and add the new one (its handle changes, and a token must be issued for the new account).

## The test tier

`tests/test_mailbox_org_calendar.py` runs every one of its tests for both kinds against the CalDAV stand-in (`tests/caldav_standin.py`); account setup is tested to accept `--kind caldav` with Synology-form and Nextcloud-form `https://` sources, and to refuse the same sources as for mailbox.org.

## Acceptance on the real account (operator-only)

Run in an isolated gate: a scratch database, another port, a checkout of your own, and the real calendar.

1. Add the account with `--kind caldav` and a **view-only** user as above. `list_accounts` shows `source_kind: caldav`, `read_only_enforcement: gateway` and the status `current`; `get_availability` for the coming week and `list_events` match the calendar (times, time zones, an all-day event on its own day, a recurring event on each of its days).
2. Create an event in the calendar: it shows at the next read. Confirm that nothing in the calendar changed through the gate's use.
3. Run the same gate **detached from any login session** (as the LaunchAgent will, with nobody logged in on the console where that applies) and repeat step 1: on macOS this is where Local Network Privacy shows up (see above).
4. Cut the connection to the NAS and confirm the fixed `source_unavailable` error with the status `stale`, and normal results again when it is restored.
