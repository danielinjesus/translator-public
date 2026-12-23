import pytest
from pydantic import ValidationError

from app.models import StartConfig


def test_valid_config_and_targets():
    cfg = StartConfig(source="https://youtu.be/x", source_locale="en-US", subtitles=["ko", "en", "ja"], dubbing="es")
    assert cfg.source_lang == "en"
    # The source language is passed through, not translated; dubbing language is added.
    assert cfg.target_languages == ["ko", "ja", "es"]


def test_more_than_three_subtitles_rejected():
    with pytest.raises(ValidationError, match="at most 3"):
        StartConfig(source="x", subtitles=["ko", "en", "ja", "es"])


def test_duplicates_collapse():
    cfg = StartConfig(source="x", subtitles=["ko", "ko", "en"])
    assert cfg.subtitles == ["ko", "en"]


def test_unknown_language_rejected():
    with pytest.raises(ValidationError):
        StartConfig(source="x", subtitles=["xx"])
    with pytest.raises(ValidationError):
        StartConfig(source="x", subtitles=["ko"], dubbing="klingon")


def test_needs_some_output():
    with pytest.raises(ValidationError, match="at least one"):
        StartConfig(source="x", subtitles=[], dubbing="none")


def test_dubbing_none_aliases():
    for v in (None, "", "none"):
        assert StartConfig(source="x", subtitles=["ko"], dubbing=v).dubbing is None


def test_auto_locale_is_default_and_keeps_all_targets():
    cfg = StartConfig(source="https://youtu.be/x", subtitles=["ko", "en"], dubbing="ja")
    assert cfg.source_locale == "auto" and cfg.source_lang == "auto"
    assert cfg.target_languages == ["ko", "en", "ja"]
