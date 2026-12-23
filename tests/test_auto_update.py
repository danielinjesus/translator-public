import json
import subprocess

import pytest

from scripts import auto_update


def run(cwd, *args):
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=cwd, check=True,
                   capture_output=True)


@pytest.fixture
def repos(tmp_path):
    """origin (bare), dev (where code is written) and pc (the home server's clone)."""
    origin, dev, pc = tmp_path / "origin.git", tmp_path / "dev", tmp_path / "pc"
    run(tmp_path, "init", "-q", "--bare", "-b", "main", str(origin))
    run(tmp_path, "clone", "-q", str(origin), str(dev))
    (dev / "app.py").write_text("v1\n")
    run(dev, "add", ".")
    run(dev, "commit", "-q", "-m", "v1")
    run(dev, "push", "-q", "origin", "HEAD:main")
    run(tmp_path, "clone", "-q", str(origin), str(pc))
    return dev, pc


def push(dev, name="app.py", text="v2\n"):
    (dev / name).write_text(text)
    run(dev, "add", ".")
    run(dev, "commit", "-q", "-m", f"change {name}")
    run(dev, "push", "-q", "origin", "HEAD:main")


def head(repo):
    return auto_update.git(repo, "rev-parse", "HEAD")


class FakePC:
    def __init__(self, tests=True, healthy=True, busy=False, server_mode=True, ytdlp=None, cloudflared=None, version=""):
        self.calls, self._tests, self._healthy, self._busy, self._mode = [], tests, healthy, busy, server_mode
        self._ytdlp, self._cloudflared, self._version = ytdlp, cloudflared, version   # "" = the server cannot tell its commit: never stale

    def health(self):
        h = {"active_sessions": int(self._busy)}
        if self._version is not None:   # None = a server too old to say
            h["version"] = self._version
        return h

    def upgrade_ytdlp(self, root):
        self.calls.append("yt-dlp")
        return self._ytdlp

    def upgrade_cloudflared(self, root):
        if self._cloudflared is not None:
            self.calls.append("cloudflared")
        return self._cloudflared

    def restart_tunnel(self):
        self.calls.append("restart-tunnel")

    def server_mode(self):
        return self._mode

    def busy(self):
        return self._busy

    def stop_server(self):
        self.calls.append("stop")

    def wait_healthy(self):
        self.calls.append("healthy?")
        return self._healthy

    def run_tests(self, root):
        self.calls.append("tests")
        return self._tests

    def pip_install(self, root):
        self.calls.append("pip:" + ("held" if (root / auto_update.HOLD).exists() else "free"))


def test_a_server_behind_its_own_checkout_restarts(repos):
    """A commit made on the server PC moves the checkout but brings no update: the server must still restart."""
    dev, pc = repos
    current = head(pc)
    assert auto_update.update(pc, FakePC(version=current)) == "up to date"
    machine = FakePC(version="0" * 40)
    assert auto_update.update(pc, machine) == "restarted" and machine.calls[:2] == ["stop", "healthy?"]
    assert "restarted the server on" in (pc / "update.log").read_text(encoding="utf-8")
    assert "(it ran 0000000)" in (pc / "update.log").read_text(encoding="utf-8")
    assert auto_update.update(pc, FakePC(version=None)) == "restarted"           # too old to name its commit
    assert "(it ran an older commit)" in (pc / "update.log").read_text(encoding="utf-8")
    busy = FakePC(version="0" * 40, busy=True)
    assert auto_update.update(pc, busy) == "up to date" and "stop" not in busy.calls
    off = FakePC(version="0" * 40, server_mode=False)
    assert auto_update.update(pc, off) == "up to date" and "stop" not in off.calls
    (pc / "app.py").write_text("editing\n")                                      # uncommitted edit: wait
    editing = FakePC(version="0" * 40)
    assert auto_update.update(pc, editing) == "up to date" and "stop" not in editing.calls


def test_new_code_is_tested_then_the_server_restarts(repos):
    dev, pc = repos
    assert auto_update.update(pc, FakePC()) == "up to date"
    push(dev)
    machine = FakePC()
    assert auto_update.update(pc, machine, check_only=True).startswith("newer code")
    assert auto_update.update(pc, machine) == "deployed"
    assert head(pc) == head(dev)
    assert machine.calls == ["tests", "stop", "healthy?"]          # tested before the restart
    assert "deployed" in (pc / "update.log").read_text()


def test_failing_tests_keep_the_old_code_running(repos):
    dev, pc = repos
    old = head(pc)
    push(dev)
    machine = FakePC(tests=False)
    assert auto_update.update(pc, machine).startswith("rolled back")
    assert head(pc) == old and (pc / "app.py").read_text() == "v1\n"
    assert "stop" not in machine.calls                              # the running server was never touched


def test_a_server_that_does_not_come_back_is_rolled_back(repos):
    dev, pc = repos
    old = head(pc)
    push(dev)
    machine = FakePC(healthy=False)
    assert auto_update.update(pc, machine).startswith("rolled back")
    assert head(pc) == old
    assert machine.calls == ["tests", "stop", "healthy?", "stop"]  # restarted again on the old code


def test_waits_while_someone_is_watching(repos):
    dev, pc = repos
    old = head(pc)
    push(dev)
    assert auto_update.update(pc, FakePC(busy=True)) == "busy"
    assert head(pc) == old


def test_new_packages_install_while_the_server_is_held(repos):
    dev, pc = repos
    push(dev, "requirements.txt", "fastapi\n")
    machine = FakePC()
    assert auto_update.update(pc, machine) == "deployed"
    assert machine.calls == ["stop", "pip:held", "tests", "stop", "healthy?"]
    assert not (pc / auto_update.HOLD).exists()


def test_hand_edits_on_the_server_are_never_overwritten(repos):
    dev, pc = repos
    push(dev)
    (pc / "app.py").write_text("edited on the PC\n")
    assert auto_update.update(pc, FakePC()) == "local changes"
    assert (pc / "app.py").read_text() == "edited on the PC\n"


def test_hand_edits_in_other_files_do_not_stop_the_update(repos):
    """They stopped every update for 11 days (2026-10-18..30); git can bring the new code in beside them."""
    dev, pc = repos
    push(dev, "notes.txt", "n1\n")
    assert auto_update.update(pc, FakePC()) == "deployed"
    (pc / "notes.txt").write_text("edited on the PC\n")
    push(dev)
    assert auto_update.update(pc, FakePC()) == "deployed"
    assert head(pc) == head(dev) and (pc / "app.py").read_text() == "v2\n"
    assert (pc / "notes.txt").read_text() == "edited on the PC\n"
    assert "kept files changed by hand on this PC: notes.txt" in (pc / "update.log").read_text(encoding="utf-8")
    push(dev, text="v3\n")
    assert auto_update.update(pc, FakePC(tests=False)).startswith("rolled back")   # going back keeps them too
    assert (pc / "app.py").read_text() == "v2\n" and (pc / "notes.txt").read_text() == "edited on the PC\n"


def test_a_blocked_update_says_why_until_it_goes_through(repos):
    dev, pc = repos
    push(dev, "new.py", "x\n")
    (pc / "new.py").write_text("mine\n")                             # not committed here, added on GitHub
    assert auto_update.update(pc, FakePC()) == "local changes"
    blocked = pc / auto_update.BLOCKED
    assert json.loads(blocked.read_text(encoding="utf-8"))["files"] == ["new.py"]
    blocked.write_text(json.dumps({"since": "2026-10-29 12:04"}), encoding="utf-8")
    assert auto_update.update(pc, FakePC()) == "local changes"
    assert json.loads(blocked.read_text(encoding="utf-8"))["since"] == "2026-10-29 12:04"   # how long it waits
    (pc / "new.py").unlink()
    assert auto_update.update(pc, FakePC()) == "deployed" and not blocked.exists()


def test_without_server_mode_it_only_updates_the_files(repos):
    dev, pc = repos
    push(dev)
    machine = FakePC(server_mode=False)
    assert auto_update.update(pc, machine) == "deployed, restart by hand"
    assert machine.calls == ["tests"]


def test_yt_dlp_is_upgraded_once_a_day_and_the_server_picks_it_up(repos):
    _, pc = repos
    machine = FakePC(ytdlp="2026.10.15")
    assert auto_update.update(pc, machine) == "yt-dlp 2026.10.15"
    assert machine.calls == ["yt-dlp", "stop", "healthy?"]
    machine.calls.clear()
    assert auto_update.update(pc, machine) == "up to date"        # checked less than a day ago
    assert machine.calls == []


def test_cloudflared_is_upgraded_once_a_day_when_nobody_is_watching(repos):
    _, pc = repos
    busy = FakePC(cloudflared="2026.10.5", busy=True)
    assert auto_update.update(pc, busy) == "up to date"           # waits while someone is watching (WebSocket)
    assert "restart-tunnel" not in busy.calls
    machine = FakePC(cloudflared="2026.10.5")
    assert auto_update.update(pc, machine) == "cloudflared 2026.10.5"
    assert machine.calls == ["cloudflared", "restart-tunnel"]
    assert "cloudflared updated to 2026.10.5" in (pc / "update.log").read_text(encoding="utf-8")
    machine.calls.clear()
    assert auto_update.update(pc, machine) == "up to date"        # checked less than a day ago
    assert machine.calls == []


def test_the_downloaded_cloudflared_replaces_the_old_one(tmp_path, monkeypatch):
    """Windows: `cloudflared update` leaves cloudflared.exe.new beside the exe (seen 2026-10-30, stuck on 2026.10.1)."""
    from scripts import tunnel
    links = tmp_path / "Links"
    links.mkdir()
    (links / "cloudflared.exe").write_text("2026.10.1")
    download = "2026.10.6"

    def fake_run(args, **kwargs):
        if args[1:] == ["update"]:
            (links / "cloudflared.exe.new").write_text(download)
        return subprocess.CompletedProcess(args, 11)

    monkeypatch.setattr(tunnel, "WINGET_LINKS", links)
    monkeypatch.setattr(tunnel, "cloudflared", lambda: str(links / "cloudflared.exe"))
    monkeypatch.setattr(auto_update, "cloudflared_version", lambda exe: exe.read_text() if exe.exists() else "")
    monkeypatch.setattr(auto_update.subprocess, "run", fake_run)
    assert auto_update.upgrade_cloudflared(tmp_path) == "2026.10.6"
    assert (links / "cloudflared.exe").read_text() == "2026.10.6" and not (links / "cloudflared.exe.new").exists()
    assert (links / "cloudflared.exe.old").read_text() == "2026.10.1"

    download = ""                                                  # a download that does not run stays out
    assert auto_update.upgrade_cloudflared(tmp_path) is None
    assert (links / "cloudflared.exe").read_text() == "2026.10.6"
