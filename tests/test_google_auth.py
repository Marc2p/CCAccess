"""Pruebas de autenticación OAuth 2.0 (PKCE, loopback local, refresco y errores) sin red externa."""
import base64
import hashlib
import json
import threading
import time
from urllib.parse import parse_qs, urlsplit

import pytest
import requests

from ccaccess.carddav import DavError
from ccaccess.google_auth import (
    GoogleAuthSession,
    authorize_interactive,
    default_oauth_client,
    generate_pkce_pair,
    has_default_oauth_client,
    parse_client_secrets_json,
)


class _Resp:
    def __init__(self, status: int, body: dict | None = None):
        self.status_code = status
        self._body = body if body is not None else {}
        self.content = json.dumps(self._body).encode("utf-8")

    def json(self):
        return self._body


class _FakeSession:
    def __init__(self, handler):
        self.handler = handler
        self.calls = []
        self.headers = {}

    def post(self, url, data=None, timeout=None):
        self.calls.append(("POST", url, data))
        return self.handler("POST", url, data, {})

    def get(self, url, headers=None, timeout=None):
        self.calls.append(("GET", url, headers))
        return self.handler("GET", url, None, headers or {})

    def request(self, method, url, headers=None, **kwargs):
        self.calls.append((method, url, headers, kwargs))
        return self.handler(method, url, kwargs.get("data"), headers or {})


def test_pkce_pair_is_valid_s256():
    verifier, challenge = generate_pkce_pair()
    assert 43 <= len(verifier) <= 128
    expected = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).rstrip(b"=").decode("ascii")
    assert challenge == expected
    assert "=" not in challenge


def test_parse_client_secrets_json():
    good = json.dumps({"installed": {"client_id": "123.apps.googleusercontent.com", "client_secret": "sec"}})
    assert parse_client_secrets_json(good) == ("123.apps.googleusercontent.com", "sec")

    web = json.dumps({"web": {"client_id": "x", "client_secret": "y"}})
    with pytest.raises(DavError, match="Aplicación de escritorio"):
        parse_client_secrets_json(web)

    with pytest.raises(DavError, match="no es válido"):
        parse_client_secrets_json("{roto")

    with pytest.raises(DavError, match="client_id"):
        parse_client_secrets_json(json.dumps({"installed": {}}))


def test_default_oauth_client_from_env(monkeypatch):
    monkeypatch.delenv("CCACCESS_GOOGLE_CLIENT_ID", raising=False)
    monkeypatch.delenv("CCACCESS_GOOGLE_CLIENT_SECRET", raising=False)
    assert default_oauth_client() == ("", "")
    assert not has_default_oauth_client()

    monkeypatch.setenv("CCACCESS_GOOGLE_CLIENT_ID", "env-id")
    monkeypatch.setenv("CCACCESS_GOOGLE_CLIENT_SECRET", "env-sec")
    assert default_oauth_client() == ("env-id", "env-sec")
    assert has_default_oauth_client()


def test_authorize_interactive_loopback_pkce_and_state():
    seen_url = {}

    def fake_browser(url: str) -> bool:
        seen_url["url"] = url
        params = parse_qs(urlsplit(url).query)
        redirect = params["redirect_uri"][0]
        state = params["state"][0]

        def send_callbacks():
            # 1) Petición a ruta distinta (/favicon.ico) -> 404, no rompe la espera
            r0 = requests.get(redirect.replace("/callback", "/favicon.ico"), timeout=3)
            assert r0.status_code == 404
            # 2) state incorrecto -> 400, rechazado
            r1 = requests.get(f"{redirect}?code=malo&state=otro", timeout=3)
            assert r1.status_code == 400
            # 3) state correcto -> 200 y página accesible en español
            r2 = requests.get(f"{redirect}?code=codigo-ok&state={state}", timeout=3)
            assert r2.status_code == 200
            assert 'lang="es"' in r2.text and "Conexión completada" in r2.text

        threading.Thread(target=send_callbacks, daemon=True).start()
        return True

    def fake_http(method, url, data, headers):
        if "oauth2.googleapis.com/token" in url:
            assert data["code"] == "codigo-ok"
            assert data["client_id"] == "cid-1"
            assert data["client_secret"] == "sec-1"
            assert data["code_verifier"]
            return _Resp(200, {"access_token": "at-1", "refresh_token": "rt-1", "expires_in": 3600})
        if "userinfo" in url:
            assert headers["Authorization"] == "Bearer at-1"
            return _Resp(200, {"email": "ana@gmail.com"})
        raise AssertionError(f"URL inesperada: {url}")

    tokens = authorize_interactive(
        "cid-1",
        "sec-1",
        timeout=10,
        open_browser=fake_browser,
        session=_FakeSession(fake_http),
    )
    assert tokens.access_token == "at-1"
    assert tokens.refresh_token == "rt-1"
    assert tokens.email == "ana@gmail.com"
    q = parse_qs(urlsplit(seen_url["url"]).query)
    assert q["code_challenge_method"] == ["S256"]
    assert q["access_type"] == ["offline"]


def test_authorize_interactive_access_denied():
    def fake_browser(url: str) -> bool:
        params = parse_qs(urlsplit(url).query)
        redirect = params["redirect_uri"][0]
        state = params["state"][0]
        threading.Thread(
            target=lambda: requests.get(f"{redirect}?error=access_denied&state={state}", timeout=3),
            daemon=True,
        ).start()
        return True

    with pytest.raises(DavError, match="cancelada"):
        authorize_interactive("cid-1", timeout=5, open_browser=fake_browser)


def test_authorize_interactive_can_be_cancelled():
    cancel = threading.Event()

    def fake_browser(_url: str) -> bool:
        threading.Timer(0.15, cancel.set).start()
        return True

    with pytest.raises(DavError, match="cancelado"):
        authorize_interactive("cid-1", timeout=5, cancel_event=cancel, open_browser=fake_browser)


def test_google_auth_session_refreshes_on_expiry_and_401():
    rotated = []
    api_attempts = []
    refresh_count = [0]

    def fake_http(method, url, data, headers):
        if "oauth2.googleapis.com/token" in url:
            refresh_count[0] += 1
            n = refresh_count[0]
            body = {"access_token": f"tok-{n}", "expires_in": 3600}
            if n == 2:
                body["refresh_token"] = "rt-rotado"
            return _Resp(200, body)
        api_attempts.append(headers["Authorization"])
        if len(api_attempts) == 1:
            return _Resp(401, {"error": "unauthorized"})
        return _Resp(200, {"ok": True})

    auth = GoogleAuthSession("cid", "sec", "rt-inicial", on_refresh_token=rotated.append)
    auth.session = _FakeSession(fake_http)

    r = auth.request("GET", "https://example.googleapis.com/v1/test")
    assert r.status_code == 200
    assert api_attempts == ["Bearer tok-1", "Bearer tok-2"]
    assert auth.refresh_token == "rt-rotado"
    assert rotated == ["rt-rotado"]


def test_google_auth_session_invalid_grant_message():
    def fake_http(method, url, data, headers):
        return _Resp(400, {"error": "invalid_grant", "error_description": "Token has been expired or revoked."})

    auth = GoogleAuthSession("cid", "sec", "rt-caducado", expires_at=time.monotonic() - 10)
    auth.session = _FakeSession(fake_http)
    with pytest.raises(DavError, match="caducado o fue revocada"):
        auth.get_access_token()
