Change 1 of 3 from the repo audit: upgrades dependencies (releases before 2026-11-15) to clear known advisories, adds macOS CI with a weekly `pip-audit`, a version check for the installed tool and plugin lockfiles, and update docs.

`mcp` 2.2+ withholds exception text, so the gateway now passes on its own error messages, upstream HTTP statuses and fixed network messages, and logs upstream reasons to stderr without URLs or arguments.

## Acceptance criteria
- [x] AC1: `pip-audit` reports no known vulnerabilities; `mcp>=2.2.0`, `pyjwt[crypto]>=2.15.0`
- [x] AC2: lint, format, types, tests and smoke test pass with the same 13 tools
- [x] AC3: CI fails on lockfile, lint, format, type, test or audit failure (static test; this PR is the first live run)
- [x] AC4: weekly scheduled audit (static test; first live run after merge)
- [x] AC5: read-only permissions, SHA-pinned actions, no secrets
- [x] AC6: version check reports stale copies and changes nothing
- [x] AC7: README "Updating" section

## Records
[Spec](spec.md) · [Plan](plan.md) · [Review](review.md) (PASS; open follow-ups #12 and #20-24, plus the unchanged diagram note #13)

## Verification
At 5925c06: `uv lock --check`, 287 tests, ruff check and format, mypy pass; `pip-audit` clean and smoke test 13 tools (builder-reported). Not verified: scheduled run, live Google or bank errors, live Google consent on `oauthlib` 4, README update commands.

## After merge
Reinstall the tool, update both plugin lockfiles, then run the version check (README "Updating").

🤖 Generated with [Claude Code](https://claude.com/claude-code)
