"""Autenticación OAuth 2.0 (RFC 8252) para Google, sin dependencias de Qt.

Usa Authorization Code + PKCE (S256) + parámetro state abriendo el navegador del
sistema y escuchando el callback en 127.0.0.1 con puerto efímero.
"""
from __future__ import annotations

import base64
import hashlib
import html
import json
import os
import secrets
import threading
import time
import webbrowser
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlencode, urlsplit

import requests

from ccaccess import __version__
from ccaccess.carddav import DavError

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
REVOKE_URL = "https://oauth2.googleapis.com/revoke"
USERINFO_URL = "https://www.googleapis.com/oauth2/v3/userinfo"

SCOPES = (
    "https://www.googleapis.com/auth/contacts",
    "https://www.googleapis.com/auth/calendar",
    "https://www.googleapis.com/auth/userinfo.email",
)

TIMEOUT = 20
OAUTH_TIMEOUT = 180

# Hueco opcional para credenciales oficiales de una release verificada.
# En el repositorio abierto se mantienen vacías: nunca se commitean secretos.
OFFICIAL_CLIENT_ID = ""
OFFICIAL_CLIENT_SECRET = ""


@dataclass
class OAuthTokens:
    access_token: str
    refresh_token: str
    expires_at: float
    email: str = ""


def default_oauth_client() -> tuple[str, str]:
    """Credenciales OAuth predeterminadas (variables de entorno o release oficial)."""
    cid = os.environ.get("CCACCESS_GOOGLE_CLIENT_ID", "").strip() or OFFICIAL_CLIENT_ID.strip()
    secret = os.environ.get("CCACCESS_GOOGLE_CLIENT_SECRET", "").strip() or OFFICIAL_CLIENT_SECRET.strip()
    return cid, secret


def has_default_oauth_client() -> bool:
    cid, _ = default_oauth_client()
    return bool(cid)


def parse_client_secrets_json(text: str) -> tuple[str, str]:
    """Lee el JSON de cliente OAuth descargado de Google Cloud Console.

    Devuelve (client_id, client_secret) o lanza DavError con un mensaje claro.
    """
    try:
        data = json.loads(text)
    except ValueError as e:
        raise DavError("El archivo JSON de credenciales de Google no es válido.") from e
    if not isinstance(data, dict):
        raise DavError("El archivo de credenciales de Google no tiene el formato esperado.")
    if "installed" in data and isinstance(data["installed"], dict):
        info = data["installed"]
    elif "web" in data:
        raise DavError(
            "Este archivo corresponde a una aplicación web. En Google Cloud debes crear "
            "un ID de cliente OAuth de tipo «Aplicación de escritorio»."
        )
    else:
        info = data
    client_id = str(info.get("client_id", "")).strip()
    client_secret = str(info.get("client_secret", "")).strip()
    if not client_id:
        raise DavError("El archivo JSON no contiene el campo client_id.")
    return client_id, client_secret


def generate_pkce_pair() -> tuple[str, str]:
    """Genera (code_verifier, code_challenge) para PKCE S256 (RFC 7636)."""
    verifier = secrets.token_urlsafe(64)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


def build_auth_url(
    client_id: str,
    redirect_uri: str,
    state: str,
    code_challenge: str,
    login_hint: str = "",
) -> str:
    params = {
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": " ".join(SCOPES),
        "access_type": "offline",
        "prompt": "select_account consent",
        "state": state,
        "code_challenge": code_challenge,
        "code_challenge_method": "S256",
    }
    if login_hint:
        params["login_hint"] = login_hint
    return f"{AUTH_URL}?{urlencode(params)}"


def _html_page(title: str, heading: str, body: str) -> bytes:
    doc = (
        "<!DOCTYPE html>\n"
        '<html lang="es"><head><meta charset="utf-8">'
        f"<title>{html.escape(title)}</title></head>"
        f"<body><main><h1>{html.escape(heading)}</h1>"
        f"<p>{html.escape(body)}</p></main></body></html>"
    )
    return doc.encode("utf-8")


def _oauth_error_message(code: str, description: str = "") -> str:
    if code == "access_denied":
        return "Autorización cancelada en Google."
    if code == "invalid_grant":
        return (
            "La autorización de Google ha caducado o fue revocada. "
            "Vuelve a iniciar sesión en Archivo > Cuenta."
        )
    if code == "invalid_client":
        return (
            "Las credenciales de cliente de Google (Client ID o Client Secret) no son válidas."
        )
    if code == "unauthorized_client":
        return (
            "El cliente OAuth de Google no está configurado como «Aplicación de escritorio»."
        )
    detail = f"{code}: {description}".strip(": ")
    return f"Google rechazó la autenticación ({detail})." if detail else "Google rechazó la autenticación."


def _parse_token_response(r: requests.Response) -> dict:
    try:
        data = r.json()
    except ValueError:
        data = {}
    if r.status_code != 200:
        err = str(data.get("error", ""))
        desc = str(data.get("error_description", ""))
        if err:
            raise DavError(_oauth_error_message(err, desc))
        raise DavError(f"Google respondió {r.status_code} al autenticar.")
    if not data.get("access_token"):
        raise DavError("Respuesta de autenticación de Google incompleta.")
    return data


def exchange_code(
    client_id: str,
    client_secret: str,
    code: str,
    code_verifier: str,
    redirect_uri: str,
    session: requests.Session | None = None,
) -> OAuthTokens:
    payload = {
        "client_id": client_id,
        "code": code,
        "code_verifier": code_verifier,
        "redirect_uri": redirect_uri,
        "grant_type": "authorization_code",
    }
    if client_secret:
        payload["client_secret"] = client_secret
    http = session or requests
    try:
        r = http.post(TOKEN_URL, data=payload, timeout=TIMEOUT)
    except requests.RequestException as e:
        raise DavError(f"No se pudo conectar con Google: {e}") from e
    data = _parse_token_response(r)
    refresh = str(data.get("refresh_token", "")).strip()
    if not refresh:
        raise DavError(
            "Google no devolvió un token de actualización. "
            "Vuelve a intentarlo aceptando los permisos solicitados."
        )
    expires_in = int(data.get("expires_in", 3600))
    return OAuthTokens(
        access_token=str(data["access_token"]),
        refresh_token=refresh,
        expires_at=time.monotonic() + max(expires_in, 60),
    )


def fetch_user_email(access_token: str, session: requests.Session | None = None) -> str:
    http = session or requests
    try:
        r = http.get(
            USERINFO_URL,
            headers={"Authorization": f"Bearer {access_token}"},
            timeout=TIMEOUT,
        )
    except requests.RequestException as e:
        raise DavError(f"No se pudo obtener la dirección de correo de Google: {e}") from e
    if r.status_code != 200:
        raise DavError(f"Google respondió {r.status_code} al consultar la cuenta.")
    try:
        data = r.json()
    except ValueError as e:
        raise DavError("Respuesta no válida al consultar la cuenta de Google.") from e
    return str(data.get("email", "")).strip()


def refresh_access_token(
    client_id: str,
    client_secret: str,
    refresh_token: str,
    session: requests.Session | None = None,
) -> tuple[str, float, str]:
    payload = {
        "client_id": client_id,
        "refresh_token": refresh_token,
        "grant_type": "refresh_token",
    }
    if client_secret:
        payload["client_secret"] = client_secret
    http = session or requests
    try:
        r = http.post(TOKEN_URL, data=payload, timeout=TIMEOUT)
    except requests.RequestException as e:
        raise DavError(f"No se pudo conectar con Google: {e}") from e
    data = _parse_token_response(r)
    expires_in = int(data.get("expires_in", 3600))
    rotated = str(data.get("refresh_token", "")).strip()
    return str(data["access_token"]), time.monotonic() + max(expires_in, 60), rotated


def revoke_token(token: str, session: requests.Session | None = None) -> None:
    """Revoca un token en Google (mejor esfuerzo: ignora fallos de red)."""
    if not token:
        return
    http = session or requests
    try:
        http.post(REVOKE_URL, data={"token": token}, timeout=5)
    except requests.RequestException:
        pass


def authorize_interactive(
    client_id: str,
    client_secret: str = "",
    *,
    login_hint: str = "",
    timeout: float = OAUTH_TIMEOUT,
    cancel_event: threading.Event | None = None,
    open_browser=webbrowser.open,
    session: requests.Session | None = None,
) -> OAuthTokens:
    """Ejecuta el flujo OAuth 2.0 en el navegador del sistema con callback en 127.0.0.1."""
    client_id = client_id.strip()
    client_secret = client_secret.strip()
    if not client_id:
        raise DavError("Falta el ID de cliente (Client ID) de Google.")

    verifier, challenge = generate_pkce_pair()
    expected_state = secrets.token_urlsafe(32)
    result: dict[str, str] = {}

    class CallbackHandler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            parsed = urlsplit(self.path)
            if parsed.path != "/callback":
                self.send_response(404)
                self.end_headers()
                return
            params = parse_qs(parsed.query)
            state = (params.get("state") or [""])[0]
            if not state or not secrets.compare_digest(state, expected_state):
                body = _html_page(
                    "CCAccess — Error de seguridad",
                    "No se pudo completar el inicio de sesión",
                    "La respuesta de autorización no coincide con la solicitud actual. "
                    "Cierra esta pestaña y vuelve a intentarlo desde CCAccess.",
                )
                self.send_response(400)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            err = (params.get("error") or [""])[0]
            if err:
                result["error"] = err
                result["error_description"] = (params.get("error_description") or [""])[0]
                body = _html_page(
                    "CCAccess — Autorización cancelada",
                    "Inicio de sesión cancelado",
                    "No se ha autorizado el acceso a Google. Puedes cerrar esta pestaña y volver a CCAccess.",
                )
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            code = (params.get("code") or [""])[0]
            if not code:
                result["error"] = "missing_code"
                body = _html_page(
                    "CCAccess — Error",
                    "Respuesta incompleta",
                    "Google no devolvió ningún código de autorización. Cierra esta pestaña e inténtalo de nuevo.",
                )
                self.send_response(400)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            result["code"] = code
            body = _html_page(
                "CCAccess — Conexión con Google",
                "Conexión completada",
                "Ya puedes cerrar esta pestaña y volver a CCAccess.",
            )
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format, *args):  # noqa: A002
            pass  # no escribir ruido en consola

    server = HTTPServer(("127.0.0.1", 0), CallbackHandler)
    server.timeout = 0.25
    try:
        port = server.server_address[1]
        redirect_uri = f"http://127.0.0.1:{port}/callback"
        url = build_auth_url(client_id, redirect_uri, expected_state, challenge, login_hint=login_hint)
        opened = open_browser(url)
        if opened is False:
            raise DavError("No se pudo abrir el navegador del sistema para iniciar sesión en Google.")
        deadline = time.monotonic() + timeout
        while "code" not in result and "error" not in result:
            if cancel_event is not None and cancel_event.is_set():
                raise DavError("Inicio de sesión con Google cancelado.")
            if time.monotonic() >= deadline:
                raise DavError(
                    "Se agotó el tiempo de espera del inicio de sesión con Google. Vuelve a intentarlo."
                )
            server.handle_request()
    finally:
        server.server_close()

    if "error" in result:
        raise DavError(_oauth_error_message(result["error"], result.get("error_description", "")))

    tokens = exchange_code(client_id, client_secret, result["code"], verifier, redirect_uri, session=session)
    try:
        tokens.email = fetch_user_email(tokens.access_token, session=session)
    except DavError:
        tokens.email = login_hint
    return tokens


class GoogleAuthSession:
    """Sesión HTTP compartida entre Google Contacts y Google Calendar con refresco seguro entre hilos."""

    def __init__(
        self,
        client_id: str,
        client_secret: str,
        refresh_token: str,
        *,
        access_token: str = "",
        expires_at: float = 0.0,
        on_refresh_token=None,
    ):
        self.client_id = client_id
        self.client_secret = client_secret
        self.refresh_token = refresh_token
        self._access_token = access_token
        self._expires_at = expires_at
        self._on_refresh_token = on_refresh_token
        self._lock = threading.Lock()
        self.session = requests.Session()
        self.session.headers["User-Agent"] = f"CCAccess/{__version__}"

    def get_access_token(self, force_refresh: bool = False) -> str:
        with self._lock:
            if not force_refresh and self._access_token and time.monotonic() < self._expires_at - 60:
                return self._access_token
            if not self.refresh_token:
                raise DavError("No hay una sesión de Google guardada. Configura la cuenta en Archivo > Cuenta.")
            token, expires_at, rotated = refresh_access_token(
                self.client_id, self.client_secret, self.refresh_token, session=self.session
            )
            self._access_token = token
            self._expires_at = expires_at
            if rotated and rotated != self.refresh_token:
                self.refresh_token = rotated
                if self._on_refresh_token is not None:
                    self._on_refresh_token(rotated)
            return token

    def request(self, method: str, url: str, **kwargs) -> requests.Response:
        """Realiza una petición autenticada con Bearer token y reintenta si caducó (401) o hay límite (429/503)."""
        headers = dict(kwargs.pop("headers", None) or {})
        kwargs.setdefault("timeout", TIMEOUT)

        for attempt in range(3):
            token = self.get_access_token(force_refresh=False)
            headers["Authorization"] = f"Bearer {token}"
            try:
                r = self.session.request(method, url, headers=headers, **kwargs)
            except requests.RequestException as e:
                raise DavError(f"No se pudo conectar con Google: {e}") from e
            if r.status_code == 401 and attempt == 0:
                token = self.get_access_token(force_refresh=True)
                headers["Authorization"] = f"Bearer {token}"
                try:
                    r = self.session.request(method, url, headers=headers, **kwargs)
                except requests.RequestException as e:
                    raise DavError(f"No se pudo conectar con Google: {e}") from e
                return r
            if r.status_code in (429, 503) and attempt < 2:
                time.sleep(0.5 * (attempt + 1))
                continue
            return r
        return r  # pragma: no cover
