"""Pruebas de soporte multicuenta (gestor de cuentas, contactos y calendario) con Qt sin pantalla."""
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from datetime import datetime  # noqa: E402

import pytest  # noqa: E402
from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication, QLabel, QMessageBox  # noqa: E402

from ccaccess.caldav_client import Calendar, Event  # noqa: E402
from ccaccess.carddav import AddressBook, Contact, DavError, parse_vcard  # noqa: E402
from ccaccess.ui import accounts_dialog as ad_mod  # noqa: E402
from ccaccess.ui import calendar_tab as ct_mod  # noqa: E402
from ccaccess.ui import main_window as mw_mod  # noqa: E402
from ccaccess.ui.account_dialog import AccountDialog  # noqa: E402
from ccaccess.ui.account_store import Account  # noqa: E402
from ccaccess.ui.accounts_dialog import AccountsDialog  # noqa: E402
from ccaccess.ui.calendar_tab import CalendarSource, CalendarTab  # noqa: E402
from ccaccess.ui.contact_dialog import ALL_BOOKS, ContactDialog  # noqa: E402
from ccaccess.ui.dialogs import EnterButton  # noqa: E402
from ccaccess.ui.event_dialog import ALL_CALENDARS, EventDialog  # noqa: E402
from ccaccess.ui.main_window import MainWindow  # noqa: E402


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def messages(monkeypatch):
    shown = []
    for name in ("warning", "information"):
        monkeypatch.setattr(QMessageBox, name, staticmethod(lambda *a, **k: shown.append(a[2])))
    return shown


class FakeCardClient:
    def __init__(self, books, contacts_by_book, fail_discover=False, fail_save=False):
        self._books = books
        self._contacts = contacts_by_book
        self.fail_discover = fail_discover
        self.fail_save = fail_save
        self.saved = []
        self.deleted = []

    def discover_addressbooks(self):
        if self.fail_discover:
            raise DavError("Servidor no disponible")
        return list(self._books)

    def fetch_contacts(self, book_url):
        return list(self._contacts.get(book_url, []))

    def save_contact(self, book_url, contact):
        if self.fail_save:
            raise DavError("Solo lectura")
        self.saved.append((book_url, contact.name, contact.href))

    def delete_contact(self, contact):
        self.deleted.append(contact.href)


class FakeCalClient:
    def __init__(self, calendars, events_by_url, fail_discover=False, fail_save=False):
        self._calendars = calendars
        self._events = events_by_url
        self.fail_discover = fail_discover
        self.fail_save = fail_save
        self.saved = []
        self.deleted = []
        self.raw_calls = []

    def discover_calendars(self):
        if self.fail_discover:
            raise DavError("Error de calendario")
        return list(self._calendars)

    def fetch_events(self, cal, start, end):
        out = []
        for ev in self._events.get(cal.url, []):
            out.append(Event(**{**ev.__dict__, "calendar": cal.name}))
        return out

    def save_event(self, cal, ev):
        if self.fail_save:
            raise DavError("Calendario de solo lectura")
        self.saved.append((cal.url if cal else None, ev.summary, ev.href))

    def delete_event(self, ev, scope=""):
        self.deleted.append((ev.href, scope))

    def fetch_raw(self, cal):
        self.raw_calls.append(cal.url)
        return []


def _vcard(uid: str, fn: str, email: str = "") -> Contact:
    raw = f"BEGIN:VCARD\nVERSION:3.0\nUID:{uid}\nFN:{fn}\n" + (f"EMAIL:{email}\n" if email else "") + "END:VCARD\n"
    return parse_vcard(f"/{uid}.vcf", raw, '"1"')


def test_accounts_dialog_transactional_and_accessible(app, monkeypatch):
    a1 = Account("https://contacts.icloud.com", "ana@icloud.com", "pw1", label="iCloud", id="id1")
    dlg = AccountsDialog(accounts=[a1])

    # Accesibilidad: EnterButton y buddy en la lista
    assert isinstance(dlg.btn_add, EnterButton)
    assert isinstance(dlg.btn_edit, EnterButton)
    assert isinstance(dlg.btn_del, EnterButton)
    buddies = {lab.buddy() for lab in dlg.findChildren(QLabel) if lab.buddy() is not None}
    assert dlg.list in buddies

    # AccountDialog conserva label y sin placeholders
    adlg = AccountDialog(account=a1)
    assert adlg.label.text() == "iCloud"
    for w in (adlg.label, adlg.url, adlg.caldav_url, adlg.user, adlg.password):
        assert w.placeholderText() == ""

    # Añadir una cuenta en memoria
    a2 = Account("https://nc.example.com/dav/", "ana", "pw2", label="Nextcloud")

    class FakeAddDlg:
        def __init__(self, *a, **k):
            pass

        def exec(self):
            return True

        def account(self):
            return a2

    monkeypatch.setattr(ad_mod, "AccountDialog", FakeAddDlg)
    clicked = []
    dlg.btn_add.setFocus()
    QTest.keyClick(dlg.btn_add, Qt.Key.Key_Return)
    assert dlg.list.count() == 2
    assert len(dlg.accounts()) == 2

    # Eliminar la primera cuenta (confirmado)
    dlg.list.setCurrentRow(0)
    monkeypatch.setattr(ad_mod, "confirm", lambda *a, **k: True)
    dlg.delete_account()
    assert len(dlg.accounts()) == 1 and dlg.accounts()[0].label == "Nextcloud"
    # La lista original pasada al diálogo NO se mutó antes de Guardar
    assert a1.label == "iCloud" and not clicked


def test_main_window_multi_account_contacts_all_books_and_routing(app, monkeypatch, messages):
    a1 = Account("https://a.example/dav/", "ana", "pw1", label="iCloud", id="a1")
    a2 = Account("https://b.example/dav/", "ana", "pw2", label="Nextcloud", id="a2")

    c1 = FakeCardClient(
        [AddressBook("https://a.example/b1/", "Personal")],
        {"https://a.example/b1/": [_vcard("u1", "Ana Pérez", "ana@icloud.com")]},
    )
    c2 = FakeCardClient(
        [AddressBook("https://b.example/b2/", "Personal")],
        {"https://b.example/b2/": [_vcard("u2", "Ana Pérez", "ana@nextcloud.es"), _vcard("u3", "Luis", "l@b.es")]},
    )
    cal1 = FakeCalClient([Calendar("https://a.example/c1/", "Personal")], {})
    cal2 = FakeCalClient([Calendar("https://b.example/c2/", "Personal")], {})
    clients = {"a1": (c1, cal1), "a2": (c2, cal2)}

    win = MainWindow()
    win._start_job = lambda fn, done, fail: done(fn())
    win.calendar_tab.reminders_enabled = False
    win._make_clients = lambda acc: clients[acc.id]
    win.accounts = [a1, a2]
    win.connect_accounts()

    # Desplegable incluye «Todas las libretas» + nombres desambiguados por cuenta
    combo_texts = [win.book_combo.itemText(i) for i in range(win.book_combo.count())]
    assert combo_texts == ["Todas las libretas", "Personal (iCloud)", "Personal (Nextcloud)"]

    # En «Todas las libretas», cada fila muestra el sufijo para distinguir duplicados con NVDA
    list_texts = [win.list.item(i).text() for i in range(win.list.count())]
    assert "Ana Pérez (Personal (iCloud))" in list_texts
    assert "Ana Pérez (Personal (Nextcloud))" in list_texts
    assert "Luis (Personal (Nextcloud))" in list_texts

    # Los detalles muestran la libreta/cuenta
    win.list.setCurrentRow(list_texts.index("Luis (Personal (Nextcloud))"))
    assert "Libreta: Personal (Nextcloud)" in win.detail.toPlainText()

    # Editar/Eliminar el contacto de Nextcloud mientras estamos en «Todas las libretas» va al cliente c2
    monkeypatch.setattr(mw_mod, "confirm", lambda *a, **k: True)
    win.delete_contact()
    assert c2.deleted == ["/u3.vcf"] and c1.deleted == []

    # Filtrar a una libreta concreta muestra nombres sin sufijo redundante
    win.book_combo.setCurrentIndex(1)  # Personal (iCloud)
    assert [win.list.item(i).text() for i in range(win.list.count())] == ["Ana Pérez"]


def test_new_contact_option_b_creates_in_all_books_and_handles_partial_error(app, monkeypatch, messages):
    a1 = Account("https://a.example/dav/", "ana", "pw1", label="iCloud", id="a1")
    a2 = Account("https://b.example/dav/", "ana", "pw2", label="Nextcloud", id="a2")
    c1 = FakeCardClient([AddressBook("https://a.example/b1/", "Personal")], {"https://a.example/b1/": []})
    c2 = FakeCardClient([AddressBook("https://b.example/b2/", "Personal")], {"https://b.example/b2/": []})
    cal_empty = FakeCalClient([], {})

    win = MainWindow()
    win._start_job = lambda fn, done, fail: done(fn())
    win.calendar_tab.reminders_enabled = False
    win._make_clients = lambda acc: (c1 if acc.id == "a1" else c2, cal_empty)
    win.accounts = [a1, a2]
    win.connect_accounts()

    # Comprobar que ContactDialog incluye «Todas las libretas» cuando hay 2+ libretas
    real_dlg = ContactDialog(win, books=[(s.display_name, s) for s in win.books])
    assert real_dlg.book is not None
    assert real_dlg.book.itemText(0) == "Todas las libretas"
    assert real_dlg.selected_book() is ALL_BOOKS

    class FakeNewContactDlg:
        def __init__(self, *a, **k):
            pass

        def exec(self):
            return True

        def contact(self):
            return Contact("", "", "Clara Ruiz")

        def selected_book(self):
            return ALL_BOOKS

    said = []
    orig_say = win.say
    win.say = lambda text: (said.append(text), orig_say(text))
    monkeypatch.setattr(mw_mod, "ContactDialog", FakeNewContactDlg)
    win.new_contact()
    assert c1.saved == [("https://a.example/b1/", "Clara Ruiz", "")]
    assert c2.saved == [("https://b.example/b2/", "Clara Ruiz", "")]
    assert any("creado en 2 libretas" in s for s in said)
    assert not messages

    # Si una libreta falla, se crea en la otra, se anuncia y se muestra aviso de guardado parcial
    c1.saved.clear()
    c2.saved.clear()
    said.clear()
    c2.fail_save = True
    win.new_contact()
    assert len(c1.saved) == 1 and c2.saved == []
    assert any("creado en 1 libreta" in s and "Falló en:" in s for s in said)
    assert messages and "Falló en:" in messages[-1]


def test_partial_account_failure_still_loads_working_account(app, messages):
    a1 = Account("https://a.example/dav/", "ana", "pw1", label="OK", id="a1")
    a2 = Account("https://b.example/dav/", "ana", "pw2", label="Caida", id="a2")
    c_ok = FakeCardClient(
        [AddressBook("https://a.example/b1/", "Personal")],
        {"https://a.example/b1/": [_vcard("u1", "Ana")]},
    )
    c_bad = FakeCardClient([], {}, fail_discover=True)
    cal_ok = FakeCalClient([Calendar("https://a.example/c1/", "Agenda")], {})
    cal_bad = FakeCalClient([], {}, fail_discover=True)

    win = MainWindow()
    win._start_job = lambda fn, done, fail: done(fn())
    win.calendar_tab.reminders_enabled = False
    win._make_clients = lambda acc: (c_ok, cal_ok) if acc.id == "a1" else (c_bad, cal_bad)
    win.accounts = [a1, a2]
    win.connect_accounts()

    assert win.list.count() == 1 and win.list.item(0).text() == "Ana"
    assert len(win.calendar_tab.calendars) == 1


def test_calendar_tab_multi_account_mixes_routes_and_creates_in_all_calendars(app, monkeypatch, messages):
    ev1 = Event("e1", "Médico", datetime(2026, 7, 1, 10), datetime(2026, 7, 1, 11), False, href="/e1.ics")
    ev2 = Event("e2", "Dentista", datetime(2026, 7, 1, 12), datetime(2026, 7, 1, 13), False, href="/e2.ics")
    cal_a = Calendar("https://a.example/c/", "Personal (iCloud)")
    cal_b = Calendar("https://b.example/c/", "Personal (Nextcloud)")
    cli_a = FakeCalClient([cal_a], {cal_a.url: [ev1]})
    cli_b = FakeCalClient([cal_b], {cal_b.url: [ev2]})

    said = []
    tab = CalendarTab(lambda fn, done: done(fn()), said.append)
    tab.reminders_enabled = False
    tab.set_calendar_sources([CalendarSource(cli_a, cal_a), CalendarSource(cli_b, cal_b)])

    assert len(tab.events) == 2
    # Eliminar el evento de Nextcloud llama solo a cli_b
    day = tab.tree.topLevelItem(0)
    dentist_item = next(day.child(i) for i in range(day.childCount()) if "Dentista" in day.child(i).text(0))
    tab.tree.setCurrentItem(dentist_item)
    monkeypatch.setattr(ct_mod, "confirm", lambda *a, **k: True)
    tab.delete_event()
    assert cli_b.deleted == [("/e2.ics", "")] and cli_a.deleted == []

    # EventDialog al crear ofrece «Todos los calendarios» (Opción B)
    edlg = EventDialog(tab, None, tab.calendars)
    assert edlg.cal.itemText(0) == "Todos los calendarios"
    assert edlg.calendar() is ALL_CALENDARS

    class FakeNewEventDlg:
        def __init__(self, *a, **k):
            pass

        def exec(self):
            return True

        def result_event(self):
            return Event("", "Cumple", datetime(2026, 7, 2, 10), datetime(2026, 7, 2, 11), False)

        def calendar(self):
            return ALL_CALENDARS

    monkeypatch.setattr(ct_mod, "EventDialog", FakeNewEventDlg)
    tab.new_event()
    assert cli_a.saved == [(cal_a.url, "Cumple", "")]
    assert cli_b.saved == [(cal_b.url, "Cumple", "")]
    assert any("creado en 2 calendarios" in s for s in said)
