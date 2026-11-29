"""Check that the installed gateway tool and plugin lockfiles are up to date.

    uv run python scripts/check_versions.py <commit-sha> --lockfile PATH [--lockfile PATH]

Only reads files. Exit status: 0 every copy is current, 1 a copy differs from the
target commit or is below a floor in pyproject.toml, 2 something could not be read.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import tomllib
from collections.abc import Callable
from dataclasses import dataclass
from email.parser import Parser
from functools import partial
from pathlib import Path

_PROJECT = "jb-gateway-mcp"
_CHECKED = ("mcp", "pyjwt")
_SHA = r"[0-9a-f]{40}"
_PYPROJECT = Path(__file__).resolve().parent.parent / "pyproject.toml"
_DEFAULT_TOOL_DIR = Path.home() / ".local" / "share" / "uv" / "tools" / _PROJECT
_READ_ERRORS = (OSError, ValueError, KeyError, TypeError, AttributeError)


@dataclass(frozen=True)
class Installed:
    commit: str
    versions: dict[str, list[str]]


def _target_sha(value: str) -> str:
    if not re.fullmatch(_SHA, value.lower()):
        raise argparse.ArgumentTypeError(f"expected a 40-character commit SHA, got {value!r}")
    return value.lower()


def _version_key(version: str) -> tuple[list[int], bool]:
    match = re.fullmatch(r"(\d+(?:\.\d+)*)(.*)", version)
    if match is None:
        raise ValueError(f"unrecognised version {version!r}")
    release = [int(part) for part in match[1].split(".")]
    is_final = not re.match(r"(a|b|rc|\.dev)", match[2])
    return release + [0] * (4 - len(release)), is_final


def _read_floors(pyproject: Path) -> dict[str, str]:
    floors: dict[str, str] = {}
    for requirement in tomllib.loads(pyproject.read_text())["project"]["dependencies"]:
        match = re.fullmatch(r"([\w.-]+)(?:\[[^\]]*\])?>=([\d.]+)", requirement)
        if match and match[1] in _CHECKED:
            floors[match[1]] = match[2]
    if missing := set(_CHECKED) - floors.keys():
        raise ValueError(f"no >= floor for {', '.join(sorted(missing))}")
    return floors


def _installed(commit: str, packages: list[tuple[str, str]]) -> Installed:
    if not re.fullmatch(_SHA, commit):
        raise ValueError(f"no commit recorded for {_PROJECT}")
    versions = {
        wanted: sorted({version for name, version in packages if name == wanted})
        for wanted in _CHECKED
    }
    if missing := [name for name, found in versions.items() if not found]:
        raise ValueError(f"{', '.join(missing)} not found")
    return Installed(commit, versions)


def _read_tool(tool_dir: Path) -> Installed:
    commit = ""
    packages: list[tuple[str, str]] = []
    for metadata in tool_dir.glob("lib/python*/site-packages/*.dist-info/METADATA"):
        headers = Parser().parsestr(metadata.read_text(encoding="utf-8"), headersonly=True)
        name = str(headers["Name"]).lower().replace("_", "-")
        packages.append((name, str(headers["Version"])))
        if name == _PROJECT:
            direct_url = json.loads((metadata.parent / "direct_url.json").read_text())
            commit = direct_url["vcs_info"]["commit_id"]
    if not packages:
        raise ValueError("no installed packages found")
    return _installed(commit, packages)


def _read_lockfile(path: Path) -> Installed:
    packages = tomllib.loads(path.read_text())["package"]
    commit = ""
    for package in packages:
        if package["name"] == _PROJECT:
            commit = package["source"]["git"].partition("#")[2]
    return _installed(commit, [(p["name"], p.get("version", "")) for p in packages])


def _check(label: str, read: Callable[[], Installed], target: str, floors: dict[str, str]) -> int:
    try:
        copy = read()
        problems = 0 if copy.commit == target else 1
        lines = [f"  commit {copy.commit}" + (" (differs from target)" if problems else "")]
        for name, versions in copy.versions.items():
            for version in versions:
                low = _version_key(version) < _version_key(floors[name])
                problems += low
                lines.append(f"  {name} {version}" + (f" (below {floors[name]})" if low else ""))
    except _READ_ERRORS as exc:
        print(f"{label}\n  unreadable: {exc!r}", file=sys.stderr)
        return 2
    print("\n".join([label, *lines]))
    return 1 if problems else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0] if __doc__ else None)
    parser.add_argument("target", type=_target_sha, help="commit every copy should be at")
    parser.add_argument(
        "--lockfile", action="append", required=True, type=Path, help="plugin uv.lock (repeatable)"
    )
    parser.add_argument(
        "--tool-dir", type=Path, default=_DEFAULT_TOOL_DIR, help="installed uv tool directory"
    )
    args = parser.parse_args(argv)

    try:
        floors = _read_floors(_PYPROJECT)
    except _READ_ERRORS as exc:
        print(f"{_PYPROJECT}\n  unreadable: {exc!r}", file=sys.stderr)
        return 2

    copies = [(f"installed tool: {args.tool_dir}", partial(_read_tool, args.tool_dir))]
    copies += [(f"lockfile: {path}", partial(_read_lockfile, path)) for path in args.lockfile]
    status = max([_check(label, read, args.target, floors) for label, read in copies])
    print(f"target {args.target}: " + ("all copies current" if status == 0 else "not current"))
    return status


if __name__ == "__main__":
    sys.exit(main())
