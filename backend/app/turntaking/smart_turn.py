"""Optional local offline Pipecat Smart Turn v3 ONNX end-of-turn predictor.

Strictly offline: probes ``LOCAL_SMART_TURN_MODEL`` or ``backend/models/smart-turn/*.onnx``
without ever downloading weights at runtime. When unavailable, reports ``smart_turn_onnx``
as unavailable and returns ``None`` so linguistic + Silero VAD endpointing remains active.
"""

from __future__ import annotations

import importlib.util
import os
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

UNAVAILABLE_SMART_TURN_ONNX = "smart_turn_onnx"
_SMART_TURN_SAMPLE_RATE = 16_000
_SMART_TURN_MAX_SAMPLES = 8 * _SMART_TURN_SAMPLE_RATE  # 8 seconds @ 16 kHz


@dataclass(frozen=True, slots=True)
class SmartTurnAvailability:
    available: bool
    model_path: str | None
    unavailable_signals: tuple[str, ...]
    detail: str


def _find_local_smart_turn_onnx() -> str | None:
    explicit = os.getenv("LOCAL_SMART_TURN_MODEL", "").strip()
    if explicit:
        path = Path(explicit).expanduser()
        if path.is_file():
            return str(path.resolve())
        if path.is_dir():
            candidates = sorted(path.glob("*.onnx"))
            if candidates:
                return str(candidates[0].resolve())

    default_dir = Path(__file__).resolve().parents[2] / "models" / "smart-turn"
    if default_dir.is_dir():
        candidates = sorted(default_dir.glob("*.onnx"))
        if candidates:
            return str(candidates[0].resolve())
    return None


def detect_smart_turn_availability() -> SmartTurnAvailability:
    """Probe for a locally staged Smart Turn v3 ONNX checkpoint without network access."""
    has_onnx = importlib.util.find_spec("onnxruntime") is not None
    has_numpy = importlib.util.find_spec("numpy") is not None
    if not has_onnx or not has_numpy:
        return SmartTurnAvailability(
            available=False,
            model_path=None,
            unavailable_signals=(UNAVAILABLE_SMART_TURN_ONNX,),
            detail="onnxruntime/numpy unavailable for optional Smart Turn v3 ONNX.",
        )

    model_path = _find_local_smart_turn_onnx()
    if model_path is None:
        return SmartTurnAvailability(
            available=False,
            model_path=None,
            unavailable_signals=(UNAVAILABLE_SMART_TURN_ONNX,),
            detail=(
                "Optional Smart Turn v3 ONNX model not staged locally "
                "(place smart-turn-v3.2-cpu.onnx in backend/models/smart-turn/ or set LOCAL_SMART_TURN_MODEL)."
            ),
        )
    return SmartTurnAvailability(
        available=True,
        model_path=model_path,
        unavailable_signals=(),
        detail=f"Local Smart Turn ONNX detected at {Path(model_path).name}.",
    )


@lru_cache(maxsize=2)
def _load_smart_turn_session(model_path: str) -> Any:
    import onnxruntime  # type: ignore[import-not-found]

    opts = onnxruntime.SessionOptions()
    opts.inter_op_num_threads = 1
    opts.intra_op_num_threads = 1
    opts.log_severity_level = 4
    return onnxruntime.InferenceSession(
        model_path,
        providers=["CPUExecutionProvider"],
        sess_options=opts,
    )


class LocalSmartTurnPredictor:
    """Audio-native end-of-turn probability predictor backed by a local Smart Turn ONNX graph."""

    def __init__(self, *, model_path: str | None = None, enabled: bool = True) -> None:
        self._session: Any = None
        self._input_name: str | None = None
        self._input_rank: int = 2
        self._expected_len: int = _SMART_TURN_MAX_SAMPLES

        if not enabled:
            self._availability = SmartTurnAvailability(
                available=False,
                model_path=None,
                unavailable_signals=(UNAVAILABLE_SMART_TURN_ONNX,),
                detail="Smart Turn v3 disabled.",
            )
            return

        if model_path:
            path = Path(model_path).expanduser()
            probe = (
                SmartTurnAvailability(
                    available=True,
                    model_path=str(path.resolve()),
                    unavailable_signals=(),
                    detail=f"Local Smart Turn ONNX detected at {path.name}.",
                )
                if path.is_file()
                else SmartTurnAvailability(
                    available=False,
                    model_path=None,
                    unavailable_signals=(UNAVAILABLE_SMART_TURN_ONNX,),
                    detail=f"Configured Smart Turn model not found: {path}.",
                )
            )
        else:
            probe = detect_smart_turn_availability()

        self._availability = probe
        if probe.available and probe.model_path:
            try:
                session = _load_smart_turn_session(probe.model_path)
                meta = session.get_inputs()[0]
                shape = list(meta.shape or [])
                # Only auto-bind raw-waveform ONNX exports (1D or 2D float32 waveform input).
                if len(shape) in {1, 2}:
                    last_dim = shape[-1]
                    if isinstance(last_dim, int) and last_dim > 0:
                        self._expected_len = last_dim
                    self._input_name = meta.name
                    self._input_rank = len(shape)
                    self._session = session
                else:
                    self._availability = SmartTurnAvailability(
                        available=False,
                        model_path=probe.model_path,
                        unavailable_signals=(UNAVAILABLE_SMART_TURN_ONNX,),
                        detail=(
                            f"Smart Turn ONNX input shape {shape} is not a 1D/2D raw waveform; "
                            "falling back to linguistic + Silero VAD endpointing."
                        ),
                    )
            except Exception as exc:  # noqa: BLE001
                self._session = None
                self._availability = SmartTurnAvailability(
                    available=False,
                    model_path=probe.model_path,
                    unavailable_signals=(UNAVAILABLE_SMART_TURN_ONNX,),
                    detail=f"Smart Turn ONNX failed to initialize ({type(exc).__name__}).",
                )

    @property
    def available(self) -> bool:
        return self._session is not None and self._availability.available

    @property
    def detail(self) -> str:
        return self._availability.detail

    @property
    def unavailable_signals(self) -> tuple[str, ...]:
        return self._availability.unavailable_signals

    def predict_complete_probability(self, pcm_s16le_16k: bytes) -> float | None:
        """Return P(turn_complete) in [0, 1] for up to 8s of 16 kHz mono PCM16, or None."""
        if self._session is None or self._input_name is None or not pcm_s16le_16k:
            return None
        try:
            import numpy as np

            usable = (len(pcm_s16le_16k) // 2) * 2
            if usable <= 0:
                return None
            wav = np.frombuffer(pcm_s16le_16k[:usable], dtype="<i2").astype(np.float32) / 32768.0
            tail = wav[-self._expected_len :]
            buf = np.zeros((self._expected_len,), dtype=np.float32)
            buf[self._expected_len - len(tail) :] = tail
            inp = buf.reshape(1, self._expected_len) if self._input_rank == 2 else buf
            outputs = self._session.run(None, {self._input_name: inp})
            raw = float(np.asarray(outputs[0]).reshape(-1)[0])
            # Clamp or sigmoid-normalize if model outputs logits outside [0, 1].
            if raw < 0.0 or raw > 1.0:
                raw = 1.0 / (1.0 + float(np.exp(-max(-20.0, min(20.0, raw)))))
            return max(0.0, min(1.0, raw))
        except Exception:  # noqa: BLE001
            return None
