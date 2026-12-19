"""Pruebas de interfaz y accesibilidad del diálogo de cuenta y ventana principal con Google (offscreen)."""
import json
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest  # noqa: E402
from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication, QFileDialog, QLabel, QMessageBox  # noqa: E402

from ccaccess.caldav_client import Calendar  # noqa: E402
from ccaccess.carddav import AddressBook, Contact  # noqa: E402
from ccaccess.google_auth import OAuthTokens  # noqa: E402
from ccaccess.ui import account_dialog as ad_mod  # noqa: E402
from ccaccess.ui import main_window as mw_mod  # noqa: E402
from ccaccess.ui.account_dialog import AccountDialog  # noqa: E402
from ccaccess.ui.account_store import Account, PROVIDER_DAV, PROVIDER_GOOGLE  # noqa: E402
from ccaccess.ui.dialogs import EnterButton  # noqa: E402
from ccaccess.ui.main_window import MainWindow  # noqa: E402


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def warnings(monkeypatch):
    shown = []
    for name in ("warning", "information"):
        monkeypatch.setattr(QMessageBox, name, staticmethod(lambda *a, **k: shown.append(a[2])))
    return shown


def test_account_dialog_switches_provider_and_meets_accessibility(app, monkeypatch):
    from PySide6.QtWidgets import QDialogButtonBox

    monkeypatch.delenv("CCACCESS_GOOGLE_CLIENT_ID", raising=False)
    dlg = AccountDialog()
    ok_btn = dlg.buttons.button(QDialogButtonBox.StandardButton.Ok)
    assert dlg.provider.currentData() == PROVIDER_DAV
    assert dlg.stack.currentIndex() == 0
    assert ok_btn.text() == "&Conectar"

    # Cambiar a Google
    dlg.provider.setCurrentIndex(1)
    assert dlg.provider.currentData() == PROVIDER_GOOGLE
    assert dlg.stack.currentIndex() == 1
    assert ok_btn.text() == "&Conectar"

    # Todos los botones personalizados deben ser EnterButton y cada campo debe tener buddy
    assert isinstance(dlg.btn_load_json, EnterButton)
    assert isinstance(dlg.btn_google_cancel, EnterButton)
    buddies = {lab.buddy() for lab in dlg.findChildren(QLabel) if lab.buddy() is not None}
    for widget in (dlg.provider, dlg.url, dlg.caldav_url, dlg.user, dlg.password, dlg.google_client_id, dlg.google_client_secret):
        assert widget in buddies
        if hasattr(widget, "placeholderText"):
            assert widget.placeholderText() == ""  # sin placeholders repetitivos para NVDA


def test_account_dialog_loads_json_and_connects_directly_with_google(app, tmp_path, monkeypatch, warnings):
    from PySide6.QtWidgets import QDialogButtonBox

    monkeypatch.delenv("CCACCESS_GOOGLE_CLIENT_ID", raising=False)
    creds = tmp_path / "client.json"
    creds.write_text(
        json.dumps({"installed": {"client_id": "cid-json", "client_secret": "sec-json"}}),
        encoding="utf-8",
    )
    monkeypatch.setattr(QFileDialog, "getOpenFileName", staticmethod(lambda *a, **k: (str(creds), "")))

    dlg = AccountDialog()
    ok_btn = dlg.buttons.button(QDialogButtonBox.StandardButton.Ok)
    dlg.provider.setCurrentIndex(1)
    assert ok_btn.text() == "&Conectar"

    dlg._load_google_json()
    assert dlg.google_client_id.text() == "cid-json"
    assert dlg.google_client_secret.text() == "sec-json"

    # Pulsar Conectar (_validate) inicia OAuth directamente
    started = []
    monkeypatch.setattr(dlg, "_start_google_auth", lambda: started.append(True))
    dlg._validate()
    assert started == [True] and not warnings

    # Al terminar la autorización, el diálogo se acepta solo
    accepted = []
    monkeypatch.setattr(dlg, "accept", lambda: accepted.append(True))
    dlg._on_google_auth_done(OAuthTokens("at", "rt-1", 999999.0, "ana@gmail.com"))
    assert "ana@gmail.com" in dlg.google_status.text()
    assert accepted == [True]
    acc = dlg.account()
    assert acc == Account(
        username="ana@gmail.com",
        provider=PROVIDER_GOOGLE,
        oauth_client_id="cid-json",
        oauth_client_secret="sec-json",
        oauth_refresh_token="rt-1",
    )


def test_account_dialog_reopen_authorized_relabels_ok_button_to_reauthorize(app, monkeypatch):
    from PySide6.QtWidgets import QDialogButtonBox

    monkeypatch.delenv("CCACCESS_GOOGLE_CLIENT_ID", raising=False)
    existing = Account(
        username="ana@gmail.com",
        provider=PROVIDER_GOOGLE,
        oauth_client_id="cid-1",
        oauth_client_secret="sec-1",
        oauth_refresh_token="rt-1",
    )
    dlg = AccountDialog(account=existing)
    ok_btn = dlg.buttons.button(QDialogButtonBox.StandardButton.Ok)
    assert ok_btn.text() == "Volver a &autorizar…"

    # Pulsar «Volver a autorizar…» lanza OAuth; salir sin cambios es Cancelar
    started = []
    monkeypatch.setattr(dlg, "_start_google_auth", lambda: started.append(True))
    dlg._validate()
    assert started == [True]

    # Si cambia el Client ID o vuelve a DAV, el botón vuelve a decir «&Conectar»
    dlg.google_client_id.setText("cid-otro")
    assert ok_btn.text() == "&Conectar"
    dlg.google_client_id.setText("cid-1")
    assert ok_btn.text() == "Volver a &autorizar…"
    dlg.provider.setCurrentIndex(0)
    assert ok_btn.text() == "&Conectar"


def test_account_dialog_uses_default_oauth_client_when_configured(app, monkeypatch):
    monkeypatch.setenv("CCACCESS_GOOGLE_CLIENT_ID", "official-cid")
    monkeypatch.setenv("CCACCESS_GOOGLE_CLIENT_SECRET", "official-sec")
    dlg = AccountDialog()
    dlg.provider.setCurrentIndex(1)
    assert not dlg.use_custom_oauth.isChecked()
    assert dlg.oauth_box.isHidden()
    assert dlg._effective_oauth_client() == ("official-cid", "official-sec")

    # Pulsar Intro sobre EnterButton dispara el clic (simulación QTest)
    dlg.use_custom_oauth.setChecked(True)
    clicked = []
    dlg.btn_load_json.clicked.disconnect()
    dlg.btn_load_json.clicked.connect(lambda: clicked.append(True))
    dlg.btn_load_json.setFocus()
    QTest.keyClick(dlg.btn_load_json, Qt.Key.Key_Return)
    assert clicked == [True]


def test_main_window_connects_and_wipes_google_account(app, monkeypatch, warnings):
    revoked = []
    cleared = []

    class FakeGContacts:
        def __init__(self, auth):
            self.auth = auth

        def discover_addressbooks(self):
            return [AddressBook("people/me", "Contactos de Google")]

        def fetch_contacts(self, book_url):
            return [Contact("people/c1", "u1", "Ana Pérez", ["ana@gmail.com"])]

    class FakeGCal:
        def __init__(self, auth):
            self.auth = auth

        def discover_calendars(self):
            return [Calendar("ana@gmail.com", "Principal")]

        def fetch_events(self, cal, start, end):
            return []

    monkeypatch.setattr(mw_mod, "GoogleContactsClient", FakeGContacts)
    monkeypatch.setattr(mw_mod, "GoogleCalendarClient", FakeGCal)
    monkeypatch.setattr(mw_mod, "revoke_token", lambda tok: revoked.append(tok))
    monkeypatch.setattr(mw_mod, "clear_account", lambda: cleared.append(True))
    monkeypatch.setattr(mw_mod, "confirm", lambda *a, **k: True)

    win = MainWindow()
    win._start_job = lambda fn, done, fail: done(fn())
    win.calendar_tab.reminders_enabled = False
    win.account = Account(
        username="ana@gmail.com",
        provider=PROVIDER_GOOGLE,
        oauth_client_id="cid",
        oauth_client_secret="sec",
        oauth_refresh_token="rt-xyz",
    )
    win.connect_account()

    assert isinstance(win.client, FakeGContacts)
    assert win.list.count() == 1 and win.list.item(0).text() == "Ana Pérez"
    assert isinstance(win.calendar_tab.client, FakeGCal)
    assert len(win.calendar_tab.calendars) == 1

    win.wipe_data()
    assert cleared == [True]
    assert revoked == ["rt-xyz"]
    assert win.account is None and win.list.count() == 0
