import pytest
from app.adapters.stt import sravaani
from app.adapters.stt.locale_hint import transcript_locale
from app.contracts.session import AudioFormat


@pytest.mark.parametrize("text,hint,want", [
    ("मेरी EMI कट गई", "en", "hi-IN"),
    ("Meri EMI kat gayi hai", "en-IN", "hi-Latn"),
    ("Can you explain in English?", "auto", "en-IN"),
    ("Please repeat", None, "en-IN"),
])
def test_locale(text, hint, want):
    assert transcript_locale(text, hint) == want


@pytest.mark.asyncio
async def test_sravaani_turns(tmp_path, monkeypatch):
    assert sravaani.blocker(tmp_path)
    for file in sravaani.FILES:
        (tmp_path / file).touch()
    monkeypatch.setattr(sravaani, "find_spec", lambda _: True)
    turns = iter(["मेरी EMI", "Please explain"])
    monkeypatch.setattr(sravaani, "_decode_pcm", lambda *args: next(turns))
    adapter = sravaani.SraVaaniAdapter(str(tmp_path), "en-hi")
    for lang in ("hi-IN", "en-IN"):
        await adapter.start_turn("s", lang, AudioFormat())
        await adapter.push_audio(bytes(640), 0)
        result = await adapter.end_turn()
        assert result.language == lang
        assert result.provider == "local-sravaani-15"
        assert result.metadata["input_audio_ms"] == 20
        assert result.billable_audio_ms == 0
    await adapter.cancel()
    assert not (await adapter.end_turn()).text


def test_missing_sravaani_is_blocked_on_public_call(monkeypatch, tmp_path):
    from fastapi.testclient import TestClient
    from app.config import Settings
    from app.main import create_app

    monkeypatch.setenv("LOCAL_SRAVAANI_15_DIR", str(tmp_path))
    with TestClient(create_app(settings=Settings())) as client:
        blocked = client.get("/api/health").json()["model_blockers"]
        assert "setup_sravaani.py" in blocked["local-sravaani-15"]
        with client.websocket_connect("/ws/call", headers={"Origin": "http://127.0.0.1:5173"}) as ws:
            ws.send_json({"type": "session.start", "providers": {"stt": "local-sravaani-15"}})
            assert ws.receive_json()["code"] == "local_model_unavailable"


@pytest.mark.parametrize(("hint", "languages"), [
    ("en-hi", ["hi", "en"]), ("hi-IN", ["hi"]), ("en-IN", ["en"]), ("auto", None),
])
def test_sravaani_languages(hint, languages):
    assert sravaani._languages(hint) == languages
