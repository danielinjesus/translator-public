import pytest

from scripts.build_public_page import build


def test_builds_the_video_and_phone_pages(tmp_path):
    build(tmp_path / "4", "https://translator.example.com/")
    build(tmp_path / "5", "https://translator.example.com", "phone")
    video, phone = ((tmp_path / n / "index.html").read_text(encoding="utf-8") for n in ("4", "5"))
    assert 'window.TRANSLATOR_BACKEND = "https://translator.example.com"; window.TRANSLATOR_MODE = "video"' in video
    assert 'window.TRANSLATOR_MODE = "phone"' in phone
    assert '"/static/' not in phone and (tmp_path / "5" / "app.js").exists() and (tmp_path / "5" / "style.css").exists()


@pytest.mark.parametrize("backend, mode", [("http://plain.example.com", "video"), ("https://x.example.com", "tablet")])
def test_rejects_a_bad_backend_or_mode(tmp_path, backend, mode):
    with pytest.raises(SystemExit):
        build(tmp_path, backend, mode)
