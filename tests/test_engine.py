import pytest

from app.config import settings
from app.engine import AzureTranslationEngine


def test_live_input_is_cut_by_time_and_vod_by_meaning(monkeypatch):
    # Live news anchors rarely pause; semantic segmentation then holds a sentence for 15-20 s.
    sdk = pytest.importorskip("azure.cognitiveservices.speech")
    monkeypatch.setattr(settings, "speech_key", "test-key")  # nothing connects until start()
    monkeypatch.setattr(settings, "speech_endpoint", "https://example.cognitiveservices.azure.com/")
    monkeypatch.setattr(settings, "segmentation", "auto")

    def props(live: bool):
        return AzureTranslationEngine("en-US", ["ko"], lambda e: None, [], live=live)._rec.properties

    assert props(False).get_property(sdk.PropertyId.Speech_SegmentationStrategy) == "Semantic"
    live = props(True)
    assert live.get_property(sdk.PropertyId.Speech_SegmentationStrategy) == "Time"
    assert live.get_property(sdk.PropertyId.Speech_SegmentationMaximumTimeMs) == "20000"
