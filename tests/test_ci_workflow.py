import re
from pathlib import Path
from typing import Any

import yaml

WORKFLOW = Path(__file__).resolve().parent.parent / ".github" / "workflows" / "ci.yml"
AUDIT = "uv run pip-audit --require-hashes --disable-pip -r"
REQUIRED_COMMANDS = (
    "uv lock --check",
    "uv sync --locked",
    "uv run ruff check .",
    "uv run ruff format --check .",
    "uv run mypy .",
    "uv run pytest -q",
    "uv export --frozen --no-emit-project -o",
    AUDIT,
)


def load() -> dict[Any, Any]:
    assert WORKFLOW.is_file(), f"{WORKFLOW} is missing"
    workflow: dict[Any, Any] = yaml.safe_load(WORKFLOW.read_text())
    return workflow


def triggers(workflow: dict[Any, Any]) -> dict[str, Any]:
    # YAML 1.1 reads the bare key `on` as a boolean.
    on: dict[str, Any] = workflow[True]
    return on


def only_job(workflow: dict[Any, Any]) -> dict[str, Any]:
    (job,) = workflow["jobs"].values()
    result: dict[str, Any] = job
    return result


def test_triggers_and_required_steps() -> None:
    workflow = load()
    on = triggers(workflow)
    job = only_job(workflow)
    script = "\n".join(step.get("run", "") for step in job["steps"])

    assert "pull_request" in on
    assert on["pull_request"] is None
    assert on["push"] == {"branches": ["main"]}
    assert job["runs-on"] == "macos-26"
    positions = [script.find(command) for command in REQUIRED_COMMANDS]
    assert -1 not in positions
    assert positions == sorted(positions)
    assert "||" not in script
    assert "if" not in job
    assert not any({"if", "continue-on-error"} & step.keys() for step in job["steps"])
    assert "continue-on-error" not in job
    (setup_uv,) = [s for s in job["steps"] if s.get("uses", "").startswith("astral-sh/setup-uv@")]
    assert setup_uv["with"]["version"] == "0.5.9"


def test_weekly_schedule_runs_audit() -> None:
    workflow = load()
    ((cron,),) = [[entry["cron"] for entry in triggers(workflow)["schedule"]]]
    minute, hour, day, month, weekday = cron.split()

    assert minute.isdigit() and hour.isdigit() and weekday.isdigit()
    assert (day, month) == ("*", "*")
    assert any(AUDIT in step.get("run", "") for step in only_job(workflow)["steps"])


def test_read_only_pinned_no_secrets() -> None:
    workflow = load()
    job = only_job(workflow)
    steps = job["steps"]
    actions = [step["uses"] for step in steps if "uses" in step]

    assert workflow["permissions"] == {"contents": "read"}
    assert "permissions" not in job
    assert actions
    assert all(re.fullmatch(r"[\w.-]+/[\w.-]+@[0-9a-f]{40}", action) for action in actions)
    (checkout,) = [s for s in steps if s.get("uses", "").startswith("actions/checkout@")]
    assert checkout["with"]["persist-credentials"] is False
    (setup_uv,) = [s for s in steps if s.get("uses", "").startswith("astral-sh/setup-uv@")]
    assert setup_uv["with"]["enable-cache"] is False
    assert 0 < job["timeout-minutes"] <= 30
    assert "pull_request_target" not in triggers(workflow)
    text = WORKFLOW.read_text()
    assert "secrets" not in text
    assert "github.token" not in text
