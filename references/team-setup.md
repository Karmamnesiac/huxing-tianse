# Team Setup and Sharing

The skill is self-contained except for Python packages installed from `scripts/requirements.txt`. Do not share a workstation `.venv`, OCR cache, user profile, or output directory.

## Agent installation contract

The teammate only needs to attach the ZIP to their agent and ask it to install the skill. The receiving agent must:

1. Inspect the archive and confirm it contains one `huxing-tianse` folder with `SKILL.md`, `assets/`, `references/`, and `scripts/`.
2. Extract or copy that folder into the local Codex skills directory as `huxing-tianse`. Do not copy any pre-existing `.venv`, OCR cache, source PDF, output, credential, or user profile data.
3. Read the installed `SKILL.md` completely.
4. Locate Codex's bundled Python or another Python 3.10+ interpreter and run:

```text
python scripts/bootstrap_environment.py --setup-only
```

5. Verify that the bootstrap reports `status: ready`. When no matching runtime exists, it creates a versioned environment under the current user's local application-data directory, installs the pinned packages from the bundled `wheelhouse/` directory when present, checks package consistency, compiles the main script, validates all bundled material assets, and writes a requirements-hash marker.
6. Run coloring through the managed environment, for example:

```text
python scripts/bootstrap_environment.py --run -- batch INPUT_DIR --workers 4
```

The user should not be asked to run or double-click a CMD/PowerShell launcher. Python discovery and environment setup belong to the receiving agent. Set `FLOOR_PLAN_RUNTIME_ROOT` only when the generated runtime must be relocated. For an offline machine, set `FLOOR_PLAN_WHEELHOUSE` to a directory containing all wheels from `scripts/requirements.txt`; the bootstrap then installs with `--no-index`.

After the marker exists, `--run` reuses the environment immediately. It does not reinstall packages or repeat `pip check`, compilation, or material validation. If the agent is already running inside another environment that satisfies `scripts/requirements.txt`, it should call `scripts/color_plan.py` directly and skip bootstrap entirely.

## Build a clean share package

Run:

```text
python scripts/package_skill.py "D:\share\huxing-tianse-team.zip"
```

The package excludes `.venv`, `__pycache__`, compiled bytecode, Git data, OCR caches, source PDFs, and colored outputs. It includes a file hash manifest for audit and accidental-corruption checks.

## Portability boundary

- The skill package includes a Windows CPython 3.12 wheelhouse for the pinned dependencies, so setup can run offline on a compatible Windows machine. If the wheelhouse is removed or the target Python/platform differs, the bootstrap can use the network or an external `FLOOR_PLAN_WHEELHOUSE` directory.
- The package contains no credentials, authentication state, workstation paths, or user data.
- The standard team target is 64-bit Windows with Codex or Python 3.10+. Other platforms can use the Python bootstrap when compatible wheels exist.


