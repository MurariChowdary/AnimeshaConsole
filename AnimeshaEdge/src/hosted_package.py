"""Build the hosted console's upload: one zip for cPanel's File Manager.

    python -m src.hosted_package                 -> dist/animesha-cpanel.zip (+ the folder)
    python -m src.hosted_package --out <folder>  build the folder somewhere else (tests)

The zip is hosted/cpanel/ plus the site console's own pages from src/web, so the
console people use from anywhere is always the one the edge PC serves -- one
app, two places. Nothing secret goes in: config.php is written on the server
by setup.php, and site keys exist only on the edge PCs.
"""

from __future__ import annotations

import argparse
import shutil
import sys
import zipfile
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
HOSTED = REPO / "hosted" / "cpanel"
WEB = REPO / "src" / "web"
FROM_WEB = ("index.html", "app.js", "app.css")
NEVER = {"config.php"}  # a developer's local test config must never ship


def build(out: Path) -> list[str]:
    if out.exists():
        shutil.rmtree(out)
    shutil.copytree(HOSTED, out, ignore=lambda _d, names: [n for n in names if n in NEVER or n == "README.md"])
    static = out / "static"
    static.mkdir(exist_ok=True)
    for name in FROM_WEB:
        shutil.copy2(WEB / name, static / name)
    shutil.copy2(REPO / "assets" / "animesha.png", static / "animesha.png")
    return sorted(str(p.relative_to(out)).replace("\\", "/") for p in out.rglob("*") if p.is_file())


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build the cPanel upload for the hosted console.")
    parser.add_argument("--out", default=str(REPO / "dist" / "animesha-cpanel"))
    args = parser.parse_args(argv)
    out = Path(args.out)
    files = build(out)
    archive = out.with_suffix(".zip")
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as bundle:
        for name in files:
            bundle.write(out / name, f"animesha/{name}")
    print(f"Built {archive} ({len(files)} files)")
    print("Upload it in cPanel > File Manager > public_html, Extract, then open "
          "https://yourdomain/animesha/setup.php -- see hosted/cpanel/README.md.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
