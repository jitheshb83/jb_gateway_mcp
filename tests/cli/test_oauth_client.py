"""Runs `onboard-google` through the real google-auth-oauthlib/oauthlib stack,
faking only the browser, the redirect listener and the HTTP transport."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlencode, urlsplit

import requests
from pytest_mock import MockerFixture

from jb_gateway_mcp.cli.onboard_google import _DEFAULT_SCOPES, main
from jb_gateway_mcp.credentials import TokenRecord

AUTH_URI = "https://accounts.example.test/o/oauth2/auth"
TOKEN_URI = "https://oauth2.example.test/token"


def test_login_flow_exchanges_code(tmp_path: Path, mocker: MockerFixture) -> None:
    secrets_path = tmp_path / "client_secret.json"
    secrets_path.write_text(
        json.dumps(
            {
                "installed": {
                    "client_id": "synthetic-client-id",
                    "client_secret": "synthetic-client-secret",
                    "auth_uri": AUTH_URI,
                    "token_uri": TOKEN_URI,
                    "redirect_uris": ["http://localhost"],
                }
            }
        )
    )

    browser = mocker.patch("google_auth_oauthlib.flow.webbrowser.get").return_value

    def make_server(host: str, port: int, app: Callable[..., Any], **_: object) -> Any:
        def redirect_back() -> None:
            auth_url = browser.open.call_args.args[0]
            state = parse_qs(urlsplit(auth_url).query)["state"][0]
            environ = {
                "wsgi.url_scheme": "http",
                "HTTP_HOST": f"{host}:{port}",
                "PATH_INFO": "/",
                "QUERY_STRING": urlencode({"state": state, "code": "synthetic-code"}),
            }
            app(environ, lambda *args: None)

        server = mocker.Mock(server_port=port)
        server.handle_request.side_effect = redirect_back
        return server

    mocker.patch(
        "google_auth_oauthlib.flow.wsgiref.simple_server.make_server", side_effect=make_server
    )

    def send(request: requests.PreparedRequest, **_: object) -> requests.Response:
        response = requests.Response()
        response.status_code = 200
        response.headers["Content-Type"] = "application/json"
        response._content = json.dumps(
            {
                "access_token": "synthetic-access-token",
                "refresh_token": "synthetic-refresh-token",
                "expires_in": 3600,
                "token_type": "Bearer",
                "scope": " ".join(_DEFAULT_SCOPES),
            }
        ).encode()
        response.request = request
        return response

    transport = mocker.patch("requests.adapters.HTTPAdapter.send", side_effect=send)
    put_token = mocker.patch("jb_gateway_mcp.cli.onboard_google.CredentialStore.put_token")
    mocker.patch(
        "sys.argv",
        ["onboard-google", "--account", "me@example.com", "--client-secrets", str(secrets_path)],
    )

    main()

    auth_url = browser.open.call_args.args[0]
    auth_query = parse_qs(urlsplit(auth_url).query)
    assert auth_url.startswith(f"{AUTH_URI}?")
    assert auth_query["scope"] == [" ".join(_DEFAULT_SCOPES)]
    assert auth_query["code_challenge_method"] == ["S256"]

    transport.assert_called_once()
    token_request = transport.call_args.args[0]
    assert token_request.url == TOKEN_URI
    body = parse_qs(str(token_request.body))
    assert body["grant_type"] == ["authorization_code"]
    assert body["code"] == ["synthetic-code"]
    assert body["code_verifier"]

    (record,) = put_token.call_args.args
    assert isinstance(record, TokenRecord)
    assert record.access_token == "synthetic-access-token"
    assert record.refresh_token == "synthetic-refresh-token"
    assert record.client_id == "synthetic-client-id"
    assert record.token_uri == TOKEN_URI
