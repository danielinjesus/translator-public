"""Hourly record of how the server PC is doing, for the graph at /api/metrics (logs/metrics.csv).

    python -m scripts.metrics          # one sample (the update task runs this every 5 minutes)
    python -m scripts.metrics --now    # print a sample without recording it

Every run takes one sample; when the clock passes the hour, the samples of the hour that ended become one row:
CPU as the average over the whole hour (from the system's own CPU time counters, so a busy minute between two
samples still counts), memory at its lowest free / highest used, users at their highest, and how often the server
answered locally and through the public address. Updates are not recorded here: the graph reads them from
update.log. The state between runs lives in .metrics-state.json.
"""
from __future__ import annotations

import csv
import ctypes
import json
import os
import shutil
import subprocess
import sys
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

from scripts import auto_update

ROOT = auto_update.ROOT
CSV = ROOT / "logs" / "metrics.csv"
STATE = ROOT / ".metrics-state.json"
PUBLIC_HEALTH = f"https://{os.environ.get('TRANSLATOR_HOSTNAME', 'translator.cloudaimarket.com')}/healthz"
KST = timezone(timedelta(hours=9), "KST")
COLUMNS = ["hour", "samples", "cpu_pct", "server_cpu_pct", "ram_free_gb", "ram_total_gb", "server_mb",
           "tunnel_mb", "users_max", "local_up_pct", "public_up_pct", "budget_paused", "month_cost_krw",
           "on_ac", "battery_pct", "uptime_h", "disk_free_gb"]


# ------------------------------------------------------------------ Windows counters (replaced in tests)
class FILETIME(ctypes.Structure):
    _fields_ = [("lo", ctypes.c_uint32), ("hi", ctypes.c_uint32)]

    def __int__(self) -> int:
        return self.hi << 32 | self.lo


class MEMORYSTATUSEX(ctypes.Structure):
    _fields_ = [("dwLength", ctypes.c_uint32), ("dwMemoryLoad", ctypes.c_uint32),
                ("ullTotalPhys", ctypes.c_uint64), ("ullAvailPhys", ctypes.c_uint64),
                ("ullTotalPageFile", ctypes.c_uint64), ("ullAvailPageFile", ctypes.c_uint64),
                ("ullTotalVirtual", ctypes.c_uint64), ("ullAvailVirtual", ctypes.c_uint64),
                ("ullAvailExtendedVirtual", ctypes.c_uint64)]


class SYSTEM_POWER_STATUS(ctypes.Structure):
    _fields_ = [("ACLineStatus", ctypes.c_uint8), ("BatteryFlag", ctypes.c_uint8),
                ("BatteryLifePercent", ctypes.c_uint8), ("SystemStatusFlag", ctypes.c_uint8),
                ("BatteryLifeTime", ctypes.c_uint32), ("BatteryFullLifeTime", ctypes.c_uint32)]


def system_times() -> tuple[int, int]:
    """(busy, total) CPU time of the whole machine since boot, in 100 ns units (all cores together)."""
    idle, kernel, user = FILETIME(), FILETIME(), FILETIME()
    ctypes.windll.kernel32.GetSystemTimes(ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user))
    total = int(kernel) + int(user)          # kernel time includes idle time
    return total - int(idle), total


def process_table() -> list[tuple[int, str, int, float]]:
    """(pid, image name, CPU time in 100 ns units, private MB) for every process, in one system call.
    Not OpenProcess: the server, the tunnel and this task run in different logon sessions (S4U) and cannot open
    each other; not WMI: a PowerShell start every 5 minutes is slow on the server PC. Private memory, because
    Windows trims an idle server's working set to a few MB. Offsets: SYSTEM_PROCESS_INFORMATION on 64-bit."""
    nt = ctypes.windll.ntdll
    size = ctypes.c_ulong(0x40000)
    while True:
        buf = ctypes.create_string_buffer(size.value)
        status = nt.NtQuerySystemInformation(5, buf, size, ctypes.byref(size)) & 0xFFFFFFFF
        if status != 0xC0000004:            # STATUS_INFO_LENGTH_MISMATCH: grow and ask again
            break
        size = ctypes.c_ulong(size.value + 0x10000)
    if status != 0:
        raise OSError(f"NtQuerySystemInformation 0x{status:08X}")
    raw, out, offset = buf.raw, [], 0
    u32, u64 = (lambda o: int.from_bytes(raw[o:o + 4], "little")), (lambda o: int.from_bytes(raw[o:o + 8], "little"))
    while True:
        name_len, name_ptr = int.from_bytes(raw[offset + 56:offset + 58], "little"), u64(offset + 64)
        name = ctypes.wstring_at(name_ptr, name_len // 2) if name_ptr else ""
        out.append((u64(offset + 80), name, u64(offset + 40) + u64(offset + 48), u64(offset + 200) / 2**20))
        step = u32(offset)
        if not step:
            return out
        offset += step


def processes(server: int | None, table=process_table) -> dict:
    """{"server": (CPU time in 100 ns units, private MB) | None, "tunnel": private MB of cloudflared | None}."""
    found, tunnel = None, []
    for pid, name, cpu, mb in table():
        if server and pid == server:
            found = (cpu, mb)
        elif name.lower() == "cloudflared.exe":
            tunnel.append(mb)
    return {"server": found, "tunnel": sum(tunnel) if tunnel else None}


def server_pid() -> int | None:
    out = subprocess.run(["netstat", "-ano", "-p", "TCP"], capture_output=True, text=True).stdout
    for line in out.splitlines():
        parts = line.split()
        if len(parts) >= 5 and parts[1].endswith(f":{auto_update.PORT}") and parts[3] == "LISTENING":
            return int(parts[4])
    return None


def public_up() -> bool:
    # Cloudflare turns away Python's default User-Agent (error 1010), so name ourselves
    req = urllib.request.Request(PUBLIC_HEALTH, headers={"User-Agent": "live-translator-metrics"})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return json.load(r).get("ok") is True
    except (OSError, ValueError):
        return False


def sample() -> dict:
    """One look at the PC now. Raw counters (cpu_busy, cpu_total, server_cpu) become averages per hour later."""
    busy, total = system_times()
    mem = MEMORYSTATUSEX(dwLength=ctypes.sizeof(MEMORYSTATUSEX))
    ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(mem))
    power = SYSTEM_POWER_STATUS()
    ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(power))
    ctypes.windll.kernel32.GetTickCount64.restype = ctypes.c_uint64
    pid = server_pid()
    procs = processes(pid)
    server = procs["server"]
    health = auto_update.health()
    cost = budget_cost()
    return {
        "cpu_busy": busy, "cpu_total": total,
        "server_pid": pid, "server_cpu": server[0] if server else None,
        "server_mb": server[1] if server else None, "tunnel_mb": procs["tunnel"],
        "ram_free_gb": mem.ullAvailPhys / 2**30, "ram_total_gb": mem.ullTotalPhys / 2**30,
        "users": (health or {}).get("active_sessions"),
        "local_up": health is not None, "public_up": public_up(),
        "budget_paused": (ROOT / ".budget_stop").exists(), "month_cost_krw": cost,
        "on_ac": {0: False, 1: True}.get(power.ACLineStatus),
        "battery_pct": None if power.BatteryLifePercent == 255 else power.BatteryLifePercent,
        "uptime_h": ctypes.windll.kernel32.GetTickCount64() / 3_600_000,
        "disk_free_gb": shutil.disk_usage(ROOT).free / 2**30,
    }


def budget_cost() -> float | None:
    """The billing month's cost as budget_guard last read it (once an hour), if it did."""
    try:
        return float(json.loads((ROOT / ".budget-last.json").read_text(encoding="utf-8"))["cost"])
    except (OSError, ValueError, KeyError, TypeError):
        return None


# ------------------------------------------------------------------ hours
def hour_of(t: datetime) -> str:
    return t.strftime("%Y-%m-%d %H:00")


def _num(values: list, pick) -> str:
    values = [v for v in values if v is not None]
    return f"{pick(values):.2f}" if values else ""


def summarize(hour: str, samples: list[dict], start: dict | None) -> dict:
    """One CSV row for an hour. `start` is the last sample before the hour (the CPU counters' starting point)."""
    first, last = start or samples[0], samples[-1]
    row = {"hour": hour, "samples": len(samples)}
    total = last["cpu_total"] - first["cpu_total"]
    if total > 0:   # a restart resets the counters: no average for that hour
        row["cpu_pct"] = f"{100 * (last['cpu_busy'] - first['cpu_busy']) / total:.1f}"
        same = [s for s in [first, *samples] if s.get("server_pid") == last.get("server_pid")
                and s.get("server_cpu") is not None]
        if len(same) >= 2:   # a server restart starts a new process: average over the part since then
            span = same[-1]["cpu_total"] - same[0]["cpu_total"]
            if span > 0:
                row["server_cpu_pct"] = f"{100 * (same[-1]['server_cpu'] - same[0]['server_cpu']) / span:.1f}"
    row["ram_free_gb"] = _num([s["ram_free_gb"] for s in samples], min)
    row["ram_total_gb"] = _num([s["ram_total_gb"] for s in samples], max)
    row["server_mb"] = _num([s["server_mb"] for s in samples], max)
    row["tunnel_mb"] = _num([s["tunnel_mb"] for s in samples], max)
    users = [s["users"] for s in samples if s["users"] is not None]
    row["users_max"] = max(users) if users else ""
    row["local_up_pct"] = f"{100 * sum(s['local_up'] for s in samples) / len(samples):.0f}"
    row["public_up_pct"] = f"{100 * sum(s['public_up'] for s in samples) / len(samples):.0f}"
    row["budget_paused"] = "yes" if any(s["budget_paused"] for s in samples) else ""
    row["month_cost_krw"] = _num([s["month_cost_krw"] for s in samples], max)
    row["on_ac"] = "no" if any(s["on_ac"] is False for s in samples) else ("yes" if last["on_ac"] else "")
    row["battery_pct"] = _num([s["battery_pct"] for s in samples], min)
    row["uptime_h"] = _num([last["uptime_h"]], max)
    row["disk_free_gb"] = _num([last["disk_free_gb"]], min)
    return row


def append_row(path: Path, row: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    new = not path.exists() or path.stat().st_size == 0
    with path.open("a", encoding="utf-8-sig" if new else "utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=COLUMNS, extrasaction="ignore")
        if new:
            writer.writeheader()
        writer.writerow(row)


def record(now: datetime, s: dict, state_path: Path = STATE, csv_path: Path = CSV) -> dict | None:
    """Adds the sample to its hour; returns the row written when an hour ended, else None."""
    try:
        state = json.loads(state_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        state = {}
    hour, written = hour_of(now), None
    if state.get("hour") and state["hour"] != hour and state.get("samples"):
        written = summarize(state["hour"], state["samples"], state.get("start"))
        append_row(csv_path, written)
        state = {"start": state["samples"][-1]}
    state.setdefault("start", None)
    state["hour"] = hour
    state.setdefault("samples", []).append(s)
    state_path.write_text(json.dumps(state), encoding="utf-8")
    return written


def main() -> None:
    if sys.platform != "win32":
        sys.exit("metrics: Windows only (the server PC)")
    s = sample()
    if "--now" in sys.argv:
        print(json.dumps(s, indent=1))
        return
    try:
        auto_update.daily_cloudflared(ROOT, auto_update.Machine)
    except Exception as exc:  # noqa: BLE001
        auto_update.log(ROOT, f"cloudflared check error: {exc}")
    row = record(datetime.now(KST), s)
    if row:
        print("metrics:", row)


if __name__ == "__main__":
    main()
