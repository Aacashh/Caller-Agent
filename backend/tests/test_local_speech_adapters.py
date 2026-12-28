"""Synthetic tests for local speech adapter contracts and offline model setup."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from threading import Event
from types import SimpleNamespace

import pytest

from app.adapters.stt import local_whisper
from app.adapters.tts import local_dhvaani, local_kokoro, local_pcm, local_piper, local_pocket
from app.contracts.session import AudioFormat


@pytest.mark.parametrize("cuda, precision, beam", [(True, "float16", 1), (False, "int8", 3)])
def test_whisper_selects_local_runtime(tmp_path, monkeypatch, cuda, precision, beam):
    pytest.importorskip("numpy")
    device = "cuda" if cuda else "cpu"

    def decode(samples, **options):
        assert options["beam_size"] == beam
        return [], SimpleNamespace(language="en", language_probability=1.0)

    def load(path, **options):
        assert options == dict(device=device, compute_type=precision, local_files_only=True)
        return SimpleNamespace(model=SimpleNamespace(device=device, is_multilingual=True), transcribe=decode)

    monkeypatch.setitem(sys.modules, "faster_whisper", SimpleNamespace(WhisperModel=load))
    monkeypatch.setattr(local_whisper, "_use_cuda", lambda: cuda)
    try:
        local_whisper._transcribe(str(tmp_path), b"\x01\x00" * 320, 16000, "en")
    finally:
        local_whisper._load_model.cache_clear()


@pytest.mark.parametrize(
    ("all_probs", "expected_lang"),
    [
        ([("ur", 0.73), ("en", 0.04), ("hi", 0.23)], "hi"),
        ([("fr", 0.72), ("en", 0.22), ("hi", 0.06)], "en"),
        ([("fr", 0.50), ("hi", 0.35), ("en", 0.15)], "hi"),
    ],
)
def test_whisper_en_hi_constrains_detection_away_from_french(tmp_path, monkeypatch, all_probs, expected_lang):
    pytest.importorskip("numpy")
    used_languages: list[str | None] = []

    def detect_language(audio, vad_filter=False):
        return all_probs[0][0], all_probs[0][1], all_probs

    def decode(samples, **options):
        used_languages.append(options["language"])
        return [SimpleNamespace(text="My May EMI", no_speech_prob=0.1)], SimpleNamespace(
            language=options["language"], language_probability=0.9
        )

    def load(path, **options):
        return SimpleNamespace(
            model=SimpleNamespace(device="cpu", is_multilingual=True),
            detect_language=detect_language,
            transcribe=decode,
        )

    monkeypatch.setitem(sys.modules, "faster_whisper", SimpleNamespace(WhisperModel=load))
    monkeypatch.setattr(local_whisper, "_use_cuda", lambda: False)
    try:
        text, lang, _prob = local_whisper._transcribe(str(tmp_path), b"\x01\x00" * 320, 16000, "en-hi")
        assert text == "My May EMI"
        assert used_languages == [expected_lang]
        assert lang == expected_lang
    finally:
        local_whisper._load_model.cache_clear()


def test_local_speech_blockers_check_files_and_optional_dependencies(tmp_path, monkeypatch) -> None:
    assert "Configure" in local_whisper.local_whisper_blocker(None)
    assert "tokenizer.json" in local_whisper.local_whisper_blocker(str(tmp_path))
    for name in ("config.json", "model.bin", "tokenizer.json", "vocabulary.txt"):
        (tmp_path / name).touch()
    monkeypatch.setattr(local_whisper, "find_spec", lambda name: None)
    assert "--extra whisper" in local_whisper.local_whisper_blocker(str(tmp_path))
    monkeypatch.setattr(local_whisper, "find_spec", lambda name: object())
    assert local_whisper.local_whisper_blocker(str(tmp_path)) is None

    assert "voices/hf_alpha.pt" in local_kokoro.local_kokoro_blocker(str(tmp_path))
    assert "Hindi voice" in local_kokoro.local_kokoro_blocker(str(tmp_path), voice="../hf_alpha")
    (tmp_path / "kokoro-v1_0.pth").touch()
    (tmp_path / "voices").mkdir()
    (tmp_path / "voices" / "hf_alpha.pt").touch()
    (tmp_path / "voices" / "af_heart.pt").touch()
    monkeypatch.setattr(local_kokoro, "find_spec", lambda name: None if name == "en_core_web_sm" else object())
    assert "en_core_web_sm" in local_kokoro.local_kokoro_blocker(str(tmp_path))

    assert "unpacked model.safetensors" in local_pocket.local_pocket_blocker(str(tmp_path))
    for name in ("config.yaml", "tokenizer.model", "voice_prompt.wav", "model_bf16.safetensors"):
        (tmp_path / name).touch()
    monkeypatch.setattr(local_pocket, "find_spec", lambda name: object())
    assert local_pocket.local_pocket_blocker(str(tmp_path)) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("hint, decoder_language, locale", [("hi-IN", "hi", "hi-IN"), (None, None, "hi-IN")])
async def test_whisper_batches_audio_and_reports_final_without_billable_usage(
    tmp_path, monkeypatch, hint, decoder_language, locale,
) -> None:
    in_format = AudioFormat(sample_rate_hz=24_000)
    clip = b"\x01\x00" * in_format.samples_per_frame
    calls = []

    def transcribe(model_dir, pcm, sample_rate, language):
        calls.append((Path(model_dir), pcm, sample_rate, language))
        return "मैं May की EMI पूछ रहा हूँ।", "hi", 0.84

    monkeypatch.setattr(local_whisper, "local_whisper_blocker", lambda model_dir: None)
    monkeypatch.setattr(local_whisper, "_transcribe", transcribe)
    adapter = local_whisper.LocalWhisperSTTAdapter("base", str(tmp_path), language=hint)
    await adapter.start_turn("synthetic-session", "synthetic-turn", in_format)
    assert await adapter.push_audio(clip, 0) == []
    assert await adapter.push_audio(clip, in_format.samples_per_frame) == []
    assert calls == []

    first, second = await asyncio.gather(adapter.end_turn(), adapter.end_turn())
    assert first is second
    assert calls == [(tmp_path, clip * 2, 24_000, decoder_language)]
    assert first.is_final and first.partials_available
    assert first.text == "मैं May की EMI पूछ रहा हूँ।"
    assert first.language == locale and first.confidence is None
    assert first.metadata["input_audio_ms"] == 40
    assert first.metadata["language_probability"] == 0.84
    assert first.billable_audio_ms == 0


@pytest.mark.asyncio
async def test_whisper_cancel_abandons_inflight_result_and_next_turn_starts_cleanly(tmp_path, monkeypatch) -> None:
    started = Event()
    release = Event()

    def transcribe(*args):
        started.set()
        release.wait(timeout=2)
        return "Synthetic late transcript.", "en", 0.8

    monkeypatch.setattr(local_whisper, "local_whisper_blocker", lambda model_dir: None)
    monkeypatch.setattr(local_whisper, "_transcribe", transcribe)
    adapter = local_whisper.LocalWhisperSTTAdapter("tiny", str(tmp_path))
    await adapter.start_turn("synthetic-session", "old-turn", AudioFormat())
    await adapter.push_audio(b"\x01\x00" * 320, 0)
    pending = asyncio.create_task(adapter.end_turn())
    try:
        assert await asyncio.to_thread(started.wait, 2)
        await adapter.cancel()
        assert (await pending).metadata["cancelled"] is True
        await adapter.start_turn("synthetic-session", "new-turn", AudioFormat())
        assert (await adapter.end_turn()).text is None
    finally:
        release.set()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "text, language, engine_language, voice, rate",
    [
        ("The May EMI was paid.", "en-IN", "a", "af_heart", 24_000),
        ("मई की किस्त कट चुकी है।", "hi-IN", "h", "hf_alpha", 16_000),
        ("मेरी May वाली EMI कट गई है।", "en-IN", "h", "hf_alpha", 24_000),
        ("May wali EMI cut gayi hai.", "hx", "h", "hf_alpha", 16_000),
    ],
)
async def test_kokoro_selects_voice_and_frames_resampled_pcm(
    tmp_path, monkeypatch, text, language, engine_language, voice, rate,
) -> None:
    calls = []

    def load_pipeline(model_dir, code):
        def synthesize(piece, *, voice):
            calls.append((model_dir, code, piece, Path(voice)))
            yield SimpleNamespace(audio=object())

        return synthesize

    monkeypatch.setattr(local_kokoro, "local_kokoro_blocker", lambda *a, **kw: None)
    monkeypatch.setattr(local_kokoro, "_load_pipeline", load_pipeline)
    monkeypatch.setattr(local_kokoro, "float_audio_to_pcm", lambda samples: b"\x12\x00" * 960)
    adapter = local_kokoro.LocalKokoroTTSAdapter(str(tmp_path))
    audio_format = AudioFormat(sample_rate_hz=rate)
    chunks = [chunk async for chunk in adapter.synthesize(text, audio_format, language=language)]
    assert calls == [(tmp_path, engine_language, text, tmp_path / "voices" / f"{voice}.pt")]
    assert len(chunks) == 2
    assert all(chunk.voice == voice and chunk.sample_rate_hz == rate for chunk in chunks)
    assert all(len(chunk.pcm_bytes) == audio_format.bytes_per_frame for chunk in chunks)
    assert [chunk.is_final for chunk in chunks] == [False, True]
    assert chunks[0].pcm_bytes == b"\x12\x00" * audio_format.samples_per_frame


@pytest.mark.asyncio
async def test_pocket_english_voice_framing_and_cancellation(tmp_path, monkeypatch) -> None:
    state = object()
    calls = []

    class FakePocketModel:
        sample_rate = 24_000

        def generate_audio_stream(self, voice_state, text, *, stop):
            calls.append((voice_state, text))
            yield object()

    monkeypatch.setattr(local_pocket, "local_pocket_blocker", lambda model_dir: None)
    monkeypatch.setattr(local_pocket, "_load_voice", lambda model_dir: (FakePocketModel(), state))
    monkeypatch.setattr(local_pocket, "float_audio_to_pcm", lambda samples: b"\x12\x00" * 960)
    adapter = local_pocket.LocalPocketTTSAdapter(str(tmp_path))
    with pytest.raises(ValueError, match="English text"):
        await anext(adapter.synthesize("May wali EMI", AudioFormat(), language="hi-IN"))
    assert calls == []

    text = "The May EMI is marked paid."
    stream = adapter.synthesize(text, AudioFormat(sample_rate_hz=24_000), language="en-IN")
    first = await anext(stream)
    assert first.voice == "hindifullmale" and not first.is_final
    assert calls == [(state, text)]
    await adapter.cancel()
    assert [chunk async for chunk in stream] == []

    chunks = [chunk async for chunk in adapter.synthesize(text, AudioFormat(), language="en-IN")]
    assert [chunk.is_final for chunk in chunks] == [False, True]


def test_pocket_config_rebinds_all_download_references(tmp_path) -> None:
    pytest.importorskip("yaml")
    original_yaml = """\
weights_path: hf://publisher/model.safetensors
weights_path_without_voice_cloning: https://example.invalid/other.safetensors
flow_lm:
  weights_path: hf://publisher/flow.safetensors
  lookup_table:
    tokenizer_path: hf://publisher/tokenizer.model
mimi:
  weights_path: hf://publisher/mimi.safetensors
"""
    config = tmp_path / "config.yaml"
    config.write_text(original_yaml, encoding="utf-8")
    weights = tmp_path / "model_bf16.safetensors"
    weights.touch()
    cfg = local_pocket._local_config(tmp_path)
    assert cfg["weights_path"] == str(weights)
    assert cfg["flow_lm"]["lookup_table"]["tokenizer_path"] == str(tmp_path / "tokenizer.model")
    assert cfg["weights_path_without_voice_cloning"] is None
    assert cfg["flow_lm"]["weights_path"] is None
    assert cfg["mimi"]["weights_path"] is None
    assert config.read_text(encoding="utf-8") == original_yaml


def test_kokoro_only_caches_fixed_phrases(monkeypatch, tmp_path):
    np = pytest.importorskip("numpy")
    monkeypatch.setattr(local_kokoro, "_WARM_AUDIO", {})
    monkeypatch.setattr(local_kokoro, "local_kokoro_blocker", lambda *a, **kw: None)
    calls = []

    def pipeline(text, voice):
        calls.append(text)
        yield SimpleNamespace(audio=np.r_[np.zeros(9600), np.ones(240) * 0.1])

    monkeypatch.setattr(local_kokoro, "_load_pipeline", lambda *args: pipeline)
    voice = local_kokoro.LocalKokoroTTSAdapter(str(tmp_path))
    voice.preload()
    rendered = len(calls)
    other_call = local_kokoro.LocalKokoroTTSAdapter(str(tmp_path))
    pcm, _ = other_call._prepared_pcm("Hello!", "en-IN", 24000)
    assert len(pcm) == 2 * (960 + 240)
    assert other_call._prepared_pcm("Hello!", "en-IN", 16000)
    assert other_call._prepared_pcm("Synthetic custom text.", "en-IN", 16000) is None
    assert len(calls) == rendered
    for _ in range(2):
        other_call._render("Synthetic custom text.", "en-IN", Event())
    assert len(calls) == rendered + 2
    assert all("Synthetic" not in key[-2] for key in local_kokoro._WARM_AUDIO)


def test_trim_speech_edges_caps_trailing_silence_and_preserves_short_clips():
    np = pytest.importorskip("numpy")
    # 500ms leading silence + 100ms speech + 600ms trailing silence at 24 kHz
    long_clip = np.r_[np.zeros(12000), np.ones(2400) * 0.2, np.zeros(14400)]
    raw_pcm = local_pcm.float_audio_to_pcm(long_clip)
    trimmed_clause = local_pcm.trim_speech_edges(raw_pcm, 24000, clause=True)
    trimmed_sent = local_pcm.trim_speech_edges(raw_pcm, 24000, clause=False)
    assert len(trimmed_clause) == 2 * (960 + 2400 + 3360)
    assert len(trimmed_sent) == 2 * (960 + 2400 + 5280)
    # Trailing sample faded to 0
    assert int(np.frombuffer(trimmed_clause, dtype="<i2")[-1]) == 0


@pytest.mark.asyncio
async def test_dhvaani_blocker_manifest_tuple_output_and_cancellation(tmp_path, monkeypatch):
    np = pytest.importorskip("numpy")
    assert "setup_dhvaani.py" in local_dhvaani.local_dhvaani_blocker(None)
    assert "setup_dhvaani.py" in local_dhvaani.local_dhvaani_blocker(str(tmp_path))

    # Populate synthetic manifest files and verify hash + stray .py protection
    sample_file = tmp_path / "model.json"
    content = b'{"ok": true}'
    sample_file.write_bytes(content)
    import hashlib
    git_sha1 = hashlib.sha1(f"blob {len(content)}\0".encode() + content).hexdigest()
    monkeypatch.setattr(local_dhvaani, "FILES", {"model.json": git_sha1})
    local_dhvaani.verify_files(tmp_path)

    stray = tmp_path / "unexpected.py"
    stray.write_text("print('bad')", encoding="utf-8")
    with pytest.raises(ValueError, match="Unexpected Python module"):
        local_dhvaani.verify_files(tmp_path)
    stray.unlink()

    (tmp_path / "synthetic.wav").write_bytes(b"RIFF")
    monkeypatch.setattr(local_dhvaani, "find_spec", lambda pkg: object())
    assert local_dhvaani.local_dhvaani_blocker(str(tmp_path)) is None

    class FakeDhVaaniModel:
        def synthesize(self, *, text, prompt_wav, prompt_text, **options):
            assert options["num_step"] == 6
            return np.ones(1920, dtype=np.float32) * 0.1, 24000

    monkeypatch.setattr(local_dhvaani, "_load", lambda _: FakeDhVaaniModel())
    adapter = local_dhvaani.LocalDhVaaniTTSAdapter(str(tmp_path), steps=6)
    chunks = [c async for c in adapter.synthesize("Hello.", AudioFormat(sample_rate_hz=24000), language="en-IN")]
    assert len(chunks) == 4
    assert all(c.sample_rate_hz == 24000 and c.provider == "local-dhvaani" for c in chunks)
    assert [c.is_final for c in chunks] == [False, False, False, True]


@pytest.mark.asyncio
async def test_piper_blocker_and_en_hi_voice_selection(tmp_path, monkeypatch):
    assert "Piper" in local_piper.local_piper_blocker(None)
    assert "Piper" in local_piper.local_piper_blocker(str(tmp_path))
    seen_paths = []

    class FakePiperVoice:
        config = SimpleNamespace(sample_rate=22050)

        def synthesize(self, text, *, syn_config):
            assert syn_config.volume == pytest.approx(0.9)
            yield SimpleNamespace(audio_int16_bytes=b"\x10\x00" * 441)

    monkeypatch.setattr(local_piper, "local_piper_blocker", lambda _: None)
    monkeypatch.setattr(local_piper, "_load", lambda path: (seen_paths.append(Path(path).name), FakePiperVoice())[1])
    adapter = local_piper.LocalPiperTTSAdapter(str(tmp_path))
    en_chunks = [c async for c in adapter.synthesize("Hello.", AudioFormat(sample_rate_hz=24000), language="en-IN")]
    hi_chunks = [c async for c in adapter.synthesize("नमस्ते.", AudioFormat(sample_rate_hz=24000), language="hi-IN")]
    assert en_chunks and en_chunks[0].voice == "lessac"
    assert hi_chunks and hi_chunks[0].voice == "pratham"
    assert seen_paths == ["en_US-lessac-medium.onnx", "hi_IN-pratham-medium.onnx"]
