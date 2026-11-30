"""What an MCP client is told when a tool call fails."""

import errno
import http.client
import json
import logging
import os
import socket
import ssl
import subprocess
import sys
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httplib2  # type: ignore[import-untyped]
import httpx
import pytest
import requests
from google.auth.exceptions import RefreshError, TransportError
from google.oauth2.credentials import Credentials
from googleapiclient.errors import HttpError  # type: ignore[import-untyped]
from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client
from mcp.server.mcpserver.exceptions import ToolError
from pytest_mock import MockerFixture

from jb_gateway_mcp import server, token_lifecycle
from jb_gateway_mcp.adapters import enable_banking, google_calendar, google_drive, google_gmail
from jb_gateway_mcp.audit import AuditLogger
from jb_gateway_mcp.credentials import CredentialStore, TokenRecord
from jb_gateway_mcp.credentials_bank import (
    AppCredential,
    BankAccount,
    BankCredentialStore,
    BankSession,
    NeedsReconsentError,
)
from jb_gateway_mcp.policy import PolicyEngine
from jb_gateway_mcp.router import ToolRouter
from tests.test_server import WRAPPER_CASES

ADAPTERS = (google_gmail, google_calendar, google_drive, enable_banking)
ALL_TOOLS = [spec for module in ADAPTERS for spec in module.TOOLS]

SESSION = BankSession(
    institution="dnb",
    session_id="synthetic-session",
    accounts=(BankAccount(uid="synthetic-uid", masked_iban=None, name="", currency="NOK"),),
    valid_until=datetime.now(UTC) + timedelta(days=1),
)


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture(autouse=True)
def empty_keychain(mocker: MockerFixture) -> None:
    mocker.patch("keyring.get_password", return_value=None)


def use_router(
    mocker: MockerFixture,
    tmp_path: Path,
    granted: Iterable[str] = (),
    register: bool = True,
) -> None:
    allow = "".join(f"      - {{tool: {name}, scope: synthetic}}\n" for name in granted)
    policy_path = tmp_path / "policy.yaml"
    policy_path.write_text(
        f"callers:\n  {server.CALLER_ID}:\n    allow:\n{allow}" if allow else "callers: {}\n"
    )
    router = ToolRouter(PolicyEngine(policy_path), AuditLogger(tmp_path / "audit.jsonl"))
    if register:
        handlers: dict[str, Any] = {}
        for google in (google_gmail, google_calendar, google_drive):
            handlers |= google.get_handlers(CredentialStore())
        handlers |= enable_banking.get_handlers(BankCredentialStore())
        for spec in ALL_TOOLS:
            router.register(spec.name, spec.scope, handlers[spec.name])
    mocker.patch.object(server, "router", router)


async def error_text(tool: str, arguments: dict[str, Any]) -> str:
    with pytest.raises(ToolError) as excinfo:
        await server.mcp.call_tool(tool, arguments)
    return str(excinfo.value)


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("tool", "arguments"),
    [(case[1], case[2]) for case in WRAPPER_CASES],
    ids=[case[1] for case in WRAPPER_CASES],
)
async def test_policy_denial_keeps_reason(
    tool: str, arguments: dict[str, Any], mocker: MockerFixture, tmp_path: Path
) -> None:
    use_router(mocker, tmp_path)

    assert await error_text(tool, arguments) == (
        f"Error executing tool {tool}: no grant for caller {server.CALLER_ID} on tool {tool}"
    )


@pytest.mark.anyio
async def test_unregistered_tool_keeps_text(mocker: MockerFixture, tmp_path: Path) -> None:
    use_router(mocker, tmp_path, granted=["drive.read_file"], register=False)

    text = await error_text("drive.read_file", {"account": "me@example.com", "file_id": "f1"})

    assert text == (
        "Error executing tool drive.read_file: "
        "tool 'drive.read_file' is granted by policy but has no registered handler"
    )


EMAIL = {"account": "me@example.com", "to": "b@example.com", "subject": "hi", "body": "text"}
EVENT = {
    "account": "me@example.com",
    "calendar_id": "primary",
    "summary": "s",
    "start_iso": "2026-08-01T10:00:00+00:00",
    "end_iso": "2026-08-01T11:00:00+00:00",
}


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("tool", "arguments", "message"),
    [
        ("gmail.send_message", EMAIL | {"to": " "}, "'to' must be a non-empty string"),
        ("gmail.send_message", EMAIL | {"subject": ""}, "'subject' must be a non-empty string"),
        ("gmail.send_message", EMAIL | {"body": ""}, "'body' must be a non-empty string"),
        ("calendar.create_event", EVENT | {"summary": ""}, "'summary' must be a non-empty string"),
        (
            "calendar.create_event",
            EVENT | {"start_iso": "soon"},
            "start_iso/end_iso must be ISO-8601 datetimes: Invalid isoformat string: 'soon'",
        ),
        (
            "bank.get_balance",
            {"institution": "dnb", "account_uid": "other-uid"},
            "account_uid 'other-uid' is not part of the 'dnb' consent",
        ),
    ],
)
async def test_input_check_keeps_text(
    tool: str,
    arguments: dict[str, Any],
    message: str,
    mocker: MockerFixture,
    tmp_path: Path,
) -> None:
    use_router(mocker, tmp_path, granted=[tool])
    mocker.patch.object(BankCredentialStore, "get_valid_session", return_value=SESSION)

    assert await error_text(tool, arguments) == f"Error executing tool {tool}: {message}"


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("tool", "arguments", "message"),
    [
        (
            "drive.read_file",
            {"account": "me@example.com", "file_id": "f1"},
            "no credential stored for provider='google' account='me@example.com'",
        ),
        (
            "bank.list_accounts",
            {"institution": "dnb"},
            "no bank consent stored for institution='dnb'; "
            "run: uv run onboard-bank --institution dnb",
        ),
    ],
)
async def test_missing_credential_keeps_text(
    tool: str,
    arguments: dict[str, Any],
    message: str,
    mocker: MockerFixture,
    tmp_path: Path,
) -> None:
    use_router(mocker, tmp_path, granted=[tool])

    assert await error_text(tool, arguments) == f"Error executing tool {tool}: {message}"


@pytest.mark.anyio
@pytest.mark.parametrize(
    "error_type",
    [
        NeedsReconsentError,
        token_lifecycle.NeedsReconsentError,
        token_lifecycle.TokenRefreshError,
    ],
)
async def test_consent_and_refresh_errors_keep_text(
    error_type: type[Exception], mocker: MockerFixture
) -> None:
    mocker.patch.object(server.router, "handle", side_effect=error_type("synthetic reason"))

    text = await error_text("bank.list_accounts", {"institution": "dnb"})

    assert text == "Error executing tool bank.list_accounts: synthetic reason"


BALANCE = {"institution": "dnb", "account_uid": "synthetic-uid"}
DRIVE_FILE = {"account": "me@example.com", "file_id": "synthetic-file-id"}
BANK_URL = "https://api.enablebanking.com/accounts/synthetic-uid/balances"
GOOGLE_URL = "https://www.googleapis.com/drive/v3/files/synthetic-file-id"
SENSITIVE = ("https://", "synthetic-uid", "synthetic-file-id", "synthetic-jwt", "me@example.com")


def use_bank(mocker: MockerFixture, tmp_path: Path) -> None:
    use_router(mocker, tmp_path, granted=["bank.get_balance"])
    mocker.patch.object(BankCredentialStore, "get_valid_session", return_value=SESSION)
    mocker.patch.object(
        BankCredentialStore,
        "get_app_credential",
        return_value=AppCredential(application_id="synthetic-app", private_key_pem="unused"),
    )
    mocker.patch.object(enable_banking, "mint_jwt", return_value="synthetic-jwt")


def use_google(mocker: MockerFixture, tmp_path: Path, expires_in: timedelta) -> None:
    use_router(mocker, tmp_path, granted=["drive.read_file"])
    record = TokenRecord(
        provider="google",
        account="me@example.com",
        access_token="synthetic-access",
        refresh_token="synthetic-refresh",
        expires_at=datetime.now(UTC) + expires_in,
        client_id="synthetic-client",
        client_secret="synthetic-secret",
        token_uri="https://oauth2.googleapis.com/token",
    )
    mocker.patch.object(CredentialStore, "get_token", return_value=record)


def bank_responds(mocker: MockerFixture, status: int, body: bytes = b"") -> None:
    mocker.patch(
        "jb_gateway_mcp.adapters.enable_banking.httpx.get",
        return_value=httpx.Response(status, content=body, request=httpx.Request("GET", BANK_URL)),
    )


def google_responds(mocker: MockerFixture, status: int, reason: str, body: bytes) -> None:
    response = httplib2.Response({"status": status})
    response.reason = reason
    mocker.patch.object(httplib2.Http, "request", return_value=(response, body))


def upstream_log(caplog: pytest.LogCaptureFixture) -> str:
    records = [r for r in caplog.records if r.name == server.__name__]
    assert len(records) == 1
    record = records[0]
    assert record.levelno == logging.WARNING
    assert not record.exc_info
    return record.getMessage()


@pytest.mark.anyio
async def test_bank_http_error_shows_status_only(mocker: MockerFixture, tmp_path: Path) -> None:
    use_bank(mocker, tmp_path)
    bank_responds(mocker, 429)

    text = await error_text("bank.get_balance", BALANCE)

    assert text == "Error executing tool bank.get_balance: bank API returned HTTP 429"


@pytest.mark.anyio
async def test_google_http_error_shows_status_only(mocker: MockerFixture, tmp_path: Path) -> None:
    use_router(mocker, tmp_path, granted=["drive.read_file"])
    client = mocker.patch.object(google_drive, "build_google_client").return_value
    client.files.return_value.get.return_value.execute.side_effect = HttpError(
        httplib2.Response({"status": 403}),
        b'{"error": {"message": "synthetic detail"}}',
        uri=GOOGLE_URL,
    )

    text = await error_text("drive.read_file", DRIVE_FILE)

    assert text == "Error executing tool drive.read_file: Google API returned HTTP 403"


@pytest.mark.anyio
async def test_google_401_shows_status_and_is_logged(
    mocker: MockerFixture, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    use_google(mocker, tmp_path, expires_in=timedelta(hours=1))
    google_responds(mocker, 401, "Unauthorized", b"{}")

    text = await error_text("drive.read_file", DRIVE_FILE)

    assert text == "Error executing tool drive.read_file: Google API returned HTTP 401"
    assert upstream_log(caplog) == "drive.read_file: upstream HTTP 401: Unauthorized"


@pytest.mark.anyio
@pytest.mark.parametrize(
    "error",
    [
        httpx.ConnectError(BANK_URL),
        httpx.ConnectTimeout(BANK_URL),
        httpx.ReadTimeout(BANK_URL),
        httpx.RemoteProtocolError(BANK_URL),
    ],
    ids=lambda error: type(error).__name__,
)
async def test_bank_network_error(
    error: Exception, mocker: MockerFixture, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    use_bank(mocker, tmp_path)
    mocker.patch.object(httpx.HTTPTransport, "handle_request", side_effect=error)

    text = await error_text("bank.get_balance", BALANCE)

    assert text == "Error executing tool bank.get_balance: bank API could not be reached"
    assert upstream_log(caplog) == (
        f"bank.get_balance: upstream unreachable: {type(error).__name__}"
    )


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("target", "error", "raised"),
    [
        ("socket.getaddrinfo", socket.gaierror(socket.EAI_NONAME, "x"), "ServerNotFoundError"),
        ("socket.socket.connect", ConnectionRefusedError(), "ConnectionRefusedError"),
        ("socket.socket.connect", TimeoutError(), "TimeoutError"),
        ("socket.socket.connect", OSError(errno.ENETUNREACH, "x"), "OSError"),
        ("socket.socket.connect", OSError(errno.EHOSTUNREACH, "x"), "OSError"),
        ("socket.socket.connect", OSError(errno.EADDRNOTAVAIL, "x"), "OSError"),
        ("socket.socket.connect", OSError(errno.ENETDOWN, "x"), "OSError"),
        ("socket.socket.connect", OSError(errno.EHOSTDOWN, "x"), "OSError"),
        ("ssl.SSLContext.wrap_socket", ssl.SSLCertVerificationError(), "SSLCertVerificationError"),
        ("httplib2.Http.request", http.client.IncompleteRead(b""), "IncompleteRead"),
        ("httplib2.Http.request", TransportError(GOOGLE_URL), "TransportError"),  # type: ignore[no-untyped-call]
    ],
)
async def test_google_network_error(
    target: str,
    error: Exception,
    raised: str,
    mocker: MockerFixture,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for name in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY"):
        monkeypatch.delenv(name, raising=False)
    use_google(mocker, tmp_path, expires_in=timedelta(hours=1))
    if target != "socket.getaddrinfo":
        address = (socket.AF_INET, socket.SOCK_STREAM, 0, "", ("192.0.2.1", 443))
        mocker.patch("socket.getaddrinfo", return_value=[address])
    if target == "ssl.SSLContext.wrap_socket":
        mocker.patch("socket.socket.connect")
    mocker.patch(target, side_effect=error)

    text = await error_text("drive.read_file", DRIVE_FILE)

    assert text == "Error executing tool drive.read_file: Google API could not be reached"
    assert upstream_log(caplog) == f"drive.read_file: upstream unreachable: {raised}"


@pytest.mark.anyio
@pytest.mark.parametrize(
    "error",
    [requests.exceptions.ConnectionError(), requests.exceptions.ReadTimeout()],
    ids=lambda error: type(error).__name__,
)
async def test_google_unreachable_during_token_refresh(
    error: Exception, mocker: MockerFixture, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    use_google(mocker, tmp_path, expires_in=timedelta(hours=-1))
    mocker.patch.object(requests.Session, "request", side_effect=error)

    text = await error_text("drive.read_file", DRIVE_FILE)

    assert text == "Error executing tool drive.read_file: Google API could not be reached"
    assert upstream_log(caplog) == "drive.read_file: upstream unreachable: TransportError"


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("body", "reason"),
    [
        (
            json.dumps(
                {
                    "message": "no access to synthetic-uid",
                    "code": 403,
                    "error": "ACCESS_DENIED",
                    "detail": BANK_URL,
                }
            ).encode(),
            "Forbidden ACCESS_DENIED",
        ),
        (b'{"error": "see https://example.test/synthetic-uid"}', "Forbidden"),
        (b"<html>synthetic-uid</html>", "Forbidden"),
        (b'["synthetic-uid"]', "Forbidden"),
        (b"", "Forbidden"),
    ],
)
async def test_bank_http_error_logs_status_and_reason(
    body: bytes,
    reason: str,
    mocker: MockerFixture,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    use_bank(mocker, tmp_path)
    bank_responds(mocker, 403, body)

    await error_text("bank.get_balance", BALANCE)

    logged = upstream_log(caplog)
    assert logged == f"bank.get_balance: upstream HTTP 403: {reason}"
    assert not any(value in logged for value in SENSITIVE)


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("error", "reason"),
    [
        (
            {
                "message": "File not found: synthetic-file-id.",
                "errors": [{"reason": "notFound", "message": "synthetic-file-id"}],
                "status": "NOT_FOUND",
                "details": [{"reason": "SYNTHETIC_DETAIL", "metadata": {"uri": GOOGLE_URL}}],
            },
            "Not Found NOT_FOUND notFound SYNTHETIC_DETAIL",
        ),
        ({"message": "me@example.com", "errors": [{"reason": GOOGLE_URL}]}, "Not Found"),
        ("synthetic-file-id is missing", "Not Found"),
        ({"errors": 1}, "Not Found"),
    ],
)
async def test_google_http_error_logs_status_and_reason(
    error: object,
    reason: str,
    mocker: MockerFixture,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    use_google(mocker, tmp_path, expires_in=timedelta(hours=1))
    google_responds(mocker, 404, "Not Found", json.dumps({"error": error}).encode())

    await error_text("drive.read_file", DRIVE_FILE)

    logged = upstream_log(caplog)
    assert logged == f"drive.read_file: upstream HTTP 404: {reason}"
    assert not any(value in logged for value in SENSITIVE)


@pytest.mark.anyio
@pytest.mark.parametrize(
    "value",
    [
        "synthetic@example",
        "synthetic-uid",
        "12345678",
        "synthetic.account.id",
        "acc123",
        "synthetic uid",
        "A" * 65,
    ],
)
async def test_id_like_error_code_is_not_logged(
    value: str, mocker: MockerFixture, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    use_bank(mocker, tmp_path)
    bank_responds(mocker, 403, json.dumps({"error": value}).encode())

    await error_text("bank.get_balance", BALANCE)

    assert upstream_log(caplog) == "bank.get_balance: upstream HTTP 403: Forbidden"


@pytest.mark.anyio
@pytest.mark.parametrize(
    "code", ["PAYMENT_SUBMISSION_NOT_SUPPORTED", "userRateLimitExceeded", "A" * 64]
)
async def test_error_code_is_logged(
    code: str, mocker: MockerFixture, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    use_bank(mocker, tmp_path)
    bank_responds(mocker, 403, json.dumps({"error": code}).encode())

    await error_text("bank.get_balance", BALANCE)

    assert upstream_log(caplog) == f"bank.get_balance: upstream HTTP 403: Forbidden {code}"


@pytest.mark.anyio
@pytest.mark.parametrize(("status", "phrase"), [(403, "Forbidden "), (599, "")])
async def test_bank_reason_phrase_is_not_logged(
    status: int,
    phrase: str,
    mocker: MockerFixture,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    use_bank(mocker, tmp_path)
    response = httpx.Response(
        status,
        content=b'{"error": "ACCESS_DENIED"}',
        request=httpx.Request("GET", BANK_URL),
        extensions={"reason_phrase": b"no access to synthetic-uid"},
    )
    mocker.patch("jb_gateway_mcp.adapters.enable_banking.httpx.get", return_value=response)

    await error_text("bank.get_balance", BALANCE)

    assert upstream_log(caplog) == (
        f"bank.get_balance: upstream HTTP {status}: {phrase}ACCESS_DENIED"
    )


@pytest.mark.anyio
async def test_google_reason_phrase_is_not_logged(
    mocker: MockerFixture, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    use_google(mocker, tmp_path, expires_in=timedelta(hours=1))
    google_responds(mocker, 404, "synthetic-file-id not found", b"{}")

    await error_text("drive.read_file", DRIVE_FILE)

    assert upstream_log(caplog) == "drive.read_file: upstream HTTP 404: Not Found"


@pytest.mark.anyio
async def test_logged_reason_is_capped(
    mocker: MockerFixture, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    use_google(mocker, tmp_path, expires_in=timedelta(hours=1))
    errors = [{"reason": letter * 64} for letter in "ABCDE"]
    body = json.dumps({"error": {"errors": errors}}).encode()
    google_responds(mocker, 500, "Internal Server Error", body)

    await error_text("drive.read_file", DRIVE_FILE)

    reason = upstream_log(caplog).removeprefix("drive.read_file: upstream HTTP 500: ")
    assert reason.startswith("Internal Server Error AAA")
    assert len(reason) == 200


@pytest.mark.anyio
@pytest.mark.parametrize(
    "body",
    [
        b'{"error": {"errors": [{"reason": "synthetic-file-id"}]}}',
        b"<html>synthetic-file-id</html>",
    ],
    ids=["reason", "invalid-json"],
)
async def test_google_library_does_not_log_403(
    body: bytes, mocker: MockerFixture, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    use_google(mocker, tmp_path, expires_in=timedelta(hours=1))
    google_responds(mocker, 403, "Forbidden", body)

    await error_text("drive.read_file", DRIVE_FILE)

    assert [record.name for record in caplog.records] == [server.__name__]
    assert "synthetic-file-id" not in caplog.text


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("refresh_error", "raised", "cause"),
    [
        (
            RefreshError("invalid_grant: synthetic detail"),  # type: ignore[no-untyped-call]
            "NeedsReconsentError",
            "RefreshError",
        ),
        (
            RefreshError("synthetic detail"),  # type: ignore[no-untyped-call]
            "TokenRefreshError",
            "RefreshError",
        ),
        (None, "TokenRefreshError", "none"),
    ],
)
async def test_token_refresh_failure_is_logged(
    refresh_error: Exception | None,
    raised: str,
    cause: str,
    mocker: MockerFixture,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    use_google(mocker, tmp_path, expires_in=timedelta(hours=-1))
    mocker.patch.object(Credentials, "refresh", side_effect=refresh_error)

    text = await error_text("drive.read_file", DRIVE_FILE)

    assert "account='me@example.com'" in text
    assert upstream_log(caplog) == (
        f"drive.read_file: token refresh failed: {raised} (cause: {cause})"
    )


def test_upstream_warnings_go_to_stderr() -> None:
    script = """
import asyncio, httpx
from jb_gateway_mcp import server

def fail(*args):
    raise httpx.ConnectError("https://example.test/synthetic-uid")

server.router.handle = fail
try:
    asyncio.run(server.mcp.call_tool("bank.list_accounts", {"institution": "dnb"}))
except Exception:
    pass
"""
    # rich wraps log lines at the terminal width.
    env = os.environ | {"COLUMNS": "200"}
    result = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True, check=True, env=env
    )

    assert result.stdout == ""
    stderr = " ".join(result.stderr.split())
    assert "bank.list_accounts: upstream unreachable: ConnectError" in stderr
    assert "synthetic-uid" not in stderr


@pytest.mark.anyio
async def test_handled_error_is_not_logged_at_info(tmp_path: Path) -> None:
    policy_path = tmp_path / "policy.yaml"
    policy_path.write_text(
        "callers:\n  local:\n    allow:\n      - {tool: gmail.list_messages, scope: synthetic}\n"
    )
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "jb_gateway_mcp.server"],
        env={
            "JB_GATEWAY_AUDIT_LOG": str(tmp_path / "audit.jsonl"),
            "JB_GATEWAY_POLICY_FILE": str(policy_path),
            "PYTHON_KEYRING_BACKEND": "keyring.backends.null.Keyring",
        },
    )
    stderr_path = tmp_path / "stderr.log"
    with stderr_path.open("w") as errlog:
        async with (
            stdio_client(params, errlog=errlog) as (read, write),
            ClientSession(read, write) as session,
        ):
            await session.initialize()
            result = await session.call_tool(
                "gmail.list_messages", {"account": "synthetic@example.com"}
            )

    assert "synthetic@example.com" in result.content[0].text  # type: ignore[union-attr]
    assert "synthetic@example.com" not in stderr_path.read_text()


WRITE_TOOLS = ("gmail.send_message", "calendar.create_event")


@pytest.mark.anyio
@pytest.mark.parametrize(
    "error",
    [ConnectionError(), TimeoutError(), OSError(errno.ENETUNREACH, "x"), ssl.SSLError()],
    ids=lambda error: type(error).__name__,
)
@pytest.mark.parametrize(
    ("tool", "arguments"),
    [(case[1], case[2]) for case in WRAPPER_CASES],
    ids=[case[1] for case in WRAPPER_CASES],
)
async def test_network_error_message_depends_on_tool(
    tool: str,
    arguments: dict[str, Any],
    error: Exception,
    mocker: MockerFixture,
    caplog: pytest.LogCaptureFixture,
) -> None:
    mocker.patch.object(server.router, "handle", side_effect=error)

    text = await error_text(tool, arguments)

    if tool.startswith("bank."):
        assert text == f"Error executing tool {tool}"
        assert not [r for r in caplog.records if r.name == server.__name__]
        return
    expected = f"Error executing tool {tool}: Google API could not be reached"
    if tool in WRITE_TOOLS:
        expected += "; the action may have gone through, so check before retrying"
    assert text == expected
    assert upstream_log(caplog) == f"{tool}: upstream unreachable: {type(error).__name__}"


@pytest.mark.anyio
async def test_audit_log_failure_is_generic(mocker: MockerFixture, tmp_path: Path) -> None:
    (tmp_path / "audit.jsonl").mkdir()
    use_router(mocker, tmp_path)

    text = await error_text("bank.list_accounts", {"institution": "dnb"})

    assert text == "Error executing tool bank.list_accounts"


@pytest.mark.anyio
@pytest.mark.parametrize(
    "error_type",
    [RuntimeError, ValueError, PermissionError, LookupError, KeyError, OSError, FileNotFoundError],
)
async def test_unexpected_error_is_generic(
    error_type: type[Exception], mocker: MockerFixture
) -> None:
    mocker.patch.object(
        server.router, "handle", side_effect=error_type("synthetic internal detail")
    )

    text = await error_text("bank.list_accounts", {"institution": "dnb"})

    assert text == "Error executing tool bank.list_accounts"
