"""Download the pinned IISc model code and weights only after HF access is granted."""
from pathlib import Path
from huggingface_hub import snapshot_download, get_token
from app.adapters.stt.sravaani import REPO, REVISION, FILES, blocker, _load

if __name__ == "__main__":
    if not get_token():
        raise SystemExit(f"Accept https://huggingface.co/{REPO} and run hf auth login privately.")
    destination = Path(__file__).resolve().parent / "models" / "sravaani-15"
    snapshot_download(REPO, revision=REVISION, token=True, local_dir=destination,
                      allow_patterns=list(FILES))
    if problem := blocker(destination):
        raise SystemExit(problem)
    _, device = _load(str(destination))
    print("Loaded SraVaani 1.5 on", device)
