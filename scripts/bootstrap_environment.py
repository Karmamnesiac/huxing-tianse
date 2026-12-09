#!/usr/bin/env python3
"""Create and reuse an isolated runtime for the huxing-tianse skill."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
import venv
from pathlib import Path


BOOTSTRAP_VERSION = 2
SCRIPT_DIR = Path(__file__).resolve().parent
SKILL_ROOT = SCRIPT_DIR.parent
REQUIREMENTS = SCRIPT_DIR / "requirements.txt"
COLOR_PLAN = SCRIPT_DIR / "color_plan.py"
ASSETS = SKILL_ROOT / "assets"
BUNDLED_WHEELHOUSE = SKILL_ROOT / "wheelhouse"


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def runtime_root(requirements_hash: str) -> Path:
    configured = os.environ.get("FLOOR_PLAN_RUNTIME_ROOT")
    if configured:
        base = Path(configured).expanduser()
    else:
        local_app_data = os.environ.get("LOCALAPPDATA")
        base = (
            Path(local_app_data) / "CodexSkillRuntimes"
            if local_app_data
            else Path.home() / ".codex-skill-runtimes"
        )
    return base / "huxing-tianse" / requirements_hash[:16]


def runtime_python(runtime: Path) -> Path:
    if os.name == "nt":
        return runtime / "Scripts" / "python.exe"
    return runtime / "bin" / "python"


def marker_matches(marker_path: Path, requirements_hash: str, python_path: Path) -> bool:
    if not marker_path.exists() or not python_path.exists():
        return False
    try:
        marker = json.loads(marker_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return False
    return (
        marker.get("bootstrap_version") == BOOTSTRAP_VERSION
        and marker.get("requirements_sha256") == requirements_hash
    )


def run_checked(command: list[str]) -> None:
    subprocess.run(command, check=True)


def ensure_runtime() -> Path:
    if sys.version_info < (3, 10):
        raise RuntimeError("Python 3.10 or newer is required")
    requirements_hash = sha256_file(REQUIREMENTS)
    runtime = runtime_root(requirements_hash)
    python_path = runtime_python(runtime)
    marker_path = runtime / "floor-plan-runtime.json"
    if marker_matches(marker_path, requirements_hash, python_path):
        return python_path

    print(f"Preparing huxing-tianse runtime at {runtime}", file=sys.stderr)
    runtime.parent.mkdir(parents=True, exist_ok=True)
    if not python_path.exists():
        venv.EnvBuilder(with_pip=True).create(runtime)

    pip_command = [
        str(python_path),
        "-m",
        "pip",
        "install",
        "--disable-pip-version-check",
    ]
    wheelhouse = os.environ.get("FLOOR_PLAN_WHEELHOUSE")
    wheelhouse_path = Path(wheelhouse).expanduser() if wheelhouse else BUNDLED_WHEELHOUSE
    if wheelhouse_path.is_dir():
        pip_command.extend(["--no-index", "--find-links", str(wheelhouse_path)])
    pip_command.extend(["--requirement", str(REQUIREMENTS)])
    run_checked(pip_command)
    run_checked([str(python_path), "-m", "pip", "check"])
    run_checked([str(python_path), "-m", "py_compile", str(COLOR_PLAN)])
    run_checked(
        [
            str(python_path),
            str(SCRIPT_DIR / "check_material_assets.py"),
            str(ASSETS),
        ]
    )
    marker_path.write_text(
        json.dumps(
            {
                "bootstrap_version": BOOTSTRAP_VERSION,
                "requirements_sha256": requirements_hash,
                "base_python": sys.executable,
                "base_python_version": sys.version.split()[0],
                "skill_root": str(SKILL_ROOT),
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    return python_path


def main() -> int:
    parser = argparse.ArgumentParser()
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--setup-only", action="store_true")
    mode.add_argument("--print-python", action="store_true")
    mode.add_argument("--run", action="store_true")
    args, remaining = parser.parse_known_args()
    if remaining[:1] == ["--"]:
        remaining = remaining[1:]

    try:
        python_path = ensure_runtime()
    except Exception as exc:
        print(f"Environment setup failed: {exc}", file=sys.stderr)
        return 1

    if args.setup_only:
        print(json.dumps({"status": "ready", "python": str(python_path)}, ensure_ascii=False))
        return 0
    if args.print_python:
        print(python_path)
        return 0
    if not remaining:
        print("No color_plan.py command was supplied", file=sys.stderr)
        return 2
    return subprocess.call([str(python_path), str(COLOR_PLAN), *remaining])


if __name__ == "__main__":
    raise SystemExit(main())

