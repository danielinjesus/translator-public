import csv
from datetime import datetime

from app import server_metrics
from scripts import metrics


def s(busy, total, *, server_cpu=None, pid=1, users=0, up=True, free=4.0, uptime=10.0, ac=True):
    return {"cpu_busy": busy, "cpu_total": total, "server_pid": pid, "server_cpu": server_cpu, "server_mb": 200.0,
            "tunnel_mb": 40.0, "ram_free_gb": free, "ram_total_gb": 7.9, "users": users, "local_up": up,
            "public_up": up, "budget_paused": False, "month_cost_krw": 23000.0, "on_ac": ac, "battery_pct": 100,
            "uptime_h": uptime, "disk_free_gb": 380.0}


def rows(path):
    with path.open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def test_a_row_per_hour_with_averages_over_the_whole_hour(tmp_path):
    state, out = tmp_path / "state.json", tmp_path / "logs" / "metrics.csv"
    at = lambda h, m: datetime(2026, 10, 18, h, m)
    assert metrics.record(at(10, 55), s(0, 0, server_cpu=0), state, out) is None
    first = metrics.record(at(11, 5), s(100, 1000, server_cpu=20, users=2, free=3.5), state, out)
    assert first["hour"] == "2026-10-18 10:00" and first["samples"] == 1     # the 10:00 hour ended
    assert metrics.record(at(11, 30), s(300, 2000, server_cpu=60, users=1, up=False), state, out) is None
    assert metrics.record(at(11, 55), s(400, 3000, server_cpu=90), state, out) is None
    written = metrics.record(at(12, 0), s(500, 4000, server_cpu=95), state, out)
    assert [r["hour"] for r in rows(out)] == ["2026-10-18 10:00", "2026-10-18 11:00"]
    r = rows(out)[1]
    assert r == {k: str(v) for k, v in written.items()}
    # 11:00 hour: from the 10:55 sample (start) to the 11:55 sample: (400-0)/(3000-0)
    assert r["cpu_pct"] == "13.3" and r["server_cpu_pct"] == "3.0"
    assert r["users_max"] == "2" and r["ram_free_gb"] == "3.50" and r["samples"] == "3"
    assert r["local_up_pct"] == "67" and r["on_ac"] == "yes" and r["month_cost_krw"] == "23000.00"


def test_a_restart_gives_no_cpu_average_and_a_server_restart_only_counts_its_new_process(tmp_path):
    state, out = tmp_path / "state.json", tmp_path / "m.csv"
    metrics.record(datetime(2026, 1, 1, 9, 50), s(900, 9000, server_cpu=500, pid=7), state, out)
    metrics.record(datetime(2026, 1, 1, 10, 10), s(10, 100, server_cpu=1, pid=8, uptime=0.1), state, out)  # reboot
    metrics.record(datetime(2026, 1, 1, 10, 40), s(60, 600, server_cpu=26, pid=8, uptime=0.6), state, out)
    metrics.record(datetime(2026, 1, 1, 11, 0), s(70, 700, pid=8), state, out)
    r = rows(out)[-1]
    assert r["hour"] == "2026-01-01 10:00" and r["cpu_pct"] == ""    # counters went back to zero
    state.unlink()
    metrics.record(datetime(2026, 1, 2, 9, 55), s(0, 0, server_cpu=100, pid=7), state, out)
    metrics.record(datetime(2026, 1, 2, 10, 20), s(100, 1000, server_cpu=5, pid=9), state, out)   # server restarted
    metrics.record(datetime(2026, 1, 2, 10, 50), s(200, 2000, server_cpu=55, pid=9), state, out)
    metrics.record(datetime(2026, 1, 2, 11, 0), s(0, 0), state, out)
    r = rows(out)[-1]
    assert r["cpu_pct"] == "10.0" and r["server_cpu_pct"] == "5.0"   # (55-5)/(2000-1000), pid 9 only


def test_events_from_update_log_with_their_commits(tmp_path):
    log = tmp_path / "update.log"
    log.write_text(
        "[2026-10-17 21:48:46] update e820203 -> 9b87d8b (20 files)\n"
        "[2026-10-17 21:49:49] tests: 115 passed in 61.75s\n"
        "[2026-10-17 21:50:09] deployed 9b87d8b\n"
        "[2026-10-18 01:00:00] update 9b87d8b -> 1111111 (1 file)\n"
        "[2026-10-18 01:01:00] rolled back to 9b87d8b: tests failed\n"
        "[2026-10-18 02:00:00] yt-dlp updated to 2026.10.1\n"
        "[2026-10-18 02:30:00] cloudflared updated to 2026.10.5\n"
        "[2026-10-18 03:00:00] budget: paused translating, this billing month cost 190,500 of 190,000 KRW\n"
        "garbage line\n", encoding="utf-8")
    evs = server_metrics.events(tmp_path, [tmp_path / "update.old.log", log],
                                git_log=lambda root, a, b: [f"{b[:7]} subject"])
    assert [e["kind"] for e in evs] == ["deploy", "rollback", "ytdlp", "ytdlp", "budget"]
    assert evs[3]["title"] == "cloudflared 업데이트" 
    assert evs[0]["time"] == "2026-10-17 21:50:09" and evs[0]["commits"] == ["9b87d8b subject"]
    assert "파일 20개" in evs[0]["detail"] and evs[1]["detail"] == "tests failed"
    assert evs[4]["title"] == "예산: 번역 중지"


def test_restarts_and_runs_per_hour():
    rows_ = [{"hour": "2026-10-18 09:00", "uptime_h": "30.0"}, {"hour": "2026-10-18 10:00", "uptime_h": "0.5"}]
    (r,) = server_metrics.restarts(rows_)
    assert r["kind"] == "restart" and r["time"] == "2026-10-18 10:30:00"
    usage_rows = [{"start": "2026-10-18 10:05:00", "end_reason": "finished"},
                  {"start": "2026-10-18 10:40:00", "end_reason": "busy"}, {"start": "", "end_reason": ""}]
    assert server_metrics.runs_per_hour(usage_rows) == {"2026-10-18 10:00": {"runs": 1, "refused": 1}}


def test_processes_picks_the_server_and_sums_the_tunnel():
    table = lambda: [(4, "System", 10, 0.1), (77, "python.exe", 500, 204.0), (9, "cloudflared.exe", 1, 30.0),
                     (10, "CLOUDFLARED.EXE", 2, 33.5), (78, "python.exe", 9, 50.0)]
    assert metrics.processes(77, table) == {"server": (500, 204.0), "tunnel": 63.5}
    assert metrics.processes(None, table)["server"] is None


def test_process_table_reads_this_machine():
    import sys

    import pytest
    if sys.platform != "win32":
        pytest.skip("Windows only")
    import os
    me = [r for r in metrics.process_table() if r[0] == os.getpid()]
    assert me and me[0][1].lower().startswith("python") and me[0][2] > 0 and me[0][3] > 1


def test_health_checks_stay_out_of_the_access_log():
    import logging

    from app import main
    rec = lambda path: logging.LogRecord("uvicorn.access", 20, "", 0, '%s - "%s %s HTTP/%s" %d',
                                         ("1.2.3.4:5", "GET", path, "1.1", 200), None)
    f = main._NoHealthChecks()
    assert not f.filter(rec("/healthz")) and f.filter(rec("/api/config")) and f.filter(rec("/healthz2"))


def test_commits_reads_git(tmp_path):
    assert server_metrics.commits(tmp_path, "aaaaaaa", "bbbbbbb") == []   # not a repo: nothing, no error
