"""Cliente de calendario para Google Calendar API v3, sin dependencias de Qt.

Expone la misma interfaz que CalDavClient (discover_calendars, fetch_events,
save_event, import_event, fetch_raw, delete_event) para integrarse en CCAccess
sin modificar la lógica CalDAV ni CalendarTab.
"""
from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from urllib.parse import quote, unquote

import icalendar
from dateutil import rrule as du_rrule

from ccaccess.caldav_client import Calendar, Event, _alarm_minutes, _to_local
from ccaccess.carddav import DavConflict, DavError
from ccaccess.google_auth import GoogleAuthSession
from ccaccess.recurrence import DAY_CODES, _norm, build_rrule, parse_rrule

CALENDAR_BASE = "https://www.googleapis.com/calendar/v3"
WRITABLE_ROLES = {"owner", "writer"}


def _check_response(r, action: str) -> dict:
    try:
        data = r.json() if r.content else {}
    except ValueError:
        data = {}
    if r.status_code in (200, 201, 204):
        return data
    err = data.get("error", {}) if isinstance(data, dict) else {}
    message = str(err.get("message", "")).strip()
    if r.status_code == 401:
        raise DavError(
            "La sesión de Google ha caducado o fue revocada. Vuelve a iniciar sesión en Archivo > Cuenta."
        )
    if r.status_code == 403:
        if "not been used" in message or "disabled" in message:
            raise DavError(
                "La API Google Calendar no está habilitada en tu proyecto de Google Cloud."
            )
        raise DavError("No tienes permiso para modificar este calendario o evento en Google.")
    if r.status_code in (409, 412):
        raise DavConflict(
            "El elemento cambió en el servidor o ya existe. "
            "Actualiza la lista (F5) y vuelve a intentarlo."
        )
    if r.status_code in (404, 410):
        raise DavConflict(
            "El evento ya no existe en Google Calendar. Actualiza la agenda (F5) para ver los cambios."
        )
    detail = f": {message}" if message else ""
    raise DavError(f"Google Calendar respondió {r.status_code} al {action}{detail}")


def _encode_href(cal_id: str, event_id: str) -> str:
    return f"{quote(cal_id, safe='')}/{quote(event_id, safe='')}"


def _decode_href(href: str) -> tuple[str, str]:
    cal_part, _, ev_part = href.partition("/")
    return unquote(cal_part), unquote(ev_part)


def _parse_gdt(obj: dict | None) -> tuple[datetime, bool, object]:
    """Devuelve (local_naive_datetime, all_day, raw_key_for_recurrence)."""
    obj = obj or {}
    if "date" in obj and obj["date"]:
        d = date.fromisoformat(str(obj["date"]))
        return datetime.combine(d, time.min), True, d
    dt_str = str(obj.get("dateTime", "")).strip()
    if not dt_str:
        now = datetime.now().replace(second=0, microsecond=0)
        return now, False, now.astimezone(timezone.utc)
    aware = datetime.fromisoformat(dt_str.replace("Z", "+00:00"))
    local = aware.astimezone().replace(tzinfo=None) if aware.tzinfo else aware
    return local, False, aware


def _to_gdt(dt: datetime, all_day: bool, tz_name: str = "") -> dict:
    if all_day:
        return {"date": dt.date().isoformat()}
    out = {"dateTime": dt.astimezone().isoformat()}
    if tz_name:
        out["timeZone"] = tz_name
    return out


def _cmp_key(value) -> datetime:
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc).replace(tzinfo=None) if value.tzinfo else value
    return datetime.combine(value, time.min)


def _extract_rrule(item: dict | None) -> str:
    for line in (item or {}).get("recurrence") or []:
        text = str(line).strip()
        if text.upper().startswith("RRULE:"):
            return text[6:]
    return ""


def _extract_alarm(item: dict, cal_defaults: list[dict]) -> int | None:
    rem = item.get("reminders") or {}
    entries = cal_defaults if rem.get("useDefault") else (rem.get("overrides") or [])
    if not entries:
        return None
    for entry in entries:
        if entry.get("method") == "popup" and "minutes" in entry:
            return int(entry["minutes"])
    first = entries[0]
    return int(first["minutes"]) if "minutes" in first else None


def _build_reminders_payload(
    ev: Event, existing_item: dict | None, cal_defaults: list[dict]
) -> dict | None:
    """Construye el objeto reminders; devuelve None si el aviso no cambió (para no tocar los originales)."""
    if existing_item is not None and _extract_alarm(existing_item, cal_defaults) == ev.alarm:
        return None
    base_entries: list[dict] = []
    if existing_item is not None:
        rem = existing_item.get("reminders") or {}
        src = cal_defaults if rem.get("useDefault") else (rem.get("overrides") or [])
        # Conservar avisos no emergentes (p. ej. email) exactamente como hace CalDAV con otros VALARM.
        base_entries = [dict(x) for x in src if x.get("method") != "popup"]
    overrides = list(base_entries)
    if ev.alarm is not None:
        overrides.insert(0, {"method": "popup", "minutes": int(ev.alarm)})
    return {"useDefault": False, "overrides": overrides}


def _google_item_to_vevent(item: dict, cal_defaults: list[dict], is_override: bool = False) -> icalendar.Event:
    vev = icalendar.Event()
    uid = str(item.get("iCalUID") or item.get("id") or "")
    if uid:
        vev.add("UID", uid)
    vev.add("DTSTAMP", datetime.now(timezone.utc))
    vev.add("SUMMARY", str(item.get("summary") or "(sin título)"))
    if item.get("location"):
        vev.add("LOCATION", str(item["location"]))
    if item.get("description"):
        vev.add("DESCRIPTION", str(item["description"]))
    start_local, all_day, start_raw = _parse_gdt(item.get("start"))
    end_local, _, end_raw = _parse_gdt(item.get("end"))
    if all_day:
        vev.add("DTSTART", start_local.date())
        vev.add("DTEND", end_local.date())
    else:
        vev.add("DTSTART", start_raw.astimezone(timezone.utc) if isinstance(start_raw, datetime) and start_raw.tzinfo else start_local.astimezone(timezone.utc))
        vev.add("DTEND", end_raw.astimezone(timezone.utc) if isinstance(end_raw, datetime) and end_raw.tzinfo else end_local.astimezone(timezone.utc))
    if is_override and item.get("originalStartTime"):
        _, orig_all_day, orig_raw = _parse_gdt(item["originalStartTime"])
        if orig_all_day:
            vev.add("RECURRENCE-ID", orig_raw)
        elif isinstance(orig_raw, datetime) and orig_raw.tzinfo:
            vev.add("RECURRENCE-ID", orig_raw.astimezone(timezone.utc))
        else:
            vev.add("RECURRENCE-ID", orig_raw)
    if not is_override:
        for line in item.get("recurrence") or []:
            text = str(line).strip()
            if text.upper().startswith("RRULE:"):
                try:
                    vev.add("RRULE", icalendar.vRecur.from_ical(text[6:]))
                except Exception:
                    pass
    alarm = _extract_alarm(item, cal_defaults)
    if alarm is not None:
        al = icalendar.Alarm()
        al.add("ACTION", "DISPLAY")
        al.add("DESCRIPTION", str(item.get("summary") or ""))
        al.add("TRIGGER", -timedelta(minutes=alarm))
        vev.add_component(al)
    return vev


def _build_export_ics(master: dict, overrides: list[dict], cal_defaults: list[dict]) -> str:
    cal = icalendar.Calendar()
    cal.add("PRODID", "-//CCAccess//ES")
    cal.add("VERSION", "2.0")
    cal.add_component(_google_item_to_vevent(master, cal_defaults, is_override=False))
    for ov in overrides:
        if ov.get("status") == "cancelled":
            if ov.get("originalStartTime"):
                _, orig_all_day, orig_raw = _parse_gdt(ov["originalStartTime"])
                val = orig_raw if orig_all_day else orig_raw.astimezone(timezone.utc)
                cal.subcomponents[0].add("EXDATE", val)
            continue
        cal.add_component(_google_item_to_vevent(ov, cal_defaults, is_override=True))
    return cal.to_ical().decode("utf-8")


def _shift_byday_rule(rule_str: str, delta_days: int) -> str:
    if not delta_days:
        return rule_str
    try:
        rr = icalendar.vRecur.from_ical(rule_str)
    except Exception:
        return rule_str
    byday = [str(d) for d in rr.get("BYDAY", [])]
    if str(rr.get("FREQ", [""])[0]) == "WEEKLY" and byday and all(d in DAY_CODES for d in byday):
        rr["BYDAY"] = [DAY_CODES[(DAY_CODES.index(d) + delta_days) % 7] for d in byday]
        return rr.to_ical().decode()
    return rule_str


def _until_before(key, all_day: bool):
    if all_day:
        d = key.date() if isinstance(key, datetime) else key
        return d - timedelta(days=1)
    dt = key if isinstance(key, datetime) else datetime.combine(key, time.min)
    before = dt - timedelta(seconds=1)
    return before.astimezone(timezone.utc) if before.tzinfo else before.astimezone(timezone.utc)


def _shorten_rrule(rule_str: str, key, all_day: bool) -> str:
    rr = icalendar.vRecur.from_ical(rule_str)
    rr.pop("COUNT", None)
    rr["UNTIL"] = [_until_before(key, all_day)]
    return rr.to_ical().decode()


def _count_before(master_start_raw, rule_str: str, key) -> int:
    start = master_start_raw if isinstance(master_start_raw, datetime) else datetime.combine(master_start_raw, time.min)
    n = 0
    for occ in du_rrule.rrulestr(rule_str, dtstart=start):
        if _cmp_key(occ) >= _cmp_key(key):
            break
        n += 1
    return n


def _is_instance_exception(instance: dict, master: dict | None) -> bool:
    if not master:
        return False
    if str(instance.get("summary") or "") != str(master.get("summary") or ""):
        return True
    if str(instance.get("location") or "") != str(master.get("location") or ""):
        return True
    if str(instance.get("description") or "") != str(master.get("description") or ""):
        return True
    orig = instance.get("originalStartTime")
    start = instance.get("start")
    if orig and start:
        orig_dt, orig_ad, _ = _parse_gdt(orig)
        st_dt, st_ad, _ = _parse_gdt(start)
        if orig_ad != st_ad or orig_dt != st_dt:
            return True
    return False


class GoogleCalendarClient:
    """Cliente de Google Calendar API v3 compatible con la interfaz de CalDavClient."""

    def __init__(self, auth: GoogleAuthSession):
        self.auth = auth
        self._cal_info: dict[str, dict] = {}  # cal_id -> {accessRole, timeZone, defaultReminders, name}
        self._meta: dict[str, dict] = {}  # href -> metadatos en memoria (sin caché en disco)

    def _require_writable(self, cal_id: str) -> None:
        info = self._cal_info.get(cal_id)
        if info and info.get("accessRole") not in WRITABLE_ROLES:
            raise DavError(f"El calendario «{info.get('name', cal_id)}» es de solo lectura.")

    def _cal_tz(self, cal_id: str) -> str:
        return str((self._cal_info.get(cal_id) or {}).get("timeZone") or "UTC")

    def _cal_defaults(self, cal_id: str) -> list[dict]:
        return list((self._cal_info.get(cal_id) or {}).get("defaultReminders") or [])

    def discover_calendars(self) -> list[Calendar]:
        items: list[dict] = []
        token = ""
        while True:
            params = {"showHidden": "false"}
            if token:
                params["pageToken"] = token
            r = self.auth.request("GET", f"{CALENDAR_BASE}/users/me/calendarList", params=params)
            data = _check_response(r, "listar calendarios")
            items.extend(data.get("items") or [])
            token = str(data.get("nextPageToken", "")).strip()
            if not token:
                break

        items.sort(key=lambda c: (not bool(c.get("primary")), str(c.get("summaryOverride") or c.get("summary") or "").casefold()))
        calendars: list[Calendar] = []
        self._cal_info = {}
        for item in items:
            if item.get("deleted"):
                continue
            cal_id = str(item.get("id", "")).strip()
            if not cal_id:
                continue
            name = str(item.get("summaryOverride") or item.get("summary") or cal_id).strip()
            self._cal_info[cal_id] = {
                "name": name,
                "accessRole": str(item.get("accessRole", "owner")),
                "timeZone": str(item.get("timeZone", "UTC")),
                "defaultReminders": list(item.get("defaultReminders") or []),
            }
            calendars.append(Calendar(cal_id, name))
        return calendars

    def _fetch_event_item(self, cal_id: str, event_id: str) -> dict:
        r = self.auth.request(
            "GET",
            f"{CALENDAR_BASE}/calendars/{quote(cal_id, safe='')}/events/{quote(event_id, safe='')}",
        )
        return _check_response(r, "obtener evento")

    def fetch_events(self, cal: Calendar, start: datetime, end: datetime) -> list[Event]:
        cal_id = cal.url
        cal_defaults = self._cal_defaults(cal_id)
        items: list[dict] = []
        token = ""
        time_min = start.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
        time_max = end.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
        while True:
            params = {
                "singleEvents": "true",
                "orderBy": "startTime",
                "timeMin": time_min,
                "timeMax": time_max,
                "maxResults": "2500",
            }
            if token:
                params["pageToken"] = token
            r = self.auth.request(
                "GET",
                f"{CALENDAR_BASE}/calendars/{quote(cal_id, safe='')}/events",
                params=params,
            )
            data = _check_response(r, "cargar eventos")
            items.extend(data.get("items") or [])
            token = str(data.get("nextPageToken", "")).strip()
            if not token:
                break

        # Recuperar los eventos maestros de las series presentes para conocer RRULE y ETag maestro.
        masters: dict[str, dict] = {}
        for item in items:
            if item.get("status") == "cancelled":
                continue
            rec_id = str(item.get("recurringEventId", "")).strip()
            if rec_id and rec_id not in masters:
                try:
                    masters[rec_id] = self._fetch_event_item(cal_id, rec_id)
                except DavError:
                    masters[rec_id] = {}

        events: list[Event] = []
        for item in items:
            if item.get("status") == "cancelled" or not item.get("start"):
                continue
            ev_id = str(item.get("id", "")).strip()
            rec_id = str(item.get("recurringEventId", "")).strip()
            master = masters.get(rec_id) if rec_id else None
            is_rec = bool(rec_id) or bool(_extract_rrule(item))

            s, all_day, start_key = _parse_gdt(item.get("start"))
            if item.get("end"):
                e, _, _ = _parse_gdt(item.get("end"))
            else:
                e = s + (timedelta(days=1) if all_day else timedelta())

            occ_key = None
            if is_rec:
                if item.get("originalStartTime"):
                    _, _, occ_key = _parse_gdt(item["originalStartTime"])
                else:
                    occ_key = start_key

            href = _encode_href(cal_id, ev_id)
            rrule_str = _extract_rrule(master if master else item)
            etag = str(item.get("etag", "")).strip()
            raw_ics = _build_export_ics(
                master if master else item,
                [item] if master and _is_instance_exception(item, master) else [],
                cal_defaults,
            )
            self._meta[href] = {
                "cal_id": cal_id,
                "event_id": ev_id,
                "recurring_event_id": rec_id,
                "item": item,
                "master": master,
            }
            events.append(
                Event(
                    uid=str(item.get("iCalUID") or ev_id),
                    summary=str(item.get("summary") or "").strip() or "(sin título)",
                    start=s,
                    end=e,
                    all_day=all_day,
                    location=str(item.get("location") or "").strip(),
                    description=str(item.get("description") or "").strip(),
                    calendar=cal.name,
                    href=href,
                    etag=etag,
                    raw=raw_ics,
                    recurring=is_rec,
                    alarm=_extract_alarm(item, cal_defaults),
                    rrule=rrule_str,
                    occ_key=occ_key,
                    occ_start=s,
                    occ_end=e,
                    is_exception=_is_instance_exception(item, master),
                )
            )
        events.sort(key=lambda ev: (ev.start, ev.summary.casefold()))
        return events

    def _patch_event(self, cal_id: str, event_id: str, body: dict, etag: str = "") -> dict:
        headers = {"If-Match": etag} if etag else {}
        r = self.auth.request(
            "PATCH",
            f"{CALENDAR_BASE}/calendars/{quote(cal_id, safe='')}/events/{quote(event_id, safe='')}",
            headers=headers,
            json=body,
        )
        return _check_response(r, "guardar evento")

    def _delete_raw(self, cal_id: str, event_id: str, etag: str = "") -> None:
        headers = {"If-Match": etag} if etag else {}
        r = self.auth.request(
            "DELETE",
            f"{CALENDAR_BASE}/calendars/{quote(cal_id, safe='')}/events/{quote(event_id, safe='')}",
            headers=headers,
        )
        _check_response(r, "eliminar evento")

    def _create_event(self, cal_id: str, body: dict) -> dict:
        r = self.auth.request(
            "POST",
            f"{CALENDAR_BASE}/calendars/{quote(cal_id, safe='')}/events",
            json=body,
        )
        return _check_response(r, "crear evento")

    def _resolve_meta(self, ev: Event) -> tuple[str, str, dict | None, dict | None]:
        meta = self._meta.get(ev.href)
        if meta:
            return meta["cal_id"], meta["event_id"], meta.get("item"), meta.get("master")
        cal_id, ev_id = _decode_href(ev.href)
        item = self._fetch_event_item(cal_id, ev_id)
        rec_id = str(item.get("recurringEventId", "")).strip()
        master = self._fetch_event_item(cal_id, rec_id) if rec_id else None
        return cal_id, ev_id, item, master

    def save_event(self, cal: Calendar | None, ev: Event) -> None:
        if not ev.href:
            if cal is None:
                raise DavError("Falta el calendario de destino.")
            cal_id = cal.url
            self._require_writable(cal_id)
            tz = self._cal_tz(cal_id)
            body: dict = {
                "summary": ev.summary,
                "start": _to_gdt(ev.start, ev.all_day, tz),
                "end": _to_gdt(ev.end, ev.all_day, tz),
                "location": ev.location,
                "description": ev.description,
                "reminders": _build_reminders_payload(ev, None, self._cal_defaults(cal_id)),
            }
            if ev.rrule:
                body["recurrence"] = [f"RRULE:{ev.rrule}"]
            self._create_event(cal_id, body)
            return

        cal_id, ev_id, item, master = self._resolve_meta(ev)
        self._require_writable(cal_id)
        cal_defaults = self._cal_defaults(cal_id)

        if not ev.recurring:
            tz = str((item or {}).get("start", {}).get("timeZone") or self._cal_tz(cal_id))
            body = {
                "summary": ev.summary,
                "location": ev.location,
                "description": ev.description,
                "start": _to_gdt(ev.start, ev.all_day, tz),
                "end": _to_gdt(ev.end, ev.all_day, tz),
            }
            rem = _build_reminders_payload(ev, item, cal_defaults)
            if rem is not None:
                body["reminders"] = rem
            if ev.rrule:
                body["recurrence"] = [f"RRULE:{ev.rrule}"]
            self._patch_event(cal_id, ev_id, body, etag=ev.etag)
            return

        if ev.scope == "this":
            tz = str((item or {}).get("start", {}).get("timeZone") or self._cal_tz(cal_id))
            body = {
                "summary": ev.summary,
                "location": ev.location,
                "description": ev.description,
                "start": _to_gdt(ev.start, ev.all_day, tz),
                "end": _to_gdt(ev.end, ev.all_day, tz),
            }
            rem = _build_reminders_payload(ev, item, cal_defaults)
            if rem is not None:
                body["reminders"] = rem
            self._patch_event(cal_id, ev_id, body, etag=ev.etag)
            return

        target_master = master or item or {}
        master_id = str(target_master.get("id") or ev_id)
        master_etag = str(target_master.get("etag") or ev.etag)

        if ev.scope == "following":
            self._save_following(cal_id, ev, target_master, master_id, master_etag)
            return

        self._save_series(cal_id, ev, target_master, master_id, master_etag)

    def _save_series(
        self, cal_id: str, ev: Event, master: dict, master_id: str, master_etag: str
    ) -> None:
        cal_defaults = self._cal_defaults(cal_id)
        tz = str((master.get("start") or {}).get("timeZone") or self._cal_tz(cal_id))
        old_start, old_all_day, _ = _parse_gdt(master.get("start"))
        old_end, _, _ = _parse_gdt(master.get("end"))

        delta_days = 0
        new_start, new_end = old_start, old_end
        times_changed = ev.occ_start is not None and (
            ev.start != ev.occ_start or ev.end != ev.occ_end or ev.all_day != old_all_day
        )
        if times_changed and ev.occ_start is not None:
            delta = ev.start - ev.occ_start
            delta_days = (ev.start.date() - ev.occ_start.date()).days
            if ev.all_day:
                first_date = (old_start + timedelta(days=delta_days)).date()
                span = max((ev.end.date() - ev.start.date()).days, 1)
                new_start = datetime.combine(first_date, time.min)
                new_end = datetime.combine(first_date + timedelta(days=span), time.min)
            else:
                if old_all_day:
                    new_start = datetime.combine(old_start.date() + timedelta(days=delta_days), ev.start.time())
                else:
                    new_start = old_start + delta
                new_end = new_start + (ev.end - ev.start)

        body: dict = {
            "summary": ev.summary,
            "location": ev.location,
            "description": ev.description,
        }
        if times_changed:
            body["start"] = _to_gdt(new_start, ev.all_day, tz)
            body["end"] = _to_gdt(new_end, ev.all_day, tz)
        rem = _build_reminders_payload(ev, master, cal_defaults)
        if rem is not None:
            body["reminders"] = rem

        existing_rec = list(master.get("recurrence") or [])
        current_rule = _extract_rrule(master)
        desired = ev.rrule or ""
        non_rrule = [ln for ln in existing_rec if not str(ln).upper().startswith("RRULE:")]

        if not desired:
            body["recurrence"] = []
        elif _norm(desired) == _norm(current_rule):
            updated_rule = current_rule
            if ev.all_day != old_all_day and "UNTIL" in updated_rule.upper():
                spec = parse_rrule(current_rule, ev.occ_start or ev.start)
                if spec:
                    updated_rule = build_rrule(spec, "date" if ev.all_day else "utc")
            if delta_days:
                updated_rule = _shift_byday_rule(updated_rule, delta_days)
            if updated_rule != current_rule:
                body["recurrence"] = [f"RRULE:{updated_rule}", *non_rrule]
        else:
            body["recurrence"] = [f"RRULE:{desired}", *non_rrule]

        self._patch_event(cal_id, master_id, body, etag=master_etag)

    def _save_following(
        self, cal_id: str, ev: Event, master: dict, master_id: str, master_etag: str
    ) -> None:
        _, master_all_day, master_start_raw = _parse_gdt(master.get("start"))
        key = ev.occ_key
        if key is None or _cmp_key(key) <= _cmp_key(master_start_raw):
            return self._save_series(cal_id, ev, master, master_id, master_etag)

        current_rule = _extract_rrule(master)
        if not current_rule:
            # Sin RRULE en el maestro: equivale a editar esta ocurrencia.
            cal_id_ev, ev_id, item, _ = self._resolve_meta(ev)
            tz = str((item or {}).get("start", {}).get("timeZone") or self._cal_tz(cal_id_ev))
            body = {
                "summary": ev.summary,
                "location": ev.location,
                "description": ev.description,
                "start": _to_gdt(ev.start, ev.all_day, tz),
                "end": _to_gdt(ev.end, ev.all_day, tz),
            }
            self._patch_event(cal_id_ev, ev_id, body, etag=ev.etag)
            return

        short_rule = _shorten_rrule(current_rule, key, master_all_day)
        non_rrule = [
            ln for ln in (master.get("recurrence") or []) if not str(ln).upper().startswith("RRULE:")
        ]
        tz = str((master.get("start") or {}).get("timeZone") or self._cal_tz(cal_id))
        new_body: dict = {
            "summary": ev.summary,
            "location": ev.location,
            "description": ev.description,
            "start": _to_gdt(ev.start, ev.all_day, tz),
            "end": _to_gdt(ev.end, ev.all_day, tz),
            "reminders": _build_reminders_payload(ev, None, self._cal_defaults(cal_id)),
        }
        if ev.rrule:
            new_rule = ev.rrule
            rr = icalendar.vRecur.from_ical(new_rule)
            if "COUNT" in rr and _norm(new_rule) == _norm(current_rule):
                done = _count_before(master_start_raw, current_rule, key)
                rr["COUNT"] = [max(int(rr["COUNT"][0]) - done, 1)]
                new_rule = rr.to_ical().decode()
            new_body["recurrence"] = [f"RRULE:{new_rule}"]

        created = self._create_event(cal_id, new_body)
        new_id = str(created.get("id", "")).strip()
        try:
            self._patch_event(
                cal_id,
                master_id,
                {"recurrence": [f"RRULE:{short_rule}", *non_rrule]},
                etag=master_etag,
            )
        except DavError:
            if new_id:
                try:
                    self._delete_raw(cal_id, new_id)
                except DavError:
                    pass
            raise

    def delete_event(self, ev: Event, scope: str = "") -> None:
        cal_id, ev_id, item, master = self._resolve_meta(ev)
        self._require_writable(cal_id)
        if not ev.recurring or scope not in ("this", "following"):
            target = master if (ev.recurring and master) else item
            target_id = str((target or {}).get("id") or ev_id)
            target_etag = str((target or {}).get("etag") or ev.etag)
            self._delete_raw(cal_id, target_id, etag=target_etag)
            return

        if scope == "this":
            self._delete_raw(cal_id, ev_id, etag=ev.etag)
            return

        target_master = master or item or {}
        master_id = str(target_master.get("id") or ev_id)
        master_etag = str(target_master.get("etag") or ev.etag)
        _, master_all_day, master_start_raw = _parse_gdt(target_master.get("start"))
        key = ev.occ_key
        current_rule = _extract_rrule(target_master)
        if key is None or _cmp_key(key) <= _cmp_key(master_start_raw):
            self._delete_raw(cal_id, master_id, etag=master_etag)
            return
        if not current_rule:
            self._delete_raw(cal_id, ev_id, etag=ev.etag)
            return
        short_rule = _shorten_rrule(current_rule, key, master_all_day)
        non_rrule = [
            ln
            for ln in (target_master.get("recurrence") or [])
            if not str(ln).upper().startswith("RRULE:")
        ]
        self._patch_event(
            cal_id,
            master_id,
            {"recurrence": [f"RRULE:{short_rule}", *non_rrule]},
            etag=master_etag,
        )

    def _has_ical_uid(self, cal_id: str, uid: str) -> bool:
        r = self.auth.request(
            "GET",
            f"{CALENDAR_BASE}/calendars/{quote(cal_id, safe='')}/events",
            params={"iCalUID": uid, "showDeleted": "false", "maxResults": "1"},
        )
        data = _check_response(r, "comprobar evento existente")
        return any(it.get("status") != "cancelled" for it in (data.get("items") or []))

    def import_event(self, cal: Calendar, uid: str, ics: str) -> None:
        """Importa un bloque iCalendar a Google Calendar; lanza DavConflict si el UID ya existe."""
        cal_id = cal.url
        self._require_writable(cal_id)
        if uid and self._has_ical_uid(cal_id, uid):
            raise DavConflict("El evento ya existe en Google Calendar.")
        parsed = icalendar.Calendar.from_ical(ics)
        vevents = list(parsed.walk("VEVENT"))
        masters = [v for v in vevents if v.get("RECURRENCE-ID") is None]
        if not masters:
            raise DavError("El archivo iCalendar no contiene un evento principal válido.")
        vev = masters[0]
        s, all_day = _to_local(vev.get("DTSTART").dt)
        if vev.get("DTEND") is not None:
            e, _ = _to_local(vev.get("DTEND").dt)
        elif vev.get("DURATION") is not None:
            e = s + vev.get("DURATION").dt
        else:
            e = s + (timedelta(days=1) if all_day else timedelta())

        tz = self._cal_tz(cal_id)
        body: dict = {
            "iCalUID": uid or str(vev.get("UID", "")),
            "summary": str(vev.get("SUMMARY", "")).strip() or "(sin título)",
            "start": _to_gdt(s, all_day, tz),
            "end": _to_gdt(e, all_day, tz),
        }
        if vev.get("LOCATION"):
            body["location"] = str(vev.get("LOCATION")).strip()
        if vev.get("DESCRIPTION"):
            body["description"] = str(vev.get("DESCRIPTION")).strip()
        rec_lines: list[str] = []
        if vev.get("RRULE") is not None:
            rec_lines.append("RRULE:" + vev["RRULE"].to_ical().decode())
        if rec_lines:
            body["recurrence"] = rec_lines
        alarm = _alarm_minutes(vev)
        if alarm is not None:
            body["reminders"] = {"useDefault": False, "overrides": [{"method": "popup", "minutes": alarm}]}

        r = self.auth.request(
            "POST",
            f"{CALENDAR_BASE}/calendars/{quote(cal_id, safe='')}/events/import",
            json=body,
        )
        _check_response(r, "importar evento")

    def fetch_raw(self, cal: Calendar) -> list[str]:
        """Todos los eventos del calendario sin expandir, en formato iCalendar (.ics) para exportar."""
        cal_id = cal.url
        cal_defaults = self._cal_defaults(cal_id)
        items: list[dict] = []
        token = ""
        while True:
            params = {"singleEvents": "false", "maxResults": "2500"}
            if token:
                params["pageToken"] = token
            r = self.auth.request(
                "GET",
                f"{CALENDAR_BASE}/calendars/{quote(cal_id, safe='')}/events",
                params=params,
            )
            data = _check_response(r, "exportar calendario")
            items.extend(data.get("items") or [])
            token = str(data.get("nextPageToken", "")).strip()
            if not token:
                break

        masters: dict[str, dict] = {}
        overrides: dict[str, list[dict]] = {}
        for item in items:
            rec_id = str(item.get("recurringEventId", "")).strip()
            if rec_id:
                overrides.setdefault(rec_id, []).append(item)
            elif item.get("status") != "cancelled" and item.get("start"):
                masters[str(item.get("id", ""))] = item

        return [_build_export_ics(m, overrides.get(mid, []), cal_defaults) for mid, m in masters.items()]
