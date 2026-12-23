import shutil
import time

import pytest
from fastapi.testclient import TestClient

from app.config import settings
from app.main import app


@pytest.fixture
def client(sample_video, tmp_path, monkeypatch):
    shutil.copy(sample_video, tmp_path / "sample.mp4")
    monkeypatch.setattr(settings, "media_dir", tmp_path)
    monkeypatch.setattr(settings, "usage_log", tmp_path / "logs" / "usage.csv")
    with TestClient(app) as c:
        yield c


def test_config_and_health(client):
    cfg = client.get("/api/config").json()
    assert cfg["max_subtitles"] == 3 and cfg["mock"] is True and cfg["ai_editor"] is False
    assert cfg["media"] == ["sample.mp4"] and cfg["dubbing"] == ["mock"]
    assert {"code": "ko", "label": "한국어"} in cfg["languages"]
    assert client.get("/healthz").json()["ok"] is True
    assert "Live Translator" in client.get("/").text


def test_analyze(client):
    r = client.post("/api/analyze", json={"source": "file:sample.mp4"})
    assert r.status_code == 200
    body = r.json()
    assert body["kind"] == "file" and body["media_url"] == "/media/sample.mp4"
    assert "description" not in body and "tags" not in body       # server-only fields stay private
    assert client.post("/api/analyze", json={"source": "file:../secret"}).status_code == 400
    assert client.post("/api/analyze", json={"source": "hello"}).status_code == 400


def test_websocket_validation_errors(client):
    with client.websocket_connect("/ws") as ws:
        ws.send_text("not json")
        assert ws.receive_json()["type"] == "error"
        ws.send_json({"type": "start", "config": {"source": "file:sample.mp4", "subtitles": ["ko", "en", "ja", "es"]}})
        msg = ws.receive_json()
        assert msg["type"] == "error" and "at most 3" in msg["message"]


def test_websocket_full_run(client):
    with client.websocket_connect("/ws") as ws:
        ws.send_json({"type": "start", "config": {"source": "file:sample.mp4", "source_locale": "en-US",
                                                  "subtitles": ["ko", "ja"], "dubbing": "es"}})
        seen = []
        while True:
            m = ws.receive_json()
            seen.append(m)
            if m["type"] == "status" and m["state"] == "ended":
                break
        types = [m["type"] for m in seen]
        assert types[:3] == ["status", "source", "pipeline"]
        assert "final" in types and "audio" in types
        final = next(m for m in seen if m["type"] == "final")
        assert set(final["subtitles"]) == {"ko", "ja"}
        assert client.get("/healthz").json()["active_sessions"] == 0


def test_media_route_serves_only_media_files(client, monkeypatch):
    from app.config import ROOT

    r = client.get("/media/sample.mp4", headers={"Range": "bytes=0-99"})
    assert r.status_code == 206 and len(r.content) == 100        # seeking works
    monkeypatch.setattr(settings, "media_dir", ROOT)               # even if MEDIA_DIR is misconfigured…
    for path in ("/media/.env.example", "/media/README.md", "/media/app/config.py", "/media/..%2F.env"):
        assert client.get(path).status_code == 404, path           # …nothing but video/audio is served


PUBLIC = "https://copilot.cloudaimarket.com"


def test_public_page_may_call_but_never_sees_local_files(client, monkeypatch):
    monkeypatch.setattr(settings, "cors_origins", [PUBLIC])
    remote = {"origin": PUBLIC}
    assert client.get("/api/config", headers=remote).json()["media"] == []
    assert client.get("/api/config").json()["media"] == ["sample.mp4"]          # own page: unchanged
    r = client.post("/api/analyze", json={"source": "file:sample.mp4"}, headers=remote)
    assert r.status_code == 400 and "own page" in r.json()["detail"]
    with client.websocket_connect("/ws", headers=remote) as ws:
        ws.send_json({"type": "start", "run": 1, "config": {"source": "file:sample.mp4", "subtitles": ["ko"]}})
        seen = _until_ended(ws, run=1)
        assert seen[0]["type"] == "error" and "own page" in seen[0]["message"]


def test_other_sites_cannot_start_runs(client, monkeypatch):
    from starlette.websockets import WebSocketDisconnect

    monkeypatch.setattr(settings, "cors_origins", [PUBLIC])
    with pytest.raises(WebSocketDisconnect) as exc:
        with client.websocket_connect("/ws", headers={"origin": "https://evil.example"}):
            pass
    assert exc.value.code == 1008



def test_requests_through_the_tunnel_are_always_remote(client, monkeypatch):
    """Via Cloudflare the Host is the public address: no Origin, or the tunnel's own, must not unlock local files."""
    from starlette.websockets import WebSocketDisconnect

    monkeypatch.setattr(settings, "cors_origins", [PUBLIC])
    cf = {"cf-connecting-ip": "203.0.113.7", "host": "translator.cloudaimarket.com"}
    own = {**cf, "origin": "https://translator.cloudaimarket.com"}
    for headers in (cf, own):
        assert client.get("/api/config", headers=headers).json()["media"] == []
        r = client.post("/api/analyze", json={"source": "file:sample.mp4"}, headers=headers)
        assert r.status_code == 400 and "own page" in r.json()["detail"]
        with pytest.raises(WebSocketDisconnect) as exc:
            with client.websocket_connect("/ws", headers=headers):
                pass
        assert exc.value.code == 1008
    assert client.get("/media/sample.mp4", headers=cf).status_code == 404
    assert client.get("/media/sample.mp4").status_code == 200                       # home network: unchanged
    with client.websocket_connect("/ws", headers={**cf, "origin": PUBLIC}) as ws:   # the public page still works
        ws.send_json({"type": "start", "run": 1, "config": {"source": "file:sample.mp4", "subtitles": ["ko"]}})
        assert "own page" in _until_ended(ws, run=1)[0]["message"]

def _until_ended(ws, run=None):
    seen = []
    while True:
        m = ws.receive_json()
        seen.append(m)
        if m["type"] == "status" and m["state"] == "ended" and (run is None or m.get("run") == run):
            return seen


def test_rejected_start_ends_the_run_in_the_ui(client):
    with client.websocket_connect("/ws") as ws:
        ws.send_json({"type": "start", "run": 7, "config": {"source": "file:sample.mp4", "subtitles": []}})
        seen = _until_ended(ws)
        assert seen[0]["type"] == "error" and seen[0]["run"] == 7
        assert seen[-1] == {"type": "status", "state": "ended", "run": 7}


def test_quick_stop_then_start_runs_the_new_session(client):
    cfg = {"source": "file:sample.mp4", "subtitles": ["ko"], "dubbing": None}
    with client.websocket_connect("/ws") as ws:
        ws.send_json({"type": "start", "run": 1, "config": cfg})
        while ws.receive_json().get("state") != "streaming":
            pass
        ws.send_json({"type": "stop"})
        ws.send_json({"type": "start", "run": 2, "config": cfg})       # no "already running" error
        seen = _until_ended(ws, run=2)
        runs = {m.get("run") for m in seen}
        assert 2 in runs and not any(m["type"] == "error" for m in seen if m.get("run") == 2)
        assert any(m["type"] == "final" and m["run"] == 2 for m in seen)
        assert client.get("/healthz").json()["active_sessions"] == 0


def test_subtitle_languages_change_mid_run(client):
    cfg = {"source": "file:sample.mp4", "subtitles": ["ko"], "dubbing": None}
    with client.websocket_connect("/ws") as ws:
        ws.send_json({"type": "start", "run": 1, "config": cfg})
        while ws.receive_json().get("state") != "streaming":
            pass
        ws.send_json({"type": "subtitles", "subtitles": ["ko", "ja"]})
        seen = _until_ended(ws, run=1)
        changed = [m for m in seen if m["type"] == "subtitles"]
        assert changed and changed[0]["subtitles"] == ["ko", "ja"]
        after = seen[seen.index(changed[0]):]
        assert any(m["type"] == "final" and set(m["subtitles"]) == {"ko", "ja"} for m in after)
    assert client.get("/healthz").json()["active_sessions"] == 0


def test_dubbing_language_and_video_clock_mid_run(client):
    cfg = {"source": "file:sample.mp4", "subtitles": ["ko"], "dubbing": None}
    with client.websocket_connect("/ws") as ws:
        ws.send_json({"type": "start", "run": 1, "config": cfg})
        while ws.receive_json().get("state") != "streaming":
            pass
        ws.send_json({"type": "clock", "t": 1.5})
        ws.send_json({"type": "clock", "t": "soon"})               # ignored, no error
        ws.send_json({"type": "dubbing", "dubbing": "xx"})         # unknown language: a warning, run goes on
        ws.send_json({"type": "dubbing", "dubbing": "ja"})
        seen = _until_ended(ws, run=1)
        assert any(m["type"] == "warning" for m in seen)
        assert not any(m["type"] == "error" for m in seen)
        changed = [m for m in seen if m["type"] == "dubbing"]
        assert changed and changed[0]["dubbing"] == "ja"
        assert any(m["type"] == "audio" and m["lang"] == "ja" for m in seen[seen.index(changed[0]):])
    assert client.get("/healthz").json()["active_sessions"] == 0


def test_describe_a_photo(client):
    import base64
    jpeg = base64.b64encode(b"\xff\xd8\xff" + b"0" * 2000).decode()
    r = client.post("/api/describe", json={"image_b64": jpeg, "media_type": "image/jpeg", "lang": "ko"})
    assert r.status_code == 200
    body = r.json()
    assert body["text"] and body["audio_b64"] and body["lang"] == "ko"
    assert "Microsoft Agent Framework" in body["text"]           # mock mode names what describes photos
    assert client.post("/api/describe", json={"image_b64": jpeg, "media_type": "image/gif"}).status_code == 422
    assert client.post("/api/describe", json={"image_b64": jpeg, "lang": "xx"}).status_code == 422
    assert client.post("/api/describe", json={"image_b64": jpeg}, headers={"origin": "https://evil.example"}).status_code == 403


def test_microphone_is_a_capture_source(client):
    assert client.post("/api/analyze", json={"source": "capture:mic"}).json()["title"] == "Microphone"
    assert client.post("/api/analyze", json={"source": "capture:camera"}).json()["title"] == "Camera"


def test_websocket_tab_capture(client):
    with client.websocket_connect("/ws") as ws:
        ws.send_bytes(b"\0" * 3200)                               # no run yet: ignored
        ws.send_json({"type": "start", "run": 1, "config": {"source": "capture:tab", "subtitles": ["ko"]}})
        for _ in range(35):                                     # 3.5 s of 16 kHz mono PCM16
            ws.send_bytes(b"\0" * 3200)
        seen = []
        while not any(m["type"] == "final" for m in seen):
            seen.append(ws.receive_json())
        ws.send_json({"type": "stop"})
        seen += _until_ended(ws, run=1)
        assert next(m for m in seen if m["type"] == "source")["info"]["kind"] == "capture"
        assert not any(m["type"] == "error" for m in seen)
        assert client.get("/healthz").json()["active_sessions"] == 0


def test_page_controls(client):
    page = client.get("/").text
    # the spoken-language box is never empty, even when /api/config can't be reached
    assert '<option value="auto" data-i18n="auto_detect">Auto-detect</option></select>' in page
    # buttons, not paragraphs: the subtitle box moves with ↑/↓, languages are chips, explanations are tooltips
    assert 'id="overlayUp"' in page and 'id="overlayDown"' in page and 'class="choices chips"' in page
    assert 'data-i18n-title="spoken_hint"' in page and 'data-i18n-title="capture_hint"' in page
    # YouTube | Tab or Screen sits in the top bar, YouTube lit by default; no separate "or" button below
    assert 'id="sourceToggle" class="source-toggle video-only"' in page and 'or-divider' not in page
    assert 'data-source="youtube" class="active" aria-pressed="true"' in page
    assert 'id="captureBtn" type="button" data-source="screen" aria-pressed="false"' in page
    # one page, two public modes: video (/4) hides the phone sources, phone (/5) hides the link
    assert 'class="group alt-sources phone-only"' in page and 'class="group video-only"' in page
    script = client.get("/static/app.js").text
    assert "aljazeera" not in script.lower() and "alarabiya" not in script.lower()
    assert 'orig_audio: "Original audio volume"' in script
    # the two language pickers say what is picked: languages, not on/off switches
    assert '<span data-i18n="subtitles">Languages for Subtitles</span>' in page
    assert '<span data-i18n="dubbing">Language for Dubbing</span>' in page
    assert 'subtitles: "자막 언어"' in script and 'dubbing: "더빙 언어"' in script
    # each chip list shows one row and a ▾ for the rest
    assert page.count('<div class="fold collapsed">') == 3 and page.count('class="fold-btn"') == 3
    assert 'function setupFolds()' in script
    # a run that stops by itself says why on the video; a live stream is never paused again after the start
    assert 'id="endedNote" class="ended-note" role="alert" hidden' in page and 'function showEnded()' in script
    assert 'if (sync.presented || sync.base != null || !sync.streamAt' in script
    # a reload starts with an empty link box (the last link is not remembered)
    assert 'prefs.url' not in script and 'url: $("url").value' not in script
    # embedded in /4 or /5, the users count goes to the page (shown next to its title)
    assert 'type: "translator-usage", active: usage.active, max: usage.max' in script
    assert 'html.embedded #usersBadge { display: none; }' in client.get("/static/style.css").text
    assert 'voice_auto: "🎯 Auto"' in script and 'voice_auto: "🎯 자동"' in script  # was "Match speaker"
    # with 2-3 subtitle languages each line on the video has its own background tint
    assert 'line.slot ? "l" + line.slot' in script
    css = client.get("/static/style.css").text
    assert all(f".overlay p.l{n} {{ background:" in css for n in (1, 2, 3))


def test_samples_include_bloomberg(client):
    # tech and business news for the IT audience; a channel /live link, so it never goes stale
    script = client.get("/static/app.js").text
    assert 'url: "https://www.youtube.com/@markets/live", en: "Bloomberg TV (USA, English)"' in script


def test_a_link_starts_at_once(client):
    page = client.get("/").text
    # one ▶ next to the link analyzes and starts; no second Start further down
    assert '<button id="analyzeBtn" type="button" class="primary" data-i18n="start">' in page
    assert 'id="startBtn"' not in page
    script = client.get("/static/app.js").text
    assert '$("url").addEventListener("paste"' in script
    import re
    assert re.search(r'\$\("analyzeBtn"\)\.addEventListener\("click", [^\n]*analyzeAndStart', script)


def test_users_now_and_the_full_popup(client, monkeypatch):
    assert client.get("/api/usage").json() == {"active": 0, "max": 3}
    monkeypatch.setattr(settings, "max_sessions", 0)
    with client.websocket_connect("/ws") as ws:
        ws.send_json({"type": "start", "run": 1,
                      "config": {"source": "file:sample.mp4", "subtitles": ["ko"], "visitor": "v-abc<>1"}})
        seen = _until_ended(ws, run=1)
    err = next(m for m in seen if m["type"] == "error")
    assert err["busy"] is True and err["max"] == 0                    # the page shows the "full" popup
    rows = client.get("/api/usage/log?format=csv").text.splitlines()
    assert rows[0].lstrip("\ufeff").startswith("start,end,minutes,visitor,ip")
    assert ",v-abc1," in rows[1] and rows[1].rstrip().endswith("busy,testclient")


def test_budget_pause_refuses_new_runs(client, monkeypatch, tmp_path):
    from app import main
    stop = tmp_path / ".budget_stop"
    monkeypatch.setattr(main, "BUDGET_STOP", stop)
    assert client.get("/healthz").json()["budget_paused"] is False
    stop.touch()                                                      # scripts/budget_guard.py paused it
    assert client.get("/healthz").json()["budget_paused"] is True
    with client.websocket_connect("/ws") as ws:
        ws.send_json({"type": "start", "run": 1, "config": {"source": "file:sample.mp4", "subtitles": ["ko"]}})
        seen = _until_ended(ws, run=1)
    err = next(m for m in seen if m["type"] == "error")
    assert "budget" in err["message"] and not any(m["type"] == "source" for m in seen)
    assert client.get("/api/usage/log?format=csv").text.splitlines()[1].rstrip().endswith("budget,testclient")


def test_usage_log_rows_and_who_may_read_them(client, monkeypatch):
    cfg = {"source": "file:sample.mp4", "subtitles": ["ko"], "dubbing": "ja", "visitor": "v-1234"}
    with client.websocket_connect("/ws") as ws:
        ws.send_json({"type": "start", "run": 1, "config": cfg})
        _until_ended(ws, run=1)
    for _ in range(50):   # the row is written just after "ended" (the run's finally): failed 1 in 3 without this
        if settings.usage_log.exists() and "v-1234" in settings.usage_log.read_text(encoding="utf-8"):
            break
        time.sleep(0.1)
    page = client.get("/api/usage/log")
    assert page.status_code == 200 and "v-1234" in page.text and "sample.mp4" in page.text and "finished" in page.text
    tunneled = {"cf-connecting-ip": "203.0.113.9"}
    assert client.get("/api/usage/log", headers=tunneled).status_code == 404           # no key set: this PC only
    monkeypatch.setattr(settings, "usage_log_key", "s3cret")
    assert client.get("/api/usage/log?key=nope", headers=tunneled).status_code == 404
    assert client.get("/api/usage/log?key=s3cret", headers=tunneled).status_code == 200
    data = client.get("/api/usage/log?key=s3cret&format=json", headers=tunneled).json()   # e.g. an admin site
    assert data["columns"][:3] == ["start", "end", "minutes"] and data["rows"][0]["visitor"] == "v-1234"


def test_metrics_page_and_who_may_read_it(client, monkeypatch, tmp_path):
    from app import main
    out = tmp_path / "metrics.csv"
    out.write_text("﻿hour,cpu_pct,uptime_h\n2026-10-18 10:00,12.5,3\n", encoding="utf-8")
    monkeypatch.setattr(main, "METRICS_CSV", out)
    page = client.get("/api/metrics")
    assert page.status_code == 200 and "번역 서버 기록" in page.text
    data = client.get("/api/metrics?format=json").json()
    assert data["rows"][0]["cpu_pct"] == "12.5" and isinstance(data["events"], list) and "runs" in data
    assert client.get("/api/metrics?format=csv").text.lstrip("﻿").startswith("hour,cpu_pct")
    tunneled = {"cf-connecting-ip": "203.0.113.9"}
    assert client.get("/api/metrics", headers=tunneled).status_code == 404
    monkeypatch.setattr(settings, "usage_log_key", "s3cret")
    assert client.get("/api/metrics?key=s3cret&format=json", headers=tunneled).status_code == 200


def test_admin_landing_page(client, monkeypatch, tmp_path):
    from app import main
    monkeypatch.setattr(main, "METRICS_CSV", tmp_path / "none.csv")
    page = client.get("/api/admin")
    assert page.status_code == 200 and "번역 서버 관리" in page.text and 'withKey("metrics")' in page.text
    assert page.headers["x-robots-tag"] == "noindex, nofollow" and page.headers["referrer-policy"] == "no-referrer"
    d = client.get("/api/admin?format=json").json()
    assert d["health"]["ok"] is True and d["max_sessions"] == 3 and d["last_hour"] is None
    assert isinstance(d["events"], list) and isinstance(d["runs"], list)
    tunneled = {"cf-connecting-ip": "203.0.113.9"}
    assert client.get("/api/admin", headers=tunneled).status_code == 404
    monkeypatch.setattr(settings, "usage_log_key", "s3cret")
    assert client.get("/api/admin?key=s3cret", headers=tunneled).status_code == 200


def test_a_blocked_update_shows_on_healthz_and_the_admin_page(client, monkeypatch, tmp_path):
    import json
    from app import main
    monkeypatch.setattr(main, "METRICS_CSV", tmp_path / "none.csv")
    monkeypatch.setattr(main, "ROOT", tmp_path)
    assert client.get("/healthz").json()["update_blocked"] == ""
    assert client.get("/api/admin?format=json").json()["update_blocked"] is None
    (tmp_path / ".update-blocked").write_text(json.dumps(
        {"since": "2026-10-29 12:04", "reason": "local changes", "files": ["scripts/tunnel.py"]}), encoding="utf-8")
    assert client.get("/healthz").json()["update_blocked"] == "2026-10-29 12:04"   # file names: admin page only
    assert client.get("/api/admin?format=json").json()["update_blocked"]["files"] == ["scripts/tunnel.py"]


def test_sign_in_at_the_root_from_the_internet(client, monkeypatch):
    from app import admin, main
    monkeypatch.setattr(main, "_failed_logins", {})
    tunneled = {"cf-connecting-ip": "203.0.113.7"}
    page = client.get("/", headers=tunneled)
    assert page.status_code == 200 and 'action="/api/login"' in page.text and "autofocus" in page.text
    assert "Live Translator" in client.get("/").text                        # this PC still gets the app
    monkeypatch.setattr(settings, "usage_log_key", "s3cret")
    wrong = client.post("/api/login", data={"key": "nope"}, headers=tunneled, follow_redirects=False)
    assert wrong.status_code == 401 and "키가 맞지 않아요" in wrong.text and admin.COOKIE not in wrong.cookies
    ok = client.post("/api/login", data={"key": "s3cret"}, headers=tunneled, follow_redirects=False)
    assert ok.status_code == 303 and ok.headers["location"] == "/api/admin"
    assert ok.cookies[admin.COOKIE] == admin.token("s3cret") != "s3cret"     # the cookie is not the key
    cookie = ok.headers["set-cookie"].lower()
    assert "secure" in cookie and "httponly" in cookie and "samesite=lax" in cookie
    client.cookies.set(admin.COOKIE, ok.cookies[admin.COOKIE])               # the test client is http: set by hand
    assert client.get("/api/admin?format=json", headers=tunneled).status_code == 200   # cookie, no ?key
    assert client.get("/api/metrics", headers=tunneled).status_code == 200
    assert client.get("/", headers=tunneled, follow_redirects=False).headers["location"] == "/api/admin"
    out = client.get("/api/logout", headers=tunneled, follow_redirects=False)
    assert out.status_code == 303 and admin.COOKIE in out.headers["set-cookie"]   # the cookie is cleared
    client.cookies.clear()
    assert client.get("/api/admin", headers=tunneled).status_code == 404


def test_sign_in_locks_after_too_many_wrong_keys(client, monkeypatch):
    from app import admin, main
    monkeypatch.setattr(main, "_failed_logins", {})
    monkeypatch.setattr(settings, "usage_log_key", "s3cret")
    tunneled = {"cf-connecting-ip": "203.0.113.8"}
    for _ in range(admin.MAX_TRIES):   # each wrong key also waits a second
        assert client.post("/api/login", data={"key": "x"}, headers=tunneled).status_code == 401
    locked = client.post("/api/login", data={"key": "s3cret"}, headers=tunneled, follow_redirects=False)
    assert locked.status_code == 429                                         # even the right key waits
    other = client.post("/api/login", data={"key": "s3cret"}, headers={"cf-connecting-ip": "198.51.100.1"},
                        follow_redirects=False)
    assert other.status_code == 303                                          # only that address is locked


def test_usage_log_ip_and_visitor_id():
    from types import SimpleNamespace

    from app import usage

    assert usage.client_ip({"cf-connecting-ip": "203.0.113.9"}, SimpleNamespace(host="127.0.0.1")) == "203.0.113.9"
    assert usage.client_ip({}, SimpleNamespace(host="192.168.0.5")) == "192.168.0.5"   # home network
    assert usage.visitor_id("v-12ab<script>") == "v-12abscript" and usage.visitor_id(None) == ""


def test_samples_switch_to_their_target_language(client):
    # DD News and i24NEWS -> English; NHK WORLD and Bloomberg -> Hindi: subtitles and dubbing both
    script = client.get("/static/app.js").text
    for handle, target in (("@DDnews", "en"), ("@NHKWORLDJAPAN", "hi"), ("@i24NEWS_HE", "en"), ("@markets", "hi")):
        line = next(l for l in script.splitlines() if f'youtube.com/{handle}/live' in l and "url:" in l)
        assert f'target: "{target}"' in line
    assert "if (sample.target) useLanguage(sample.target);" in script


def test_every_subtitle_language_gets_the_same_number_of_lines(client):
    # three languages used to get 2-1-1 lines; the viewer's "− 2 +" now applies to each of them
    script = client.get("/static/app.js").text
    assert "const lineBudget = (n) => Array(Math.max(n, 1)).fill(overlayLines);" in script
