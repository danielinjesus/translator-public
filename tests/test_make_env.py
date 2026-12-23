from scripts import make_env


def test_new_env_from_example_keeps_comments_and_fills_azure_lines(tmp_path, monkeypatch):
    example = tmp_path / ".env.example"
    example.write_text("# keep me\nSPEECH_ENDPOINT=\nSPEECH_KEY=\nMAX_SESSIONS=3\n", encoding="utf-8")
    monkeypatch.setattr(make_env, "EXAMPLE", example)
    monkeypatch.setattr(make_env, "ENV", tmp_path / ".env")

    make_env.write_env({"SPEECH_ENDPOINT": "https://x/", "SPEECH_KEY": "k", "FOUNDRY_MODEL": "m"})

    text = (tmp_path / ".env").read_text(encoding="utf-8")
    assert text.splitlines() == ["# keep me", "SPEECH_ENDPOINT=https://x/", "SPEECH_KEY=k",
                                 "MAX_SESSIONS=3", "FOUNDRY_MODEL=m"]   # missing keys are appended


def test_existing_env_only_swaps_azure_lines(tmp_path, monkeypatch):
    env = tmp_path / ".env"
    env.write_text("SPEECH_KEY=old\nYTDLP_COOKIES_FROM_BROWSER=chrome\n", encoding="utf-8")
    monkeypatch.setattr(make_env, "ENV", env)
    monkeypatch.setattr(make_env, "EXAMPLE", tmp_path / "missing")

    make_env.write_env({"SPEECH_KEY": "new"})

    assert make_env.read_env(env) == {"SPEECH_KEY": "new", "YTDLP_COOKIES_FROM_BROWSER": "chrome"}


def test_secret_is_never_shown():
    assert make_env.show("SPEECH_KEY", "abc") == "(set)"
    assert make_env.show("SPEECH_KEY", "") == "(empty: Entra ID sign-in)"
    assert make_env.show("FOUNDRY_MODEL", "m") == "m"


def test_public_site_is_added_to_cors_once_and_other_sites_are_kept():
    site = "https://copilot.cloudaimarket.com"
    assert make_env.cors_origins("", site) == site
    assert make_env.cors_origins(f"{site}/", site) == site
    assert make_env.cors_origins("https://a.example, https://b.example", site) == \
        f"https://a.example,https://b.example,{site}"
