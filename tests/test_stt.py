"""Adding the identified speaker's name to the transcript."""
from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from homeassistant.components.stt import SpeechResult, SpeechResultState
import pytest

from custom_components.voicebm import const
from custom_components.voicebm.stt import VoiceBMSTTEntity

MQTT = "homeassistant.components.mqtt"
STT = "custom_components.voicebm.stt.stt.async_get_speech_to_text_entity"


async def _audio():
    yield b"\0\0" * 1600


async def _transcribe(hass, tmp_path, answer, *, inject=True):
    """Run one command; answer is the engine's response, or None for silence."""
    listeners = {}
    unsubscribed = []

    async def subscribe(_hass, topic, on_message, **_):
        listeners[topic] = on_message
        return lambda: unsubscribed.append(topic)

    async def publish(_hass, topic, payload, **_):
        assert topic == const.TOPIC_ANALYZE_REQUEST
        reply_to = f"{const.TOPIC_ANALYZE_RESPONSE}/{json.loads(payload)['request_id']}"
        if answer is not None and reply_to in listeners:
            listeners[reply_to](SimpleNamespace(payload=answer))

    entry = SimpleNamespace(
        entry_id="1",
        data={const.CONF_BACKEND_STT: "stt.whisper"},
        options={
            const.CONF_IDENTITY_INJECT: inject,
            const.CONF_IDENTITY_WAIT_MS: 50,
            const.CONF_SHARE_DIR: str(tmp_path),
        },
    )
    whisper = SimpleNamespace(
        async_process_audio_stream=AsyncMock(
            return_value=SpeechResult("lights on", SpeechResultState.SUCCESS)
        )
    )
    with (
        patch(f"{MQTT}.async_subscribe", subscribe),
        patch(f"{MQTT}.async_publish", publish),
        patch(STT, return_value=whisper),
    ):
        entity = VoiceBMSTTEntity(hass, entry)
        result = await entity.async_process_audio_stream(
            SimpleNamespace(sample_rate=16000), _audio()
        )
    assert unsubscribed == list(listeners)
    return result.text


@pytest.mark.parametrize(
    ("answer", "text"),
    [
        ({"display_name": "Sam"}, "Sam: lights on"),
        ({"display_name": None}, "lights on"),
        ({"display_name": "Sam", "is_blocked": True}, "lights on"),
        ({"display_name": "Sam", "inject_enabled": False}, "lights on"),
    ],
)
async def test_name_from_the_engines_answer(hass, tmp_path, answer, text):
    assert await _transcribe(hass, tmp_path, json.dumps(answer)) == text


@pytest.mark.parametrize("answer", [None, "not json", "[]"])
async def test_transcript_survives_a_missing_or_broken_answer(hass, tmp_path, answer):
    assert await _transcribe(hass, tmp_path, answer) == "lights on"


async def test_name_is_left_out_when_the_option_is_off(hass, tmp_path):
    answer = json.dumps({"display_name": "Sam"})
    assert await _transcribe(hass, tmp_path, answer, inject=False) == "lights on"
