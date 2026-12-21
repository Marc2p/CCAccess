"""Cliente de contactos para Google People API v1, sin dependencias de Qt.

Expone la misma interfaz que CardDavClient (discover_addressbooks, fetch_contacts,
save_contact, import_contact, delete_contact) para integrarse en CCAccess sin
modificar la lógica DAV ni la vista de contactos.
"""
from __future__ import annotations

from datetime import datetime
from urllib.parse import quote

import vobject

from ccaccess.carddav import AddressBook, Contact, DavConflict, DavError, parse_vcard
from ccaccess.google_auth import GoogleAuthSession
from ccaccess.vcard_form import ContactForm, date_from_text, form_from_vcard, split_typed

PEOPLE_BASE = "https://people.googleapis.com/v1"
ALL_BOOK_URL = "people/me"
MY_CONTACTS_GROUP = "contactGroups/myContacts"

PERSON_FIELDS = ",".join(
    (
        "names",
        "nicknames",
        "organizations",
        "phoneNumbers",
        "emailAddresses",
        "addresses",
        "urls",
        "imClients",
        "birthdays",
        "events",
        "biographies",
        "memberships",
        "photos",
        "userDefined",
        "externalIds",
        "metadata",
    )
)

_GOOGLE_PHONE_TO_VCARD = {
    "mobile": ["CELL"],
    "cell": ["CELL"],
    "home": ["HOME"],
    "work": ["WORK"],
    "other": ["OTHER"],
    "homefax": ["HOME", "FAX"],
    "workfax": ["WORK", "FAX"],
    "otherfax": ["FAX"],
    "fax": ["FAX"],
    "pager": ["PAGER"],
    "main": ["VOICE"],
    "googleVoice": ["VOICE"],
}

_VCARD_PHONE_TO_GOOGLE = {
    ("cell",): "mobile",
    ("home",): "home",
    ("work",): "work",
    ("other",): "other",
    ("fax", "home"): "homeFax",
    ("fax", "work"): "workFax",
    ("fax",): "otherFax",
    ("pager",): "pager",
    ("voice",): "main",
}


def _check_response(r, action: str) -> dict:
    try:
        data = r.json() if r.content else {}
    except ValueError:
        data = {}
    if r.status_code in (200, 201, 204):
        return data
    err = data.get("error", {}) if isinstance(data, dict) else {}
    status_str = str(err.get("status", "")).upper()
    message = str(err.get("message", "")).strip()
    if r.status_code == 401:
        raise DavError(
            "La sesión de Google ha caducado o fue revocada. Vuelve a iniciar sesión en Archivo > Cuenta."
        )
    if r.status_code == 403:
        if "not been used" in message or "disabled" in message:
            raise DavError(
                "La API Google People no está habilitada en tu proyecto de Google Cloud."
            )
        raise DavError("No tienes permiso para acceder o modificar contactos en esta cuenta de Google.")
    if r.status_code in (409, 412) or (
        r.status_code == 400 and ("etag" in message.lower() or status_str in ("FAILED_PRECONDITION", "ABORTED"))
    ):
        raise DavConflict(
            "El elemento cambió en el servidor o ya existe. "
            "Actualiza la lista (F5) y vuelve a intentarlo."
        )
    if r.status_code == 404:
        raise DavConflict(
            "El contacto ya no existe en Google. Actualiza la lista (F5) para ver los cambios."
        )
    detail = f": {message}" if message else ""
    raise DavError(f"Google respondió {r.status_code} al {action}{detail}")


def _date_dict_to_iso(d: dict) -> str:
    if not isinstance(d, dict):
        return ""
    month = int(d.get("month") or 0)
    day = int(d.get("day") or 0)
    year = int(d.get("year") or 0)
    if not (month and day):
        return ""
    if year:
        return f"{year:04d}-{month:02d}-{day:02d}"
    return f"--{month:02d}-{day:02d}"


def _text_to_date_dict(text: str) -> dict | None:
    text = text.strip()
    if not text:
        return None
    if text.startswith("--") and len(text) == 7 and text[4] == "-":
        try:
            return {"month": int(text[2:4]), "day": int(text[5:7])}
        except ValueError:
            return None
    try:
        iso = date_from_text(text)
    except ValueError:
        for fmt in ("%Y-%m-%d", "%Y%m%d"):
            try:
                dt = datetime.strptime(text, fmt)
                return {"year": dt.year, "month": dt.month, "day": dt.day}
            except ValueError:
                pass
        return None
    y, m, d = iso.split("-")
    return {"year": int(y), "month": int(m), "day": int(d)}


def _vcard_types_from_google(gtype: str, is_phone: bool = False) -> list[str]:
    raw = (gtype or "").strip()
    if not raw:
        return []
    key = raw.lower()
    if is_phone:
        if key in _GOOGLE_PHONE_TO_VCARD:
            return list(_GOOGLE_PHONE_TO_VCARD[key])
    if key in ("home", "work", "other"):
        return [key.upper()]
    return [raw.upper()]


def _google_type_from_vcard(types: list[str], is_phone: bool = False) -> str:
    clean = tuple(sorted(t.lower() for t in types if t.lower() != "pref"))
    if not clean:
        return ""
    if is_phone:
        if clean in _VCARD_PHONE_TO_GOOGLE:
            return _VCARD_PHONE_TO_GOOGLE[clean]
        if "cell" in clean:
            return "mobile"
        if "fax" in clean:
            return "workFax" if "work" in clean else ("homeFax" if "home" in clean else "otherFax")
    for candidate in ("work", "home", "other"):
        if candidate in clean:
            return candidate
    return clean[0]


def _extract_vcard_uid(person: dict) -> str:
    for ext in person.get("externalIds") or []:
        if str(ext.get("type", "")).lower() == "vcard-uid" and ext.get("value"):
            return str(ext["value"]).strip()
    return str(person.get("resourceName", "")).strip()


def person_to_vcard(person: dict, group_names: dict[str, str] | None = None) -> str:
    """Convierte un recurso Person de Google People API en texto vCard 3.0."""
    group_names = group_names or {}
    card = vobject.vCard()
    uid = _extract_vcard_uid(person)
    if uid:
        card.add("uid").value = uid

    names = person.get("names") or []
    name_obj = names[0] if names else {}
    prefix = str(name_obj.get("honorificPrefix", "")).strip()
    given = str(name_obj.get("givenName", "")).strip()
    additional = str(name_obj.get("middleName", "")).strip()
    family = str(name_obj.get("familyName", "")).strip()
    suffix = str(name_obj.get("honorificSuffix", "")).strip()
    fn = str(name_obj.get("displayName", "")).strip()
    if not fn:
        fn = " ".join(p for p in (prefix, given, additional, family, suffix) if p)

    if any((prefix, given, additional, family, suffix)):
        card.add("n").value = vobject.vcard.Name(
            family=family, given=given, additional=additional, prefix=prefix, suffix=suffix
        )

    for nick in person.get("nicknames") or []:
        val = str(nick.get("value", "")).strip()
        if val:
            card.add("nickname").value = val
            break

    orgs = person.get("organizations") or []
    if orgs:
        org = orgs[0]
        org_name = str(org.get("name", "")).strip()
        title = str(org.get("title", "")).strip()
        role = str(org.get("department", "") or org.get("jobDescription", "")).strip()
        if org_name:
            card.add("org").value = [org_name]
        if title:
            card.add("title").value = title
        if role:
            card.add("role").value = role

    for ph in person.get("phoneNumbers") or []:
        val = str(ph.get("value", "")).strip()
        if not val:
            continue
        comp = card.add("tel")
        comp.value = val
        types = _vcard_types_from_google(ph.get("type", ""), is_phone=True)
        if types:
            comp.params["TYPE"] = types

    for em in person.get("emailAddresses") or []:
        val = str(em.get("value", "")).strip()
        if not val:
            continue
        comp = card.add("email")
        comp.value = val
        types = _vcard_types_from_google(em.get("type", ""))
        if types:
            comp.params["TYPE"] = types

    for adr in person.get("addresses") or []:
        street = str(adr.get("streetAddress", "")).strip()
        city = str(adr.get("city", "")).strip()
        region = str(adr.get("region", "")).strip()
        code = str(adr.get("postalCode", "")).strip()
        country = str(adr.get("country", "")).strip()
        if not any((street, city, region, code, country)):
            formatted = str(adr.get("formattedValue", "")).strip()
            if not formatted:
                continue
            street = formatted
        comp = card.add("adr")
        comp.value = vobject.vcard.Address(
            street=street, city=city, region=region, code=code, country=country
        )
        types = _vcard_types_from_google(adr.get("type", ""))
        if types:
            comp.params["TYPE"] = types

    for u in person.get("urls") or []:
        val = str(u.get("value", "")).strip()
        if not val:
            continue
        comp = card.add("url")
        comp.value = val
        types = _vcard_types_from_google(u.get("type", ""))
        if types:
            comp.params["TYPE"] = types

    for im in person.get("imClients") or []:
        user = str(im.get("username", "")).strip()
        proto = str(im.get("protocol", "")).strip().lower()
        if not user:
            continue
        comp = card.add("impp")
        comp.value = f"{proto}:{user}" if proto and ":" not in user else user
        types = _vcard_types_from_google(im.get("type", ""))
        if types:
            comp.params["TYPE"] = types

    for bd in person.get("birthdays") or []:
        iso = _date_dict_to_iso(bd.get("date"))
        if iso:
            card.add("bday").value = iso
            break

    for ev in person.get("events") or []:
        if str(ev.get("type", "")).lower() == "anniversary":
            iso = _date_dict_to_iso(ev.get("date"))
            if iso:
                card.add("anniversary").value = iso
                break

    cats = []
    for m in person.get("memberships") or []:
        gm = m.get("contactGroupMembership") or {}
        gname = group_names.get(str(gm.get("contactGroupResourceName", "")))
        if gname and gname not in cats:
            cats.append(gname)
    if cats:
        card.add("categories").value = cats

    for bio in person.get("biographies") or []:
        val = str(bio.get("value", "")).strip()
        if val:
            card.add("note").value = val
            break

    for p in person.get("photos") or []:
        if p.get("url") and not p.get("default"):
            comp = card.add("photo")
            comp.value = str(p["url"])
            comp.params["VALUE"] = ["URI"]
            break

    for ud in person.get("userDefined") or []:
        k = str(ud.get("key", "")).strip()
        v = str(ud.get("value", "")).strip()
        if k and v:
            safe_key = "".join(ch if ch.isalnum() or ch == "-" else "-" for ch in k).strip("-")
            if safe_key:
                card.add(f"x-{safe_key}").value = v

    if not fn:
        emails = card.contents.get("email", [])
        tels = card.contents.get("tel", [])
        org_c = card.contents.get("org", [])
        if emails:
            fn = str(emails[0].value)
        elif tels:
            fn = str(tels[0].value)
        elif org_c:
            v = org_c[0].value
            fn = " ".join(v) if isinstance(v, list) else str(v)
        else:
            fn = "(sin nombre)"
    card.add("fn").value = fn
    return card.serialize()


def person_to_contact(person: dict, group_names: dict[str, str] | None = None) -> Contact:
    resource_name = str(person.get("resourceName", "")).strip()
    etag = str(person.get("etag", "")).strip()
    raw = person_to_vcard(person, group_names)
    contact = parse_vcard(resource_name, raw, etag)
    if contact is None:
        return Contact(resource_name, _extract_vcard_uid(person), "(sin nombre)", etag=etag, raw=raw)
    return contact


def _contact_to_form(contact: Contact) -> ContactForm:
    if contact.form is not None:
        return contact.form
    if contact.raw:
        f = form_from_vcard(contact.raw)
    else:
        f = ContactForm()
    f.fullname = contact.name
    f.org = contact.org
    f.note = contact.note
    f.phones = list(contact.phones)
    f.emails = list(contact.emails)
    return f


def _build_name_entry(form: ContactForm, orig: ContactForm | None) -> list[dict]:
    parts = (form.prefix, form.given, form.additional, form.family, form.suffix)
    orig_parts = (
        (orig.prefix, orig.given, orig.additional, orig.family, orig.suffix) if orig else ("", "", "", "", "")
    )
    parts_changed = parts != orig_parts
    entry: dict[str, str] = {}
    if any(p.strip() for p in parts) and (parts_changed or orig is None or not orig.fullname):
        if form.prefix.strip():
            entry["honorificPrefix"] = form.prefix.strip()
        if form.given.strip():
            entry["givenName"] = form.given.strip()
        if form.additional.strip():
            entry["middleName"] = form.additional.strip()
        if form.family.strip():
            entry["familyName"] = form.family.strip()
        if form.suffix.strip():
            entry["honorificSuffix"] = form.suffix.strip()
    elif form.fullname.strip():
        tokens = form.fullname.strip().split()
        if len(tokens) == 1:
            entry["givenName"] = tokens[0]
        else:
            entry["givenName"] = " ".join(tokens[:-1])
            entry["familyName"] = tokens[-1]
    return [entry] if entry else []


def _parse_address_line(line: str) -> dict:
    types, value = split_typed(line)
    parts = [p.strip() for p in value.split(";")]
    parts += [""] * (5 - len(parts))
    item: dict[str, str] = {}
    if parts[0]:
        item["streetAddress"] = parts[0]
    if parts[1]:
        item["city"] = parts[1]
    if parts[2]:
        item["region"] = parts[2]
    if parts[3]:
        item["postalCode"] = parts[3]
    country = " ".join(parts[4:]).strip()
    if country:
        item["country"] = country
    gtype = _google_type_from_vcard(types)
    if gtype:
        item["type"] = gtype
    return item


def _parse_impp_line(line: str) -> dict:
    types, value = split_typed(line)
    proto = ""
    user = value
    if ":" in value:
        head, _, rest = value.partition(":")
        if head and rest and head.replace("-", "").isalnum():
            proto = head.lower()
            user = rest
    item: dict[str, str] = {"username": user}
    if proto:
        item["protocol"] = proto
    gtype = _google_type_from_vcard(types)
    if gtype:
        item["type"] = gtype
    return item


def _build_person_payload(
    form: ContactForm,
    orig: ContactForm | None,
    *,
    existing_person: dict | None = None,
    group_resources: list[str] | None = None,
    include_memberships: bool = False,
) -> tuple[dict, list[str]]:
    """Construye (body, update_fields) tocando únicamente los campos modificados."""
    body: dict = {}
    fields: list[str] = []
    is_new = orig is None

    name_attrs = ("fullname", "prefix", "given", "additional", "family", "suffix")
    if is_new or any(getattr(form, a).strip() != getattr(orig, a).strip() for a in name_attrs):
        body["names"] = _build_name_entry(form, orig)
        fields.append("names")

    if is_new or form.nickname.strip() != orig.nickname.strip():
        val = form.nickname.strip()
        if val or not is_new:
            body["nicknames"] = [{"value": val}] if val else []
            fields.append("nicknames")

    if is_new or any(
        getattr(form, a).strip() != getattr(orig, a).strip() for a in ("org", "title", "role")
    ):
        org_item: dict[str, str] = {}
        if form.org.strip():
            org_item["name"] = form.org.strip()
        if form.title.strip():
            org_item["title"] = form.title.strip()
        if form.role.strip():
            org_item["department"] = form.role.strip()
        if org_item or not is_new:
            body["organizations"] = [org_item] if org_item else []
            fields.append("organizations")

    if is_new or form.phones != orig.phones:
        phones = []
        for line in form.phones:
            types, value = split_typed(line)
            if not value:
                continue
            item = {"value": value}
            gtype = _google_type_from_vcard(types, is_phone=True)
            if gtype:
                item["type"] = gtype
            phones.append(item)
        if phones or not is_new:
            body["phoneNumbers"] = phones
            fields.append("phoneNumbers")

    if is_new or form.emails != orig.emails:
        emails = []
        for line in form.emails:
            types, value = split_typed(line)
            if not value:
                continue
            item = {"value": value}
            gtype = _google_type_from_vcard(types)
            if gtype:
                item["type"] = gtype
            emails.append(item)
        if emails or not is_new:
            body["emailAddresses"] = emails
            fields.append("emailAddresses")

    if is_new or form.addresses != orig.addresses:
        addrs = [_parse_address_line(ln) for ln in form.addresses if ln.strip()]
        addrs = [a for a in addrs if a]
        if addrs or not is_new:
            body["addresses"] = addrs
            fields.append("addresses")

    if is_new or form.urls != orig.urls:
        urls = []
        for line in form.urls:
            types, value = split_typed(line)
            if not value:
                continue
            item = {"value": value}
            gtype = _google_type_from_vcard(types)
            if gtype:
                item["type"] = gtype
            urls.append(item)
        if urls or not is_new:
            body["urls"] = urls
            fields.append("urls")

    if is_new or form.impps != orig.impps:
        ims = [_parse_impp_line(ln) for ln in form.impps if ln.strip()]
        if ims or not is_new:
            body["imClients"] = ims
            fields.append("imClients")

    if is_new or form.birthday.strip() != orig.birthday.strip():
        d = _text_to_date_dict(form.birthday)
        if d or not is_new:
            body["birthdays"] = [{"date": d}] if d else []
            fields.append("birthdays")

    if is_new or form.anniversary.strip() != orig.anniversary.strip():
        # Conservar otros eventos personalizados de Google distintos de anniversary.
        kept_events = [
            ev
            for ev in ((existing_person or {}).get("events") or [])
            if str(ev.get("type", "")).lower() != "anniversary"
        ]
        d = _text_to_date_dict(form.anniversary)
        if d:
            kept_events.append({"type": "anniversary", "date": d})
        if kept_events or not is_new:
            body["events"] = kept_events
            fields.append("events")

    if is_new or form.note.strip() != orig.note.strip():
        val = form.note.strip()
        if val or not is_new:
            body["biographies"] = [{"value": val, "contentType": "TEXT_PLAIN"}] if val else []
            fields.append("biographies")

    if include_memberships and group_resources is not None:
        memberships = []
        seen = set()
        for res in group_resources:
            if res and res not in seen:
                seen.add(res)
                memberships.append({"contactGroupMembership": {"contactGroupResourceName": res}})
        body["memberships"] = memberships
        fields.append("memberships")

    return body, fields


class GoogleContactsClient:
    """Cliente de Google People API v1 compatible con la interfaz de CardDavClient."""

    def __init__(self, auth: GoogleAuthSession):
        self.auth = auth
        self._group_names: dict[str, str] = {}  # resourceName -> nombre visible (solo grupos de usuario)
        self._group_by_name: dict[str, str] = {}  # nombre.casefold() -> resourceName
        self._people: dict[str, dict] = {}  # resourceName -> Person JSON original (solo en memoria)
        self._known_uids: set[str] | None = None

    def _load_groups(self) -> list[tuple[str, str]]:
        groups: list[tuple[str, str]] = []
        token = ""
        while True:
            params = {"pageSize": "1000"}
            if token:
                params["pageToken"] = token
            r = self.auth.request("GET", f"{PEOPLE_BASE}/contactGroups", params=params)
            data = _check_response(r, "consultar grupos de contactos")
            for g in data.get("contactGroups") or []:
                if g.get("groupType") != "USER_CONTACT_GROUP":
                    continue
                res = str(g.get("resourceName", "")).strip()
                name = str(g.get("formattedName") or g.get("name") or "").strip()
                if res and name:
                    groups.append((res, name))
            token = str(data.get("nextPageToken", "")).strip()
            if not token:
                break
        groups.sort(key=lambda pair: pair[1].casefold())
        self._group_names = {res: name for res, name in groups}
        self._group_by_name = {name.casefold(): res for res, name in groups}
        return groups

    def _ensure_group(self, name: str) -> str:
        key = name.strip().casefold()
        if key in self._group_by_name:
            return self._group_by_name[key]
        r = self.auth.request(
            "POST",
            f"{PEOPLE_BASE}/contactGroups",
            json={"contactGroup": {"name": name.strip()}},
        )
        data = _check_response(r, "crear etiqueta de contactos")
        res = str(data.get("resourceName", "")).strip()
        label = str(data.get("formattedName") or data.get("name") or name).strip()
        if res:
            self._group_names[res] = label
            self._group_by_name[label.casefold()] = res
        return res

    def _resolve_memberships(
        self, book_url: str, categories_text: str, existing_person: dict | None = None
    ) -> list[str]:
        res_list: list[str] = [MY_CONTACTS_GROUP]
        if existing_person:
            # Conservar membresías de sistema/dominio que no son etiquetas de usuario editables.
            for m in existing_person.get("memberships") or []:
                gm = m.get("contactGroupMembership") or {}
                gres = str(gm.get("contactGroupResourceName", "")).strip()
                if gres and gres not in self._group_names and gres not in res_list:
                    res_list.append(gres)
        if book_url.startswith("contactGroups/") and book_url not in res_list:
            res_list.append(book_url)
        for cat in (c.strip() for c in categories_text.split(",") if c.strip()):
            gres = self._ensure_group(cat)
            if gres and gres not in res_list:
                res_list.append(gres)
        return res_list

    def discover_addressbooks(self) -> list[AddressBook]:
        # Las etiquetas de Google son categorías sobre los mismos contactos, no libretas
        # independientes; cargar los grupos aquí permite mostrarlas y editarlas en Categorías.
        self._load_groups()
        return [AddressBook(ALL_BOOK_URL, "Contactos de Google")]

    def fetch_contacts(self, book_url: str) -> list[Contact]:
        if not self._group_names:
            try:
                self._load_groups()
            except DavError:
                pass
        people: list[dict] = []
        token = ""
        while True:
            params = {
                "personFields": PERSON_FIELDS,
                "pageSize": "1000",
                "sortOrder": "FIRST_NAME_ASCENDING",
            }
            if token:
                params["pageToken"] = token
            r = self.auth.request("GET", f"{PEOPLE_BASE}/people/me/connections", params=params)
            data = _check_response(r, "cargar contactos")
            people.extend(data.get("connections") or [])
            token = str(data.get("nextPageToken", "")).strip()
            if not token:
                break

        self._people = {
            str(p.get("resourceName", "")): p for p in people if p.get("resourceName")
        }
        self._known_uids = {_extract_vcard_uid(p) for p in people if _extract_vcard_uid(p)}

        contacts: list[Contact] = []
        for p in people:
            if book_url.startswith("contactGroups/"):
                member_groups = {
                    str((m.get("contactGroupMembership") or {}).get("contactGroupResourceName", ""))
                    for m in (p.get("memberships") or [])
                }
                if book_url not in member_groups:
                    continue
            contacts.append(person_to_contact(p, self._group_names))
        contacts.sort(key=lambda c: c.name.casefold())
        return contacts

    def save_contact(self, book_url: str, contact: Contact) -> None:
        form = _contact_to_form(contact)
        if not contact.href:
            memberships = None
            include_memberships = False
            if book_url.startswith("contactGroups/") or form.categories.strip():
                memberships = self._resolve_memberships(book_url, form.categories)
                include_memberships = True
            body, _ = _build_person_payload(
                form, None, group_resources=memberships, include_memberships=include_memberships
            )
            r = self.auth.request(
                "POST",
                f"{PEOPLE_BASE}/people:createContact",
                params={"personFields": PERSON_FIELDS},
                json=body,
            )
            created = _check_response(r, "crear contacto")
            res = str(created.get("resourceName", "")).strip()
            if res:
                self._people[res] = created
            return

        orig = form_from_vcard(contact.raw) if contact.raw else ContactForm()
        existing = self._people.get(contact.href)
        cats_changed = [c.strip() for c in form.categories.split(",") if c.strip()] != [
            c.strip() for c in orig.categories.split(",") if c.strip()
        ]
        memberships = (
            self._resolve_memberships("", form.categories, existing) if cats_changed else None
        )
        body, update_fields = _build_person_payload(
            form,
            orig,
            existing_person=existing,
            group_resources=memberships,
            include_memberships=cats_changed,
        )
        if not update_fields:
            return
        body["resourceName"] = contact.href
        if contact.etag:
            body["etag"] = contact.etag
        path = quote(contact.href, safe="/")
        r = self.auth.request(
            "PATCH",
            f"{PEOPLE_BASE}/{path}:updateContact",
            params={"updatePersonFields": ",".join(update_fields), "personFields": PERSON_FIELDS},
            json=body,
        )
        updated = _check_response(r, "guardar contacto")
        res = str(updated.get("resourceName", "")).strip()
        if res:
            self._people[res] = updated

    def import_contact(self, book_url: str, uid: str, vcard: str) -> None:
        """Importa un vCard a Google Contacts; lanza DavConflict si el UID ya existe."""
        if self._known_uids is None:
            self.fetch_contacts(ALL_BOOK_URL)
        if uid and uid in (self._known_uids or set()):
            raise DavConflict("El contacto ya existe en Google.")
        form = form_from_vcard(vcard)
        memberships = None
        include_memberships = False
        if book_url.startswith("contactGroups/") or form.categories.strip():
            memberships = self._resolve_memberships(book_url, form.categories)
            include_memberships = True
        body, _ = _build_person_payload(
            form, None, group_resources=memberships, include_memberships=include_memberships
        )
        if uid:
            body["externalIds"] = [{"value": uid, "type": "vcard-uid"}]
        r = self.auth.request(
            "POST",
            f"{PEOPLE_BASE}/people:createContact",
            params={"personFields": PERSON_FIELDS},
            json=body,
        )
        created = _check_response(r, "importar contacto")
        if self._known_uids is not None and uid:
            self._known_uids.add(uid)
        res = str(created.get("resourceName", "")).strip()
        if res:
            self._people[res] = created

    def delete_contact(self, contact: Contact) -> None:
        path = quote(contact.href, safe="/")
        r = self.auth.request("DELETE", f"{PEOPLE_BASE}/{path}:deleteContact")
        _check_response(r, "eliminar contacto")
        self._people.pop(contact.href, None)
        if self._known_uids is not None and contact.uid:
            self._known_uids.discard(contact.uid)
