# Plan: Dependencies, CI and rollout (change 1 of 3)

## Evidence
- OSV lookup of `uv.lock`: advisories in `certifi`, `httpcore2`, `httpx2`, `mcp`, `oauthlib`, `opentelemetry-api`, `pyasn1`, `pyjwt`, `urllib3`; all have fixed releases, `oauthlib` only in 4.x (locked 3.3.1).
- oauthlib `CHANGELOG.rst`: the breaking changes listed for 4.0.0 are under "OAuth2.0 Provider". This repo reaches it only through `src/jb_gateway_mcp/cli/onboard_google.py:17`.
- `pyproject.toml:15-16`: floors `mcp>=2.0.0`, `pyjwt[crypto]>=2.10.1`; `:30-37` dev group has no `pip-audit` (latest 2.10.1).
- `uv --version`: 0.5.9; `uv lock --check` passes; `uv export` includes the dev group with hashes.
- `ruff format --check .`: 7 files. `ls .github`: absent.
- `tests/test_server.py:36-39`: the stdio test only asserts `ping`. `smoke_test.py:71-85` checks 8 tools are present.
- `~/.local/share/uv/tools/jb-gateway-mcp`: `direct_url.json` records `vcs_info.commit_id`; versions are in `*.dist-info`.
- `jb_claude_pluggins/plugins/jb-finance-mcp-plugin/uv.lock:461`: gateway commit is the `#<sha>` suffix of `source.git`.
- `tests/test_credentials.py:53-103` mocks keyring; `server.py:29-33` builds the stores at import.
- `gh api`: `actions/checkout` v7.0.1 = `3d3c42e5aac5ba805825da76410c181273ba90b1`; `astral-sh/setup-uv` v10.3.3 = `68559e99cc807c1eb7e9238fd43a15bba460eec2`, which has a checksum for uv 0.5.9 on arm64 macOS.
- `sw_vers`, `uname -m`: macOS 26, arm64; `actions/runner-images` lists label `macos-26`.
- GitHub docs: public repos disable scheduled workflows after 60 days without activity (`gh repo view`: PUBLIC).
- Re-plan, `.venv/.../mcpserver/tools/base.py:208-213` (mcp 2.3.0): only `ToolError`/`ResourceError` keep their text; other exceptions become `Error executing tool <name>`. The builder saw the same code in 2.2.0.
- Gateway errors raised today: `router.py:54,58`; `credentials.py:27`; `credentials_bank.py:31,35`; `token_lifecycle.py:25,32`; input checks `google_gmail.py:110-114`, `google_calendar.py:68,73`, `enable_banking.py:90`. HTTP failures: `enable_banking.py:103` (`httpx.HTTPStatusError`), googleapiclient `HttpError.status_code`.
- PyPI upload dates: the unrestricted upgrade took 20 releases younger than 14 days. Scratch trial with `uv lock --upgrade --exclude-newer 2026-11-15T00:00:00Z`: `pip-audit` clean, `httpx` stays 0.28.1, `mcp` 2.3.0; `uv lock --check` passes only once `[tool.uv] exclude-newer` records the date.
- `uv tool install --help` (0.5.9) has `--exclude-newer`.
- `git log`: steps 1-2 done (`d6341cc`, `bc4987c`); the unrestricted step 3 is uncommitted.

## Approach
Upgrade the whole lockfile to releases before 2026-11-15 and raise the two floors, keep client error messages by translating the gateway's own errors and HTTP statuses to `ToolError` in `server.py`, format, add one macOS CI job (uv 0.5.9, setup-uv v10.3.3 because v10.4.0 is only 9 days old), add a read-only stdlib version check, and document updating with a reinstall pinned to an exact commit.
Rejected: an update bot only; it neither clears today's advisories in this change nor checks the installed copies.

```mermaid
%%{init: {"theme": "base", "themeVariables": {"fontFamily": "ui-sans-serif, system-ui", "lineColor": "#64748B"}}}%%
flowchart TD
    subgraph REPO["this repo"]
        PY["pyproject.toml, uv.lock"]:::risk
        CI["ci.yml"]:::new
        SV["server.py error translation"]:::risk
        CV["check_versions.py"]:::new
        RM["README, DESIGN"]:::changed
        T["tests"]:::test
    end
    subgraph OUT["read only, outside repo"]
        TOOL["installed uv tool"]:::external
        LOCK["plugin uv.lock"]:::external
    end
    CI --> PY
    CV --> PY
    CV --> TOOL
    CV --> LOCK
    RM --> CV
    T -.-> CI
    T -.-> CV
    T -.-> PY
    T -.-> SV
    SV --> PY
    classDef new fill:#DCFCE7,stroke:#16A34A,color:#14532D,stroke-width:2px
    classDef changed fill:#DBEAFE,stroke:#2563EB,color:#1E3A8A,stroke-width:2px
    classDef external fill:#F3F4F6,stroke:#6B7280,color:#111827,stroke-dasharray:4 3
    classDef risk fill:#FEF3C7,stroke:#D97706,color:#78350F,stroke-width:2px
    classDef test fill:#F3E8FF,stroke:#9333EA,color:#581C87
```

## Changes
| File | Change |
|---|---|
| `pyproject.toml`, `uv.lock` | `mcp>=2.2.0`, `pyjwt[crypto]>=2.15.0`, dev `pip-audit>=2.10.1`, `[tool.uv] exclude-newer = "2026-11-15T00:00:00Z"`, full upgrade |
| `src/jb_gateway_mcp/errors.py` (new) | `ClientSafeError` marker base and `InvalidInputError(ClientSafeError, ValueError)` |
| `router.py`, `credentials.py`, `credentials_bank.py`, `token_lifecycle.py`, 3 adapters | Own errors also derive from `ClientSafeError`; router raises subclasses of `PermissionError` / `LookupError`; input checks raise `InvalidInputError`. Messages unchanged |
| `server.py` | The 12 wrappers call one `_dispatch`: `ClientSafeError` → `ToolError` with the same text; bank and Google HTTP errors → `ToolError` "<bank or Google> API returned HTTP <status>"; anything else stays generic |
| 7 files failing format | `ruff format` only |
| `.github/workflows/ci.yml` (new) | One `macos-26` job on pull request, push to `main`, weekly cron: lock check, sync, ruff, format, mypy, pytest, export + `pip-audit --require-hashes --disable-pip`. `permissions: contents: read`, SHA-pinned actions, `persist-credentials: false`, uv cache off, timeout, no secrets |
| `scripts/check_versions.py` (new) | `<40-hex sha> --lockfile PATH` (repeatable) `[--tool-dir PATH]`; floors read from `pyproject.toml`; prints commit, `mcp`, `pyjwt` per copy; exit 0 current, 1 differs or below floor, 2 unreadable; no writes, network or subprocess |
| `README.md` | "Updating" section: pull `main`; `uv tool install --reinstall --python 3.13 --exclude-newer <same date> "git+…@$SHA"`; `uv lock --upgrade` and `uv sync` in the plugin; run the check; how to move the date. Add format and audit commands to the test block; note the 60-day schedule rule; Troubleshooting says HTTP errors show only the status |
| `DESIGN.md` | Verification step mentions CI and the version check |
| `tests/` | `test_server.py` extended; new `cli/test_oauth_client.py`, `test_dependencies.py`, `test_tool_errors.py`, `test_check_versions.py`, `test_ci_workflow.py`, `test_docs.py` |

## Steps
1. Assert the exact 13 tool names over stdio; green before upgrading (verify: `uv run pytest -q tests/test_server.py`).
2. Add an offline Google login-flow test (synthetic client config, mocked token response); green on oauthlib 3.3.1 (verify: `uv run pytest -q tests/cli`).
3. Starting from the uncommitted tree: record the cutoff, `uv lock --upgrade`, `uv sync --locked`. Write error tests through `server.mcp.call_tool`, see them fail, add the translation; commit upgrade and translation together (verify: pytest, `mypy .`, `ruff check .`, audit). Anything else changing behaviour, tool names or response shapes → stop and ask.
4. `uv run ruff format .` as its own commit (verify: `ruff format --check .`).
5. Version-check tests red, then the script (verify: `uv run pytest -q tests/test_check_versions.py`).
6. Workflow tests red, then `ci.yml` (verify: `uv run pytest -q tests/test_ci_workflow.py`).
7. Docs test red, then README and DESIGN (verify: `uv run pytest -q tests/test_docs.py`).

## Test plan
| AC | Test (file::name) | Kind |
|---|---|---|
| AC1 | `test_dependencies.py::test_security_floors`; audit command | unit + smoke |
| AC2 | `test_server.py::test_ping_over_stdio` (exact 13 names); `cli/test_oauth_client.py::test_login_flow_exchanges_code`; full verification | integration |
| AC2 | `test_tool_errors.py`: each own error keeps its text; bank and Google HTTP errors show status only, no URL or account id; an unexpected error is generic | integration |
| AC3 | `test_ci_workflow.py::test_triggers_and_required_steps`; first PR run | static + live |
| AC4 | `test_ci_workflow.py::test_weekly_schedule_runs_audit`; first scheduled run after merge | static + live |
| AC5 | `test_ci_workflow.py::test_read_only_pinned_no_secrets` | static |
| AC6 | `test_check_versions.py`: current → 0; stale commit, low version, one of two lockfiles stale → 1; missing input, bad SHA → 2; inputs unchanged | unit, synthetic dirs |
| AC7 | `test_docs.py::test_readme_updating_section` | static |

## Verification
- `uv lock --check && uv run pytest -q && uv run ruff check . && uv run ruff format --check . && uv run mypy .`
- `uv export --frozen --no-emit-project -o <tmp>/requirements.txt && uv run pip-audit --require-hashes --disable-pip -r <tmp>/requirements.txt`
- `uv run python .claude/skills/run-jb-gateway-mcp/scripts/smoke_test.py` → 13 tools, passes
- `uv run python scripts/check_versions.py "$(git rev-parse origin/main)" --lockfile <plugin>/uv.lock` against the real copies → exit 1 expected (both stale), nothing written

## Risks & rollback
- Full upgrade may break checks or behaviour. The login flow is tested only offline; re-running `onboard-google` once after merge would confirm it live. Rollback: revert the commits; reinstall the tool at `2dfb488`.
- AC3 is proven only after you confirm a push and PR; AC4 only after merge. GitHub pauses the schedule after 60 idle days.
- `uv tool install` ignores `uv.lock`; the version check covers only commit, `mcp` and `pyjwt`.
- A test that silently relies on this Mac would first fail in CI.
- Unexpected errors reach clients without detail; the traceback is on the server's stderr.
- An advisory fixed only after the cutoff fails the audit until the date is moved. The plugin lockfile command has no cutoff.
- After merge, you run: reinstall, plugin lockfile PR, version check.

## Decisions
- Lockfile upgrade scope? → Upgrade everything
- How to pin pip-audit? → Dev dependency (recommended option)
- Plugin lockfile command in README? → Upgrade all (recommended option)
- How should tool errors reach clients under the new mcp? → Safe messages (recommended option)
- Limit the upgrade to releases before 2026-11-15? → Cut off at 15 Nov (recommended option)

## Open questions
None
