"""Stop the server before the Azure credit runs out, and start it again in the next billing month.

    python -m scripts.budget_guard           # at most once an hour (the update task calls it every 5 minutes)
    python -m scripts.budget_guard --now     # check now and print the numbers

The credit's remaining balance cannot be read for a Visual Studio subscription, so this compares what the billing
month has cost so far (Cost Management, ActualCost, BillingMonthToDate) with BUDGET_STOP_KRW from .env
(credit minus a margin: cost data arrives 8-24 hours late). At or above it, it leaves .budget_stop and restarts
the server, which ends the runs going on; while the file exists the server refuses new runs with a message (it
stays up, so /healthz and auto_update work as usual). When the month's cost is below the limit again (a new
billing month), the file goes and translating works again.
The e-mail comes from an Azure budget with the same amount, not from this PC.

Reads cost with the server's own sign-in (AZURE_CLIENT_ID in .env, role Cost Management Reader on the
subscription), or with an `az login` on this PC if that sign-in has no access. If cost cannot be read, nothing
changes: it never stops the server on a guess.
"""
from __future__ import annotations

import json
import os
import sys
import time
import urllib.request
from pathlib import Path

from scripts import auto_update

ROOT = auto_update.ROOT
STOP = ".budget_stop"          # app/main.py refuses new runs while this file exists
STAMP = ".budget-checked"
LAST = ".budget-last.json"     # the last cost read, for the hourly server record (scripts/metrics.py)
HOUR = 3600
SCOPE = "https://management.azure.com/.default"


def settings() -> tuple[str, float]:
    from dotenv import load_dotenv
    load_dotenv(ROOT / ".env")
    return os.environ.get("AZURE_SUBSCRIPTION_ID", "").strip(), float(os.environ.get("BUDGET_STOP_KRW") or 0)


def month_cost(subscription: str) -> tuple[float, str]:
    """(cost so far in this billing month, currency)."""
    from azure.identity import AzureCliCredential, EnvironmentCredential
    body = {"type": "ActualCost", "timeframe": "BillingMonthToDate",
            "dataset": {"granularity": "None", "aggregation": {"cost": {"name": "Cost", "function": "Sum"}}}}
    url = (f"https://management.azure.com/subscriptions/{subscription}/providers/Microsoft.CostManagement/query"
           "?api-version=2023-03-01")
    errors = []
    for credential in (EnvironmentCredential(), AzureCliCredential()):   # the server's sign-in first
        try:
            token = credential.get_token(SCOPE).token
            req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST",
                                         headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=60) as r:
                rows = json.load(r)["properties"]["rows"]
            return (float(rows[0][0]), str(rows[0][1])) if rows else (0.0, "")
        except Exception as exc:  # noqa: BLE001  (no sign-in, or no access: try the next one)
            errors.append(f"{type(credential).__name__}: {str(exc).splitlines()[0][:120]}")
    raise RuntimeError("; ".join(errors))


def decide(cost: float, limit: float, stopped: bool) -> str:
    if cost >= limit:
        return "stopped" if stopped else "stop"
    return "resume" if stopped else "ok"


def check(root: Path = ROOT, read_cost=month_cost, stop_server=auto_update.stop_server, force: bool = False,
          config=settings) -> str:
    subscription, limit = config()
    if not subscription or limit <= 0:
        return "off (set AZURE_SUBSCRIPTION_ID and BUDGET_STOP_KRW in .env)"
    stamp, stop = root / STAMP, root / STOP
    if not force and stamp.exists() and time.time() - stamp.stat().st_mtime < HOUR:
        return "checked within the hour"
    stamp.touch()
    try:
        cost, currency = read_cost(subscription)
    except Exception as exc:  # noqa: BLE001  (no access or no network: keep things as they are)
        auto_update.log(root, f"budget: could not read the cost ({str(exc).splitlines()[0][:200]})")
        return "unknown"
    (root / LAST).write_text(json.dumps({"cost": cost, "currency": currency, "limit": limit}), encoding="utf-8")
    action = decide(cost, limit, stop.exists())
    numbers = f"{cost:,.0f} of {limit:,.0f} {currency}".strip()
    if action == "stop":
        stop.touch()
        stop_server()
        auto_update.log(root, f"budget: paused translating, this billing month cost {numbers}")
    elif action == "resume":
        stop.unlink(missing_ok=True)
        auto_update.log(root, f"budget: below the limit again ({numbers}), translating works again")
    return f"{action}: {numbers}"


def main() -> None:
    print(check(force="--now" in sys.argv))


if __name__ == "__main__":
    main()
