"""Keep this PC on the latest code: fetch, fast-forward, test, restart, and go back if anything fails.

    python -m scripts.auto_update           # once (the "Live Translator Update" task runs this every 5 minutes)
    python -m scripts.auto_update --check   # only say whether GitHub has newer code

Pull, not push: the home PC asks GitHub, so no port is opened and no runner is installed. It reads the repo with a
read-only deploy key (scripts/deploy_key.py). New code goes live only if the tests pass on this PC and the server
answers /healthz afterwards; otherwise the previous commit comes back. It waits while someone is watching.
Files changed by hand on this PC are kept: the update goes ahead when GitHub did not change the same files, and
otherwise waits, with the reason in .update-blocked (shown on /healthz and the admin page).
Once a day it also upgrades yt-dlp (YouTube changes often). Everything it does is written to update.log.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.request
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PORT = int(os.environ.get("TRANSLATOR_PORT", "8000"))
HEALTH = f"http://127.0.0.1:{PORT}/healthz"
SERVER_TASK = "Live Translator Server"
HOLD = ".hold"           # serve.bat does not start the server while this file exists
LOG_MAX = 5_000_000


def log(root: Path, msg: str) -> None:
    line = f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {msg}"
    print(line, flush=True)
    path = root / "update.log"
    if path.exists() and path.stat().st_size > LOG_MAX:
        path.replace(root / "update.old.log")
    with path.open("a", encoding="utf-8") as f:
        f.write(line + "\n")


def git(root: Path, *args: str) -> str:
    # core.quotepath=off: file names as they are (수정기록.md), not "\354\210…"
    p = subprocess.run(["git", "-c", "core.quotepath=off", *args], cwd=root, capture_output=True, text=True,
                       encoding="utf-8", env={**os.environ, "GIT_TERMINAL_PROMPT": "0"})
    if p.returncode != 0:
        raise RuntimeError(f"git {' '.join(args[:2])}: {(p.stderr.strip().splitlines() or ['failed'])[-1]}")
    return p.stdout.strip()


def needs_install(files: list[str]) -> bool:
    return any(Path(f).name.startswith("requirements") for f in files)


# ------------------------------------------------------------------ this PC (replaced in tests)
def server_mode() -> bool:
    """Only a server-mode PC restarts by itself; with run.bat the person at the PC restarts it."""
    return subprocess.run(["schtasks", "/query", "/tn", SERVER_TASK], capture_output=True).returncode == 0


def health() -> dict | None:
    try:
        with urllib.request.urlopen(HEALTH, timeout=5) as r:
            return json.load(r)
    except OSError:
        return None


def busy() -> bool:
    h = health()
    return bool(h and h.get("active_sessions"))


def stop_server() -> None:
    """Ends the server process on the port; serve.bat starts it again (from the new code) unless HOLD exists."""
    out = subprocess.run(["netstat", "-ano", "-p", "TCP"], capture_output=True, text=True).stdout
    for line in out.splitlines():
        parts = line.split()
        if len(parts) >= 5 and parts[1].endswith(f":{PORT}") and parts[3] == "LISTENING":
            subprocess.run(["taskkill", "/pid", parts[4], "/f"], capture_output=True)


def wait_healthy(timeout: float = 180) -> bool:
    end = time.monotonic() + timeout
    time.sleep(5)   # let the old process go away first
    while time.monotonic() < end:
        if health():
            return True
        time.sleep(3)
    return False


def run_tests(root: Path) -> bool:
    p = subprocess.run([sys.executable, "-m", "pytest", "-q", "-x", "-p", "no:cacheprovider"], cwd=root,
                       capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=1200)
    summary = (p.stdout.strip().splitlines() or ["no output"])[-1]
    log(root, f"tests: {summary}")
    return p.returncode == 0


def pip_install(root: Path) -> None:
    subprocess.run([sys.executable, "-m", "pip", "install", "-q", "-r", "requirements-dev.txt"], cwd=root, check=True)


def ytdlp_version() -> str:
    p = subprocess.run([sys.executable, "-c", "import importlib.metadata as m; print(m.version('yt-dlp'))"],
                       capture_output=True, text=True)
    return p.stdout.strip()


def upgrade_ytdlp(root: Path) -> str | None:
    """YouTube changes often and yt-dlp follows within days. Returns the new version if it changed."""
    before = ytdlp_version()
    subprocess.run([sys.executable, "-m", "pip", "install", "-q", "-U", "yt-dlp"], cwd=root, capture_output=True)
    after = ytdlp_version()
    return after if after != before else None


def cloudflared_version(exe: str | Path) -> str:
    """'2026.10.5' from `cloudflared --version`, or '' if it cannot run."""
    try:
        p = subprocess.run([str(exe), "--version"], capture_output=True, text=True, timeout=15)
    except (OSError, subprocess.SubprocessError):
        return ""
    m = re.search(r"version (\S+)", p.stdout + p.stderr)
    return m.group(1) if p.returncode == 0 and m else ""


def tunnel_version(root: Path = ROOT) -> str:
    """The version the running tunnel logged when it last started (tunnel.log), if any."""
    log_file = root / "tunnel.log"
    if not log_file.exists():
        return ""
    try:
        text = log_file.read_text(encoding="utf-8", errors="replace")[-65536:]
    except OSError:
        return ""
    matches = re.findall(r"INF Version (\S+)", text)
    return matches[-1] if matches else ""


def upgrade_cloudflared(root: Path = ROOT) -> str | None:
    r"""Updates cloudflared into %LOCALAPPDATA%\Microsoft\WinGet\Links (ahead of Program Files on PATH in
    _env.bat, and writable without administrator rights by the S4U update task). Returns the new version when the
    binary or the running tunnel was on an older one."""
    from scripts import tunnel
    links = tunnel.WINGET_LINKS
    target = links / "cloudflared.exe"
    try:
        src = Path(tunnel.cloudflared())
    except SystemExit:
        return None
    before = tunnel_version(root) or cloudflared_version(target if target.exists() else src)
    try:
        links.mkdir(parents=True, exist_ok=True)
        if not target.exists():
            shutil.copy2(src, target)
        (links / "cloudflared.exe.old").unlink(missing_ok=True)
        subprocess.run([str(target), "update"], capture_output=True, text=True, timeout=180)
        put_in_place(links)
    except (OSError, subprocess.SubprocessError):
        return None
    after = cloudflared_version(target)
    return after if after and after != before else None


def put_in_place(links: Path) -> None:
    """On Windows `cloudflared update` only downloads cloudflared.exe.new beside the exe and leaves the swap to
    whoever restarts it: swap it in here (a running exe can be renamed, not overwritten). A download that does not
    run stays out."""
    new, target = links / "cloudflared.exe.new", links / "cloudflared.exe"
    if new.exists() and cloudflared_version(new):
        target.replace(links / "cloudflared.exe.old")
        new.replace(target)


def restart_tunnel() -> None:
    subprocess.run(["taskkill", "/im", "cloudflared.exe", "/f"], capture_output=True)


class Machine:
    """What update() does to this PC, kept in one place so the tests can stand in for it."""
    server_mode = staticmethod(server_mode)
    health = staticmethod(health)
    busy = staticmethod(busy)
    stop_server = staticmethod(stop_server)
    wait_healthy = staticmethod(wait_healthy)
    run_tests = staticmethod(run_tests)
    pip_install = staticmethod(pip_install)
    upgrade_ytdlp = staticmethod(upgrade_ytdlp)
    upgrade_cloudflared = staticmethod(upgrade_cloudflared)
    restart_tunnel = staticmethod(restart_tunnel)


YTDLP_STAMP = ".ytdlp-checked"
CLOUDFLARED_STAMP = ".cloudflared-checked"
BLOCKED = ".update-blocked"   # why GitHub's code is not coming in (app/admin.py shows it)
DAY = 24 * 3600


def blocked(root: Path, reason: str, files: list[str] | None = None) -> None:
    """Remembers why the update waits; "since" stays from the first time, so the admin page shows how long."""
    path = root / BLOCKED
    try:
        since = json.loads(path.read_text(encoding="utf-8"))["since"]
    except (OSError, ValueError, KeyError, TypeError):
        since = f"{datetime.now():%Y-%m-%d %H:%M}"
    path.write_text(json.dumps({"since": since, "reason": reason, "files": files or []}, ensure_ascii=False),
                    encoding="utf-8")


def daily_ytdlp(root: Path, pc: type[Machine] | Machine) -> str | None:
    stamp = root / YTDLP_STAMP
    if stamp.exists() and time.time() - stamp.stat().st_mtime < DAY:
        return None
    stamp.touch()
    version = pc.upgrade_ytdlp(root)
    if not version:
        return None
    log(root, f"yt-dlp updated to {version}")
    if pc.server_mode() and not pc.busy():   # if busy, the next restart picks it up
        pc.stop_server()
        pc.wait_healthy()
    return f"yt-dlp {version}"


def daily_cloudflared(root: Path, pc: type[Machine] | Machine) -> str | None:
    stamp = root / CLOUDFLARED_STAMP
    if stamp.exists() and time.time() - stamp.stat().st_mtime < DAY:
        return None
    if pc.server_mode() and pc.busy():
        return None   # restarting the tunnel drops live WebSockets: wait until nobody is watching
    stamp.touch()
    version = pc.upgrade_cloudflared(root)
    if not version:
        return None
    log(root, f"cloudflared updated to {version}")
    if pc.server_mode():
        pc.restart_tunnel()
    return f"cloudflared {version}"


def stale_server(root: Path, pc: type[Machine] | Machine, head: str) -> str | None:
    """The checkout is current but the server runs older code (a commit made on this PC, which no update
    brings): restart it when nobody is watching. /healthz names the server's commit; a server too old to name
    it counts as stale, an empty name (git failed there) never does."""
    if git(root, "status", "--porcelain", "--untracked-files=no"):
        return None   # someone is editing here: wait until it is committed
    h = pc.server_mode() and pc.health()
    if not h or h.get("version", "-") in (head, "") or h.get("active_sessions"):
        return None
    pc.stop_server()
    if not pc.wait_healthy():
        log(root, f"restart for {head[:7]}: the server did not come back")
        return "restart failed"
    ran = h.get("version")
    log(root, f"restarted the server on {head[:7]} (it ran {ran[:7] if ran else 'an older commit'})")
    return "restarted"


# ------------------------------------------------------------------ the update
def update(root: Path = ROOT, pc: type[Machine] | Machine = Machine, check_only: bool = False) -> str:
    branch = git(root, "rev-parse", "--abbrev-ref", "HEAD")
    git(root, "fetch", "--quiet", "origin", branch)
    old, new = git(root, "rev-parse", "HEAD"), git(root, "rev-parse", f"origin/{branch}")
    if old == new:
        if check_only:
            return "up to date"
        (root / BLOCKED).unlink(missing_ok=True)
        return (stale_server(root, pc, old) or daily_ytdlp(root, pc)
                or daily_cloudflared(root, pc) or "up to date")
    if check_only:
        return f"newer code on GitHub: {old[:7]} -> {new[:7]}"
    files = git(root, "diff", "--name-only", "--no-renames", old, new).splitlines()   # a rename: both names
    mine = git(root, "diff", "--name-only", "HEAD").splitlines()                      # changed here, not committed
    clash = sorted(set(files) & {*mine, *git(root, "ls-files", "--others", "--exclude-standard").splitlines()})
    if clash:
        log(root, f"skipped: files were changed by hand on this PC and on GitHub ({', '.join(clash)})")
        blocked(root, "local changes", clash)
        return "local changes"
    if git(root, "merge-base", old, new) != old:
        log(root, f"skipped: {branch} on GitHub does not continue from {old[:7]} (history rewritten?)")
        blocked(root, "diverged")
        return "diverged"
    restart = pc.server_mode()
    if restart and pc.busy():
        return "busy"   # someone is watching: try again in 5 minutes (a run lasts at most 30)

    (root / BLOCKED).unlink(missing_ok=True)
    git(root, "merge", "--ff-only", "--quiet", new)
    log(root, f"update {old[:7]} -> {new[:7]} ({len(files)} files)")
    if mine:
        log(root, f"kept files changed by hand on this PC: {', '.join(mine)}")
    hold = root / HOLD

    def back(reason: str) -> str:
        git(root, "reset", "--keep" if mine else "--hard", "--quiet", old)   # --keep leaves the hand edits
        if needs_install(files):
            pc.pip_install(root)
        log(root, f"rolled back to {old[:7]}: {reason}")
        return f"rolled back ({reason})"

    try:
        if needs_install(files):
            if restart:   # packages in use cannot be replaced: stop first, start after
                hold.touch()
                pc.stop_server()
            pc.pip_install(root)
        if not pc.run_tests(root):
            return back("tests failed")
        if not restart:
            log(root, f"deployed {new[:7]} (not in server mode: restart run.bat to use it)")
            return "deployed, restart by hand"
        hold.unlink(missing_ok=True)
        pc.stop_server()
        if not pc.wait_healthy():
            result = back("server did not come back")
            pc.stop_server()
            return result
        log(root, f"deployed {new[:7]}")
        return "deployed"
    finally:
        hold.unlink(missing_ok=True)


def sync_tunnel(root: Path = ROOT) -> None:
    """The tunnel's rules live in the code (scripts/tunnel.py); a deploy that changed them reaches cloudflared
    here: rewrite its config and end it, and tunnel_loop.bat starts it again within 30 seconds."""
    from scripts import tunnel
    if server_mode() and tunnel.sync_config():
        restart_tunnel()
        log(root, "tunnel: new rules from the code, restarted cloudflared")


def main() -> None:
    try:
        if "--check" not in sys.argv:
            sync_tunnel()
        print(update(check_only="--check" in sys.argv))
    except Exception as exc:  # noqa: BLE001  (the task runs every 5 minutes; the log says why it stopped)
        log(ROOT, f"error: {exc}")
        sys.exit(1)


if __name__ == "__main__":
    main()
