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


def test_google_account_roundtrip_and_secrets_only_in_keyring(store):
    from ccaccess.ui.account_store import PROVIDER_GOOGLE, update_google_refresh_token

    acc = Account(
        username="ana@gmail.com",
        provider=PROVIDER_GOOGLE,
        oauth_client_id="123.apps.googleusercontent.com",
        oauth_client_secret="sec-google",
        oauth_refresh_token="rt-google",
    )
    save_account(acc)
    loaded = load_account()
    assert loaded == acc
    # Ningún secreto debe acabar en QSettings
    s = account_store._settings()
    values = [str(s.value(k)) for k in s.allKeys()]
    assert "sec-google" not in values and "rt-google" not in values
    assert ("CCAccess", "google:refresh_token") in store.data
    assert ("CCAccess", "google:client_secret") in store.data

    update_google_refresh_token("rt-rotado")
    assert load_account().oauth_refresh_token == "rt-rotado"

    clear_account()
    assert load_account() is None
    assert store.data == {}


def test_switching_providers_cleans_old_secrets(store):
    from ccaccess.ui.account_store import PROVIDER_GOOGLE

    save_account(Account("https://x/dav/", "ana", "pw-dav"))
    assert ("CCAccess", "ana@https://x/dav/") in store.data

    save_account(
        Account(
            username="ana@gmail.com",
            provider=PROVIDER_GOOGLE,
            oauth_client_id="cid",
            oauth_client_secret="sec",
            oauth_refresh_token="rt",
        )
    )
    assert ("CCAccess", "ana@https://x/dav/") not in store.data
    assert ("CCAccess", "google:refresh_token") in store.data

    save_account(Account("https://y/dav/", "luis", "pw-2"))
    assert ("CCAccess", "google:refresh_token") not in store.data
    assert ("CCAccess", "google:client_secret") not in store.data
    assert load_account() == Account("https://y/dav/", "luis", "pw-2")
