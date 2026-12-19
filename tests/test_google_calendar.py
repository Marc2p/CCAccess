"""Pruebas del cliente de Google Calendar API v3 (eventos, avisos, series, conflictos e import/export)."""
import json
from dataclasses import replace
from datetime import datetime, timezone

import pytest

from ccaccess.caldav_client import Calendar, Event, parse_events
from ccaccess.carddav import DavConflict, DavError
from ccaccess.google_calendar import GoogleCalendarClient


class _Resp:
    def __init__(self, status: int, body: dict | None = None):
        self.status_code = status
        self._body = body if body is not None else {}
        self.content = json.dumps(self._body).encode("utf-8") if body is not None else b""

    def json(self):
        return self._body


class _FakeAuth:
    def __init__(self, handler):
        self.handler = handler
        self.calls = []

    def request(self, method, url, params=None, json=None, headers=None, **kwargs):
        self.calls.append((method, url, params or {}, json, headers or {}))
        return self.handler(method, url, params or {}, json, headers or {})


CAL_LIST = {
    "items": [
        {"id": "festivos@group.calendar.google.com", "summary": "Festivos", "accessRole": "reader", "timeZone": "UTC"},
        {
            "id": "ana@gmail.com",
            "summary": "Principal",
            "primary": True,
            "accessRole": "owner",
            "timeZone": "UTC",
            "defaultReminders": [{"method": "popup", "minutes": 10}, {"method": "email", "minutes": 30}],
        },
    ]
}

MASTER_WEEKLY = {
    "id": "ser1",
    "iCalUID": "ser1@google.com",
    "etag": '"m-etag"',
    "summary": "Yoga",
    "location": "Gimnasio",
    "start": {"dateTime": "2026-07-01T18:00:00Z", "timeZone": "UTC"},
    "end": {"dateTime": "2026-07-01T19:00:00Z", "timeZone": "UTC"},
    "recurrence": ["RRULE:FREQ=WEEKLY;COUNT=4"],
    "reminders": {"useDefault": True},
}

INST_1 = {
    "id": "ser1_20260701T180000Z",
    "recurringEventId": "ser1",
    "iCalUID": "ser1@google.com",
    "etag": '"i1-etag"',
    "summary": "Yoga",
    "location": "Gimnasio",
    "originalStartTime": {"dateTime": "2026-07-01T18:00:00Z", "timeZone": "UTC"},
    "start": {"dateTime": "2026-07-01T18:00:00Z", "timeZone": "UTC"},
    "end": {"dateTime": "2026-07-01T19:00:00Z", "timeZone": "UTC"},
    "reminders": {"useDefault": True},
}

INST_2 = {
    "id": "ser1_20260708T180000Z",
    "recurringEventId": "ser1",
    "iCalUID": "ser1@google.com",
    "etag": '"i2-etag"',
    "summary": "Yoga especial",
    "location": "Parque",
    "originalStartTime": {"dateTime": "2026-07-08T18:00:00Z", "timeZone": "UTC"},
    "start": {"dateTime": "2026-07-08T18:00:00Z", "timeZone": "UTC"},
    "end": {"dateTime": "2026-07-08T19:00:00Z", "timeZone": "UTC"},
    "reminders": {"useDefault": False, "overrides": [{"method": "popup", "minutes": 15}, {"method": "email", "minutes": 60}]},
}

ALLDAY_EVENT = {
    "id": "ad1",
    "iCalUID": "ad1@google.com",
    "etag": '"ad-etag"',
    "summary": "Vacaciones",
    "start": {"date": "2026-07-03"},
    "end": {"date": "2026-07-05"},
    "reminders": {"useDefault": False, "overrides": []},
}


def test_discover_calendars_orders_primary_first_and_blocks_readonly_write():
    def handler(method, url, params, body, headers):
        if url.endswith("/calendarList"):
            return _Resp(200, CAL_LIST)
        raise AssertionError(url)

    client = GoogleCalendarClient(_FakeAuth(handler))
    cals = client.discover_calendars()
    assert [c.name for c in cals] == ["Principal", "Festivos"]

    ev = Event("", "Prueba", datetime(2026, 7, 1, 10), datetime(2026, 7, 1, 11), False)
    with pytest.raises(DavError, match="solo lectura"):
        client.save_event(cals[1], ev)


def test_fetch_events_maps_all_day_recurring_alarms_and_exceptions():
    def handler(method, url, params, body, headers):
        if url.endswith("/calendarList"):
            return _Resp(200, CAL_LIST)
        if url.endswith("/events") and params.get("singleEvents") == "true":
            return _Resp(200, {"items": [INST_1, ALLDAY_EVENT, INST_2]})
        if url.endswith("/events/ser1"):
            return _Resp(200, MASTER_WEEKLY)
        raise AssertionError((method, url))

    client = GoogleCalendarClient(_FakeAuth(handler))
    cals = client.discover_calendars()
    evs = client.fetch_events(cals[0], datetime(2026, 7, 1, tzinfo=timezone.utc), datetime(2026, 7, 31, tzinfo=timezone.utc))
    assert len(evs) == 3

    by_summary = {e.summary: e for e in evs}
    assert by_summary["Vacaciones"].all_day and by_summary["Vacaciones"].alarm is None
    y1 = by_summary["Yoga"]
    assert y1.recurring and y1.rrule == "FREQ=WEEKLY;COUNT=4" and not y1.is_exception and y1.alarm == 10
    y2 = by_summary["Yoga especial"]
    assert y2.recurring and y2.is_exception and y2.alarm == 15
    assert "BEGIN:VCALENDAR" in y1.raw


def test_edit_simple_event_preserves_email_reminder_and_sends_if_match():
    def handler(method, url, params, body, headers):
        if url.endswith("/calendarList"):
            return _Resp(200, CAL_LIST)
        if url.endswith("/events") and params.get("singleEvents") == "true":
            return _Resp(
                200,
                {
                    "items": [
                        {
                            "id": "e1",
                            "iCalUID": "e1@g",
                            "etag": '"etag-1"',
                            "summary": "Reunión",
                            "start": {"dateTime": "2026-07-02T10:00:00Z", "timeZone": "UTC"},
                            "end": {"dateTime": "2026-07-02T11:00:00Z", "timeZone": "UTC"},
                            "reminders": {
                                "useDefault": False,
                                "overrides": [
                                    {"method": "popup", "minutes": 15},
                                    {"method": "email", "minutes": 60},
                                ],
                            },
                        }
                    ]
                },
            )
        if method == "PATCH":
            return _Resp(200, {})
        raise AssertionError((method, url))

    auth = _FakeAuth(handler)
    client = GoogleCalendarClient(auth)
    cal = client.discover_calendars()[0]
    ev = client.fetch_events(cal, datetime(2026, 7, 1, tzinfo=timezone.utc), datetime(2026, 7, 10, tzinfo=timezone.utc))[0]

    client.save_event(None, replace(ev, summary="Reunión 2", alarm=30))
    patch = [c for c in auth.calls if c[0] == "PATCH"][0]
    assert patch[4]["If-Match"] == '"etag-1"'
    overrides = patch[3]["reminders"]["overrides"]
    assert {"method": "popup", "minutes": 30} in overrides
    assert {"method": "email", "minutes": 60} in overrides


def test_recurring_edit_this_series_and_following_with_rollback():
    fail_master_patch = [False]

    def handler(method, url, params, body, headers):
        if url.endswith("/calendarList"):
            return _Resp(200, CAL_LIST)
        if url.endswith("/events") and params.get("singleEvents") == "true":
            return _Resp(200, {"items": [INST_1, INST_2]})
        if url.endswith("/events/ser1") and method == "GET":
            return _Resp(200, MASTER_WEEKLY)
        if method == "POST" and url.endswith("/events"):
            return _Resp(200, {"id": "ser2"})
        if method == "PATCH":
            if fail_master_patch[0] and url.endswith("/events/ser1"):
                return _Resp(412, {"error": {"message": "Precondition failed"}})
            return _Resp(200, {})
        if method == "DELETE":
            return _Resp(204, None)
        raise AssertionError((method, url))

    auth = _FakeAuth(handler)
    client = GoogleCalendarClient(auth)
    cal = client.discover_calendars()[0]
    evs = client.fetch_events(cal, datetime(2026, 7, 1, tzinfo=timezone.utc), datetime(2026, 7, 31, tzinfo=timezone.utc))
    second = [e for e in evs if e.summary == "Yoga especial"][0]

    # 1) Solo esta ocurrencia -> PATCH sobre la instancia
    client.save_event(None, replace(second, summary="Pilates", scope="this"))
    assert auth.calls[-1][0] == "PATCH" and "ser1_20260708T180000Z" in auth.calls[-1][1]

    # 2) Toda la serie -> PATCH sobre el maestro ser1 con If-Match del maestro
    client.save_event(None, replace(second, summary="Yoga general", scope="series"))
    assert auth.calls[-1][0] == "PATCH" and auth.calls[-1][1].endswith("/events/ser1")
    assert auth.calls[-1][4]["If-Match"] == '"m-etag"'

    # 3) Esta y las siguientes -> POST nueva serie (COUNT ajustado a 3) + PATCH maestro con UNTIL
    auth.calls.clear()
    client.save_event(None, replace(second, summary="Yoga tarde", scope="following"))
    post_call = [c for c in auth.calls if c[0] == "POST"][0]
    patch_call = [c for c in auth.calls if c[0] == "PATCH"][0]
    assert "COUNT=3" in post_call[3]["recurrence"][0]
    assert "UNTIL=" in patch_call[3]["recurrence"][0] and "COUNT" not in patch_call[3]["recurrence"][0]

    # 4) Si el PATCH del maestro falla con 412, se revierte borrando la serie nueva y lanza DavConflict
    auth.calls.clear()
    fail_master_patch[0] = True
    with pytest.raises(DavConflict):
        client.save_event(None, replace(second, summary="Yoga choque", scope="following"))
    assert any(c[0] == "DELETE" and c[1].endswith("/events/ser2") for c in auth.calls)


def test_recurring_delete_scopes():
    def handler(method, url, params, body, headers):
        if url.endswith("/calendarList"):
            return _Resp(200, CAL_LIST)
        if url.endswith("/events") and params.get("singleEvents") == "true":
            return _Resp(200, {"items": [INST_1, INST_2]})
        if url.endswith("/events/ser1") and method == "GET":
            return _Resp(200, MASTER_WEEKLY)
        return _Resp(200, {})

    auth = _FakeAuth(handler)
    client = GoogleCalendarClient(auth)
    cal = client.discover_calendars()[0]
    evs = client.fetch_events(cal, datetime(2026, 7, 1, tzinfo=timezone.utc), datetime(2026, 7, 31, tzinfo=timezone.utc))
    first = [e for e in evs if e.summary == "Yoga"][0]
    second = [e for e in evs if e.summary == "Yoga especial"][0]

    # Solo esta ocurrencia -> DELETE instancia
    client.delete_event(second, "this")
    assert auth.calls[-1][0] == "DELETE" and "ser1_20260708T180000Z" in auth.calls[-1][1]

    # Esta y las siguientes desde la segunda -> PATCH maestro con UNTIL
    client.delete_event(second, "following")
    assert auth.calls[-1][0] == "PATCH" and "UNTIL=" in auth.calls[-1][3]["recurrence"][0]

    # Esta y las siguientes desde la primera -> DELETE maestro
    client.delete_event(first, "following")
    assert auth.calls[-1][0] == "DELETE" and auth.calls[-1][1].endswith("/events/ser1")


def test_import_event_and_fetch_raw_export():
    imported = []

    def handler(method, url, params, body, headers):
        if url.endswith("/calendarList"):
            return _Resp(200, CAL_LIST)
        if method == "GET" and params.get("iCalUID") == "dup-1":
            return _Resp(200, {"items": [{"id": "x", "status": "confirmed"}]})
        if method == "GET" and params.get("iCalUID") == "new-1":
            return _Resp(200, {"items": []})
        if method == "POST" and url.endswith("/events/import"):
            imported.append(body)
            return _Resp(200, {"id": "imp1"})
        if method == "GET" and params.get("singleEvents") == "false":
            cancelled = {
                "id": "ser1_20260715T180000Z",
                "recurringEventId": "ser1",
                "status": "cancelled",
                "originalStartTime": {"dateTime": "2026-07-15T18:00:00Z"},
            }
            return _Resp(200, {"items": [MASTER_WEEKLY, INST_2, cancelled, ALLDAY_EVENT]})
        raise AssertionError((method, url, params))

    client = GoogleCalendarClient(_FakeAuth(handler))
    cal = client.discover_calendars()[0]
    ics = (
        "BEGIN:VCALENDAR\nVERSION:2.0\nPRODID:-//t//ES\nBEGIN:VEVENT\nUID:new-1\n"
        "DTSTART:20260710T090000Z\nDTEND:20260710T100000Z\nSUMMARY:Cita\nEND:VEVENT\nEND:VCALENDAR\n"
    )
    with pytest.raises(DavConflict):
        client.import_event(cal, "dup-1", ics)

    client.import_event(cal, "new-1", ics)
    assert imported[0]["iCalUID"] == "new-1" and imported[0]["summary"] == "Cita"

    raws = client.fetch_raw(cal)
    assert len(raws) == 2
    ser_ics = [r for r in raws if "Yoga" in r][0]
    assert "RRULE:FREQ=WEEKLY;COUNT=4" in ser_ics
    assert "EXDATE" in ser_ics
    parsed = parse_events(ser_ics, datetime(2026, 7, 1), datetime(2026, 7, 31))
    assert len(parsed) == 3  # 4 menos 1 cancelada
