"""Guarda las cuentas: metadatos en QSettings, contraseñas en el llavero del sistema."""
from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, replace
from urllib.parse import urlsplit

import keyring
import keyring.errors
from PySide6.QtCore import QSettings

SERVICE = "CCAccess"
_ACCOUNTS_KEY = "accounts/list"


@dataclass
class Account:
    url: str
    username: str
    password: str
    caldav_url: str = ""  # vacía = deducirla de `url`
    label: str = ""  # nombre visible opcional (p. ej. "iCloud", "Trabajo")
    id: str = ""  # identificador estable para el llavero en modo multicuenta


def account_display_name(acc: Account) -> str:
    """Nombre corto y legible de la cuenta para listas, libretas y calendarios."""
    if acc.label.strip():
        return acc.label.strip()
    host = (urlsplit(acc.url).hostname or "").strip()
    user = acc.username.strip()
    if user and "@" in user:
        return user
    if user and host:
        return f"{user} ({host})"
    return user or host or "Cuenta"


def _settings() -> QSettings:
    return QSettings("CCAccess", "CCAccess")


def _keyring_key(acc_id: str, user: str, url: str) -> str:
    return f"account:{acc_id}" if acc_id else f"{user}@{url}"


def _delete_secret(key: str) -> None:
    if not key:
        return
    try:
        keyring.delete_password(SERVICE, key)
    except keyring.errors.PasswordDeleteError:
        pass


def _read_raw_list(s: QSettings) -> list[dict] | None:
    raw = s.value(_ACCOUNTS_KEY, "")
    if not raw:
        return None
    try:
        data = json.loads(str(raw))
    except ValueError:
        return None
    return data if isinstance(data, list) else None


def load_accounts() -> list[Account]:
    """Carga todas las cuentas guardadas, migrando automáticamente el formato de cuenta única."""
    s = _settings()
    raw_list = _read_raw_list(s)
    if raw_list is not None:
        out: list[Account] = []
        for item in raw_list:
            if not isinstance(item, dict):
                continue
            url = str(item.get("url", "")).strip()
            user = str(item.get("username", "")).strip()
            if not url or not user:
                continue
            aid = str(item.get("id", "")).strip()
            pw = keyring.get_password(SERVICE, _keyring_key(aid, user, url))
            if pw is None and aid:
                pw = keyring.get_password(SERVICE, f"{user}@{url}")
            out.append(
                Account(
                    url=url,
                    username=user,
                    password=pw or "",
                    caldav_url=str(item.get("caldav_url", "") or "").strip(),
                    label=str(item.get("label", "") or "").strip(),
                    id=aid,
                )
            )
        return out

    # Formato anterior (una sola cuenta en account/*): migración transparente.
    url = s.value("account/url", "")
    user = s.value("account/username", "")
    if not url or not user:
        return []
    pw = keyring.get_password(SERVICE, f"{user}@{url}") or ""
    return [Account(url, user, pw, s.value("account/caldav_url", "") or "")]


def save_accounts(accounts: list[Account]) -> list[Account]:
    """Guarda la lista completa de cuentas y limpia del llavero las eliminadas."""
    s = _settings()
    old_keys: set[str] = set()
    for item in _read_raw_list(s) or []:
        if isinstance(item, dict):
            old_keys.add(
                _keyring_key(
                    str(item.get("id", "")).strip(),
                    str(item.get("username", "")).strip(),
                    str(item.get("url", "")).strip(),
                )
            )
    legacy_url = s.value("account/url", "")
    legacy_user = s.value("account/username", "")
    if legacy_url and legacy_user:
        old_keys.add(f"{legacy_user}@{legacy_url}")

    saved: list[Account] = []
    meta: list[dict] = []
    new_keys: set[str] = set()
    for acc in accounts:
        aid = acc.id.strip() or uuid.uuid4().hex[:12]
        item = replace(acc, id=aid)
        key = _keyring_key(aid, item.username, item.url)
        keyring.set_password(SERVICE, key, item.password)
        new_keys.add(key)
        saved.append(item)
        meta.append(
            {
                "id": item.id,
                "label": item.label,
                "url": item.url,
                "username": item.username,
                "caldav_url": item.caldav_url,
            }
        )

    for stale in old_keys - new_keys:
        _delete_secret(stale)

    for legacy_key in ("account/url", "account/username", "account/caldav_url"):
        s.remove(legacy_key)
    s.setValue(_ACCOUNTS_KEY, json.dumps(meta, ensure_ascii=False))
    s.sync()
    return saved


def clear_accounts() -> None:
    """Borra del disco todas las cuentas y sus contraseñas del llavero."""
    s = _settings()
    for item in _read_raw_list(s) or []:
        if isinstance(item, dict):
            _delete_secret(
                _keyring_key(
                    str(item.get("id", "")).strip(),
                    str(item.get("username", "")).strip(),
                    str(item.get("url", "")).strip(),
                )
            )
    url = s.value("account/url", "")
    user = s.value("account/username", "")
    if url and user:
        _delete_secret(f"{user}@{url}")
    s.clear()
    s.sync()


# --- envoltorios retrocompatibles (cuenta única) ----------------------------
def load_account() -> Account | None:
    accounts = load_accounts()
    return accounts[0] if accounts else None


def clear_account() -> None:
    """Borra del disco las cuentas y contraseñas guardadas."""
    clear_accounts()


def save_account(acc: Account) -> None:
    s = _settings()
    s.remove(_ACCOUNTS_KEY)
    s.setValue("account/url", acc.url)
    s.setValue("account/username", acc.username)
    s.setValue("account/caldav_url", acc.caldav_url)
    keyring.set_password(SERVICE, _keyring_key(acc.id, acc.username, acc.url), acc.password)
