import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
TARGET = "a" * 40
STALE = "b" * 40
CURRENT = {"mcp": "3.1.0", "pyjwt": "4.2.0"}


@pytest.fixture
def script(tmp_path: Path) -> Path:
    """A copy of the script beside a synthetic pyproject.toml, which sets the floors."""
    root = tmp_path / "repo"
    (root / "scripts").mkdir(parents=True)
    (root / "pyproject.toml").write_text(
        '[project]\ndependencies = ["httpx>=0.1", "mcp>=3.1.0", "pyjwt[crypto]>=4.2.0"]\n'
    )
    target = root / "scripts" / "check_versions.py"
    source = REPO_ROOT / "scripts" / "check_versions.py"
    if source.exists():
        shutil.copy(source, target)
    return target


def make_tool(root: Path, commit: str = TARGET, **versions: str) -> Path:
    tool_dir = root / "tool"
    site = tool_dir / "lib" / "python3.13" / "site-packages"
    packages = {"jb-gateway-mcp": "0.1.0", "mcp-types": "0.0.1", **CURRENT, **versions}
    for name, version in packages.items():
        info = site / f"{name.replace('-', '_')}-{version}.dist-info"
        info.mkdir(parents=True)
        display = "PyJWT" if name == "pyjwt" else name
        (info / "METADATA").write_text(
            f"Metadata-Version: 2.4\nName: {display}\nVersion: {version}\n\nName: body-text\n"
        )
        if name == "jb-gateway-mcp":
            (info / "direct_url.json").write_text(
                json.dumps(
                    {
                        "url": "https://example.test/gateway.git",
                        "vcs_info": {"vcs": "git", "commit_id": commit},
                    }
                )
            )
    return tool_dir


def make_lock(root: Path, name: str = "uv.lock", commit: str = TARGET, **versions: str) -> Path:
    entries = [
        '[[package]]\nname = "jb-gateway-mcp"\nversion = "0.1.0"\n'
        f'source = {{ git = "https://example.test/gateway.git#{commit}" }}\n'
    ]
    entries += [
        f'[[package]]\nname = "{package}"\nversion = "{version}"\n'
        for package, version in {**CURRENT, **versions}.items()
    ]
    path = root / name
    path.write_text("version = 1\n\n" + "\n".join(entries))
    return path


def run(
    script: Path, target: str, tool_dir: Path, *locks: Path
) -> subprocess.CompletedProcess[str]:
    command = [sys.executable, str(script), target, "--tool-dir", str(tool_dir)]
    for lock in locks:
        command += ["--lockfile", str(lock)]
    return subprocess.run(command, capture_output=True, text=True, check=False)


def snapshot(root: Path) -> dict[str, tuple[bytes, int]]:
    return {
        str(path.relative_to(root)): (
            path.read_bytes() if path.is_file() else b"",
            path.stat().st_mtime_ns,
        )
        for path in root.rglob("*")
    }


def test_current_copies_exit_0(script: Path, tmp_path: Path) -> None:
    result = run(script, TARGET.upper(), make_tool(tmp_path), make_lock(tmp_path))

    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.count(f"commit {TARGET}") == 2
    assert result.stdout.count("mcp 3.1.0") == 2
    assert result.stdout.count("pyjwt 4.2.0") == 2


@pytest.mark.parametrize("stale_copy", ["tool", "lockfile"])
def test_stale_commit_exits_1(script: Path, tmp_path: Path, stale_copy: str) -> None:
    tool = make_tool(tmp_path, commit=STALE if stale_copy == "tool" else TARGET)
    lock = make_lock(tmp_path, commit=STALE if stale_copy == "lockfile" else TARGET)

    result = run(script, TARGET, tool, lock)

    assert result.returncode == 1, result.stdout + result.stderr
    assert f"commit {STALE}" in result.stdout
    assert result.stdout.count("differs from target") == 1


@pytest.mark.parametrize("stale_copy", ["tool", "lockfile"])
@pytest.mark.parametrize(
    ("package", "version", "floor"),
    [("mcp", "3.0.9", "3.1.0"), ("pyjwt", "4.1.0", "4.2.0"), ("mcp", "3.1.0rc1", "3.1.0")],
)
def test_low_version_exits_1(
    script: Path, tmp_path: Path, stale_copy: str, package: str, version: str, floor: str
) -> None:
    low = {package: version}
    tool = make_tool(tmp_path, **(low if stale_copy == "tool" else {}))
    lock = make_lock(tmp_path, **(low if stale_copy == "lockfile" else {}))

    result = run(script, TARGET, tool, lock)

    assert result.returncode == 1, result.stdout + result.stderr
    assert f"{package} {version} (below {floor})" in result.stdout


def test_one_of_two_lockfiles_stale_exits_1(script: Path, tmp_path: Path) -> None:
    current = make_lock(tmp_path, "current.lock")
    stale = make_lock(tmp_path, "stale.lock", commit=STALE)

    result = run(script, TARGET, make_tool(tmp_path), current, stale)

    assert result.returncode == 1, result.stdout + result.stderr
    assert str(current) in result.stdout
    assert str(stale) in result.stdout
    assert result.stdout.count("differs from target") == 1


@pytest.mark.parametrize(
    "broken",
    ["no tool", "no direct_url", "no lockfile", "invalid lockfile", "no gateway", "no floors"],
)
def test_unreadable_input_exits_2(script: Path, tmp_path: Path, broken: str) -> None:
    tool = make_tool(tmp_path, commit=STALE)
    lock = make_lock(tmp_path)
    if broken == "no tool":
        shutil.rmtree(tool)
    elif broken == "no direct_url":
        next(tool.rglob("direct_url.json")).unlink()
    elif broken == "no lockfile":
        lock.unlink()
    elif broken == "invalid lockfile":
        lock.write_text("[[package\n")
    elif broken == "no gateway":
        lock.write_text('[[package]]\nname = "mcp"\nversion = "3.1.0"\n')
    else:
        (script.parent.parent / "pyproject.toml").write_text("[project]\ndependencies = []\n")

    result = run(script, TARGET, tool, lock)

    assert result.returncode == 2, result.stdout + result.stderr
    assert "unreadable: " in result.stderr
    assert "Traceback" not in result.stderr


@pytest.mark.parametrize("target", ["abc1234", "g" * 40, "main"])
def test_bad_sha_exits_2(script: Path, tmp_path: Path, target: str) -> None:
    result = run(script, target, make_tool(tmp_path), make_lock(tmp_path))

    assert result.returncode == 2
    assert "40-character commit SHA" in result.stderr


def test_lockfile_is_required(script: Path, tmp_path: Path) -> None:
    result = run(script, TARGET, make_tool(tmp_path))

    assert result.returncode == 2
    assert "--lockfile" in result.stderr


def test_inputs_unchanged(script: Path, tmp_path: Path) -> None:
    tool = make_tool(tmp_path, commit=STALE)
    lock = make_lock(tmp_path, mcp="1.0.0")
    before = snapshot(tmp_path)

    result = run(script, TARGET, tool, lock)

    assert result.returncode == 1, result.stdout + result.stderr
    assert snapshot(tmp_path) == before
