import os
from unittest.mock import patch

import pytest

from services import ai_service
from services.media import LoadedImage


def _loaded():
    return [LoadedImage("data:image/png;base64,AAAA", "image/png", 4)]


def test_vision_capability_matrix():
    assert ai_service._model_supports_vision("nvidia", "meta/llama-3.2-11b-vision-instruct") is True
    assert ai_service._model_supports_vision("groq", "openai/gpt-oss-120b") is False
    assert ai_service._model_supports_vision("openai", "gpt-4o-mini") is True
    assert ai_service._model_supports_vision("openai", "gpt-4.1") is False
    assert ai_service._model_supports_vision("gemini", "gemini-2.5-flash") is True


def test_huggingface_requires_vision_model_and_token():
    with patch.dict(os.environ, {"HF_TOKEN": "test"}, clear=False):
        with patch.object(ai_service, "HUGGINGFACE_VISION_MODEL", "CohereLabs/aya-vision-32b"):
            assert ai_service._provider_has_vision_model("huggingface") is True
    with patch.dict(os.environ, {}, clear=False):
        with patch.object(ai_service, "HUGGINGFACE_VISION_MODEL", "CohereLabs/aya-vision-32b"):
            assert ai_service._provider_has_vision_model("huggingface") is False


def test_describe_images_sends_real_data_urls_to_vision_model():
    loaded = _loaded()
    with patch.object(ai_service, "load_images", return_value=(loaded, [])) as loader, patch.object(
        ai_service, "_request_generation", return_value="파란 배경의 고양이 그림"
    ) as generator:
        result = ai_service.describe_images(["https://cdn.discordapp.com/avatar.png"])

    assert result == "파란 배경의 고양이 그림"
    loader.assert_called_once()
    messages = generator.call_args.args[0]
    assert messages[0]["role"] == "system"
    assert messages[1]["content"][0]["type"] == "text"
    assert messages[1]["content"][1]["type"] == "image_url"
    assert messages[1]["content"][1]["image_url"]["url"].startswith("data:image/png;base64,")
    assert generator.call_args.args[1] == [loaded[0].data_url]
    assert generator.call_args.kwargs["temperature"] == 0.2


def test_describe_images_fails_loudly_when_no_image_loads():
    with patch.object(ai_service, "load_images", return_value=([], [("https://x/a.png", "이미지가 너무 큽니다")])):
        with pytest.raises(ai_service.VisionUnsupportedError) as exc:
            ai_service.describe_images(["https://x/a.png"])
    assert "이미지가 너무 큽니다" in str(exc.value)
    assert "이미지 분석" in str(exc.value)