"""Create or refresh .env on a new PC straight from Azure: run `az login` first, nothing to copy by hand.
It also lets the public page use this server (CORS_ORIGINS gets https://copilot.cloudaimarket.com).

    python -m scripts.make_env              # write .env (or refresh only the Azure lines of an existing one)
    python -m scripts.make_env --keyless    # leave SPEECH_KEY empty and sign in with Entra ID (needs the role)
    python -m scripts.make_env --check      # change nothing; say whether .env already matches Azure
    python -m scripts.make_env --service-principal
        # for a shared PC: create a sign-in for this PC alone that can use only this Foundry resource
        # (Speech + agents), put it in .env, no key. Then `az logout`, so your own Azure account
        # (which can create, delete and spend) is not left signed in on that PC.

Secrets are never printed. The defaults point at this project's resources; override them with
environment variables of the same name (TRANSLATOR_SUBSCRIPTION, TRANSLATOR_RESOURCE_GROUP,
TRANSLATOR_RESOURCE, TRANSLATOR_PROJECT, TRANSLATOR_MODEL).
"""
from __future__ import annotations

import json
import os
import platform
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ENV, EXAMPLE = ROOT / ".env", ROOT / ".env.example"

# Where the Foundry resource (Speech + agents) lives: the Visual Studio Enterprise subscription
SUBSCRIPTION = os.environ.get("TRANSLATOR_SUBSCRIPTION", "00000000-0000-0000-0000-000000000000")
RESOURCE_GROUP = os.environ.get("TRANSLATOR_RESOURCE_GROUP", "rg-translator")
RESOURCE = os.environ.get("TRANSLATOR_RESOURCE", "translator-foundry")
PROJECT = os.environ.get("TRANSLATOR_PROJECT", "translator")
MODEL = os.environ.get("TRANSLATOR_MODEL", "gpt-6-luna")
# The public page (copilot.cloudaimarket.com/4) runs on this server through the tunnel only if it is allowed
PUBLIC_SITE = os.environ.get("TRANSLATOR_PUBLIC_SITE", "https://copilot.cloudaimarket.com")
SECRETS = {"SPEECH_KEY", "AZURE_CLIENT_SECRET"}
# "Foundry User" (formerly "Azure AI User"): reads the resource and uses its data plane (Speech, agents, models).
# It cannot list keys, change the resource or touch anything else in the subscription.
FOUNDRY_USER_ROLE = "53ca6127-db72-4b80-b1b0-d745d6d5456d"
SECRET_YEARS = "1"


def az(*args: str, subscription: bool = True, output: str = "tsv") -> str:
    exe = shutil.which("az") or shutil.which("az.cmd")
    if not exe:
        sys.exit("Azure CLI not found. Run scripts\\setup.bat (or: winget install -e --id Microsoft.AzureCLI), "
                 "open a new window and run `az login`.")
    extra = ["--subscription", SUBSCRIPTION] if subscription else []
    p = subprocess.run([exe, *args, *extra, "-o", output], capture_output=True, text=True, encoding="utf-8")
    if p.returncode != 0:
        last = (p.stderr.strip().splitlines() or ["unknown error"])[-1]
        sys.exit(f"az {' '.join(args[:3])} failed: {last}\n"
                 f"Run `az login` with the account that can read {RESOURCE} in subscription {SUBSCRIPTION}.")
    return p.stdout.strip()


def azure_values(keyless: bool) -> dict[str, str]:
    show = ["cognitiveservices", "account", "show", "-n", RESOURCE, "-g", RESOURCE_GROUP]
    endpoint = az(*show, "--query", "properties.endpoint")
    subdomain = az(*show, "--query", "properties.customSubDomainName") or RESOURCE
    key = "" if keyless else az("cognitiveservices", "account", "keys", "list",
                                "-n", RESOURCE, "-g", RESOURCE_GROUP, "--query", "key1")
    return {
        "SPEECH_ENDPOINT": endpoint,
        "SPEECH_KEY": key,
        "FOUNDRY_PROJECT_ENDPOINT": f"https://{subdomain}.services.ai.azure.com/api/projects/{PROJECT}",
        "FOUNDRY_MODEL": MODEL,
        "MOCK_MODE": "false",
    }


def principal_name(computer: str | None = None) -> str:
    return f"live-translator-{(computer or platform.node() or 'pc').lower()}"


def service_principal() -> dict[str, str]:
    """A sign-in for this PC alone, limited to the one Foundry resource. Run again to get a fresh secret."""
    rid = az("cognitiveservices", "account", "show", "-n", RESOURCE, "-g", RESOURCE_GROUP, "--query", "id")
    sp = json.loads(az("ad", "sp", "create-for-rbac", "--name", principal_name(), "--role", FOUNDRY_USER_ROLE,
                       "--scopes", rid, "--years", SECRET_YEARS, subscription=False, output="json"))
    return {"AZURE_TENANT_ID": sp["tenant"], "AZURE_CLIENT_ID": sp["appId"], "AZURE_CLIENT_SECRET": sp["password"]}


def cors_origins(current: str, site: str = PUBLIC_SITE) -> str:
    """Add the public site to CORS_ORIGINS, keeping any sites already listed."""
    sites = [s.strip().rstrip("/") for s in current.split(",") if s.strip()]
    return ",".join(sites if site.rstrip("/") in sites else [*sites, site.rstrip("/")])


def read_env(path: Path) -> dict[str, str]:
    values = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if line and not line.lstrip().startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            values[k.strip()] = v.strip()
    return values


def write_env(new: dict[str, str]) -> None:
    # Keep every other line (comments, your own settings) exactly as it is; only swap the Azure lines.
    base = ENV if ENV.exists() else EXAMPLE
    lines, done = [], set()
    for line in base.read_text(encoding="utf-8").splitlines():
        k = line.split("=", 1)[0].strip() if "=" in line and not line.lstrip().startswith("#") else ""
        if k in new:
            lines.append(f"{k}={new[k]}")
            done.add(k)
        else:
            lines.append(line)
    lines += [f"{k}={v}" for k, v in new.items() if k not in done]
    ENV.write_text("\n".join(lines) + "\n", encoding="utf-8")


def show(name: str, value: str) -> str:
    if name in SECRETS:
        return "(set)" if value else "(empty: Entra ID sign-in)"
    return value


def main() -> None:
    current = read_env(ENV) if ENV.exists() else {}
    check, own_principal = "--check" in sys.argv, "--service-principal" in sys.argv and "--check" not in sys.argv
    # A PC that already has its own sign-in stays keyless (the key could do more than that sign-in can)
    keyless = "--keyless" in sys.argv or own_principal or bool(current.get("AZURE_CLIENT_ID"))
    print(f"Reading {RESOURCE} in {RESOURCE_GROUP} ...", flush=True)
    new = azure_values(keyless)
    new["CORS_ORIGINS"] = cors_origins(current.get("CORS_ORIGINS", ""))
    if check:
        if not ENV.exists():
            sys.exit(".env does not exist yet. Run without --check to create it.")
        same = True
        for k, v in new.items():
            ok = current.get(k, "") == v
            same &= ok
            print(f"{'same     ' if ok else 'DIFFERENT'} {k}")
        sys.exit(0 if same else 1)
    if own_principal:
        print(f"Creating the sign-in {principal_name()} (role Foundry User on {RESOURCE} only) ...", flush=True)
        new.update(service_principal())
    write_env(new)
    for k, v in new.items():
        print(f"  {k} = {show(k, v)}")
    print(f"Wrote {ENV}. Next: scripts\\selfcheck.bat, then scripts\\run.bat")
    if own_principal:
        print(f"The secret expires in {SECRET_YEARS} year: run this again before then. "
              "Now sign your own account out of this PC: az logout")


if __name__ == "__main__":
    main()
