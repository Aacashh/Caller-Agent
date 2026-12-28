"""Phrase-streamed DhVaani. Only the pinned publisher code can load."""
from functools import lru_cache
from importlib.util import find_spec
import hashlib
import json
from pathlib import Path
from threading import Event, Lock

from app.adapters.tts.local_pcm import LocalPCMVoice, float_audio_to_pcm, torch_device, trim_speech_edges

REVISION = "582a342b3eb310f973a8e0af06798b453234b6ab"
FILES = json.loads(Path(__file__).with_name("dhvaani-manifest.json").read_text(encoding="utf-8"))
PROMPT = "Welcome to this demonstration. How may I help you with your payment today?"
_LOCK = Lock()


def local_dhvaani_blocker(directory):
    if not directory or not all((Path(directory) / file).is_file() for file in FILES):
        return "Grant DhVaani access, sign in with hf auth login and run backend/setup_dhvaani.py."
    if not (Path(directory) / "synthetic.wav").is_file():
        return "Run backend/setup_dhvaani.py to prepare the synthetic voice."
    if any(find_spec(pkg) is None for pkg in ("torch", "torchaudio", "soundfile", "vocos", "transformers")):
        return "Install matching Torch, TorchAudio and backend/requirements-local-dhvaani.txt."
    return None


def verify_files(directory):
    root = Path(directory)
    for name, expected in FILES.items():
        path = root / name
        with path.open("rb") as stream:
            if len(expected) == 64:
                digest = hashlib.file_digest(stream, "sha256").hexdigest()
            else:
                content = stream.read()
                digest = hashlib.sha1(f"blob {len(content)}\0".encode() + content).hexdigest()
        if digest != expected:
            raise ValueError(f"Unexpected DhVaani file {name}. Reinstall the pinned revision.")
    if any(p.relative_to(root).as_posix() not in FILES for p in root.rglob("*.py")):
        raise ValueError("Unexpected Python module in the DhVaani installation.")


@lru_cache(maxsize=1)
def _load(directory):
    verify_files(directory)
    from transformers import AutoModel
    return AutoModel.from_pretrained(str(directory), local_files_only=True, trust_remote_code=True,
                                     use_safetensors=True).to(torch_device()).eval()


class LocalDhVaaniTTSAdapter(LocalPCMVoice):
    provider_id = "local-dhvaani"
    model_id = "ARTPARK-IISc/DhVaani-0.5"
    voice_id = "synthetic-demo"

    def __init__(self, directory: str | Path | None, *, steps=8, guidance=1., speed=1., seed=666):
        super().__init__()
        self.directory = Path(directory).expanduser().resolve() if directory else None
        self.options = dict(num_step=steps, guidance_scale=guidance, speed=speed, seed=seed)

    def preload(self):
        self._render("Hello.", "en", Event())

    def _render(self, text, language, stop):
        blocker = local_dhvaani_blocker(self.directory)
        if blocker:
            raise RuntimeError(blocker)
        try:
            with _LOCK:
                model = _load(self.directory)
                if stop.is_set():
                    return b"", 24000, self.voice_id
                raw = model.synthesize(
                    text=text,
                    prompt_wav=str(self.directory / "synthetic.wav"),
                    prompt_text=PROMPT,
                    **self.options,
                )
                rate = 24000
                if isinstance(raw, tuple):
                    audio = raw[0]
                    if len(raw) > 1 and isinstance(raw[1], (int, float)):
                        rate = int(raw[1])
                elif isinstance(raw, dict):
                    audio = raw.get("audio") if "audio" in raw else raw.get("wav")
                    rate = int(raw.get("sampling_rate") or raw.get("sample_rate") or 24000)
                else:
                    audio = raw
                pcm = trim_speech_edges(
                    float_audio_to_pcm(audio),
                    rate,
                    clause=text.rstrip().endswith((",", ";", ":", "—", "–")),
                )
                return pcm, rate, self.voice_id
        except Exception:
            raise RuntimeError("DhVaani synthesis failed. Verify the pinned runtime, vocoder and reference.") from None
