"""Download a gated model only with the operator's authorized local Hugging Face session."""
from pathlib import Path
from threading import Event
import wave

from huggingface_hub import snapshot_download
from huggingface_hub.errors import GatedRepoError, HfHubHTTPError
from app.adapters.tts.local_dhvaani import FILES, REVISION, PROMPT, verify_files
from app.adapters.tts.local_piper import LocalPiperTTSAdapter, local_piper_blocker
from app.voice_catalog import local_dir


def _ensure_vocos() -> None:
    try:
        from vocos import Vocos
        Vocos.from_pretrained("charactr/vocos-mel-24khz")
        return
    except Exception:
        pass
    snapshot_download(
        "charactr/vocos-mel-24khz",
        revision="0feb3fdd929bcd6649e0e7c5a688cf7dd012ef21",
        allow_patterns=["config.yaml", "pytorch_model.bin"],
    )


def setup():
    piper_dir = local_dir("local-piper")
    piper_blocker = local_piper_blocker(piper_dir)
    if piper_blocker:
        raise SystemExit(piper_blocker)

    target = Path(local_dir("local-dhvaani") or Path(__file__).parent / "models/dhvaani")
    target.mkdir(parents=True, exist_ok=True)
    if not all((target / name).is_file() for name in FILES):
        try:
            snapshot_download(
                "ARTPARK-IISc/DhVaani-0.5",
                revision=REVISION,
                local_dir=target,
                allow_patterns=list(FILES),
                token=True,
            )
        except (GatedRepoError, HfHubHTTPError):
            raise SystemExit(
                "Grant access to ARTPARK-IISc/DhVaani-0.5 on Hugging Face and run 'hf auth login' first."
            ) from None
    verify_files(target)
    _ensure_vocos()
    pcm, rate, _ = LocalPiperTTSAdapter(piper_dir)._render(PROMPT, "en", Event())
    with wave.open(str(target / "synthetic.wav"), "wb") as out:
        out.setparams((1, 2, rate, 0, "NONE", ""))
        out.writeframes(pcm)
    print("Verified DhVaani and prepared a synthetic reference.")


if __name__ == "__main__":
    setup()
