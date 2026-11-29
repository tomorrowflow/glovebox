"""The Office 365 calendar source: Microsoft Graph with a credential that cannot write.

The gate signs in to the work account as a delegated user with the one permission
`Calendars.Read` and reads the default calendar through `calendarView`, which Graph expands
into single occurrences. Nothing is requested that could create, change or answer an event,
so read-only is enforced by the provider (ADR 0003). The sign-in, the token cache, the check
that a token cannot write and the paging of Graph answers are those of the Office 365 mail
source (`glovebox.o365`); the operator signs in once, from the gateway host, with
`glovebox o365-login --calendar`. The login's credentials file also names the calendar's
`timezone`, an IANA name (UTC if left out).

As for every calendar source, titles, locations, attendees, organizers, bodies and every other
upstream value are never read out of a response (ADR 0004), and nothing an upstream said
reaches an exception, a log line or a response: a failure is a fixed class only.
"""

import time
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, tzinfo
from pathlib import Path
from urllib.parse import quote, urlsplit
from zoneinfo import ZoneInfo

from glovebox.calendars import (
    CalendarSource,
    SourceCalendar,
    SourceEvent,
    clip_to_look_ahead,
    combined_status,
    identified,
    identity,
    look_ahead,
    midnight,
    minute,
)
from glovebox.credentials import Secret, read_credentials
from glovebox.fields import BusyStatus
from glovebox.o365 import (
    CALENDAR_SCOPES,
    READ_DEADLINE_SECONDS,
    Login,
    LoginError,
    Session,
    get_page,
    graph_problem,
    next_page,
    remember,
    time_zone_of,
)
from glovebox.sources import SourceBlocked, SourceError, SourceKind

PAGE_SIZE = 100
MAX_PAGES = 100
EVENT_FIELDS = "id,start,end,isAllDay,isCancelled,showAs,responseStatus"

# What Graph says about an event, as a busy status. A value that is not a key here is outside
# the vocabulary, Graph's own `unknown` included: it says nothing about the time.
SHOW_AS: dict[str, BusyStatus] = {
    "free": "free",
    "tentative": "tentative",
    "busy": "busy",
    "oof": "busy",
    "workingElsewhere": "free",
}
RESPONSES: dict[str, BusyStatus] = {
    "none": "busy",
    "organizer": "busy",
    "accepted": "busy",
    "tentativelyAccepted": "tentative",
    "notResponded": "tentative",
    "declined": "free",
}


@dataclass(frozen=True)
class Page:
    values: list[object]
    next_link: str | None


class O365CalendarSource:
    """The default calendar of a work account, read through Microsoft Graph.

    The account's source is the Graph endpoint and its credentials file the login made by
    `glovebox o365-login --calendar`.
    """

    kind: SourceKind = "o365_calendar"

    def __init__(self, location: str, credentials: Path, secret: Secret) -> None:
        self._location = location.rstrip("/")
        self._credentials = credentials
        self._secret = secret

    def fetch_events(self, now: datetime) -> SourceCalendar:
        """The calendar's events, timed ones from a view in UTC and all-day ones from a view in
        the calendar's own zone.

        A local wall time is ambiguous in the hour that repeats when summer time ends, so a
        timed event is read as the UTC instant Graph gives. An all-day event is a date, and
        Graph gives its midnights in the zone it is asked for. The views are read one after the
        other, so an entry one view shows and the other does not have as that kind is counted
        as left out, and availability is not offered as free.
        """
        deadline = time.monotonic() + READ_DEADLINE_SECONDS
        if graph_problem(self._location) is not None:
            raise SourceBlocked  # nothing is sent: access is not granted
        try:
            login = Login.parse(self._secret)
            zone = time_zone_of(login)
            session = Session(login, CALENDAR_SCOPES)
        except LoginError:
            raise SourceBlocked from None
        except Exception:
            raise SourceError from None
        try:
            token = session.access_token()
        finally:
            remember(self._credentials, session)
        try:
            in_utc = self._read_view(token, now, "UTC", deadline)
            in_zone = (
                in_utc if zone.key == "UTC" else self._read_view(token, now, zone.key, deadline)
            )
        except SourceBlocked:
            # Graph refused a token the cache thought good: it is not handed out again.
            session.forget_access_tokens()
            remember(self._credentials, session)
            raise
        return self._calendar(in_utc, in_zone, zone, now)

    def _calendar(
        self, in_utc: list[object], in_zone: list[object], zone: ZoneInfo, now: datetime
    ) -> SourceCalendar:
        events: list[SourceEvent] = []
        failed = 0
        unreadable: list[int] = []
        read_as: list[set[str]] = []  # per view, the IDs of the entries read as that view's kind
        passed_over: list[set[str]] = []  # per view, the IDs of the other kind's entries
        for all_day, raws in ((False, in_utc), (True, in_zone)):
            unreadable.append(0)
            read_as.append(set())
            passed_over.append(set())
            for raw in raws:
                entry_id = raw.get("id") if isinstance(raw, Mapping) else None
                if (
                    not isinstance(raw, Mapping)
                    or not isinstance(entry_id, str)
                    or (flag := all_day_flag(raw)) is None
                ):
                    unreadable[-1] += 1
                    continue
                if flag != all_day:
                    passed_over[-1].add(entry_id)
                    continue
                read_as[-1].add(entry_id)
                event = parse_event(raw, zone, all_day)
                if event is None:
                    failed += 1
                elif clip_to_look_ahead(event.start, event.end, now) is not None:
                    events.append(event)
        # Both views list the same entries, so an entry of no known kind is one entry however
        # many views show it, and still counts if only the zone view does. The views are read
        # one after the other: a timed entry the zone view passed over, or an all-day one the
        # UTC view passed over, that the other view did not read as that kind changed between
        # the reads. It was never read, and its time is not known.
        unmatched = (passed_over[1] - read_as[0]) | (passed_over[0] - read_as[1])
        skipped = failed + max(unreadable) + len(unmatched)
        return SourceCalendar(
            events=identified(events),
            skipped=skipped,
            # What a left-out entry holds is not known, so no time is known to be free.
            incomplete_from=look_ahead(now)[0] if skipped else None,
        )

    def _read_view(self, token: str, now: datetime, zone: str, deadline: float) -> list[object]:
        """Every event of the look-ahead, as Graph gives it with times in `zone`."""
        window_start, window_end = look_ahead(now)
        url = self._calendar_view(window_start, window_end)
        origin = urlsplit(self._location)[:2]
        prefer = f'outlook.timezone="{zone}"'
        values: list[object] = []
        for _ in range(MAX_PAGES):
            page = self._parse_page(get_page(url, token, deadline, prefer), origin)
            values += page.values
            if page.next_link is None:
                return values
            url = page.next_link
        raise SourceError

    def _calendar_view(self, start: datetime, end: datetime) -> str:
        query = {
            "startDateTime": start.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "endDateTime": end.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "$select": EVENT_FIELDS,
            "$top": str(PAGE_SIZE),
        }
        pairs = (
            f"{quote(key, safe='$')}={quote(value, safe=',:')}" for key, value in query.items()
        )
        return f"{self._location}/me/calendarView?{'&'.join(pairs)}"

    @staticmethod
    def _parse_page(document: Mapping[str, object], origin: tuple[str, str]) -> Page:
        values = document.get("value")
        if not isinstance(values, list):
            raise SourceError
        return Page(values, next_page(document, origin))


def open_o365_calendar(location: str, credentials: Path | None) -> CalendarSource:
    """The adapter for one Office 365 calendar account.

    Raises CredentialsError, which carries no detail, if the file cannot be used, and
    SourceBlocked if the account has none.
    """
    if credentials is None:
        raise SourceBlocked
    return O365CalendarSource(location, credentials, read_credentials(credentials))


def all_day_flag(raw: Mapping[str, object]) -> bool | None:
    """Whether an event is an all-day one, or None if its flag is not a boolean."""
    flag = raw.get("isAllDay", False)
    return flag if isinstance(flag, bool) else None


def parse_event(raw: Mapping[str, object], zone: ZoneInfo, all_day: bool) -> SourceEvent | None:
    """One occurrence as the gate keeps it, or None if it cannot be understood.

    A timed event's times must be given in UTC; an all-day event's are its dates, in `zone`
    (or UTC), `end` exclusive.
    """
    event_id = raw.get("id")
    if not isinstance(event_id, str) or not event_id:
        return None
    zones: Mapping[str, tzinfo] = {"UTC": UTC, zone.key: zone} if all_day else {"UTC": UTC}
    start, end = _moment(raw.get("start"), zones), _moment(raw.get("end"), zones)
    if start is None or end is None:
        return None
    if all_day:
        first, last = start.date(), end.date()
        if last <= first:
            return None
        begin, finish = midnight(first, zone), midnight(last, zone)
    else:
        begin, finish = minute(start), minute(end)
        if finish <= begin:
            return None
    return SourceEvent(
        upstream_id=identity(event_id, None),
        start=begin,
        end=finish,
        all_day=all_day,
        busy_status=busy_status(raw),
    )


def _moment(value: object, zones: Mapping[str, tzinfo]) -> datetime | None:
    """A Graph `dateTimeTimeZone` as an aware time. The zone it names must be one of `zones`;
    a time in any other zone is not understood."""
    if not isinstance(value, Mapping):
        return None
    moment, name = value.get("dateTime"), value.get("timeZone")
    if not isinstance(moment, str) or not isinstance(name, str) or name not in zones:
        return None
    try:
        parsed = datetime.fromisoformat(moment)
    except ValueError:
        return None
    return None if parsed.tzinfo is not None else parsed.replace(tzinfo=zones[name])


def busy_status(raw: Mapping[str, object]) -> BusyStatus:
    """The busy status of an event from whether it is cancelled, how its time is shown and how
    the operator answered it; anything outside what Graph documents makes it `unknown`."""
    cancelled = raw.get("isCancelled", False)
    shown, answer = raw.get("showAs"), raw.get("responseStatus")
    response = answer.get("response") if isinstance(answer, Mapping) else None
    return combined_status(
        [
            ("free" if cancelled else "busy") if isinstance(cancelled, bool) else None,
            SHOW_AS.get(shown) if isinstance(shown, str) else None,
            RESPONSES.get(response) if isinstance(response, str) else None,
        ]
    )
