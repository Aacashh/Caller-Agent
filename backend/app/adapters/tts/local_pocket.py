"""Pocket TTS with a staged Indian English checkpoint and voice reference."""

from __future__ import annotations

import asyncio
import logging
from app.adapters.protocols import SynthesizedAudioChunk
from app.adapters.stt.audio_convert import Pcm16MonoResampler
from app.contracts.session import SUPPORTED_SAMPLE_RATES_HZ
from functools import lru_cache
from importlib.util import find_spec
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Lock

from app.adapters.tts.local_pcm import DEVANAGARI, LocalPCMVoice, float_audio_to_pcm, speech_pieces, torch_device

_MODEL_FILES = ("config.yaml", "tokenizer.model", "voice_prompt.wav")
_WEIGHT_FILES = ("model_bf16.safetensors", "model.safetensors")
_LOCK = Lock()


def _weight_file(model_dir: Path) -> Path | None:
    return next((model_dir / name for name in _WEIGHT_FILES if (model_dir / name).is_file()), None)


def local_pocket_blocker(model_dir: str | None) -> str | None:
    if not model_dir:
        return "Configure the local Pocket TTS Indian English model directory."
    path = Path(model_dir).expanduser()
    missing = [name for name in _MODEL_FILES if not (path / name).is_file()]
    if _weight_file(path) is None:
        missing.append("model_bf16.safetensors or unpacked model.safetensors")
    if missing:
        return f"Local Pocket TTS model is missing {', '.join(missing)}."
    if any(find_spec(package) is None for package in ("pocket_tts", "torch", "yaml")):
        return "Install backend/requirements-local-pocket.txt."
    return None


def _local_config(model_dir: Path) -> dict:
    import yaml

    cfg = yaml.safe_load((model_dir / "config.yaml").read_text(encoding="utf-8"))
    weights = _weight_file(model_dir)
    if weights is None:
        raise ValueError("Missing local Pocket TTS checkpoint.")
    # Rebind the publisher's hosted references before the Pocket loader sees the config.
    cfg["weights_path"] = str(weights)
    cfg["weights_path_without_voice_cloning"] = None
    cfg["flow_lm"]["weights_path"] = None
    cfg["flow_lm"]["lookup_table"]["tokenizer_path"] = str(model_dir / "tokenizer.model")
    cfg["mimi"]["weights_path"] = None
    return cfg


@lru_cache(maxsize=1)
def _load_voice(model_dir: Path):
    import yaml
    from pocket_tts import TTSModel

    logging.getLogger("pocket_tts").setLevel(logging.ERROR)
    with TemporaryDirectory(prefix="caller-pocket-") as directory:
        config = Path(directory) / "config.yaml"
        config.write_text(yaml.safe_dump(_local_config(model_dir)), encoding="utf-8")
        device = torch_device()
        model = TTSModel.load_model(config=config, quantize=device == "cpu").to(device)
    state = model.get_state_for_audio_prompt(model_dir / "voice_prompt.wav")
    return model, state


class LocalPocketTTSAdapter(LocalPCMVoice):
    provider_id = "local-pocket-indian-english"
    model_id = "pocket-tts-indian-english-male-indictts"
    voice_id = "hindifullmale"

    def __init__(self, model_dir: str | None, *, temperature=.3, steps=1) -> None:
        super().__init__()
        self.temperature = temperature
        self.steps = steps
        self._model_dir = str(Path(model_dir).expanduser().resolve()) if model_dir else None

    def _generate(self, text, language, stop):
        hint = (language or "").lower().replace("_", "-").split("-", 1)[0]
        if DEVANAGARI.search(text) or hint not in {"", "en"}:
            raise ValueError("The Pocket Indian English voice requires English text. Select local-kokoro for Hindi or mixed text.")
        blocker = local_pocket_blocker(self._model_dir)
        if blocker:
            raise RuntimeError(blocker)
        try:
            with _LOCK:
                if not stop.is_set():
                    model, state = _load_voice(Path(self._model_dir))
                    # The model is shared. Set both knobs under the inference lock on every call.
                    model.temp = self.temperature
                    model.sampler_decode_steps = self.steps
                    for piece in speech_pieces(text, max_chars=150):
                        if stop.is_set():
                            break
                        for audio in model.generate_audio_stream(state, piece, stop=stop):
                            if stop.is_set():
                                break
                            yield float_audio_to_pcm(audio), model.sample_rate
        except Exception:
            raise RuntimeError("Local Pocket TTS synthesis failed. Verify the Indian English checkpoint and voice reference.") from None

    def preload(self):
        for _ in self._generate("Hello.", "en", Event()):
            pass

    async def synthesize(self, text, audio_format, *, language=None):
        if not text.strip():
            return
        if (audio_format.sample_rate_hz not in SUPPORTED_SAMPLE_RATES_HZ or audio_format.channels != 1
                or audio_format.encoding != "pcm_s16le" or audio_format.bytes_per_frame <= 0):
            raise ValueError("Pocket requires mono PCM16 at 16 or 24 kHz.")
        self._stop.set()
        stop = self._stop = Event()
        loop = asyncio.get_running_loop()
        queue = asyncio.Queue()

        def produce():
            try:
                converter = None
                for pcm, source_rate in self._generate(text, language, stop):
                    if stop.is_set():
                        break
                    if converter is None:
                        converter = Pcm16MonoResampler(source_rate, audio_format.sample_rate_hz)
                    loop.call_soon_threadsafe(queue.put_nowait, converter.convert(pcm))
            finally:
                loop.call_soon_threadsafe(queue.put_nowait, None)

        def frame(pcm, final):
            return SynthesizedAudioChunk(
                pcm_bytes=pcm, sample_rate_hz=audio_format.sample_rate_hz, is_final=final,
                voice=self.voice_id, provider=self.provider_id,
                metadata={"model": self.model_id, "char_count": len(text), "local_inference": True},
            )

        worker = asyncio.create_task(asyncio.to_thread(produce))
        pending = b""
        size = audio_format.bytes_per_frame
        try:
            while (chunk := await queue.get()) is not None:
                pending += chunk
                # Retain just one frame so only the actual last frame carries EOS.
                while len(pending) > size:
                    if stop.is_set():
                        return
                    yield frame(pending[:size], False)
                    pending = pending[size:]
            await worker
            if stop.is_set():
                return
            if not pending:
                raise RuntimeError("Pocket returned no audio.")
            yield frame(pending, True)
        finally:
            stop.set()
            await asyncio.gather(worker, return_exceptions=True)
