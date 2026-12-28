"""Estimated API spend in the provider's billing currency, plus measured latency."""
from __future__ import annotations

from typing import Any, Literal
from app.voice_catalog import CATALOG, MODELS, PIPELINES

TIMINGS = {
    "stt.final": ("stt", "finalize_ms"),
    "llm.reply_text": ("llm", "dialogue_ms"),
    "tts.first_audio_received": ("tts", "ttfa_ms"),
    "playback.started": ("playback", "speech_end_to_first_rendered_audio_ms"),
}


def _normalize_run_kind(
    raw_kind: str | None,
    mode: str | None,
    *,
    any_live_provider: bool,
) -> Literal["live", "fixture", "local"]:
    if raw_kind in {"live", "fixture", "local"}:
        return raw_kind  # type: ignore[return-value]
    if any_live_provider or mode == "live":
        return "live"
    if mode == "fixture":
        return "fixture"
    return "local"


def _round_inr(value: float) -> float:
    return round(max(0.0, float(value)), 6)


def compute_session_usage_and_cost(
    events: list[dict[str, Any]],
    session_row: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Compute per-session usage metrics and INR cost breakdown from redacted CallEvents."""
    raw_run_kind: str | None = None
    mode: str | None = str(session_row.get("mode")) if session_row and session_row.get("mode") else None
    preset_id: str | None = None
    providers: dict[str, str | None] = {
        "stt": None,
        "llm": None,
        "tts": None,
        "preset_id": None,
    }

    ended_stage_usage: dict[str, Any] | None = None
    agg_stt_ms = 0.0
    agg_prompt_tokens = 0
    agg_completion_tokens = 0
    agg_total_tokens = 0
    agg_cached_tokens = 0
    agg_tts_chars = 0
    timings: dict[str, list[float]] = {stage: [] for stage, _ in TIMINGS.values()}
    snapshot = {}
    version = CATALOG["version"]
    incomplete = False

    for ev in events:
        ev_type = ev.get("type")
        payload = ev.get("payload") if isinstance(ev.get("payload"), dict) else {}

        if ev_type in TIMINGS:
            stage, field = TIMINGS[ev_type]
            value = payload.get(field)
            if isinstance(value, (int, float)) and value >= 0:
                timings[stage].append(value)
        if ev_type == "session.started":
            snapshot = payload.get("pricing") or {}
            version = payload.get("pricing_version", version)
            if payload.get("run_kind") in {"live", "fixture", "local"}:
                raw_run_kind = str(payload["run_kind"])
            if payload.get("mode"):
                mode = str(payload["mode"])
            if payload.get("preset_id"):
                preset_id = str(payload["preset_id"])
            ev_providers = payload.get("providers")
            if isinstance(ev_providers, dict):
                if ev_providers.get("stt"):
                    providers["stt"] = str(ev_providers["stt"])
                if ev_providers.get("llm"):
                    providers["llm"] = str(ev_providers["llm"])
                if ev_providers.get("tts"):
                    providers["tts"] = str(ev_providers["tts"])

        elif ev_type == "session.ended":
            if payload.get("run_kind") in {"live", "fixture", "local"}:
                raw_run_kind = str(payload["run_kind"])
            if payload.get("preset_id") and not preset_id:
                preset_id = str(payload["preset_id"])
            su = payload.get("stage_usage")
            if isinstance(su, dict):
                ended_stage_usage = su

        elif ev_type == "stt.final":
            b_ms = payload.get("billable_audio_ms")
            if not isinstance(b_ms, (int, float)):
                b_ms = payload.get("stt_billable_ms")
            if isinstance(b_ms, (int, float)) and b_ms > 0:
                agg_stt_ms += float(b_ms)
            if not providers["stt"] and payload.get("provider"):
                providers["stt"] = str(payload["provider"])

        elif ev_type == "llm.reply_text" or (ev_type == "error" and "llm_usage" in payload):
            if not providers["llm"] and payload.get("provider"):
                providers["llm"] = str(payload["provider"])
            usage = payload.get("llm_usage")
            if not isinstance(usage, dict):
                usage = payload.get("usage")
            if not isinstance(usage, dict):
                meta = payload.get("metadata")
                if isinstance(meta, dict) and isinstance(meta.get("usage"), dict):
                    usage = meta["usage"]
            if isinstance(usage, dict):
                p_tok = usage.get("prompt", usage.get("prompt_tokens"))
                c_tok = usage.get("completion", usage.get("completion_tokens"))
                t_tok = usage.get("total", usage.get("total_tokens"))
                cached = usage.get("cached", usage.get("cached_tokens", usage.get("cached_prompt_tokens")))
                if usage.get("complete") is False or p_tok is None or c_tok is None:
                    incomplete = True
                if any(isinstance(v, (int, float)) for v in (p_tok, c_tok, t_tok)):
                    p_val = int(p_tok or 0) if isinstance(p_tok, (int, float)) else 0
                    c_val = int(c_tok or 0) if isinstance(c_tok, (int, float)) else 0
                    t_val = int(t_tok) if isinstance(t_tok, (int, float)) else (p_val + c_val)
                    agg_prompt_tokens += max(0, p_val)
                    agg_completion_tokens += max(0, c_val)
                    agg_total_tokens += max(0, t_val)
                    if isinstance(cached, (int, float)) and cached > 0:
                        agg_cached_tokens += int(cached)

        elif ev_type == "tts.requested":
            if not providers["tts"] and payload.get("provider"):
                providers["tts"] = str(payload["provider"])
            cc = payload.get("tts_char_count")
            if not isinstance(cc, (int, float)):
                cc = payload.get("char_count")
            if isinstance(cc, (int, float)) and cc > 0:
                agg_tts_chars += int(cc)
            elif isinstance(payload.get("spoken_text"), str):
                agg_tts_chars += len(payload["spoken_text"])

    if preset_id in PIPELINES:
        for stage, mid in zip(("stt", "llm", "tts"), PIPELINES[preset_id][1:]):
            providers[stage] = providers[stage] or mid
    providers["preset_id"] = preset_id

    # Prefer authoritative session.ended stage_usage totals when present.
    stt_billable_ms = agg_stt_ms
    llm_prompt_tokens = agg_prompt_tokens
    llm_completion_tokens = agg_completion_tokens
    llm_total_tokens = agg_total_tokens
    tts_char_count = agg_tts_chars

    if ended_stage_usage is not None:
        raw_stt = ended_stage_usage.get("stt_billable_ms")
        if isinstance(raw_stt, (int, float)) and raw_stt >= 0:
            stt_billable_ms = max(float(raw_stt), agg_stt_ms)

        raw_llm = ended_stage_usage.get("llm_usage")
        if isinstance(raw_llm, dict):
            p_tok = raw_llm.get("prompt")
            c_tok = raw_llm.get("completion")
            t_tok = raw_llm.get("total")
            if any(isinstance(v, (int, float)) for v in (p_tok, c_tok, t_tok)):
                llm_prompt_tokens = int(p_tok or 0) if isinstance(p_tok, (int, float)) else 0
                llm_completion_tokens = int(c_tok or 0) if isinstance(c_tok, (int, float)) else 0
                llm_total_tokens = (
                    int(t_tok)
                    if isinstance(t_tok, (int, float))
                    else (llm_prompt_tokens + llm_completion_tokens)
                )

        raw_tts = ended_stage_usage.get("tts_char_count")
        if isinstance(raw_tts, (int, float)) and raw_tts >= 0:
            tts_char_count = max(int(raw_tts), agg_tts_chars)

    rates = {stage: snapshot.get(stage, MODELS.get(mid, {}))
             for stage, mid in providers.items() if stage != "preset_id"}
    amounts = {currency: {"stt": 0.0, "llm": 0.0, "tts": 0.0} for currency in ("INR", "USD")}
    currencies = set()
    cached = min(agg_cached_tokens, llm_prompt_tokens)
    for stage, spec in rates.items():
        currency = CATALOG["currencies"].get(spec.get("provider"))
        if not currency:
            continue
        currencies.add(currency)
        if stage == "llm":
            amount = ((llm_prompt_tokens - cached) * spec["rate"] + cached * spec["cached"]
                      + llm_completion_tokens * spec["output"]) / 1_000_000
        elif stage == "stt":
            amount = stt_billable_ms / 60_000 * spec["rate"]
        else:
            amount = tts_char_count / 1_000 * spec["rate"]
        amounts[currency][stage] = round(max(0, amount), 9)
    for value in amounts.values():
        value["total"] = round(sum(value.values()), 9)
    run_kind = _normalize_run_kind(raw_run_kind, mode, any_live_provider=bool(currencies))

    return {
        "run_kind": run_kind,
        "providers": providers,
        "stt_billable_ms": round(stt_billable_ms, 2),
        "llm_prompt_tokens": llm_prompt_tokens,
        "llm_completion_tokens": llm_completion_tokens,
        "llm_total_tokens": llm_total_tokens,
        "tts_char_count": tts_char_count,
        "cost_inr": amounts["INR"],
        "cost_usd": amounts["USD"],
        "currency": "+".join(sorted(currencies)) or "INR",
        "is_estimated": bool(currencies),
        "usage_incomplete": incomplete and "rate" in rates["llm"],
        "is_fixture_zero_cost": not currencies,
        "rate_card": {"version": version, "models": rates, "units": CATALOG["units"]},
        "latency_ms": {k: round(sum(v) / len(v), 3) if v else None for k, v in timings.items()},
    }


def compute_overall_summary(sessions: list[dict[str, Any]]) -> dict[str, Any]:
    """Aggregate usage and INR spend across a list of persisted session summaries."""
    total_calls = len(sessions)
    live_calls = 0
    fixture_calls = 0
    total_turns = 0
    total_duration_ms = 0.0
    total_stt_billable_ms = 0.0
    total_llm_tokens = 0
    total_tts_chars = 0
    total_cost_inr = 0.0
    total_cost_usd = 0.0

    for sess in sessions:
        usage = sess.get("usage_summary") if isinstance(sess.get("usage_summary"), dict) else {}
        run_kind = sess.get("run_kind") or usage.get("run_kind")
        if run_kind == "live":
            live_calls += 1
        else:
            fixture_calls += 1

        total_turns += int(sess.get("turn_count") or 0)
        total_duration_ms += float(sess.get("duration_ms") or 0.0)
        total_stt_billable_ms += float(usage.get("stt_billable_ms") or 0.0)
        total_llm_tokens += int(usage.get("llm_total_tokens") or 0)
        total_tts_chars += int(usage.get("tts_char_count") or 0)
        total_cost_usd += (usage.get("cost_usd") or {}).get("total", 0)
        cost_block = usage.get("cost_inr")
        if isinstance(cost_block, dict):
            total_cost_inr += float(cost_block.get("total") or 0.0)

    return {
        "total_calls": total_calls,
        "live_calls": live_calls,
        "fixture_calls": fixture_calls,
        "total_turns": total_turns,
        "total_duration_ms": round(total_duration_ms, 3),
        "total_stt_billable_ms": round(total_stt_billable_ms, 2),
        "total_llm_tokens": total_llm_tokens,
        "total_tts_chars": total_tts_chars,
        "total_cost_inr": _round_inr(total_cost_inr),
        **({"total_cost_usd": round(total_cost_usd, 9)} if total_cost_usd else {}),
        "currency": ("INR+USD" if total_cost_inr else "USD") if total_cost_usd else "INR",
    }
