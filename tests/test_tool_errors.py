"""What an MCP client is told when a tool call fails."""

from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httplib2  # type: ignore[import-untyped]
import httpx
import pytest
from googleapiclient.errors import HttpError  # type: ignore[import-untyped]
from mcp.server.mcpserver.exceptions import ToolError
from pytest_mock import MockerFixture

from jb_gateway_mcp import server, token_lifecycle
from jb_gateway_mcp.adapters import enable_banking, google_calendar, google_drive, google_gmail
from jb_gateway_mcp.audit import AuditLogger
from jb_gateway_mcp.credentials import CredentialStore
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


@pytest.mark.anyio
async def test_bank_http_error_shows_status_only(mocker: MockerFixture, tmp_path: Path) -> None:
    use_router(mocker, tmp_path, granted=["bank.get_balance"])
    mocker.patch.object(BankCredentialStore, "get_valid_session", return_value=SESSION)
    mocker.patch.object(
        BankCredentialStore,
        "get_app_credential",
        return_value=AppCredential(application_id="synthetic-app", private_key_pem="unused"),
    )
    mocker.patch.object(enable_banking, "mint_jwt", return_value="synthetic-jwt")
    url = "https://api.enablebanking.com/accounts/synthetic-uid/balances"
    mocker.patch(
        "jb_gateway_mcp.adapters.enable_banking.httpx.get",
        return_value=httpx.Response(429, request=httpx.Request("GET", url)),
    )

    text = await error_text(
        "bank.get_balance", {"institution": "dnb", "account_uid": "synthetic-uid"}
    )

    assert text == "Error executing tool bank.get_balance: bank API returned HTTP 429"


@pytest.mark.anyio
async def test_google_http_error_shows_status_only(mocker: MockerFixture, tmp_path: Path) -> None:
    use_router(mocker, tmp_path, granted=["drive.read_file"])
    client = mocker.patch.object(google_drive, "build_google_client").return_value
    client.files.return_value.get.return_value.execute.side_effect = HttpError(
        httplib2.Response({"status": 403}),
        b'{"error": {"message": "synthetic detail"}}',
        uri="https://www.googleapis.com/drive/v3/files/synthetic-file-id",
    )

    text = await error_text(
        "drive.read_file", {"account": "me@example.com", "file_id": "synthetic-file-id"}
    )

    assert text == "Error executing tool drive.read_file: Google API returned HTTP 403"


@pytest.mark.anyio
@pytest.mark.parametrize(
    "error_type", [RuntimeError, ValueError, PermissionError, LookupError, KeyError]
)
async def test_unexpected_error_is_generic(
    error_type: type[Exception], mocker: MockerFixture
) -> None:
    mocker.patch.object(
        server.router, "handle", side_effect=error_type("synthetic internal detail")
    )

    text = await error_text("bank.list_accounts", {"institution": "dnb"})

    assert text == "Error executing tool bank.list_accounts"
