"""Connect this PC to the public address through a Cloudflare Tunnel (one time per PC).

    python -m scripts.tunnel            # log in if needed, create or reuse the tunnel, route DNS, write config
    python -m scripts.tunnel --status   # change nothing; is the tunnel up, does the public address answer
    python -m scripts.tunnel --relink   # log in again and redo it all (otherwise a connected PC only
                                        #   rewrites its config); --keep-login keeps cert.pem afterwards

copilot.cloudaimarket.com/4 calls https://translator.cloudaimarket.com, and the tunnel carries that to
http://localhost:8000 on this PC. Every PC logs in to Cloudflare itself (`cloudflared tunnel login`), so no
secret is copied between PCs: a PC that did not create the tunnel fetches its own credentials file with
`cloudflared tunnel token --cred-file`. scripts\\run.bat starts the tunnel when the config file exists.
Override the defaults with TRANSLATOR_TUNNEL, TRANSLATOR_HOSTNAME, TRANSLATOR_PORT.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path

NAME = os.environ.get("TRANSLATOR_TUNNEL", "translator")
HOSTNAME = os.environ.get("TRANSLATOR_HOSTNAME", "translator.cloudaimarket.com")
SERVICE = f"http://127.0.0.1:{os.environ.get('TRANSLATOR_PORT', '8000')}"   # IPv4: the server listens on 0.0.0.0, and "localhost" may resolve to ::1
CF_DIR = Path.home() / ".cloudflared"
CERT = CF_DIR / "cert.pem"
CONFIG = CF_DIR / f"{NAME}.yml"   # scripts\_tunnel.bat looks for this file
# What copilot.cloudaimarket.com/4 calls (static/app.js): /api/config, /api/analyze, /api/describe, /ws; and "/",
# where the server shows the admin sign-in to visitors from the internet (never the local app)
PUBLIC_PATHS = r"^/(api/|ws$|healthz$|$)"

# winget installs the MSI here; a window opened before the install does not have it on PATH yet.
# auto_update places a writable copy in WinGet\Links so S4U tasks can self-update cloudflared without UAC.
WINGET_LINKS = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local")) / "Microsoft" / "WinGet" / "Links"
INSTALL_DIRS = [os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"),
                os.environ.get("ProgramFiles", r"C:\Program Files")]


def cloudflared() -> str:
    linked = WINGET_LINKS / "cloudflared.exe"
    if linked.exists():
        return str(linked)
    found = shutil.which("cloudflared")
    if found:
        return found
    for base in INSTALL_DIRS:
        exe = Path(base) / "cloudflared" / "cloudflared.exe"
        if exe.exists():
            return str(exe)
    sys.exit("cloudflared not found. Run scripts\\tunnel.bat (it installs it), "
             "or: winget install -e --id Cloudflare.cloudflared")


def cf(*args: str, capture: bool = True) -> subprocess.CompletedProcess:
    p = subprocess.run([cloudflared(), *args], capture_output=capture, text=True, encoding="utf-8")
    if p.returncode != 0:
        detail = (p.stderr or p.stdout or "").strip().splitlines() if capture else []
        sys.exit(f"cloudflared {' '.join(args[:3])} failed: {(detail or ['see the messages above'])[-1]}")
    return p


def find_tunnel(listing: str, name: str = NAME) -> str | None:
    """The id of the tunnel called `name` in `cloudflared tunnel list -o json` output (lists live ones only)."""
    for t in json.loads(listing or "[]") or []:
        if t.get("name") == name:
            return t["id"]
    return None


def config_text(tunnel_id: str, cred: Path, hostname: str = HOSTNAME, service: str = SERVICE) -> str:
    # Single quotes: YAML reads Windows backslashes literally. The server's own page and its files stay on the
    # home network (any other path gets the catch-all 404, which every config must end with).
    return (f"tunnel: {tunnel_id}\n"
            f"credentials-file: '{cred}'\n"
            f"ingress:\n"
            f"  - hostname: {hostname}\n"
            f"    path: '{PUBLIC_PATHS}'\n"
            f"    service: {service}\n"
            f"  - service: http_status:404\n")


def tunnel_id() -> str | None:
    return find_tunnel(cf("tunnel", "list", "--name", NAME, "-o", "json").stdout)


def configured_id(text: str) -> str | None:
    """The tunnel id in an existing config file."""
    for line in text.splitlines():
        if line.startswith("tunnel:"):
            return line.split(":", 1)[1].strip() or None
    return None


def http_status(url: str) -> str:
    # Cloudflare turns away Python's default User-Agent (403) before the request reaches the tunnel
    req = urllib.request.Request(url, headers={"User-Agent": "live-translator-status/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return str(r.status)
    except urllib.error.HTTPError as exc:
        return str(exc.code)
    except OSError as exc:
        return f"no answer ({exc.__class__.__name__})"


def status() -> None:
    """Needs no Cloudflare login: looks at this PC and asks the public address like a visitor would."""
    running = "cloudflared.exe" in subprocess.run(["tasklist", "/fi", "imagename eq cloudflared.exe"],
                                                  capture_output=True, text=True).stdout
    config = "exists" if CONFIG.exists() else r"missing: run scripts\tunnel.bat"
    process = "running" if running else r"not running (scripts\run.bat starts it)"
    print(f"config            {CONFIG} ({config})")
    print(f"tunnel process    {process}")
    print(f"local server      {SERVICE}/healthz -> {http_status(SERVICE + '/healthz')}")
    print(f"public address    https://{HOSTNAME}/healthz -> {http_status(f'https://{HOSTNAME}/healthz')}  (200 = working)")
    print(f"admin sign-in     https://{HOSTNAME}/ -> {http_status(f'https://{HOSTNAME}/')}  (200 = working)")
    print(f"kept private      https://{HOSTNAME}/static/app.js -> "
          f"{http_status(f'https://{HOSTNAME}/static/app.js')}  (404 = correct)")


def refresh_config() -> bool:
    """Already connected on this PC: rewrite the config (new rules) without logging in again."""
    tid = configured_id(CONFIG.read_text(encoding="utf-8")) if CONFIG.exists() else None
    cred = CF_DIR / f"{tid}.json"
    if not tid or not cred.exists():
        return False
    CONFIG.write_text(config_text(tid, cred), encoding="utf-8")
    cf("--config", str(CONFIG), "tunnel", "ingress", "validate")
    print(f"Already connected (tunnel {tid}). Refreshed {CONFIG}. To redo DNS or the tunnel: --relink")
    return True


def sync_config() -> bool:
    """Server mode, after every update check: when the code's rules (PUBLIC_PATHS) differ from the config on this
    PC, rewrite it and return True (the caller restarts cloudflared, which reads it only when it starts)."""
    if not CONFIG.exists():
        return False
    old = CONFIG.read_text(encoding="utf-8")
    tid = configured_id(old)
    cred = CF_DIR / f"{tid}.json"
    if not tid or not cred.exists():
        return False
    new = config_text(tid, cred)
    if new == old:
        return False
    CONFIG.write_text(new, encoding="utf-8")
    return True


def main() -> None:
    if "--status" in sys.argv:
        status()
        return
    if "--relink" not in sys.argv and refresh_config():
        return

    if not CERT.exists():
        print("A browser opens: sign in to Cloudflare and pick the zone cloudaimarket.com.", flush=True)
        cf("tunnel", "login", capture=False)
    if not CERT.exists():
        sys.exit(f"Login did not finish ({CERT} is missing). Run scripts\\tunnel.bat again.")

    tid = tunnel_id()
    if tid:
        print(f"Reusing tunnel {NAME} ({tid})")
    else:
        cf("tunnel", "create", NAME)
        tid = tunnel_id() or sys.exit(f"Created tunnel {NAME} but cannot find it in the list.")
        print(f"Created tunnel {NAME} ({tid})")

    cred = CF_DIR / f"{tid}.json"
    if not cred.exists():   # the tunnel was made on another PC: fetch this PC's own copy
        cf("tunnel", "token", "--cred-file", str(cred), NAME)
        print(f"Fetched credentials into {cred}")

    cf("tunnel", "route", "dns", "--overwrite-dns", NAME, HOSTNAME)
    print(f"DNS: {HOSTNAME} -> tunnel {NAME}")

    CONFIG.write_text(config_text(tid, cred), encoding="utf-8")
    cf("--config", str(CONFIG), "tunnel", "ingress", "validate")
    print(f"Wrote {CONFIG}: {HOSTNAME} -> {SERVICE}")
    if "--keep-login" not in sys.argv:
        # cert.pem can create, delete and re-route tunnels for the whole zone; running this one tunnel needs only
        # the credentials file, which can do nothing else. Don't leave the bigger key on a shared PC.
        CERT.unlink(missing_ok=True)
        print(f"Removed the Cloudflare login ({CERT}); running the tunnel does not need it.")
    print("Next: scripts\\run.bat starts the server and the tunnel together. "
          "Run the tunnel on one PC at a time (two PCs would share the visitors).")


if __name__ == "__main__":
    main()
