/**
 * Pure playback & TTS timing reducer and defaults (Ticket #3).
 *
 * Explicitly separates:
 * - requestOffsetMs (tts.requested)
 * - firstAudioReceivedOffsetMs (tts.first_audio_received / server arrival)
 * - firstRenderedOffsetMs (playback.started / browser AudioWorklet ack)
 * - finalRenderedOffsetMs (playback.completed or playback.cancelled)
 */

import type {
  CallEvent,
  TtsProviderDescriptor,
  TtsSampleReply,
} from "../../contracts/protocol.ts";

export type PlaybackStatus =
  | "idle"
  | "synthesizing"
  | "playing"
  | "completed"
  | "cancelled"
  | "error";

export interface TtsErrorInfo {
  code: string;
  message: string;
  provider: string | null;
  model: string | null;
  recoverable: boolean;
  mistralAuthorizesSarvam: boolean | null;
}

export interface PlaybackSnapshot {
  playbackGeneration: number;
  minValidGeneration: number;
  renderedSampleOffset: number;
  totalRenderedSamples: number;
  expectedSamples: number;
  requestOffsetMs: number | null;
  firstAudioReceivedOffsetMs: number | null;
  ttfaMs: number | null;
  completedReceiveOffsetMs: number | null;
  firstRenderedOffsetMs: number | null;
  finalRenderedOffsetMs: number | null;
  receiveToRenderMs: number | null;
  requestToRenderMs: number | null;
  provider: string | null;
  model: string | null;
  voice: string | null;
  language: string | null;
  charCount: number | null;
  sampleFormat: string | null;
  lastError: TtsErrorInfo | null;
  status: PlaybackStatus;
}

export const INITIAL_PLAYBACK: PlaybackSnapshot = {
  playbackGeneration: 0,
  minValidGeneration: 1,
  renderedSampleOffset: 0,
  totalRenderedSamples: 0,
  expectedSamples: 0,
  requestOffsetMs: null,
  firstAudioReceivedOffsetMs: null,
  ttfaMs: null,
  completedReceiveOffsetMs: null,
  firstRenderedOffsetMs: null,
  finalRenderedOffsetMs: null,
  receiveToRenderMs: null,
  requestToRenderMs: null,
  provider: null,
  model: null,
  voice: null,
  language: null,
  charCount: null,
  sampleFormat: null,
  lastError: null,
  status: "idle",
};

export const DEFAULT_TTS_SAMPLES: TtsSampleReply[] = [
  {
    id: "sample-en",
    language_mode: "en-IN",
    language_label: "English (EN)",
    sarvam_language_code: "en-IN",
    month_token: "May",
    amount_token: "₹4,500",
    text: "This is a simulated reply. Your May EMI of ₹4,500 shows as debited, though posting is still pending.",
  },
  {
    id: "sample-hi",
    language_mode: "hi-IN",
    language_label: "Hindi (HI)",
    sarvam_language_code: "hi-IN",
    month_token: "मई",
    amount_token: "₹4,500",
    text: "यह एक सिमुलेटेड जवाब है। आपकी मई की ₹4,500 की ईएमआई डेबिट दिख रही है, लेकिन पोस्टिंग अभी लंबित है।",
  },
  {
    id: "sample-hx",
    language_mode: "hx-IN",
    language_label: "Hinglish (HX)",
    sarvam_language_code: "hi-IN",
    month_token: "May",
    amount_token: "₹4,500",
    text: "Yeh simulated reply hai. Aapki May ki ₹4,500 ki EMI debit dikh rahi hai, lekin posting abhi pending hai.",
  },
];

export const DEFAULT_TTS_PROVIDERS: TtsProviderDescriptor[] = [
  {
    provider_id: "fixture-bulbul-v4",
    model_id: "bulbul:v4-flash (fixture)",
    label: "Offline Fixture · Bulbul v4 Flash",
    default_voice: "simran_en_customer",
    available: true,
    uses_external_network: false,
    supports_streaming: true,
    blocking_reason: null,
  },
  {
    provider_id: "bulbul-v4-flash",
    model_id: "bulbul:v4-flash",
    label: "Live · Sarvam Bulbul v4 Flash",
    default_voice: "simran_en_customer",
    available: false,
    uses_external_network: true,
    supports_streaming: true,
    blocking_reason: "SARVAM_API_KEY status unavailable (backend unreachable or missing).",
  },
  {
    provider_id: "canned-pcm-local",
    model_id: "chime-v1",
    label: "Ticket #1 Canned Chime",
    default_voice: "chime-v1",
    available: true,
    uses_external_network: false,
    supports_streaming: false,
    blocking_reason: null,
  },
];

function asNum(value: unknown): number | null {
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}

function asStr(value: unknown): string | null {
  return typeof value === "string" && value.length > 0 ? value : null;
}

function isStaleGeneration(prev: PlaybackSnapshot, event: CallEvent): boolean {
  if (event.playback_generation <= 0) return false;
  return event.playback_generation < prev.minValidGeneration;
}

export function reducePlaybackEvent(
  prev: PlaybackSnapshot,
  event: CallEvent,
): PlaybackSnapshot {
  if (event.type === "session.started") {
    return { ...INITIAL_PLAYBACK };
  }

  if (event.type === "session.ended") {
    return {
      ...prev,
      status: prev.status === "playing" || prev.status === "synthesizing" ? "cancelled" : prev.status,
      minValidGeneration: Math.max(
        prev.minValidGeneration,
        asNum(event.payload.min_valid_generation) ?? prev.minValidGeneration,
      ),
    };
  }

  if (event.type === "tts.requested") {
    if (isStaleGeneration(prev, event)) return prev;
    return {
      ...prev,
      playbackGeneration: event.playback_generation,
      renderedSampleOffset: 0,
      expectedSamples: 0,
      requestOffsetMs: asNum(event.payload.request_ms) ?? event.monotonic_offset_ms,
      firstAudioReceivedOffsetMs: null,
      ttfaMs: null,
      completedReceiveOffsetMs: null,
      firstRenderedOffsetMs: null,
      finalRenderedOffsetMs: null,
      receiveToRenderMs: null,
      requestToRenderMs: null,
      provider: asStr(event.payload.provider),
      model: asStr(event.payload.model),
      voice: asStr(event.payload.voice),
      language: event.language ?? asStr(event.payload.language),
      charCount: asNum(event.payload.char_count),
      sampleFormat: asStr(event.payload.sample_format),
      lastError: null,
      status: "synthesizing",
    };
  }

  if (event.type === "tts.first_audio_received") {
    if (isStaleGeneration(prev, event)) return prev;
    const reqMs = asNum(event.payload.request_ms) ?? prev.requestOffsetMs;
    const recvMs = asNum(event.payload.first_audio_received_ms) ?? event.monotonic_offset_ms;
    const ttfa =
      asNum(event.payload.ttfa_ms) ??
      (reqMs !== null ? Math.round(Math.max(0, recvMs - reqMs) * 1000) / 1000 : null);
    return {
      ...prev,
      playbackGeneration: event.playback_generation,
      requestOffsetMs: reqMs,
      firstAudioReceivedOffsetMs: recvMs,
      ttfaMs: ttfa,
      provider: asStr(event.payload.provider) ?? prev.provider,
      model: asStr(event.payload.model) ?? prev.model,
      voice: asStr(event.payload.voice) ?? prev.voice,
      charCount: asNum(event.payload.char_count) ?? prev.charCount,
      sampleFormat: asStr(event.payload.sample_format) ?? prev.sampleFormat,
      status: "playing",
    };
  }

  if (event.type === "tts.audio_started") {
    if (isStaleGeneration(prev, event)) return prev;
    const reqMs = asNum(event.payload.request_ms) ?? prev.requestOffsetMs;
    const recvMs =
      asNum(event.payload.first_audio_received_ms) ??
      prev.firstAudioReceivedOffsetMs ??
      event.monotonic_offset_ms;
    const ttfa =
      asNum(event.payload.ttfa_ms) ??
      prev.ttfaMs ??
      (reqMs !== null ? Math.round(Math.max(0, recvMs - reqMs) * 1000) / 1000 : null);
    const isNewGen = event.playback_generation !== prev.playbackGeneration;
    return {
      ...prev,
      playbackGeneration: event.playback_generation,
      renderedSampleOffset: isNewGen ? 0 : prev.renderedSampleOffset,
      expectedSamples: isNewGen ? 0 : prev.expectedSamples,
      requestOffsetMs: reqMs,
      firstAudioReceivedOffsetMs: recvMs,
      ttfaMs: ttfa,
      firstRenderedOffsetMs: isNewGen ? null : prev.firstRenderedOffsetMs,
      finalRenderedOffsetMs: isNewGen ? null : prev.finalRenderedOffsetMs,
      receiveToRenderMs: isNewGen ? null : prev.receiveToRenderMs,
      requestToRenderMs: isNewGen ? null : prev.requestToRenderMs,
      provider: asStr(event.payload.provider) ?? prev.provider,
      model: asStr(event.payload.model) ?? prev.model,
      voice: asStr(event.payload.voice) ?? prev.voice,
      language: event.language ?? prev.language,
      charCount: asNum(event.payload.char_count) ?? prev.charCount,
      sampleFormat: asStr(event.payload.sample_format) ?? prev.sampleFormat,
      lastError: null,
      status: "playing",
    };
  }

  if (event.type === "tts.audio_completed") {
    if (isStaleGeneration(prev, event) || prev.playbackGeneration !== event.playback_generation) {
      return prev;
    }
    return {
      ...prev,
      expectedSamples: asNum(event.payload.total_samples) ?? prev.expectedSamples,
      completedReceiveOffsetMs:
        asNum(event.payload.completed_receive_ms) ?? event.monotonic_offset_ms,
      firstAudioReceivedOffsetMs:
        asNum(event.payload.first_audio_received_ms) ?? prev.firstAudioReceivedOffsetMs,
      ttfaMs: asNum(event.payload.ttfa_ms) ?? prev.ttfaMs,
    };
  }

  if (event.type === "playback.started") {
    if (isStaleGeneration(prev, event)) return prev;
    const firstRenderedMs = asNum(event.payload.first_rendered_ms) ?? event.monotonic_offset_ms;
    const recvMs = asNum(event.payload.first_audio_received_ms) ?? prev.firstAudioReceivedOffsetMs;
    const reqMs = asNum(event.payload.request_ms) ?? prev.requestOffsetMs;
    const receiveToRender =
      asNum(event.payload.receive_to_render_ms) ??
      (recvMs !== null ? Math.round(Math.max(0, firstRenderedMs - recvMs) * 1000) / 1000 : null);
    const requestToRender =
      asNum(event.payload.request_to_render_ms) ??
      (reqMs !== null ? Math.round(Math.max(0, firstRenderedMs - reqMs) * 1000) / 1000 : null);
    return {
      ...prev,
      playbackGeneration: event.playback_generation,
      renderedSampleOffset:
        asNum(event.payload.rendered_sample_offset) ?? prev.renderedSampleOffset,
      totalRenderedSamples:
        asNum(event.payload.total_rendered_samples) ?? prev.totalRenderedSamples,
      firstRenderedOffsetMs: firstRenderedMs,
      receiveToRenderMs: receiveToRender,
      requestToRenderMs: requestToRender,
      status: "playing",
    };
  }

  if (event.type === "playback.progress") {
    if (isStaleGeneration(prev, event)) return prev;
    return {
      ...prev,
      renderedSampleOffset:
        asNum(event.payload.rendered_sample_offset) ?? prev.renderedSampleOffset,
      totalRenderedSamples:
        asNum(event.payload.total_rendered_samples) ?? prev.totalRenderedSamples,
    };
  }

  if (event.type === "playback.completed") {
    if (isStaleGeneration(prev, event)) return prev;
    return {
      ...prev,
      renderedSampleOffset:
        asNum(event.payload.rendered_sample_offset) ?? prev.renderedSampleOffset,
      totalRenderedSamples:
        asNum(event.payload.total_rendered_samples) ?? prev.totalRenderedSamples,
      finalRenderedOffsetMs: asNum(event.payload.final_rendered_ms) ?? event.monotonic_offset_ms,
      receiveToRenderMs: asNum(event.payload.receive_to_render_ms) ?? prev.receiveToRenderMs,
      requestToRenderMs: asNum(event.payload.request_to_render_ms) ?? prev.requestToRenderMs,
      status: "completed",
    };
  }

  if (event.type === "playback.cancelled") {
    const minValid = Math.max(
      prev.minValidGeneration,
      asNum(event.payload.min_valid_generation) ?? event.playback_generation + 1,
    );
    const finalOffset = asNum(event.payload.final_rendered_sample_offset);
    return {
      ...prev,
      minValidGeneration: minValid,
      renderedSampleOffset:
        finalOffset !== null && event.playback_generation === prev.playbackGeneration
          ? finalOffset
          : prev.renderedSampleOffset,
      finalRenderedOffsetMs:
        asNum(event.payload.cancelled_at_ms) ??
        asNum(event.payload.final_rendered_ms) ??
        event.monotonic_offset_ms,
      status: "cancelled",
    };
  }

  if (event.type === "error" && event.source === "tts") {
    if (isStaleGeneration(prev, event)) return prev;
    return {
      ...prev,
      lastError: {
        code: asStr(event.payload.code) ?? "tts_synthesis_failed",
        message: asStr(event.payload.message) ?? "Speech synthesis failed.",
        provider: asStr(event.payload.provider),
        model: asStr(event.payload.model),
        recoverable: event.payload.recoverable !== false,
        mistralAuthorizesSarvam:
          typeof event.payload.mistral_authorizes_sarvam === "boolean"
            ? event.payload.mistral_authorizes_sarvam
            : null,
      },
      status: "error",
    };
  }

  return prev;
}
