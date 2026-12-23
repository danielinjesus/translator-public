import json

from scripts import tunnel


def test_find_tunnel_picks_the_named_one():
    listing = json.dumps([{"id": "aaa", "name": "other"}, {"id": "bbb", "name": "translator"}])
    assert tunnel.find_tunnel(listing, "translator") == "bbb"
    assert tunnel.find_tunnel(listing, "missing") is None
    assert tunnel.find_tunnel("", "translator") is None
    assert tunnel.find_tunnel("null", "translator") is None


def test_config_routes_the_hostname_to_the_local_server_and_ends_with_catch_all(tmp_path):
    cred = tmp_path / "bbb.json"
    text = tunnel.config_text("bbb", cred, "translator.cloudaimarket.com", "http://localhost:8000")
    lines = text.splitlines()
    assert lines[0] == "tunnel: bbb"
    assert lines[1] == f"credentials-file: '{cred}'"
    assert "  - hostname: translator.cloudaimarket.com" in lines
    assert "    service: http://localhost:8000" in lines
    assert f"    path: '{tunnel.PUBLIC_PATHS}'" in lines
    assert lines[-1] == "  - service: http_status:404"


def test_only_the_paths_the_public_page_calls_go_through():
    import re
    ok = re.compile(tunnel.PUBLIC_PATHS)
    for path in ("/api/config", "/api/analyze", "/api/describe", "/ws", "/healthz", "/"):   # "/" = admin sign-in
        assert ok.search(path), path
    for path in ("/media/x.mp4", "/static/app.js", "/docs", "/openapi.json", "/wsx", "/x/api/config", "/index.html"):
        assert not ok.search(path), path


def test_sync_config_rewrites_only_when_the_rules_changed(tmp_path, monkeypatch):
    monkeypatch.setattr(tunnel, "CF_DIR", tmp_path)
    monkeypatch.setattr(tunnel, "CONFIG", tmp_path / "translator.yml")
    assert tunnel.sync_config() is False                                   # not set up on this PC
    (tmp_path / "bbb.json").write_text("{}")
    tunnel.CONFIG.write_text(tunnel.config_text("bbb", tmp_path / "bbb.json").replace("|$)", ")"), encoding="utf-8")
    assert tunnel.sync_config() is True                                    # old rules: rewritten
    assert tunnel.PUBLIC_PATHS in tunnel.CONFIG.read_text(encoding="utf-8")
    assert tunnel.sync_config() is False                                   # same rules: left alone


def test_connected_pc_refreshes_its_config_without_logging_in(tmp_path, monkeypatch):
    monkeypatch.setattr(tunnel, "CF_DIR", tmp_path)
    monkeypatch.setattr(tunnel, "CONFIG", tmp_path / "translator.yml")
    calls = []
    monkeypatch.setattr(tunnel, "cf", lambda *a, **k: calls.append(a))
    assert tunnel.refresh_config() is False                             # nothing yet: full setup needed
    tunnel.CONFIG.write_text("tunnel: bbb\ncredentials-file: 'x'\ningress:\n  - service: http_status:404\n")
    assert tunnel.refresh_config() is False                             # credentials file missing
    (tmp_path / "bbb.json").write_text("{}")
    assert tunnel.refresh_config() is True
    assert tunnel.configured_id(tunnel.CONFIG.read_text(encoding="utf-8")) == "bbb"   # non-ASCII user folder
    assert tunnel.PUBLIC_PATHS in tunnel.CONFIG.read_text(encoding="utf-8")           # old config got the new rules
    assert calls == [("--config", str(tunnel.CONFIG), "tunnel", "ingress", "validate")]


def test_tunnel_targets_ipv4_like_the_server():
    assert tunnel.SERVICE.startswith("http://127.0.0.1:")   # "localhost" can resolve to ::1, which uvicorn does not listen on


def test_run_scripts_find_the_config_tunnel_writes():
    from pathlib import Path
    bat = (Path(tunnel.__file__).parent / "_tunnel.bat").read_text(encoding="utf-8")
    assert r"%USERPROFILE%\.cloudflared" + "\\" + tunnel.CONFIG.name in bat
