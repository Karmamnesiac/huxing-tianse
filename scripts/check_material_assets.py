from __future__ import annotations

import argparse
from pathlib import Path

from PIL import Image


REQUIRED = {
    "wood_warm_gray.png": "texture",
    "bathroom_cool_gray.png": "texture",
    "public_stone_light_gray.png": "texture",
    "core_medium_gray.png": "texture",
    "terrace_green.png": "texture",
    "terrace_deep_green.png": "swatch",
    "equipment_pale_green.png": "swatch",
    "landscape_plants.png": "texture",
    "white_background.png": "background",
}


def main() -> int:
    parser = argparse.ArgumentParser(description="Validate bundled floor-plan material assets.")
    parser.add_argument("asset_dir", type=Path)
    args = parser.parse_args()

    failures: list[str] = []
    for name, kind in REQUIRED.items():
        path = args.asset_dir / name
        if not path.exists():
            failures.append(f"missing: {name}")
            continue
        try:
            with Image.open(path) as image:
                image.load()
                allowed_modes = {"RGB", "RGBA"} if kind == "background" else {"RGBA"}
                if image.mode not in allowed_modes:
                    failures.append(f"{name}: expected RGBA, got {image.mode}")
                if kind == "swatch" and image.size != (64, 64):
                    failures.append(f"{name}: expected 64x64 swatch, got {image.size}")
                if kind == "background" and image.size != (4963, 3508):
                    failures.append(f"{name}: expected 4963x3508, got {image.size}")
                print(f"ok {name} {image.size} {image.mode}")
        except Exception as exc:
            failures.append(f"{name}: {exc}")

    if failures:
        print("FAIL")
        print("\n".join(failures))
        return 1
    print(f"validated {len(REQUIRED)} material assets")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

