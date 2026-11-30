import tomllib
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_security_floors() -> None:
    project = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text())
    lock = tomllib.loads((REPO_ROOT / "uv.lock").read_text())
    locked = {
        package["name"]: tuple(int(part) for part in package["version"].split("."))
        for package in lock["package"]
        if package["name"] in {"mcp", "pyjwt"}
    }

    assert "mcp>=2.2.0" in project["project"]["dependencies"]
    assert "pyjwt[crypto]>=2.15.0" in project["project"]["dependencies"]
    assert "pip-audit>=2.10.1" in project["dependency-groups"]["dev"]
    assert locked["mcp"] >= (2, 2, 0)
    assert locked["pyjwt"] >= (2, 15, 0)
