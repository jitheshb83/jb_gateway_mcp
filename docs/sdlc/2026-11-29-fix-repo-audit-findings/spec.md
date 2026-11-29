# Spec: Dependencies, CI and rollout (change 1 of 3)

## Problem
The gateway and both installed copies use packages with known advisories, nothing checks for new ones, and merging to `main` updates neither running copy.

## User flow
```mermaid
%%{init: {"theme": "base", "themeVariables": {"fontFamily": "ui-sans-serif, system-ui", "lineColor": "#64748B"}}}%%
flowchart LR
    U(["User merges PR"]):::actor --> T["Reinstalls gateway tool"]:::changed
    T --> L["Updates plugin lockfile"]:::external
    L --> C{"Version check passes?"}:::risk
    C -- yes --> OK["Both copies current"]:::new
    C -- no --> E["Lists what is behind"]:::new
    classDef new fill:#DCFCE7,stroke:#16A34A,color:#14532D,stroke-width:2px
    classDef changed fill:#DBEAFE,stroke:#2563EB,color:#1E3A8A,stroke-width:2px
    classDef external fill:#F3F4F6,stroke:#6B7280,color:#111827,stroke-dasharray:4 3
    classDef risk fill:#FEF3C7,stroke:#D97706,color:#78350F,stroke-width:2px
    classDef actor fill:#FFE4E6,stroke:#E11D48,color:#881337,stroke-width:2px
```

## Context
- The lockfile has 38 advisory IDs in 9 packages; a trial upgrade cleared them.
- The installed tool is 9 commits behind `main`; the monthly finance job's lockfile is 11 behind. Both have `mcp` 2.0.0 and `pyjwt` 2.13.0.
- There is no CI, and 7 files fail the format check.

## Evidence
- `uv export` then `pip-audit`: 38 IDs; none after a trial upgrade in a scratch clone, with 123 tests and `mypy` passing.
- `~/.local/share/uv/tools/jb-gateway-mcp` metadata: commit `2dfb488`, `mcp` 2.0.0, `pyjwt` 2.13.0.
- `com.jbgatewaymcp.financereport.monthly.plist` runs from the `jb_claude_pluggins` clone; its `plugins/jb-finance-mcp-plugin/uv.lock` pins `848c36b`.
- `pyproject.toml:15-16`: floors `mcp>=2.0.0`, `pyjwt[crypto]>=2.10.1`.
- `ls .github`: absent. `ruff format --check .`: 7 files.
- `tests/test_server.py`: one test starts the server through `uv`.
- `uv tool install --help` (0.5.9): `--reinstall` implies `--refresh`.

## Acceptance criteria
- AC1: Given the updated lockfile, when `pip-audit` runs on its export, then it reports no known vulnerabilities, and `pyproject.toml` requires `mcp>=2.2.0` and `pyjwt[crypto]>=2.15.0`.
- AC2: Given the upgraded packages, then `ruff check`, `ruff format --check`, `mypy`, `pytest` and the smoke test pass, with the same 13 tools.
- AC3: Given a pull request or a push to `main`, when CI runs, then a failure in the lockfile check, lint, format, types, tests or `pip-audit` fails the run.
- AC4: Given a week with no commits, then a scheduled run still audits the dependencies.
- AC5: Given the workflow file, then its permissions are read-only, every action is pinned to a commit SHA and it uses no secrets.
- AC6: Given the installed tool and a plugin lockfile, when the version check runs with a target commit, then it prints each copy's commit, `mcp` and `pyjwt` versions, exits non-zero if either copy differs from the target or is below the floors, and changes nothing.
- AC7: Given the README, then an "Updating" section gives the commands to reinstall the tool, update the plugin lockfile and run the version check.

## Non-goals
- Editing the plugin repo in this change; its lockfile update is a separate PR after this one merges.
- Change 2, bank correctness: repeat query parameters on later pages; 50-page limit with its own error type; totals from booked transactions only, pending shown separately; exclude cancelled, rejected and scheduled; fail on mixed currencies.
- Change 3, hardening: deny-all tracked policy, `start.sh` checking the effective policy, smoke test with its own policy; scope enforcement (low priority); audit log 0600, body redaction and one-time redaction of old entries; installer under `bash` and updating on re-run; calendar events from now; docs.

## Constraints
- Tool names and response shapes stay unchanged.
- CI runs on macOS, matching where the gateway runs, with synthetic data only.
- That `--reinstall` moves the installed tool to the new commit is unverified; the version check confirms it after merge.

## Decisions
- Split into three changes? → Yes (recommended option)
- Include pending and hold in totals? → Booked only, pending shown separately (change 2)
- Redact old audit entries? → Yes (change 3)
- Does the jb-sdlc plugin need more than the latest version? → Latest is enough

## Open questions
None
