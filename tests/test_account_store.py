import keyring
import pytest
from keyring.backend import KeyringBackend
from PySide6.QtCore import QSettings

from ccaccess.ui import account_store
from ccaccess.ui.account_store import Account, clear_account, load_account, save_account


class MemoryKeyring(KeyringBackend):
    priority = 1

    def __init__(self):
        self.data = {}

    def get_password(self, service, username):
        return self.data.get((service, username))

    def set_password(self, service, username, password):
        self.data[(service, username)] = password

    def delete_password(self, service, username):
        if (service, username) not in self.data:
            raise keyring.errors.PasswordDeleteError("no existe")
        del self.data[(service, username)]


@pytest.fixture
def store(tmp_path, monkeypatch):
    backend = MemoryKeyring()
    keyring.set_keyring(backend)
    ini = str(tmp_path / "test.ini")
    monkeypatch.setattr(
        account_store, "_settings", lambda: QSettings(ini, QSettings.Format.IniFormat)
    )
    return backend


def test_save_load_clear(store):
    save_account(Account("https://x/dav/", "ana", "secreto"))
    acc = load_account()
    assert acc == Account("https://x/dav/", "ana", "secreto")
    clear_account()
    assert load_account() is None
    assert store.data == {}


def test_caldav_url_roundtrip(store):
    save_account(Account("https://contacts.icloud.com", "ana", "pw", "https://caldav.icloud.com"))
    assert load_account().caldav_url == "https://caldav.icloud.com"


def test_clear_when_empty(store):
    clear_account()  # no debe fallar
    assert load_account() is None


def test_multi_account_save_load_delete_and_keyring_isolation(store):
    from ccaccess.ui.account_store import (
        account_display_name,
        clear_accounts,
        load_accounts,
        save_accounts,
    )

    a1 = Account("https://contacts.icloud.com", "ana@icloud.com", "pw-1", "https://caldav.icloud.com", "iCloud")
    a2 = Account("https://nc.example.com/dav/", "ana", "pw-2", label="Nextcloud")
    saved = save_accounts([a1, a2])
    assert len(saved) == 2 and saved[0].id and saved[1].id and saved[0].id != saved[1].id

    loaded = load_accounts()
    assert loaded == saved
    assert account_display_name(loaded[0]) == "iCloud"
    assert account_display_name(Account("https://nc.example.com/dav/", "ana", "pw")) == "ana (nc.example.com)"

    # Ninguna contraseña en QSettings
    s = account_store._settings()
    raw = str(s.value("accounts/list", ""))
    assert "pw-1" not in raw and "pw-2" not in raw

    # Eliminar una cuenta borra únicamente su contraseña del llavero
    remaining = save_accounts([loaded[0]])
    assert len(remaining) == 1 and len(store.data) == 1
    assert load_accounts() == remaining

    clear_accounts()
    assert load_accounts() == []
    assert store.data == {}


def test_legacy_single_account_migrates_cleanly(store):
    from ccaccess.ui.account_store import load_accounts, save_accounts

    save_account(Account("https://dav.mailbox.org/carddav/", "luis", "secreto"))
    migrated = load_accounts()
    assert len(migrated) == 1
    assert migrated[0].username == "luis" and migrated[0].password == "secreto"

    # Al guardar en formato multicuenta, se limpia la clave legada del llavero
    saved = save_accounts(migrated)
    assert ("CCAccess", "luis@https://dav.mailbox.org/carddav/") not in store.data
    assert load_accounts() == saved
