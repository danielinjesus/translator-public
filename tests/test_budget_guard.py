import pytest

from scripts import budget_guard


@pytest.mark.parametrize("cost, stopped, action", [
    (100, False, "ok"), (190, False, "stop"), (250, True, "stopped"), (10, True, "resume"),
])
def test_decide(cost, stopped, action):
    assert budget_guard.decide(cost, 190, stopped) == action


def run(root, cost, calls, force=True):
    def read(sub):
        calls.append("read")
        if isinstance(cost, Exception):
            raise cost
        return cost, "KRW"
    return budget_guard.check(root, read_cost=read, stop_server=lambda: calls.append("stop"), force=force,
                              config=lambda: ("sub", 190_000))


def test_over_the_limit_pauses_then_the_next_month_resumes(tmp_path):
    calls = []
    assert run(tmp_path, 191_000.0, calls).startswith("stop")
    assert (tmp_path / budget_guard.STOP).exists() and calls == ["read", "stop"]
    assert run(tmp_path, 195_000.0, calls).startswith("stopped")     # already paused: no second restart
    assert calls.count("stop") == 1
    assert run(tmp_path, 2_000.0, calls).startswith("resume")        # new billing month
    assert not (tmp_path / budget_guard.STOP).exists()
    assert "paused translating" in (tmp_path / "update.log").read_text(encoding="utf-8")


def test_unreadable_cost_changes_nothing(tmp_path):
    calls = []
    assert run(tmp_path, PermissionError("403 AuthorizationFailed"), calls) == "unknown"
    assert not (tmp_path / budget_guard.STOP).exists() and "stop" not in calls


def test_checks_at_most_once_an_hour(tmp_path):
    calls = []
    run(tmp_path, 1.0, calls)
    assert run(tmp_path, 1.0, calls, force=False) == "checked within the hour"
    assert calls == ["read"]


def test_off_without_settings(tmp_path):
    assert budget_guard.check(tmp_path, config=lambda: ("", 0)).startswith("off")


def test_the_server_looks_for_the_same_file():
    from app import main
    assert main.BUDGET_STOP == budget_guard.ROOT / budget_guard.STOP
