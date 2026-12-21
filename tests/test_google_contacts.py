"""Pruebas del cliente de contactos de Google People API v1 sin red externa."""
import json
from dataclasses import replace

import pytest

from ccaccess.carddav import Contact, DavConflict, DavError, describe_vcard
from ccaccess.google_contacts import ALL_BOOK_URL, GoogleContactsClient, person_to_contact
from ccaccess.vcard_form import ContactForm, form_from_vcard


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
        self.calls.append((method, url, params or {}, json))
        return self.handler(method, url, params or {}, json)


SAMPLE_PERSON = {
    "resourceName": "people/c100",
    "etag": "%EgUBAi43PRoBAgMEBQ==",
    "names": [
        {
            "displayName": "Dra. Ana María Pérez Jr.",
            "honorificPrefix": "Dra.",
            "givenName": "Ana",
            "middleName": "María",
            "familyName": "Pérez",
            "honorificSuffix": "Jr.",
        }
    ],
    "nicknames": [{"value": "Anita"}],
    "organizations": [{"name": "Acme", "title": "Directora", "department": "Ingeniería"}],
    "phoneNumbers": [
        {"value": "+34 600 111 222", "type": "mobile"},
        {"value": "910 000 000", "type": "homeFax"},
    ],
    "emailAddresses": [{"value": "ana@acme.es", "type": "work"}],
    "addresses": [
        {
            "streetAddress": "Calle Mayor 1",
            "city": "Madrid",
            "region": "Madrid",
            "postalCode": "28001",
            "country": "España",
            "type": "home",
        }
    ],
    "urls": [{"value": "https://acme.es", "type": "work"}],
    "imClients": [{"protocol": "xmpp", "username": "ana@chat.es"}],
    "birthdays": [{"date": {"year": 1990, "month": 5, "day": 14}}],
    "events": [
        {"type": "anniversary", "date": {"year": 2018, "month": 9, "day": 2}},
        {"type": "other", "date": {"year": 2020, "month": 1, "day": 1}},
    ],
    "biographies": [{"value": "Contacto clave", "contentType": "TEXT_PLAIN"}],
    "memberships": [
        {"contactGroupMembership": {"contactGroupResourceName": "contactGroups/myContacts"}},
        {"contactGroupMembership": {"contactGroupResourceName": "contactGroups/g1"}},
    ],
    "photos": [{"url": "https://lh3.googleusercontent.com/photo", "default": False}],
    "userDefined": [{"key": "Proyecto", "value": "CCAccess"}],
    "externalIds": [{"type": "vcard-uid", "value": "uid-ana-1"}],
}


def test_person_to_contact_and_vcard_roundtrip():
    c = person_to_contact(SAMPLE_PERSON, {"contactGroups/g1": "Trabajo"})
    assert c.href == "people/c100"
    assert c.uid == "uid-ana-1"
    assert c.etag == "%EgUBAi43PRoBAgMEBQ=="
    assert c.name == "Dra. Ana María Pérez Jr."
    assert c.phones == ["+34 600 111 222", "910 000 000"]
    assert c.emails == ["ana@acme.es"]
    assert c.org == "Acme"
    assert c.note == "Contacto clave"

    form = form_from_vcard(c.raw)
    assert form.prefix == "Dra." and form.given == "Ana" and form.additional == "María"
    assert form.family == "Pérez" and form.suffix == "Jr."
    assert form.nickname == "Anita" and form.title == "Directora" and form.role == "Ingeniería"
    assert form.phones == ["móvil: +34 600 111 222", "casa, fax: 910 000 000"]
    assert form.emails == ["trabajo: ana@acme.es"]
    assert form.addresses == ["casa: Calle Mayor 1; Madrid; Madrid; 28001; España"]
    assert form.urls == ["trabajo: https://acme.es"]
    assert form.impps == ["xmpp:ana@chat.es"]
    assert form.birthday == "14/05/1990"
    assert form.anniversary == "02/09/2018"
    assert form.categories == "Trabajo"

    lines = describe_vcard(c.raw)
    assert "Foto: sí" in lines
    assert any("Proyecto: CCAccess" in ln for ln in lines)


def test_discover_addressbooks_and_filter_by_group():
    p2 = {
        "resourceName": "people/c200",
        "etag": "e2",
        "names": [{"displayName": "Luis Gómez"}],
        "memberships": [{"contactGroupMembership": {"contactGroupResourceName": "contactGroups/myContacts"}}],
    }

    def handler(method, url, params, body):
        if url.endswith("/contactGroups"):
            return _Resp(
                200,
                {
                    "contactGroups": [
                        {"resourceName": "contactGroups/myContacts", "groupType": "SYSTEM_CONTACT_GROUP", "name": "myContacts"},
                        {"resourceName": "contactGroups/g1", "groupType": "USER_CONTACT_GROUP", "formattedName": "Trabajo"},
                    ]
                },
            )
        if url.endswith("/people/me/connections"):
            if not params.get("pageToken"):
                return _Resp(200, {"connections": [SAMPLE_PERSON], "nextPageToken": "p2"})
            return _Resp(200, {"connections": [p2]})
        raise AssertionError(url)

    client = GoogleContactsClient(_FakeAuth(handler))
    books = client.discover_addressbooks()
    # Google tiene una sola libreta real; las etiquetas se resuelven como Categorías sin duplicar libretas.
    assert [(b.url, b.name) for b in books] == [(ALL_BOOK_URL, "Contactos de Google")]

    all_c = client.fetch_contacts(ALL_BOOK_URL)
    assert [c.name for c in all_c] == ["Dra. Ana María Pérez Jr.", "Luis Gómez"]
    assert "Categorías: Trabajo" in describe_vcard(all_c[0].raw)


def test_update_contact_only_touches_changed_fields_and_preserves_other_events():
    def handler(method, url, params, body):
        if url.endswith("/contactGroups"):
            return _Resp(200, {"contactGroups": [{"resourceName": "contactGroups/g1", "groupType": "USER_CONTACT_GROUP", "formattedName": "Trabajo"}]})
        if url.endswith("/people/me/connections"):
            return _Resp(200, {"connections": [SAMPLE_PERSON]})
        if method == "PATCH" and ":updateContact" in url:
            return _Resp(200, SAMPLE_PERSON)
        raise AssertionError((method, url))

    auth = _FakeAuth(handler)
    client = GoogleContactsClient(auth)
    c = client.fetch_contacts(ALL_BOOK_URL)[0]
    edited_form = form_from_vcard(c.raw)
    edited_form.note = "Nota actualizada"
    edited_form.anniversary = "10/10/2020"
    edited = replace(c, note="Nota actualizada", form=edited_form)

    client.save_contact(ALL_BOOK_URL, edited)
    patch_calls = [call for call in auth.calls if call[0] == "PATCH"]
    assert len(patch_calls) == 1
    _m, _url, params, body = patch_calls[0]
    fields = set(params["updatePersonFields"].split(","))
    assert fields == {"biographies", "events"}
    assert body["etag"] == SAMPLE_PERSON["etag"]
    # El evento "other" que CCAccess no edita se conserva junto al aniversario nuevo.
    assert any(ev["type"] == "other" for ev in body["events"])
    assert any(ev["type"] == "anniversary" and ev["date"] == {"year": 2020, "month": 10, "day": 10} for ev in body["events"])
    assert "photos" not in body and "userDefined" not in body


def test_update_contact_conflict_raises_dav_conflict():
    def handler(method, url, params, body):
        if method == "PATCH":
            return _Resp(400, {"error": {"status": "FAILED_PRECONDITION", "message": "Invalid etag"}})
        return _Resp(200, {})

    client = GoogleContactsClient(_FakeAuth(handler))
    c = person_to_contact(SAMPLE_PERSON)
    f = form_from_vcard(c.raw)
    f.note = "otra"
    with pytest.raises(DavConflict):
        client.save_contact(ALL_BOOK_URL, replace(c, form=f))


def test_create_import_duplicate_and_delete_contact():
    created_bodies = []

    def handler(method, url, params, body):
        if url.endswith("/contactGroups"):
            return _Resp(200, {"contactGroups": [{"resourceName": "contactGroups/g1", "groupType": "USER_CONTACT_GROUP", "formattedName": "Trabajo"}]})
        if url.endswith("/people/me/connections"):
            return _Resp(200, {"connections": [SAMPLE_PERSON]})
        if method == "POST" and url.endswith("/people:createContact"):
            created_bodies.append(body)
            return _Resp(200, {"resourceName": "people/c999", "etag": "e9"})
        if method == "DELETE":
            return _Resp(200, {})
        raise AssertionError((method, url))

    auth = _FakeAuth(handler)
    client = GoogleContactsClient(auth)
    client.discover_addressbooks()

    # Crear dentro de una etiqueta añade membership al grupo y a myContacts
    new_form = ContactForm(fullname="Clara Ruiz", phones=["móvil: 611 222 333"])
    client.save_contact("contactGroups/g1", Contact("", "", "Clara Ruiz", form=new_form))
    assert any(
        m["contactGroupMembership"]["contactGroupResourceName"] == "contactGroups/g1"
        for m in created_bodies[-1]["memberships"]
    )

    # Importar un UID que ya existe lanza DavConflict
    vcf = "BEGIN:VCARD\nVERSION:3.0\nUID:uid-ana-1\nFN:Ana\nEND:VCARD\n"
    with pytest.raises(DavConflict):
        client.import_contact(ALL_BOOK_URL, "uid-ana-1", vcf)

    # Importar un UID nuevo lo guarda en externalIds
    vcf_new = "BEGIN:VCARD\nVERSION:3.0\nUID:uid-nuevo\nFN:Pedro\nEMAIL:p@x.es\nEND:VCARD\n"
    client.import_contact(ALL_BOOK_URL, "uid-nuevo", vcf_new)
    assert created_bodies[-1]["externalIds"] == [{"value": "uid-nuevo", "type": "vcard-uid"}]

    # Borrar llama a :deleteContact
    client.delete_contact(Contact("people/c100", "uid-ana-1", "Ana"))
    assert any(m == "DELETE" and "people/c100:deleteContact" in u for m, u, _p, _b in auth.calls)


def test_disabled_people_api_error_is_clear():
    def handler(method, url, params, body):
        return _Resp(403, {"error": {"message": "People API has not been used in project 123 or it is disabled."}})

    client = GoogleContactsClient(_FakeAuth(handler))
    with pytest.raises(DavError, match="Google People no está habilitada"):
        client.discover_addressbooks()
