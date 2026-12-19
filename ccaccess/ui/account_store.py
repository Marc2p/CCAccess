"""Guarda la cuenta: datos no secretos en QSettings, contraseñas y tokens en el llavero del sistema."""
from dataclasses import dataclass

import keyring
import keyring.errors
from PySide6.QtCore import QSettings

SERVICE = "CCAccess"
PROVIDER_DAV = "dav"
PROVIDER_GOOGLE = "google"

_GOOGLE_REFRESH_KEY = "google:refresh_token"
_GOOGLE_SECRET_KEY = "google:client_secret"


@dataclass
class Account:
    url: str = ""
    username: str = ""
    password: str = ""
    caldav_url: str = ""  # vacía = deducirla de `url`
    provider: str = PROVIDER_DAV
    oauth_client_id: str = ""
    oauth_client_secret: str = ""  # solo en el llavero
    oauth_refresh_token: str = ""  # solo en el llavero


def _settings() -> QSettings:
    return QSettings("CCAccess", "CCAccess")


def _delete_secret(key: str) -> None:
    try:
        keyring.delete_password(SERVICE, key)
    except keyring.errors.PasswordDeleteError:
        pass


def load_account() -> Account | None:
    s = _settings()
    provider = s.value("account/provider", PROVIDER_DAV) or PROVIDER_DAV
    if provider == PROVIDER_GOOGLE:
        user = s.value("account/username", "") or ""
        cid = s.value("account/google_client_id", "") or ""
        secret = keyring.get_password(SERVICE, _GOOGLE_SECRET_KEY) or ""
        refresh = keyring.get_password(SERVICE, _GOOGLE_REFRESH_KEY) or ""
        if not (user or cid or refresh):
            return None
        return Account(
            username=user,
            provider=PROVIDER_GOOGLE,
            oauth_client_id=cid,
            oauth_client_secret=secret,
            oauth_refresh_token=refresh,
        )
    url = s.value("account/url", "")
    user = s.value("account/username", "")
    if not url or not user:
        return None
    pw = keyring.get_password(SERVICE, f"{user}@{url}") or ""
    return Account(url, user, pw, s.value("account/caldav_url", "") or "")


def clear_account() -> None:
    """Borra del disco los datos y secretos guardados (DAV y Google)."""
    s = _settings()
    url = s.value("account/url", "")
    user = s.value("account/username", "")
    if url and user:
        _delete_secret(f"{user}@{url}")
    _delete_secret(_GOOGLE_REFRESH_KEY)
    _delete_secret(_GOOGLE_SECRET_KEY)
    s.clear()
    s.sync()


def update_google_refresh_token(token: str) -> None:
    """Actualiza el refresh token de Google en el llavero (p. ej. si Google lo rota)."""
    if token:
        keyring.set_password(SERVICE, _GOOGLE_REFRESH_KEY, token)
    else:
        _delete_secret(_GOOGLE_REFRESH_KEY)


def save_account(acc: Account) -> None:
    s = _settings()
    old_url = s.value("account/url", "")
    old_user = s.value("account/username", "")
    s.setValue("account/provider", acc.provider)
    if acc.provider == PROVIDER_GOOGLE:
        if old_url and old_user:
            _delete_secret(f"{old_user}@{old_url}")
        s.remove("account/url")
        s.remove("account/caldav_url")
        s.setValue("account/username", acc.username)
        s.setValue("account/google_client_id", acc.oauth_client_id)
        if acc.oauth_client_secret:
            keyring.set_password(SERVICE, _GOOGLE_SECRET_KEY, acc.oauth_client_secret)
        else:
            _delete_secret(_GOOGLE_SECRET_KEY)
        update_google_refresh_token(acc.oauth_refresh_token)
    else:
        _delete_secret(_GOOGLE_REFRESH_KEY)
        _delete_secret(_GOOGLE_SECRET_KEY)
        s.remove("account/google_client_id")
        s.setValue("account/url", acc.url)
        s.setValue("account/username", acc.username)
        s.setValue("account/caldav_url", acc.caldav_url)
        keyring.set_password(SERVICE, f"{acc.username}@{acc.url}", acc.password)
