import re
import tomllib
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
PLUGINS = ("jb-finance-mcp-plugin", "jb-google-notify-plugin")


def section(heading: str) -> str:
    text = (REPO_ROOT / "README.md").read_text()
    marker = f"\n## {heading}\n"
    assert marker in text, f"README has no '{heading}' section"
    return text.split(marker)[1].split("\n## ")[0]


def test_readme_updating_section() -> None:
    pyproject = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text())
    cutoff = pyproject["tool"]["uv"]["exclude-newer"]
    updating = section("Updating")

    commands = [
        "git pull",
        "SHA=$(git rev-parse origin/main)",
        f"uv tool install --reinstall --python 3.13 --exclude-newer {cutoff}",
        '"git+https://github.com/jitheshb83/jb_gateway_mcp.git@$SHA"',
        "uv lock --upgrade",
        "uv sync",
        'uv run python scripts/check_versions.py "$SHA"',
        "--lockfile",
    ]
    positions = [updating.find(command) for command in commands]
    assert -1 not in positions
    assert positions == sorted(positions)
    assert "`exclude-newer`" in updating


def test_readme_updating_covers_both_plugin_lockfiles() -> None:
    readme = (REPO_ROOT / "README.md").read_text()
    intro = section("Updating").split("\n1. ")[0]
    check = section("Updating").split("scripts/check_versions.py")[1].split("```")[0]

    for plugin in PLUGINS:
        assert plugin in intro
        assert (
            f"(cd /path/to/jb_claude_pluggins/plugins/{plugin} &&\n"
            "     uv lock --upgrade && uv sync)"
        ) in readme
        assert f"--lockfile /path/to/jb_claude_pluggins/plugins/{plugin}/uv.lock" in check


def test_readme_updating_restart_and_moved_main() -> None:
    updating = " ".join(section("Updating").split())

    assert "Restart every MCP client and any running gateway process" in updating
    assert "`main` has moved since step 1, start again from step 1" in updating
    assert updating.index("uv tool install") < updating.index("Restart every MCP client")
    assert updating.index("Restart every MCP client") < updating.index("uv lock --upgrade")


def test_readme_states_no_test_count() -> None:
    assert not re.search(r"\d+ tests", (REPO_ROOT / "README.md").read_text())


def test_readme_checks_and_troubleshooting() -> None:
    checks = section("5. Run it standalone (quick manual test)")
    assert "uv run ruff format --check ." in checks
    assert "uv run pip-audit --require-hashes --disable-pip -r" in checks
    assert "60 days" in checks

    troubleshooting = section("Troubleshooting")
    assert "bank API returned HTTP <status>" in troubleshooting
    assert "Google API returned HTTP <status>" in troubleshooting
    assert "bank API could not be reached" in troubleshooting
    assert "Google API could not be reached" in troubleshooting
    assert "`WARNING`" in troubleshooting


def test_readme_troubleshooting_write_retries_and_log_lines() -> None:
    troubleshooting = " ".join(section("Troubleshooting").split())

    assert "the action may have gone through, so check before retrying" in troubleshooting
    assert "`gmail.send_message`" in troubleshooting
    assert "`calendar.create_event`" in troubleshooting
    assert "Check the connection and retry" not in troubleshooting
    assert "token refresh" in troubleshooting
    assert "`googleapiclient.http` logger is limited to `ERROR`" in troubleshooting


def test_design_verification_mentions_ci_and_version_check() -> None:
    design = (REPO_ROOT / "DESIGN.md").read_text()
    step = design.split("**Verify it's working**")[1].split("\n**Network:**")[0]

    assert ".github/workflows/ci.yml" in step
    assert "scripts/check_versions.py" in step
    for plugin in PLUGINS:
        assert plugin in step


def test_design_repo_layout_lists_new_files() -> None:
    design = (REPO_ROOT / "DESIGN.md").read_text()
    layout = design.split("\n## Repo layout\n")[1].split("```")[1]

    for name in ("errors.py", "check_versions.py", ".github/workflows/", "ci.yml"):
        assert name in layout
