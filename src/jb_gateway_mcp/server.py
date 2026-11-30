import errno
import http.client
import json
import logging
import os
import re
import socket
import ssl
from pathlib import Path
from typing import Any, cast

import httplib2  # type: ignore[import-untyped]
import httpx
from google.auth.exceptions import RefreshError, TransportError
from googleapiclient.errors import HttpError  # type: ignore[import-untyped]
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from jb_gateway_mcp import token_lifecycle
from jb_gateway_mcp.adapters import enable_banking, google_calendar, google_drive, google_gmail
from jb_gateway_mcp.audit import AuditLogger
from jb_gateway_mcp.credentials import CredentialStore
from jb_gateway_mcp.credentials_bank import BankCredentialStore
from jb_gateway_mcp.errors import ClientSafeError
from jb_gateway_mcp.policy import PolicyEngine
from jb_gateway_mcp.router import ToolRouter

logger = logging.getLogger(__name__)

# At INFO, mcp logs each ToolError and httpx each request URL: account emails and ids.
mcp = MCPServer("jb-gateway-mcp", log_level="WARNING")
# Its warnings repeat Google's 403 reason or whole response body.
logging.getLogger("googleapiclient.http").setLevel(logging.ERROR)

_REASON_MAX_CHARS = 200
# Upstream free text can echo ids and queries, so only code-shaped values are logged.
_ERROR_CODE = re.compile(r"[A-Za-z_]{1,64}")
_GOOGLE_NETWORK_ERRORS = (
    TransportError,
    httplib2.ServerNotFoundError,
    http.client.HTTPException,
    ConnectionError,
    TimeoutError,
    socket.gaierror,
    ssl.SSLError,
)
# These raise a bare OSError; any other errno may be a local file error.
_NETWORK_ERRNOS = {
    errno.EADDRNOTAVAIL,
    errno.EHOSTDOWN,
    errno.EHOSTUNREACH,
    errno.ENETDOWN,
    errno.ENETUNREACH,
}
_GOOGLE_TOOLS = {
    spec.name for module in (google_gmail, google_calendar, google_drive) for spec in module.TOOLS
}
# A network failure on these may follow a request that already took effect.
_WRITE_TOOLS = {"gmail.send_message", "calendar.create_event"}
_REFRESH_ERRORS = (token_lifecycle.NeedsReconsentError, token_lifecycle.TokenRefreshError)

# stdio v1 caller identity: the OS process boundary is the trust boundary, so a
# stable string set by whoever launches this process is enough for policy/audit
# (see DESIGN.md section 7). Read once at startup, used for every tool call.
CALLER_ID = os.environ.get("JB_GATEWAY_CALLER_ID", "local")

_policy_path = Path(
    os.environ.get("JB_GATEWAY_POLICY_FILE", str(Path.home() / ".jb_gateway_mcp" / "policy.yaml"))
)
_audit_path = Path(
    os.environ.get("JB_GATEWAY_AUDIT_LOG", str(Path.home() / ".jb_gateway_mcp" / "audit.jsonl"))
)
_audit_path.parent.mkdir(parents=True, exist_ok=True)

credential_store = CredentialStore()
bank_credential_store = BankCredentialStore()
policy = PolicyEngine(_policy_path)
audit = AuditLogger(_audit_path)
router = ToolRouter(policy, audit)

for _module in (google_gmail, google_calendar, google_drive):
    _handlers = _module.get_handlers(credential_store)
    for _spec in _module.TOOLS:
        router.register(_spec.name, _spec.scope, _handlers[_spec.name], _spec.cache_ttl_seconds)

_bank_handlers = enable_banking.get_handlers(bank_credential_store)
for _spec in enable_banking.TOOLS:
    router.register(_spec.name, _spec.scope, _bank_handlers[_spec.name], _spec.cache_ttl_seconds)


def _error_codes(values: list[Any]) -> list[str]:
    codes = (v for v in values if isinstance(v, str) and _ERROR_CODE.fullmatch(v))
    return list(dict.fromkeys(codes))


def _bank_codes(response: httpx.Response) -> list[str]:
    # ErrorResponse in https://enablebanking.com/docs/api/reference/: `error` is an
    # enum, while `message` and `detail` are free text.
    try:
        code = response.json()["error"]
    except (ValueError, KeyError, TypeError):
        code = None
    return _error_codes([code])


def _google_codes(exc: HttpError) -> list[str]:
    try:
        error = json.loads(exc.content)["error"]
        items = [*error.get("errors", []), *error.get("details", [])]
        values = [error.get("status"), *(item.get("reason") for item in items)]
    except (ValueError, KeyError, TypeError, AttributeError):
        values = []
    return _error_codes(values)


def _http_failure(tool_name: str, api: str, status: int, codes: list[str]) -> ToolError:
    # The upstream reason phrase is free text, so the standard one is logged.
    reason = " ".join(filter(None, [http.client.responses.get(status), *codes]))
    logger.warning("%s: upstream HTTP %s: %s", tool_name, status, reason[:_REASON_MAX_CHARS])
    return ToolError(f"{api} API returned HTTP {status}")


def _network_failure(tool_name: str, api: str, exc: Exception) -> ToolError:
    logger.warning("%s: upstream unreachable: %s", tool_name, type(exc).__name__)
    message = f"{api} API could not be reached"
    if tool_name in _WRITE_TOOLS:
        message += "; the action may have gone through, so check before retrying"
    return ToolError(message)


def _dispatch(tool_name: str, params: dict[str, Any]) -> Any:
    # mcp withholds the text of any other exception. Upstream failures get fixed
    # messages because their text carries the URL, including account and file ids.
    try:
        return router.handle(CALLER_ID, tool_name, params)
    except ClientSafeError as exc:
        if isinstance(exc, _REFRESH_ERRORS):
            # Messages carry the account, so only class names are logged.
            cause = type(exc.__cause__).__name__ if exc.__cause__ else "none"
            logger.warning(
                "%s: token refresh failed: %s (cause: %s)", tool_name, type(exc).__name__, cause
            )
        raise ToolError(str(exc)) from exc
    except httpx.HTTPStatusError as exc:
        response = exc.response
        raise _http_failure(tool_name, "bank", response.status_code, _bank_codes(response)) from exc
    except HttpError as exc:
        raise _http_failure(tool_name, "Google", exc.status_code, _google_codes(exc)) from exc
    except RefreshError as exc:
        # The API client holds only an access token, so its 401 surfaces as a failed
        # refresh. token_lifecycle wraps the RefreshError of a real refresh.
        raise _http_failure(tool_name, "Google", 401, []) from exc
    except httpx.RequestError as exc:
        raise _network_failure(tool_name, "bank", exc) from exc
    except _GOOGLE_NETWORK_ERRORS as exc:
        if tool_name not in _GOOGLE_TOOLS:
            raise
        raise _network_failure(tool_name, "Google", exc) from exc
    except OSError as exc:
        if tool_name not in _GOOGLE_TOOLS or exc.errno not in _NETWORK_ERRNOS:
            raise
        raise _network_failure(tool_name, "Google", exc) from exc


@mcp.tool()
def ping() -> str:
    """Smoke-test tool confirming the gateway process is reachable."""
    return "pong"


@mcp.tool(name="gmail.list_messages")
def gmail_list_messages(account: str, query: str = "") -> list[dict[str, Any]]:
    """List Gmail messages for an account, optionally filtered by query."""
    params = {"account": account, "query": query}
    return cast(list[dict[str, Any]], _dispatch("gmail.list_messages", params))


@mcp.tool(name="gmail.read_message")
def gmail_read_message(account: str, message_id: str) -> dict[str, Any]:
    """Read a single Gmail message's subject/from/snippet/body."""
    params = {"account": account, "message_id": message_id}
    return cast(dict[str, Any], _dispatch("gmail.read_message", params))


@mcp.tool(name="gmail.send_message")
def gmail_send_message(account: str, to: str, subject: str, body: str) -> dict[str, Any]:
    """Send an email from an account."""
    params = {"account": account, "to": to, "subject": subject, "body": body}
    return cast(dict[str, Any], _dispatch("gmail.send_message", params))


@mcp.tool(name="calendar.list_events")
def calendar_list_events(
    account: str, calendar_id: str = "primary", max_results: int = 10
) -> list[dict[str, Any]]:
    """List upcoming events on a calendar."""
    params = {"account": account, "calendar_id": calendar_id, "max_results": max_results}
    return cast(list[dict[str, Any]], _dispatch("calendar.list_events", params))


@mcp.tool(name="calendar.create_event")
def calendar_create_event(
    account: str, calendar_id: str, summary: str, start_iso: str, end_iso: str
) -> dict[str, Any]:
    """Create a new calendar event."""
    params = {
        "account": account,
        "calendar_id": calendar_id,
        "summary": summary,
        "start_iso": start_iso,
        "end_iso": end_iso,
    }
    return cast(dict[str, Any], _dispatch("calendar.create_event", params))


@mcp.tool(name="drive.list_files")
def drive_list_files(account: str, query: str = "", page_size: int = 20) -> list[dict[str, Any]]:
    """List Drive files matching a query."""
    params = {"account": account, "query": query, "page_size": page_size}
    return cast(list[dict[str, Any]], _dispatch("drive.list_files", params))


@mcp.tool(name="drive.read_file")
def drive_read_file(account: str, file_id: str) -> dict[str, Any]:
    """Read metadata and text content of a Drive file."""
    params = {"account": account, "file_id": file_id}
    return cast(dict[str, Any], _dispatch("drive.read_file", params))


@mcp.tool(name="bank.list_accounts")
def bank_list_accounts(institution: str) -> list[dict[str, Any]]:
    """List linked bank accounts for an institution (masked IBAN)."""
    params = {"institution": institution}
    return cast(list[dict[str, Any]], _dispatch("bank.list_accounts", params))


@mcp.tool(name="bank.get_balance")
def bank_get_balance(institution: str, account_uid: str) -> list[dict[str, Any]]:
    """Get current/available balances for a bank account."""
    params = {"institution": institution, "account_uid": account_uid}
    return cast(list[dict[str, Any]], _dispatch("bank.get_balance", params))


@mcp.tool(name="bank.summarize_spending")
def bank_summarize_spending(
    institution: str, account_uid: str, date_from: str, date_to: str
) -> dict[str, Any]:
    """Aggregate total in/out/net spending for a date range (no transaction detail)."""
    params = {
        "institution": institution,
        "account_uid": account_uid,
        "date_from": date_from,
        "date_to": date_to,
    }
    return cast(dict[str, Any], _dispatch("bank.summarize_spending", params))


@mcp.tool(name="bank.list_transactions_summary")
def bank_list_transactions_summary(
    institution: str, account_uid: str, date_from: str, date_to: str
) -> list[dict[str, Any]]:
    """List transactions for a date range: date, amount, currency only."""
    params = {
        "institution": institution,
        "account_uid": account_uid,
        "date_from": date_from,
        "date_to": date_to,
    }
    return cast(
        list[dict[str, Any]],
        _dispatch("bank.list_transactions_summary", params),
    )


@mcp.tool(name="bank.list_transactions_detailed")
def bank_list_transactions_detailed(
    institution: str, account_uid: str, date_from: str, date_to: str
) -> list[dict[str, Any]]:
    """List transactions including counterparty name/description (IBANs still masked)."""
    params = {
        "institution": institution,
        "account_uid": account_uid,
        "date_from": date_from,
        "date_to": date_to,
    }
    return cast(
        list[dict[str, Any]],
        _dispatch("bank.list_transactions_detailed", params),
    )


def main() -> None:
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
