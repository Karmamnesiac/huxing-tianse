#!/usr/bin/env python3
"""Create a clean team-share ZIP of the huxing-tianse skill."""

from __future__ import annotations

import argparse
import hashlib
import json
import zipfile
from pathlib import Path


SCRIPT_DIR = Path(__file__).resolve().parent
SKILL_ROOT = SCRIPT_DIR.parent
EXCLUDED_PARTS = {".git", ".venv", "__pycache__"}
EXCLUDED_SUFFIXES = {".pyc", ".pyo"}
GENERATED_FILES = {"package-manifest.json"}


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def shareable_files() -> list[Path]:
    return sorted(
        path
        for path in SKILL_ROOT.rglob("*")
        if path.is_file()
        and not EXCLUDED_PARTS.intersection(path.relative_to(SKILL_ROOT).parts)
        and path.suffix.lower() not in EXCLUDED_SUFFIXES
        and path.relative_to(SKILL_ROOT).as_posix() not in GENERATED_FILES
    )


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "output",
        nargs="?",
        type=Path,
        default=SKILL_ROOT.parent / "huxing-tianse-team.zip",
    )
    args = parser.parse_args()
    output = args.output.resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    files = shareable_files()
    required = {
        "SKILL.md",
        "scripts/bootstrap_environment.py",
        "scripts/color_plan.py",
        "scripts/requirements.txt",
    }
    relative_names = {path.relative_to(SKILL_ROOT).as_posix() for path in files}
    missing = sorted(required - relative_names)
    if missing:
        raise RuntimeError(f"package is missing required files: {missing}")

    manifest = {
        "skill": SKILL_ROOT.name,
        "files": [
            {
                "path": path.relative_to(SKILL_ROOT).as_posix(),
                "sha256": sha256_file(path),
                "bytes": path.stat().st_size,
            }
            for path in files
        ],
    }
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
        for path in files:
            archive.write(
                path,
                (Path(SKILL_ROOT.name) / path.relative_to(SKILL_ROOT)).as_posix(),
            )
        archive.writestr(
            f"{SKILL_ROOT.name}/package-manifest.json",
            json.dumps(manifest, ensure_ascii=False, indent=2),
        )
    print(
        json.dumps(
            {
                "output": str(output),
                "files": len(files) + 1,
                "bytes": output.stat().st_size,
                "sha256": sha256_file(output),
            },
            ensure_ascii=False,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

