"""Let this PC read the GitHub repo with nobody signed in: a read-only deploy key (one time per PC).

    python -m scripts.deploy_key                        # create the key, register it on GitHub, use it for origin
    python -m scripts.deploy_key --forget-github-login   # then also remove the GitHub sign-in used for `git clone`

The update task runs without a password (S4U), so it cannot open the Windows Credential Manager where `git clone`
keeps the GitHub sign-in. A deploy key is a file, opens this one repository only and can only read. It is registered
with the sign-in git already has (git credential fill), so nothing is typed or copied. That sign-in can reach every
repository of the account, which is why a shared PC should forget it afterwards.
"""
from __future__ import annotations

import json
import os
import platform
import re
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SSH_DIR = Path.home() / ".ssh"
KEY = SSH_DIR / "translator_deploy"
KNOWN_HOSTS = SSH_DIR / "known_hosts_github"
API = "https://api.github.com"


def git(*args: str, input: str | None = None) -> str:
    p = subprocess.run(["git", *args], cwd=ROOT, input=input, capture_output=True, text=True, encoding="utf-8",
                       env={**os.environ, "GIT_TERMINAL_PROMPT": "0"})
    if p.returncode != 0:
        sys.exit(f"git {' '.join(args[:2])} failed: {(p.stderr.strip().splitlines() or ['?'])[-1]}")
    return p.stdout.strip()


def repo_name(url: str) -> str:
    """owner/name from an https or ssh GitHub URL."""
    m = re.search(r"github\.com[:/]([^/]+/[^/]+?)(?:\.git)?/?$", url)
    if not m:
        sys.exit(f"origin is not a GitHub repository: {url}")
    return m.group(1)


def ssh_command(key: Path = KEY, known_hosts: Path = KNOWN_HOSTS) -> str:
    # Forward slashes: git runs this through its own shell, which would eat backslashes.
    return (f'ssh -i "{key.as_posix()}" -o IdentitiesOnly=yes -o UserKnownHostsFile="{known_hosts.as_posix()}" '
            "-o StrictHostKeyChecking=yes")


def known_hosts_text(meta: dict) -> str:
    """GitHub's own host keys, fetched over HTTPS: no "trust this host?" guess on first connect."""
    return "".join(f"github.com {k}\n" for k in meta["ssh_keys"])


def api(method: str, path: str, token: str | None = None, body: dict | None = None) -> tuple[int, dict]:
    req = urllib.request.Request(API + path, method=method, data=json.dumps(body).encode() if body else None,
                                 headers={"Accept": "application/vnd.github+json", "User-Agent": "live-translator",
                                          **({"Authorization": f"Bearer {token}"} if token else {})})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read() or b"{}")


def github_login() -> str:
    """The token `git clone` already stored (Git Credential Manager), without showing it."""
    out = git("credential", "fill", input="protocol=https\nhost=github.com\n\n")
    token = dict(line.split("=", 1) for line in out.splitlines() if "=" in line).get("password", "")
    if not token:
        sys.exit("No GitHub sign-in found. Run `git fetch` once (a browser sign-in opens), then this again.")
    return token


def main() -> None:
    repo = repo_name(git("remote", "get-url", "origin"))
    SSH_DIR.mkdir(exist_ok=True)
    if not KEY.exists():
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", f"live-translator-{platform.node()}",
                        "-f", str(KEY)], check=True)
        print(f"Created {KEY}")
    status, meta = api("GET", "/meta")
    if status != 200:
        sys.exit(f"Could not read GitHub's host keys (HTTP {status})")
    KNOWN_HOSTS.write_text(known_hosts_text(meta), encoding="utf-8")

    if git("remote", "get-url", "origin").startswith("https://"):
        title = f"live-translator {platform.node()} (read-only, scripts/deploy_key.py)"
        status, body = api("POST", f"/repos/{repo}/keys", github_login(),
                           {"title": title, "key": Path(f"{KEY}.pub").read_text().strip(), "read_only": True})
        if status == 201:
            print(f"Registered a read-only deploy key on {repo}: {title}")
        elif status == 422 and "already" in json.dumps(body):
            print("This key is already registered on GitHub.")
        else:
            sys.exit(f"GitHub refused the key (HTTP {status}): {body.get('message', body)}")
        git("config", "core.sshCommand", ssh_command())
        git("remote", "set-url", "origin", f"git@github.com:{repo}.git")
    git("ls-remote", "--heads", "origin")   # proves the key works, with no prompt
    print(f"origin now reads {repo} with the deploy key (no sign-in needed).")

    if "--forget-github-login" in sys.argv:
        git("credential", "reject", input="protocol=https\nhost=github.com\n\n")
        print("Removed the GitHub sign-in from this PC (it could reach every repository of the account).")


if __name__ == "__main__":
    main()
