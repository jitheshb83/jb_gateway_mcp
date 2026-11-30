# Review: Dependencies, CI and rollout (change 1 of 3)

Diff: main...feature/fix-repo-audit-findings @ 5925c06 · reviewers: sdlc-reviewer (three passes), code-review (high), security-review

## Acceptance criteria
| AC | Status | Evidence |
|---|---|---|
| AC1 | met | `test_dependencies.py::test_security_floors`; `pip-audit` clean |
| AC2 | met | 287 passed, ruff, format, mypy clean; smoke test passed with 13 tools; `test_ping_over_stdio` asserts the names |
| AC3 | met statically | `test_ci_workflow.py::test_triggers_and_required_steps`; first PR run pending |
| AC4 | met statically | `test_weekly_schedule_runs_audit`; first scheduled run after merge |
| AC5 | met | `test_read_only_pinned_no_secrets`; pinned SHAs match their tags |
| AC6 | met | `test_check_versions.py`; real copies → exit 1 |
| AC7 | met | `test_docs.py`; commands not executed |

Security review (at fd0ca0a): no high-confidence findings.

## Findings
| # | Severity | Where | Finding | Resolution |
|---|---|---|---|---|
| 1 | important | `server.py` | Google 401 reached the client as a generic error | fixed, acc14df |
| 2 | important | `server.py` | Network failures reached the client as generic errors | fixed, acc14df |
| 3 | important | README, DESIGN | google-notify lockfile missing from the update steps | fixed, 7fbca66 |
| 4 | important | `server.py` | Upstream HTTP reason logged nowhere | fixed, acc14df |
| 5 | nit | `server.py` | Account emails and ids logged at INFO | fixed, acc14df |
| 6-9 | nit | README, DESIGN | Restart step, `$SHA` mismatch, test count, layout | fixed, 7fbca66 |
| 10-11 | nit | tests | CI trigger assertion, leftover guard | fixed, a115db7 |
| 12 | pre-existing | `smoke_test.py:71` | Requires only 8 of 13 tools | follow-up, change 3 |
| 13 | nit | `plan.md` | Diagram omits some touched files | not fixed: editing re-opens the plan gate |
| 14 | important | `server.py`, README | A timed-out send or create could be retried and run twice | fixed, 5925c06 |
| 15-19 | nit | `server.py`, tests | Local errors labelled Google, library 403 log, silent refresh failures, loose log filter, test gaps | fixed, 5925c06 |
| 20 | important, resend pre-existing | `google_gmail.py:120`, `google_calendar.py:78`, README troubleshooting | httplib2 resends a POST once on `BadStatusLine` or `ResponseNotReady`, so a send or create can run twice; "nothing is sent or created twice" overstates the protection | follow-up, change 3 (user accepted) |
| 21 | nit | `server.py` | 5xx on send or create has no "may have gone through" warning | follow-up, change 3 |
| 22 | nit | `router.py`, `server.py` | Other post-send failures on write tools give a generic message | follow-up, change 3 |
| 23 | nit | README troubleshooting | Network failure during token refresh does not log "token refresh failed" | follow-up, change 3 |
| 24 | nit | `server.py:44`, tests | Removing `socket.gaierror` survives the tests | follow-up, change 3 |

## Verdict: PASS
