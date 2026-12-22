"""Who a clip is attributed to, using the engine code shipped in rootfs.tar.gz.

Voiceprints are synthetic vectors with a chosen cosine similarity, and MQTT is
replaced by a list. The tests cover the rules around the voice model, not how
well the model itself tells voices apart.
"""
from __future__ import annotations

import importlib
import json
import shutil
import sys
import tarfile
import time
import wave
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

ROOTFS = Path(__file__).parents[2] / "voicebm-engine-addon" / "rootfs.tar.gz"
MODULES = (
    "voicebm_config",
    "voicebm_emote",
    "voicebm_matching",
    "voicebm_stt_service",
    "voicebm_global_publisher",
    "jarvis_bridge",
    "seed_thresholds",
)
RATE = 16000
pytestmark = pytest.mark.filterwarnings("ignore:.*utcnow:DeprecationWarning")
rng = np.random.default_rng(0)


class FakeClient:
    def __init__(self):
        self.sent = []
        self.topics = []

    def subscribe(self, topic, **_):
        self.topics.append(topic)

    def publish(self, topic, payload=None, **_):
        self.sent.append((topic, payload))

    def last(self, topic):
        return next((p for t, p in reversed(self.sent) if t == topic), None)


def message(data):
    return SimpleNamespace(payload=json.dumps(data).encode())


def unit(v):
    return v / np.linalg.norm(v)


def voice():
    return unit(rng.normal(size=192))


def like(v, similarity):
    """A voiceprint with exactly this cosine similarity to v."""
    other = rng.normal(size=v.size)
    other = unit(other - (other @ v) * v)
    return similarity * v + np.sqrt(1 - similarity**2) * other


def write_wav(path, seconds, level=0.2):
    t = np.arange(int(RATE * seconds)) / RATE
    pcm = (level * np.sin(2 * np.pi * 220 * t) * 32767).astype(np.int16)
    with wave.open(str(path), "wb") as f:
        f.setnchannels(1)
        f.setsampwidth(2)
        f.setframerate(RATE)
        f.writeframes(pcm.tobytes())


class Engine:
    """The engine's modules, installed under a temporary home directory."""

    def __init__(self, tmp_path):
        with tarfile.open(ROOTFS) as tar:
            tar.extractall(tmp_path / "rootfs", filter="data")
        self.base = tmp_path / "user" / "voicebm"
        self.base.mkdir(parents=True)
        opt = tmp_path / "rootfs" / "opt"
        for name in MODULES:
            source = next(opt.glob(f"voicebm-*/**/{name}.py"))
            code = source.read_text(encoding="utf-8")
            (self.base / source.name).write_text(
                code.replace("/home/user", str(tmp_path / "user")), encoding="utf-8"
            )
        (self.base / "config.json").write_text('{"mqtt": {"broker": "", "port": 1, "user": "", "password": ""}}')
        importlib.invalidate_caches()  # the files above are new
        self.stt = importlib.import_module("voicebm_stt_service")
        self.publisher = importlib.import_module("voicebm_global_publisher")
        self.jarvis = importlib.import_module("jarvis_bridge")
        self.seed = importlib.import_module("seed_thresholds")
        self.stt.run_emote = lambda *_: None
        self.stt.setup_pending_dirs()
        self.enroll_dir = self.base / "enroll"
        self.enroll_dir.mkdir()
        self.client = FakeClient()
        self.userdata = {}
        self.tmp = tmp_path

    def settings(self, **values):
        path = self.base / "out" / "thresholds.json"
        path.parent.mkdir(exist_ok=True)
        path.write_text(json.dumps({"MATCH_T_ACTIVE": 0.5, **values}))

    def add_person(self, person_id, *voiceprints):
        folder = self.enroll_dir / person_id / "embeddings"
        folder.mkdir(parents=True)
        for i, v in enumerate(voiceprints):
            np.savetxt(folder / f"{i}.txt", v)
        meta = {"display_name": person_id.title(), "samples": []}
        (folder.parent / "metadata.json").write_text(json.dumps(meta))

    def speak(self, voiceprint, seconds=2.0, level=0.2):
        """Run one command through the matcher and return its response."""
        wav = self.tmp / "stt_1.wav"
        write_wav(wav, seconds, level)
        self.stt.create_embedding = lambda _: voiceprint
        self.stt.handle_analysis_request(
            self.client,
            self.userdata,
            message({"request_id": "r", "audio_path": str(wav), "timestamp": time.time()}),
        )
        return json.loads(self.client.last("voicebm/stt/analyze_response/r"))

    def pending(self):
        return self.stt.load_pending_buffer()

    def enroll(self, pending_id, name):
        self.stt.handle_pending_enroll(
            self.client,
            self.userdata,
            message({"id": pending_id, "person_id": name.lower(), "display_name": name}),
        )


@pytest.fixture
def engine(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(tmp_path / "user" / "voicebm"))
    for name in MODULES:
        sys.modules.pop(name, None)
    engine = Engine(tmp_path)
    yield engine
    if engine.stt.voice_off_timer:
        engine.stt.voice_off_timer.cancel()
    for name in MODULES:
        sys.modules.pop(name, None)


# ---- the gallery follows the files on disk ----------------------------------


def test_person_enrolled_by_another_service_is_recognized(engine):
    sam = voice()
    assert engine.speak(like(sam, 0.9))["speaker_id"] is None
    engine.add_person("sam", sam)
    assert engine.speak(like(sam, 0.9))["speaker_id"] == "sam"


def test_deleted_person_is_no_longer_named(engine):
    sam = voice()
    engine.add_person("sam", sam)
    assert engine.speak(sam)["speaker_id"] == "sam"
    shutil.rmtree(engine.enroll_dir / "sam")
    assert engine.speak(sam)["speaker_id"] is None


def test_renamed_person_gets_the_new_name(engine):
    sam = voice()
    engine.add_person("sam", sam)
    engine.speak(sam)
    meta = engine.enroll_dir / "sam" / "metadata.json"
    meta.write_text('{"display_name": "Samuel"}')
    assert engine.speak(sam)["display_name"] == "Samuel"


def test_half_written_voiceprint_is_skipped(engine):
    sam = voice()
    engine.add_person("sam", sam)
    np.savetxt(engine.enroll_dir / "sam" / "embeddings" / "partial.txt", sam[:50])
    assert engine.speak(sam)["speaker_id"] == "sam"


def test_enrolling_a_pending_clip(engine):
    sam = voice()
    engine.speak(sam)
    engine.enroll(engine.pending()[0]["id"], "Sam")
    assert engine.pending() == []
    assert engine.speak(like(sam, 0.9))["speaker_id"] == "sam"


def test_gallery_cap_drops_the_oldest_sample(engine):
    engine.settings(GALLERY_MAX=2)
    sam = voice()
    ids = []
    for day in range(3):
        engine.speak(sam)
        ids.append(engine.pending()[-1]["id"])
        engine.enroll(ids[-1], "Sam")
        path = engine.enroll_dir / "sam" / "metadata.json"
        meta = json.loads(path.read_text())
        meta["samples"][-1]["enrolled_at"] = f"2026-01-0{day + 1}T00:00:00Z"
        path.write_text(json.dumps(meta))
    left = {p.stem for p in (engine.enroll_dir / "sam" / "embeddings").iterdir()}
    assert left == set(ids[1:])


# ---- the decision -------------------------------------------------------------


@pytest.mark.parametrize(
    ("scores", "overrides", "expected"),
    [
        ((0.70, 0.40), {}, ("a", "accepted")),
        ((0.45, 0.10), {}, (None, "below_threshold")),
        ((0.60, 0.57), {}, (None, "ambiguous")),
        ((0.60, 0.54), {}, ("a", "accepted")),
        ((0.45, 0.10), {"a": 0.40}, ("a", "accepted")),
        ((0.65, 0.10), {"a": 0.70}, (None, "below_threshold")),
        ((0.60,), {}, ("a", "accepted")),
    ],
)
def test_decision(engine, scores, overrides, expected):
    engine.settings(MATCH_MARGIN_ACTIVE=0.05, PERSON_OVERRIDES=overrides)
    axes = np.eye(4)
    gallery = {(p, p.upper()): axes[i] for i, p in enumerate("ab"[: len(scores)])}
    clip = np.zeros(4)
    clip[: len(scores)] = scores
    clip[3] = np.sqrt(1 - sum(s * s for s in scores))
    person, _name, score, match = engine.stt.identify_speaker(clip, gallery, 0.5)
    assert (person, match["reason"]) == expected
    assert score == pytest.approx(scores[0])


def test_margin_of_zero_takes_the_best_score(engine):
    engine.settings(MATCH_MARGIN_ACTIVE=0)
    gallery = {("a", "A"): np.array([1.0, 0, 0]), ("b", "B"): np.array([0, 1.0, 0])}
    assert engine.stt.identify_speaker(np.array([0.61, 0.60, 0.5]), gallery, 0.5)[0] == "a"


@pytest.mark.parametrize(("seconds", "level"), [(0.3, 0.2), (3.0, 0.0), (3.0, 0.0005)])
def test_clip_with_too_little_speech_is_unknown_and_not_offered(engine, seconds, level):
    sam = voice()
    engine.add_person("sam", sam)
    answer = engine.speak(sam, seconds, level)
    assert (answer["speaker_id"], answer["reason"]) == (None, "too_little_speech")
    assert engine.pending() == []


def test_quiet_speech_is_still_measured(engine):
    wav = engine.tmp / "quiet.wav"
    write_wav(wav, 1.0, level=0.01)
    assert engine.stt.matching.speech_seconds(wav) == pytest.approx(1.0, abs=0.05)


# ---- what gets published --------------------------------------------------------


def test_active_speaker_and_evidence(engine):
    sam, alex = voice(), voice()
    engine.add_person("sam", sam)
    engine.add_person("alex", alex)
    engine.speak(sam)
    assert engine.client.last("voicebm/active_speaker") == "Sam"
    match = engine.pending()[0]["match"]
    assert [c["person_id"] for c in match["candidates"]] == ["sam", "alex"]
    log = (engine.base / "meta" / "match_scores.jsonl").read_text().splitlines()
    assert json.loads(log[-1])["person_id"] == "sam"


def test_voice_sensor_turns_off_by_itself(engine):
    engine.settings(VOICE_OFF_S=0.1)
    sam = voice()
    engine.add_person("sam", sam)
    engine.speak(sam)
    assert engine.client.last("sam/voice") == "ON"
    time.sleep(0.4)
    assert engine.client.last("sam/voice") == "OFF"


def test_new_command_restarts_the_voice_sensor_timer(engine):
    engine.settings(VOICE_OFF_S=0.6)
    sam = voice()
    engine.add_person("sam", sam)
    engine.speak(sam)
    time.sleep(0.35)
    engine.speak(sam)
    time.sleep(0.35)
    assert engine.client.last("sam/voice") == "ON"


def test_connecting_turns_off_sensors_left_on(engine):
    engine.add_person("sam", voice())
    engine.stt.on_connect(engine.client, engine.userdata, None, 0, None)
    assert engine.client.last("sam/voice") == "OFF"


def test_only_the_matcher_handles_pending_voices(engine):
    engine.publisher.on_connect(engine.client, {}, None, 0, None)
    assert not [t for t in engine.client.topics if "pending" in t]
    engine.client.topics.clear()
    engine.stt.on_connect(engine.client, engine.userdata, None, 0, None)
    assert "voicebm/pending_active/enroll" in engine.client.topics
    assert "voicebm/pending_active/enroll_btn" in engine.client.topics


# ---- settings survive a restart ---------------------------------------------------


def test_restart_keeps_live_changes_until_the_option_changes(engine):
    seed = engine.seed.seed
    options = {"thresholds": {"active": 0.5}, "voicebm": {"gallery_max": 75}}
    data = seed(options, {"MATCH_T_ACTIVE": 0.62, "PERSON_OVERRIDES": {"sam": 0.7}})
    assert data["MATCH_T_ACTIVE"] == 0.5  # first start with this version: the option
    assert data["GALLERY_MAX"] == 75

    data["MATCH_T_ACTIVE"] = 0.62  # changed live
    data = seed(options, data)
    assert data["MATCH_T_ACTIVE"] == 0.62
    assert data["PERSON_OVERRIDES"] == {"sam": 0.7}

    options["thresholds"]["active"] = 0.55
    assert seed(options, data)["MATCH_T_ACTIVE"] == 0.55


# ---- JARVIS enrollment --------------------------------------------------------------


@pytest.fixture
def jarvis(engine):
    engine.jarvis.APPEAR_WAIT = 0.6
    engine.jarvis.SETTLE = 0.1

    def label(name):
        engine.client.sent.clear()
        engine.jarvis.label_clip(engine.client, name, time.time())
        sent = engine.client.last("voicebm/pending_active/enroll")
        return json.loads(sent)["id"] if sent else None

    return label


def age_clip(engine, seconds):
    clips = engine.pending()
    clips[-1]["captured_at"] -= seconds
    engine.stt.save_pending_buffer(clips)


def test_jarvis_labels_the_clip_from_that_moment(engine, jarvis):
    engine.speak(voice())
    clip = engine.pending()[0]["id"]
    assert jarvis("Sam") == clip
    assert jarvis("Alex") is None  # the same clip is not labelled twice


def test_jarvis_ignores_an_earlier_clip(engine, jarvis):
    engine.speak(voice())
    age_clip(engine, 8)
    assert jarvis("Sam") is None


def test_jarvis_does_not_guess_between_clips(engine, jarvis):
    engine.speak(voice())
    engine.speak(voice())
    assert jarvis("Sam") is None


def test_jarvis_refuses_a_clip_that_sounds_like_someone_else(engine, jarvis):
    alex = voice()
    engine.add_person("alex", alex)
    engine.speak(alex)
    assert jarvis("Sam") is None
    assert jarvis("Alex") is not None
