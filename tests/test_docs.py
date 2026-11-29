import tomllib
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent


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


def test_readme_checks_and_troubleshooting() -> None:
    checks = section("5. Run it standalone (quick manual test)")
    assert "uv run ruff format --check ." in checks
    assert "uv run pip-audit --require-hashes --disable-pip -r" in checks
    assert "60 days" in checks

    troubleshooting = section("Troubleshooting")
    assert "bank API returned HTTP <status>" in troubleshooting
    assert "Google API returned HTTP <status>" in troubleshooting


def test_design_verification_mentions_ci_and_version_check() -> None:
    design = (REPO_ROOT / "DESIGN.md").read_text()
    step = design.split("**Verify it's working**")[1].split("\n**Network:**")[0]

    assert ".github/workflows/ci.yml" in step
    assert "scripts/check_versions.py" in step
