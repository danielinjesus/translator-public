from dotenv import dotenv_values

from app.config import ROOT, Settings


def _settings_from(monkeypatch, values: dict) -> Settings:
    for k, v in values.items():
        monkeypatch.setenv(k, v or "")
    return Settings()


def test_empty_media_dir_never_means_project_root(monkeypatch):
    s = _settings_from(monkeypatch, {"MEDIA_DIR": ""})
    assert s.media_dir == (ROOT / "media").resolve()


def test_copied_env_example_starts_in_mock_mode(monkeypatch):
    values = dotenv_values(ROOT / ".env.example")
    s = _settings_from(monkeypatch, {k: v for k, v in values.items() if k != "MOCK_MODE"})
    assert s.mock is True and s.agents_enabled is False
    assert s.media_dir == (ROOT / "media").resolve()
    assert s.dubbing_providers == ["elevenlabs", "grok", "foundry"]


def test_template_placeholders_count_as_unset(monkeypatch):
    s = _settings_from(monkeypatch, {
        "SPEECH_ENDPOINT": "https://<your-foundry-resource>.cognitiveservices.azure.com/",
        "FOUNDRY_PROJECT_ENDPOINT": "https://<res>.services.ai.azure.com/api/projects/<p>",
        "MOCK_MODE": "false",
    })
    assert s.speech_endpoint == "" and s.mock is True and s.foundry_project_endpoint == ""


def test_old_site_cookie_setting_name(monkeypatch):
    s = _settings_from(monkeypatch, {"YTDLP_COOKIES_FILE": "", "YOUTUBE_COOKIES_PATH": "C:/cookies.txt"})
    assert s.ytdlp_cookies_file == "C:/cookies.txt"


def test_custom_speech_model_only_for_its_locale(monkeypatch):
    from app import engine
    from app.config import settings

    monkeypatch.setattr(settings, "speech_custom_endpoint_id", "11111111-2222-3333-4444-555555555555")
    monkeypatch.setattr(settings, "speech_custom_locale", "en-US")
    assert engine.custom_model_for("en-US") == "11111111-2222-3333-4444-555555555555"
    assert engine.custom_model_for("ko-KR") == ""


def test_language_from_metadata_tag():
    from app.config import language_from_tag

    assert language_from_tag("en") == "en"
    assert language_from_tag("en-US") == "en"
    assert language_from_tag("ko") == "ko"
    assert language_from_tag("zh-Hans") == "zh-Hans"
    assert language_from_tag("zh-CN") == "zh-Hans"
    assert language_from_tag("pt-BR") is None
    assert language_from_tag(None) is None


def test_cost_guard_defaults(monkeypatch):
    s = _settings_from(monkeypatch, {"MAX_SESSION_MINUTES": "", "ALLOWED_HOSTS": ""})
    assert s.max_session_minutes == 30
    assert "youtube-nocookie.com" in s.allowed_hosts


def test_at_most_ten_languages_for_auto_detect():
    from app.config import AUTO_DETECT_LOCALES, LANGUAGES

    # Azure continuous language identification takes at most 10 candidate locales.
    assert len(AUTO_DETECT_LOCALES) <= 10
    assert {"he", "ar", "hi"} <= set(LANGUAGES)
    assert {"he-IL", "ar-SA", "hi-IN", "ko-KR", "en-US"} <= set(AUTO_DETECT_LOCALES)  # DD News is Hindi
