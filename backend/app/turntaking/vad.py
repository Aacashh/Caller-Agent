"""Shared local voice activity detection (Silero VAD with deterministic PCM fallback).

Never downloads weights from the network and never claims Silero ONNX ran when it is
absent locally offline. Supports:
1. Official `silero_vad` package (torch or onnxruntime).
2. Bundled `faster_whisper` Silero VAD v6 ONNX model (`silero_vad_v6.onnx`) via `onnxruntime`
   (or explicit `SILERO_VAD_ONNX_PATH`), running stateful streaming 512-sample windows with
   Schmitt-trigger hysteresis and hangover smoothing.
3. Deterministic pure-stdlib RMS energy + zero-crossing rate fallback when neither is present,
   explicitly setting ``signal_source="local_energy_vad_fallback"`` and
   ``unavailable_signals=("silero_vad_onnx",)``.
"""

from __future__ import annotations

import importlib.util
import math
import os
import struct
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

from app.adapters.stt.audio_convert import Pcm16MonoResampler

SIGNAL_SOURCE_SILERO = "silero_vad"
SIGNAL_SOURCE_FALLBACK = "local_energy_vad_fallback"
UNAVAILABLE_SILERO_ONNX = "silero_vad_onnx"

_SILERO_V6_SAMPLE_RATE = 16_000
_SILERO_V6_WINDOW = 512
_SILERO_V6_CONTEXT = 64


@dataclass(frozen=True, slots=True)
class SileroAvailability:
    available: bool
    signal_source: str
    unavailable_signals: tuple[str, ...]
    detail: str
    backend: str = "fallback"  # "silero_pkg" | "silero_v6_onnx" | "fallback"
    onnx_path: str | None = None


@dataclass(frozen=True, slots=True)
class VADFrameResult:
    is_speech: bool
    speech_probability: float
    rms: float
    zero_crossing_rate: float
    raw_energy_active: bool
    signal_source: str
    silero_available: bool
    unavailable_signals: tuple[str, ...]
    sample_count: int
    duration_ms: float

    def to_evidence(self) -> dict[str, Any]:
        return {
            "is_speech": self.is_speech,
            "speech_probability": round(self.speech_probability, 4),
            "rms": round(self.rms, 5),
            "zero_crossing_rate": round(self.zero_crossing_rate, 4),
            "raw_energy_active": self.raw_energy_active,
            "signal_source": self.signal_source,
            "silero_available": self.silero_available,
            "unavailable_signals": list(self.unavailable_signals),
            "sample_count": self.sample_count,
            "duration_ms": round(self.duration_ms, 2),
        }


def _find_bundled_silero_v6_onnx() -> str | None:
    """Locate a local Silero VAD v6 ONNX file without ever touching the network."""
    explicit = os.getenv("SILERO_VAD_ONNX_PATH", "").strip()
    if explicit:
        candidate = Path(explicit).expanduser()
        if candidate.is_file():
            return str(candidate.resolve())

    if importlib.util.find_spec("faster_whisper") is not None:
        try:
            from faster_whisper.vad import get_assets_path  # type: ignore[import-not-found]

            bundled = Path(get_assets_path()) / "silero_vad_v6.onnx"
            if bundled.is_file():
                return str(bundled.resolve())
        except Exception:  # noqa: BLE001
            pass
    return None


@lru_cache(maxsize=2)
def _load_silero_v6_session(onnx_path: str) -> Any:
    import onnxruntime  # type: ignore[import-not-found]

    opts = onnxruntime.SessionOptions()
    opts.inter_op_num_threads = 1
    opts.intra_op_num_threads = 1
    opts.enable_cpu_mem_arena = False
    opts.log_severity_level = 4
    return onnxruntime.InferenceSession(
        onnx_path,
        providers=["CPUExecutionProvider"],
        sess_options=opts,
    )


def detect_silero_availability() -> SileroAvailability:
    """Probe offline availability of Silero VAD (`silero_vad` or bundled ONNX) without downloading."""
    has_silero = importlib.util.find_spec("silero_vad") is not None
    has_onnx = importlib.util.find_spec("onnxruntime") is not None
    has_torch = importlib.util.find_spec("torch") is not None
    has_numpy = importlib.util.find_spec("numpy") is not None

    if has_silero and has_torch:
        return SileroAvailability(
            available=True,
            signal_source=SIGNAL_SOURCE_SILERO,
            unavailable_signals=(),
            detail="silero_vad + torch packages detected locally.",
            backend="silero_pkg",
        )
    if has_silero and has_onnx:
        return SileroAvailability(
            available=True,
            signal_source=SIGNAL_SOURCE_SILERO,
            unavailable_signals=(),
            detail="silero_vad + onnxruntime packages detected locally.",
            backend="silero_pkg",
        )

    if has_onnx and has_numpy:
        onnx_path = _find_bundled_silero_v6_onnx()
        if onnx_path is not None:
            return SileroAvailability(
                available=True,
                signal_source=SIGNAL_SOURCE_SILERO,
                unavailable_signals=(),
                detail="Loaded local offline Silero VAD v6 ONNX model (bundled with faster-whisper).",
                backend="silero_v6_onnx",
                onnx_path=onnx_path,
            )

    missing_parts: list[str] = []
    if not has_silero:
        missing_parts.append("silero_vad")
    if not has_onnx and not has_torch:
        missing_parts.append("onnxruntime")
    return SileroAvailability(
        available=False,
        signal_source=SIGNAL_SOURCE_FALLBACK,
        unavailable_signals=(UNAVAILABLE_SILERO_ONNX,),
        detail=(
            f"Offline Silero VAD unavailable (missing: {', '.join(missing_parts)}); "
            "using deterministic local RMS+ZCR PCM speech-activity fallback."
        ),
        backend="fallback",
    )


def compute_pcm_features(pcm_s16le: bytes) -> tuple[float, float, int]:
    """Compute normalized RMS energy (0..1), zero-crossing rate (0..1), and sample count."""
    sample_count = len(pcm_s16le) // 2
    if sample_count <= 0:
        return 0.0, 0.0, 0
    usable_len = sample_count * 2
    samples = struct.unpack(f"<{sample_count}h", pcm_s16le[:usable_len])
    sum_sq = 0.0
    zero_crossings = 0
    prev = samples[0]
    for s in samples:
        norm = s / 32768.0
        sum_sq += norm * norm
        if (s >= 0 > prev) or (s < 0 <= prev):
            zero_crossings += 1
        prev = s
    rms = math.sqrt(sum_sq / sample_count)
    zcr = zero_crossings / max(1, sample_count - 1)
    return rms, zcr, sample_count


class SileroOrEnergyVAD:
    """Shared local VAD attempting offline Silero first, else deterministic RMS+ZCR smoothing."""

    def __init__(
        self,
        *,
        sample_rate_hz: int = 16_000,
        rms_threshold: float = 0.02,
        min_zcr: float = 0.005,
        max_zcr: float = 0.45,
        onset_smooth_frames: int = 2,
        hangover_smooth_frames: int = 1,
        silero_threshold: float = 0.5,
        silero_neg_threshold: float = 0.35,
        silero_hangover_frames: int = 4,
        force_fallback: bool = False,
    ) -> None:
        self.sample_rate_hz = sample_rate_hz
        self.rms_threshold = float(rms_threshold)
        self.min_zcr = float(min_zcr)
        self.max_zcr = float(max_zcr)
        self.onset_smooth_frames = max(1, int(onset_smooth_frames))
        self.hangover_smooth_frames = max(0, int(hangover_smooth_frames))
        self.silero_threshold = float(silero_threshold)
        self.silero_neg_threshold = float(silero_neg_threshold)
        self.silero_hangover_frames = max(0, int(silero_hangover_frames))

        self._consecutive_active = 0
        self._hangover_remaining = 0
        self._in_speech = False

        self._silero_model: Any = None
        self._v6_session: Any = None
        self._v6_h: Any = None
        self._v6_c: Any = None
        self._v6_context: Any = None
        self._v6_buffer: Any = None
        self._v6_last_prob: float = 0.0
        self._v6_resampler: Pcm16MonoResampler | None = None
        self._v6_resampler_rate: int | None = None

        self._availability = (
            SileroAvailability(
                available=False,
                signal_source=SIGNAL_SOURCE_FALLBACK,
                unavailable_signals=(UNAVAILABLE_SILERO_ONNX,),
                detail="Forced deterministic local energy fallback for offline testing.",
                backend="fallback",
            )
            if force_fallback
            else self._try_load_silero_offline()
        )

    def _init_v6_state(self) -> None:
        import numpy as np

        self._v6_h = np.zeros((1, 1, 128), dtype=np.float32)
        self._v6_c = np.zeros((1, 1, 128), dtype=np.float32)
        self._v6_context = np.zeros((_SILERO_V6_CONTEXT,), dtype=np.float32)
        self._v6_buffer = np.zeros((0,), dtype=np.float32)
        self._v6_last_prob = 0.0
        self._v6_resampler = None
        self._v6_resampler_rate = None

    def _try_load_silero_offline(self) -> SileroAvailability:
        probe = detect_silero_availability()
        if not probe.available:
            return probe

        if probe.backend == "silero_pkg":
            try:
                from silero_vad import load_silero_vad  # type: ignore[import-not-found]

                use_onnx = importlib.util.find_spec("onnxruntime") is not None
                self._silero_model = load_silero_vad(onnx=use_onnx)
                return SileroAvailability(
                    available=True,
                    signal_source=SIGNAL_SOURCE_SILERO,
                    unavailable_signals=(),
                    detail="Loaded local offline Silero VAD model.",
                    backend="silero_pkg",
                )
            except Exception as exc:  # noqa: BLE001
                return SileroAvailability(
                    available=False,
                    signal_source=SIGNAL_SOURCE_FALLBACK,
                    unavailable_signals=(UNAVAILABLE_SILERO_ONNX,),
                    detail=(
                        f"Silero VAD could not initialize offline ({type(exc).__name__}); "
                        "using deterministic local RMS+ZCR PCM speech-activity fallback."
                    ),
                    backend="fallback",
                )

        if probe.backend == "silero_v6_onnx" and probe.onnx_path:
            try:
                self._v6_session = _load_silero_v6_session(probe.onnx_path)
                self._init_v6_state()
                return probe
            except Exception as exc:  # noqa: BLE001
                self._v6_session = None
                return SileroAvailability(
                    available=False,
                    signal_source=SIGNAL_SOURCE_FALLBACK,
                    unavailable_signals=(UNAVAILABLE_SILERO_ONNX,),
                    detail=(
                        f"Bundled Silero VAD v6 ONNX could not initialize ({type(exc).__name__}); "
                        "using deterministic local RMS+ZCR PCM speech-activity fallback."
                    ),
                    backend="fallback",
                )

        return probe

    @property
    def signal_source(self) -> str:
        return self._availability.signal_source

    @property
    def silero_available(self) -> bool:
        return self._availability.available

    @property
    def unavailable_signals(self) -> tuple[str, ...]:
        return self._availability.unavailable_signals

    @property
    def detail(self) -> str:
        return self._availability.detail

    def descriptor(self) -> dict[str, Any]:
        return {
            "signal_source": self.signal_source,
            "silero_available": self.silero_available,
            "unavailable_signals": list(self.unavailable_signals),
            "detail": self.detail,
            "rms_threshold": self.rms_threshold,
            "onset_smooth_frames": self.onset_smooth_frames,
            "hangover_smooth_frames": self.hangover_smooth_frames,
            "silero_threshold": self.silero_threshold,
            "silero_neg_threshold": self.silero_neg_threshold,
            "silero_hangover_frames": self.silero_hangover_frames,
        }

    def reset(self) -> None:
        self._consecutive_active = 0
        self._hangover_remaining = 0
        self._in_speech = False
        if self._silero_model is not None and hasattr(self._silero_model, "reset_states"):
            try:
                self._silero_model.reset_states()
            except Exception:  # noqa: BLE001
                pass
        if self._v6_session is not None:
            self._init_v6_state()

    def _apply_silero_hysteresis(self, prob: float) -> bool:
        """Schmitt-trigger hysteresis + hangover smoothing for neural speech probabilities."""
        if not self._in_speech:
            if prob >= self.silero_threshold:
                self._consecutive_active += 1
                if self._consecutive_active >= self.onset_smooth_frames:
                    self._in_speech = True
                    self._hangover_remaining = self.silero_hangover_frames
            else:
                self._consecutive_active = 0
        else:
            if prob >= self.silero_neg_threshold:
                self._hangover_remaining = self.silero_hangover_frames
            elif self._hangover_remaining > 0:
                self._hangover_remaining -= 1
            else:
                self._in_speech = False
                self._consecutive_active = 0
        return self._in_speech

    def _process_silero_v6(self, pcm_s16le: bytes, sr: int) -> float:
        import numpy as np

        raw_pcm = pcm_s16le
        if sr != _SILERO_V6_SAMPLE_RATE and sr > 0:
            if self._v6_resampler is None or self._v6_resampler_rate != sr:
                self._v6_resampler = Pcm16MonoResampler(sr, _SILERO_V6_SAMPLE_RATE)
                self._v6_resampler_rate = sr
            raw_pcm = self._v6_resampler.convert(pcm_s16le)

        usable = (len(raw_pcm) // 2) * 2
        if usable <= 0:
            return self._v6_last_prob

        samples = np.frombuffer(raw_pcm[:usable], dtype="<i2").astype(np.float32) / 32768.0
        buf = np.concatenate([self._v6_buffer, samples])

        ran = False
        max_prob = 0.0
        offset = 0
        total = len(buf)
        while total - offset >= _SILERO_V6_WINDOW:
            chunk = buf[offset : offset + _SILERO_V6_WINDOW]
            offset += _SILERO_V6_WINDOW
            inp = np.concatenate([self._v6_context, chunk]).reshape(1, _SILERO_V6_CONTEXT + _SILERO_V6_WINDOW)
            output, self._v6_h, self._v6_c = self._v6_session.run(
                None,
                {"input": inp, "h": self._v6_h, "c": self._v6_c},
            )
            self._v6_context = chunk[-_SILERO_V6_CONTEXT:]
            prob = float(np.asarray(output).reshape(-1)[0])
            if prob > max_prob:
                max_prob = prob
            ran = True

        self._v6_buffer = buf[offset:]
        if ran:
            self._v6_last_prob = max_prob
        return self._v6_last_prob

    def process_frame(
        self,
        pcm_s16le: bytes,
        *,
        sample_rate_hz: int | None = None,
    ) -> VADFrameResult:
        sr = sample_rate_hz or self.sample_rate_hz
        rms, zcr, sample_count = compute_pcm_features(pcm_s16le)
        duration_ms = (sample_count / sr) * 1000.0 if sr > 0 else 0.0

        if self._v6_session is not None and sample_count > 0:
            try:
                prob = self._process_silero_v6(pcm_s16le, sr)
                is_speech = self._apply_silero_hysteresis(prob)
                return VADFrameResult(
                    is_speech=is_speech,
                    speech_probability=prob,
                    rms=rms,
                    zero_crossing_rate=zcr,
                    raw_energy_active=prob >= self.silero_threshold,
                    signal_source=SIGNAL_SOURCE_SILERO,
                    silero_available=True,
                    unavailable_signals=(),
                    sample_count=sample_count,
                    duration_ms=duration_ms,
                )
            except Exception:  # noqa: BLE001 — degrade gracefully without lying about source
                self._v6_session = None
                self._availability = SileroAvailability(
                    available=False,
                    signal_source=SIGNAL_SOURCE_FALLBACK,
                    unavailable_signals=(UNAVAILABLE_SILERO_ONNX,),
                    detail="Silero v6 ONNX runtime failed; fell back to local RMS+ZCR PCM detector.",
                    backend="fallback",
                )

        if self._silero_model is not None and sample_count > 0:
            try:
                import torch  # type: ignore[import-not-found]

                samples = struct.unpack(f"<{sample_count}h", pcm_s16le[: sample_count * 2])
                tensor = torch.tensor([s / 32768.0 for s in samples], dtype=torch.float32)
                prob = float(self._silero_model(tensor, sr).item())
                is_speech = self._apply_silero_hysteresis(prob)
                return VADFrameResult(
                    is_speech=is_speech,
                    speech_probability=prob,
                    rms=rms,
                    zero_crossing_rate=zcr,
                    raw_energy_active=prob >= self.silero_threshold,
                    signal_source=SIGNAL_SOURCE_SILERO,
                    silero_available=True,
                    unavailable_signals=(),
                    sample_count=sample_count,
                    duration_ms=duration_ms,
                )
            except Exception:  # noqa: BLE001 — degrade gracefully without lying about source
                self._silero_model = None
                self._availability = SileroAvailability(
                    available=False,
                    signal_source=SIGNAL_SOURCE_FALLBACK,
                    unavailable_signals=(UNAVAILABLE_SILERO_ONNX,),
                    detail="Silero runtime failed; fell back to local RMS+ZCR PCM detector.",
                    backend="fallback",
                )

        # Deterministic RMS + zero-crossing speech-band heuristic with onset/hangover smoothing.
        zcr_ok = sample_count == 0 or (self.min_zcr <= zcr <= self.max_zcr)
        raw_active = rms >= self.rms_threshold and zcr_ok

        if raw_active:
            self._consecutive_active += 1
            if self._consecutive_active >= self.onset_smooth_frames:
                self._in_speech = True
                self._hangover_remaining = self.hangover_smooth_frames
        else:
            self._consecutive_active = 0
            if self._in_speech and self._hangover_remaining > 0:
                self._hangover_remaining -= 1
            else:
                self._in_speech = False

        # Smooth probability estimate mapped deterministically from normalized RMS ratio.
        ratio = rms / max(self.rms_threshold, 1e-6)
        if not zcr_ok:
            prob = min(0.25, ratio * 0.1)
        elif ratio >= 1.0:
            prob = min(0.99, 0.55 + 0.35 * min(1.0, (ratio - 1.0) / 3.0))
        else:
            prob = max(0.01, ratio * 0.45)

        return VADFrameResult(
            is_speech=self._in_speech,
            speech_probability=prob,
            rms=rms,
            zero_crossing_rate=zcr,
            raw_energy_active=raw_active,
            signal_source=SIGNAL_SOURCE_FALLBACK,
            silero_available=False,
            unavailable_signals=(UNAVAILABLE_SILERO_ONNX,),
            sample_count=sample_count,
            duration_ms=duration_ms,
        )
