"""Copy the front end into a static site folder, pointed at a remote translator server.

The public pages (copilot.cloudaimarket.com/4 and /5 on Azure Static Web Apps) show this app in an
iframe. The browser then talks straight to the server on the home PC through its tunnel address, so
the server must list the site in CORS_ORIGINS.

One front end, two pages: "video" (/4: a YouTube link or a shared tab, the default) and "phone"
(/5: the speech around you, the camera, a photo). Both use the same server.

Usage: python scripts/build_public_page.py <out_dir> <backend_url> [video|phone]
  e.g. python scripts/build_public_page.py ..\\copilot-site\\4\\live https://translator.cloudaimarket.com
       python scripts/build_public_page.py ..\\copilot-site\\5\\live https://translator.cloudaimarket.com phone
"""
from __future__ import annotations

import re
import shutil
import sys
from pathlib import Path

STATIC = Path(__file__).resolve().parents[1] / "static"
MODES = ("video", "phone")


def build(out_dir: Path, backend: str, mode: str = "video") -> None:
    if mode not in MODES:
        raise SystemExit(f"mode must be one of {', '.join(MODES)}, got {mode!r}")
    if not re.fullmatch(r"https://[A-Za-z0-9.-]+(:\d+)?", backend.rstrip("/")):
        raise SystemExit(f"backend must be an https origin like https://translator.example.com, got {backend!r}")
    out_dir.mkdir(parents=True, exist_ok=True)
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    for name in ("style.css", "app.js"):
        if f'"/static/{name}"' not in html:
            raise SystemExit(f"static/index.html no longer loads /static/{name}; update this script")
        html = html.replace(f'"/static/{name}"', f'"{name}"')  # relative: the page lives in a sub-folder
        shutil.copy2(STATIC / name, out_dir / name)
    html = html.replace('<script src="app.js"></script>',
                        f'<script>window.TRANSLATOR_BACKEND = "{backend.rstrip("/")}"; '
                        f'window.TRANSLATOR_MODE = "{mode}";</script>\n'
                        '  <script src="app.js"></script>')
    (out_dir / "index.html").write_text(html, encoding="utf-8", newline="\n")
    print(f"wrote {out_dir} ({mode} page, backend {backend})")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # folder names may not be ASCII
    if len(sys.argv) not in (3, 4):
        raise SystemExit(__doc__)
    build(Path(sys.argv[1]), *sys.argv[2:])
