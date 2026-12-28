/**
 * TypeScript mirror of backend/app/contracts/events.py and session.py.
 */

export type EventSource =
  | "client"
  | "orchestrator"
  | "audio"
  | "stt"
  | "llm"
  | "tts"
  | "playback"
  | "policy"
  | "fixture"
  | "trace";

export type EvidenceType = "observed" | "inferred" | "unavailable";

export interface AudioFormatRequest {
  encoding: "pcm_s16le";
  channels: 1;
  sample_rate_hz: 16000 | 24000;
  frame_ms: 10 | 20 | 40;
}

export interface AudioFormat extends AudioFormatRequest {
  sample_width_bytes: number;
  samples_per_frame: number;
  bytes_per_frame: number;
}

export interface Capabilities {
  duplex_binary_audio: boolean;
  audio_frame_protocol: string;
  partial_transcripts: boolean;
  streaming_tts: boolean;
  tool_calling: boolean;
  playback_cancellation: boolean;
  playback_ack: boolean;
  recording: boolean;
  phoenix_export: boolean;
  external_egress: boolean;
}

export interface CallEvent {
  event_id: string;
  session_id: string;
  sequence: number;
  turn_id: string | null;
  parent_event_id: string | null;
  monotonic_offset_ms: number;
  wall_time_iso: string;
  source: EventSource;
  type: string;
  evidence_type: EvidenceType;
  config_generation: number;
  playback_generation: number;
  language: string | null;
  trace_id: string | null;
  span_id: string | null;
  payload: Record<string, unknown>;
}

export interface SessionRejectedMessage {
  type: "session.rejected";
  code: string;
  message: string;
  retryable: boolean;
}

export interface ErrorMessage {
  type: "error";
  code: string;
  message: string;
  request_id?: string | null;
  fatal: boolean;
}

// Ticket #4: explicit dialogue provider readiness descriptors (no secrets).
export type DialogueProviderId =
  | "canned-local"
  | "scripted-emi-local"
  | "sarvam-105b-conversations"
  | "mistral-5-0-nano" | "mistral-5-0-flash" | "mistral-small-2603" | "mistral-large-4-0";

export interface DialogueProviderDescriptor {
  id: string;
  label: string;
  ready: boolean;
  external_egress: boolean;
  tool_calling: boolean;
  blocker: string | null;
}

export interface HealthResponse {
  status: string;
  mode: string;
  audio_transient: boolean;
  active_session: boolean;
  allowed_origins: string[];
  providers: {
    mistral_key_present: boolean;
    sarvam_key_present: boolean;
    external_calls_enabled: boolean;
    mistral_authorizes_sarvam: boolean;
  };
  // Ticket #4: additive dialogue provider readiness list.
  dialogue_providers?: DialogueProviderDescriptor[];
  voice_controls?: Record<string, Record<string, {
    label: string; default: number | string; options?: Record<string, string>;
    min?: number; max?: number; step?: number;
  }>>;
  model_warmup?: Record<string, "warming" | "ready" | "failed" | "unavailable">;
  model_blockers?: Record<string, string | null>;
}

// Ticket #3: safe public TTS readiness catalog & synthetic EN/HI/HX sample replies.
export interface TtsProviderDescriptor {
  provider_id: string;
  model_id: string;
  label: string;
  default_voice: string;
  available: boolean;
  uses_external_network: boolean;
  supports_streaming: boolean;
  blocking_reason: string | null;
}

export interface TtsSampleReply {
  id: string;
  language_mode: string;
  language_label: string;
  sarvam_language_code: string;
  month_token: string;
  amount_token: string;
  text: string;
}

export interface TtsStatusResponse {
  default_provider: string;
  providers: TtsProviderDescriptor[];
  samples: TtsSampleReply[];
}

// Ticket #2: STT provider selection and public fixture catalog types.
export type SttProviderId = "noop-local" | "fixture-saaras-v4" | "saaras-v4"
  | "local-whisper-tiny" | "local-whisper-base-en" | "local-whisper-base" | "local-whisper-small" | "local-sravaani-15"
  | "voxtral-mini-transcribe-3-1" | "voxtral-small-transcribe-3-1" | "voxtral-mini-transcribe-realtime-3-1";
export type SttMode = "codemix" | "transcribe" | "translate" | "verbatim" | "translit";

export interface ProviderSelection {
  stt?: SttProviderId | string | null;
  llm?: string | null;
  tts?: string | null;
  voice_settings?: Record<string, string | number>;
  turn_mode?: "manual_test" | "shared_vad" | "provider_native";
  stt_mode?: SttMode | null;
  stt_language?: string | null;
  // Ticket #4: separate dialogue fixture ID so STT and EMI fixtures never collide.
  call_direction?: "inbound" | "outbound";
  dialogue_fixture_id?: string | null;
  // Ticket #6: explicit India voice preset and pre-input simulation disclosure ack.
  preset_id?: string | null;
  linked_demo_account?: boolean;
  simulation_acknowledged?: boolean | null;
  // Ticket #7: configurable pause/endpointing thresholds for shared_vad mode.
  complete_silence_ms?: number | null;
  unfinished_silence_ms?: number | null;
  backchannel_max_ms?: number | null;
  // Ticket #8: operator-controlled lookup delay and slow-update threshold.
  lookup_delay_ms?: number | null;
  slow_update_ms?: number | null;
}

export interface SttProviderDescriptor {
  id: SttProviderId;
  label: string;
  ready: boolean;
  fixture: boolean;
  supports_partials: boolean;
  model?: string;
  modes?: SttMode[];
  blocker: string | null;
}

export interface SttFixtureDescriptor {
  fixture_id: string;
  code: "EN" | "HI" | "HX";
  label: string;
  language_code: string;
  script: "latin" | "devanagari" | "mixed";
  expected_meaning: string;
  partial_texts: string[];
  final_text: string;
  duration_ms: number;
  frequency_hz: number;
  mode: SttMode;
  fixture: boolean;
}

export interface SttCatalogResponse {
  sarvam_key_present: boolean;
  mistral_key_present: boolean;
  mistral_authorizes_sarvam: boolean;
  live_blocker: string | null;
  providers: SttProviderDescriptor[];
  fixtures: SttFixtureDescriptor[];
}

export type ServerMessage = CallEvent | SessionRejectedMessage | ErrorMessage;

export function isCallEvent(msg: unknown): msg is CallEvent {
  return (
    typeof msg === "object" &&
    msg !== null &&
    "event_id" in msg &&
    "session_id" in msg &&
    "sequence" in msg &&
    "monotonic_offset_ms" in msg
  );
}

export function isSessionRejected(msg: unknown): msg is SessionRejectedMessage {
  return typeof msg === "object" && msg !== null && (msg as { type?: unknown }).type === "session.rejected";
}

export function isErrorMessage(msg: unknown): msg is ErrorMessage {
  return typeof msg === "object" && msg !== null && (msg as { type?: unknown }).type === "error";
}

// Ticket #5: Local SQLite history, turn waterfall, and Arize Phoenix export health contracts.
export type PhoenixHealthStatus = "healthy" | "pending" | "unavailable";
export type TraceExportStatus = "pending" | "exported" | "failed";

export interface PhoenixProcessStatus {
  base_url: string;
  installed: boolean;
  reachable: boolean;
  managed_running: boolean;
  message: string | null;
}

export interface ObservabilityHealth {
  status: PhoenixHealthStatus;
  collector_reachable: boolean;
  pending_count: number;
  exported_count: number;
  failed_count: number;
  total_count: number;
  last_exported_at_iso: string | null;
  last_error: string | null;
  phoenix_ui_url: string;
  phoenix_project_url: string;
  otlp_endpoint: string;
  project_name: string;
  phoenix_installed: boolean;
  db_enabled: boolean;
  phoenix_process?: PhoenixProcessStatus;
}

export interface EvidenceCounts {
  observed: number;
  inferred: number;
  unavailable: number;
}

export interface PersistedSessionSummary {
  session_id: string;
  mode: string | null;
  fixture_id: string | null;
  started_at_iso: string;
  ended_at_iso: string | null;
  duration_ms: number;
  event_count: number;
  turn_count: number;
  last_sequence: number;
  audio_transient: boolean;
  status: string;
  pending_exports?: number;
  exported_traces?: number;
  failed_exports?: number;
  session_trace_id?: string;
  phoenix_session_url: string;
}

export interface TurnSummary {
  turn_id: string;
  session_id: string;
  trace_id: string;
  phoenix_trace_url: string;
  export_status: TraceExportStatus;
  export_attempts: number;
  export_last_error: string | null;
  first_offset_ms: number;
  last_offset_ms: number;
  duration_ms: number;
  first_rendered_offset_ms: number | null;
  event_count: number;
  evidence_counts: EvidenceCounts;
  unavailable_reasons: string[];
  stt_preview: string | null;
  reply_preview: string | null;
}

export interface WaterfallSpan {
  span_id: string;
  parent_span_id: string | null;
  trace_id: string;
  event_id: string | null;
  parent_event_id: string | null;
  sequence: number;
  source: string;
  type: string;
  label: string;
  openinference_kind: string;
  otel_kind: number;
  evidence_type: EvidenceType;
  start_ms: number;
  end_ms: number;
  duration_ms: number;
  start_time_unix_ns: number;
  end_time_unix_ns: number;
  playback_generation: number;
  language: string | null;
  is_root: boolean;
  is_first_rendered_marker: boolean;
  is_error: boolean;
  links: Array<Record<string, unknown>>;
  attributes: Record<string, unknown>;
}

export interface TurnWaterfallResponse {
  session_id: string;
  turn_id: string;
  trace_id: string;
  phoenix_trace_url: string;
  export_status: TraceExportStatus;
  export_attempts: number;
  export_last_error: string | null;
  exported_at_iso: string | null;
  first_offset_ms: number;
  last_offset_ms: number;
  total_duration_ms: number;
  first_rendered_offset_ms: number | null;
  evidence_counts: EvidenceCounts;
  unavailable_reasons: string[];
  spans: WaterfallSpan[];
}

export interface SessionDetailResponse {
  session: PersistedSessionSummary;
  turns: TurnSummary[];
  events: CallEvent[];
}

// Ticket #6: Public non-secret India voice preset and per-stage readiness contracts.
export type VoicePresetId = keyof typeof import("../../../backend/app/voice_models.json").pipelines;
export type VoiceRunKind = "live" | "local" | "fixture" | "blocked";

export interface VoiceStageReadiness {
  stage: "S1" | "L1" | "T1";
  role: "stt" | "llm" | "tts";
  label: string;
  provider_id: string;
  model_id: string;
  ready: boolean;
  run_kind: VoiceRunKind;
  external_egress: boolean;
  blocker: string | null;
}

export interface VoicePresetDescriptor {
  preset_id: VoicePresetId;
  label: string;
  region: string;
  description: string;
  mode: "live" | "fixture";
  turn_mode: "manual_test";
  run_kind: VoiceRunKind;
  ready: boolean;
  external_egress: boolean;
  approved_providers: string[];
  cloud_egress_policy: string;
  mistral_authorizes_sarvam: boolean;
  blocking_reason: string | null;
  stages: VoiceStageReadiness[];
}

export interface VoicePresetsResponse {
  default_preset_id: VoicePresetId;
  live_preset_id: VoicePresetId;
  turn_mode: "manual_test";
  turn_mode_note: string;
  simulation_disclosure_required: boolean;
  simulation_disclosure_text: string;
  sarvam_key_present: boolean;
  mistral_key_present: boolean;
  mistral_authorizes_sarvam: boolean;
  timing_note: string;
  presets: VoicePresetDescriptor[];
}

// Ticket #9: Text-only replay snapshots and side-by-side prompt comparison contracts.
export type ReplayRunMode = "fixture" | "live";
export type ReplayExecutionOrder = "a_then_b" | "b_then_a";
export type ReplayDivergenceType =
  | "tool_call_mismatch"
  | "tool_args_mismatch"
  | "tool_outcome_mismatch"
  | "wording_only"
  | "none";

export interface PromptVariantDescriptor {
  prompt_version: string;
  label: string;
  role: "production" | "test_paraphrase" | "test_control";
  is_test_variant: boolean;
  description: string;
  expected_behavior: string;
  warning: string | null;
}

export interface ReplayRunModeDescriptor {
  id: ReplayRunMode;
  label: string;
  ready: boolean;
  external_egress: boolean;
  blocker: string | null;
}

export interface ReplayPromptsResponse {
  prompts: PromptVariantDescriptor[];
  run_modes: ReplayRunModeDescriptor[];
  sarvam_key_present: boolean;
  mistral_key_present: boolean;
  mistral_authorizes_sarvam: boolean;
  audio_supported: boolean;
}

export interface ReplaySnapshotRecord {
  snapshot_id: string;
  label: string;
  schema_version: string;
  tool_schema_version?: string;
  knowledge_version?: string;
  caller_turn_text: string;
  caller_language: string;
  delivered_turns: Array<{ role: string; turn_id: string; language: string; text: string }>;
  verification_status: string;
  active_month: string | null;
  superseded_months: string[];
  fixture_id: string;
  fixture_revision: string;
  fixture_snapshot: Record<string, unknown>;
  confirmed_actions: Array<Record<string, unknown>>;
  tool_settings: Record<string, unknown>;
  model_id: string;
  sampling_settings: Record<string, unknown>;
  prompt_version: string;
  redacted_context: Record<string, unknown>;
  expected_action?: Record<string, unknown> | null;
  contains_audio: boolean;
  is_seeded_demo: boolean;
  created_at_iso: string;
  snapshot_digest: string;
}

export interface ReplayCreateSnapshotPayload {
  label: string;
  caller_turn_text: string;
  caller_language: string;
  verification_status: "unverified" | "verified" | "failed";
  active_month: string | null;
  fixture_id?: string;
  redacted_context?: Record<string, unknown>;
  expected_action?: Record<string, unknown> | null;
}

export interface ReplayToolCallRecord {
  index: number;
  tool_name: string;
  status: string;
  arguments: Record<string, unknown>;
  active_month: string | null;
  action_id: string | null;
  confirmed_demo_reference: string | null;
  guardrail_blocked: boolean;
  write_performed: boolean;
  reconciled_existing: boolean;
  reason: string | null;
  outcome: unknown;
}

export interface ReplayExpectedActionCheck {
  passed: boolean;
  checks: Array<{
    name: string;
    passed: boolean;
    expected: unknown;
    actual: unknown;
  }>;
  failure_reasons: string[];
}

export interface ReplayRunResult {
  slot: "A" | "B";
  prompt_version: string;
  prompt_label: string;
  role: string;
  is_test_variant: boolean;
  warning: string | null;
  run_mode: ReplayRunMode;
  execution_provider: string;
  model_id: string;
  sampling_settings: Record<string, unknown>;
  fixture_clock: { monotonic_ms: number; wall_time_iso: string };
  language: string;
  reply_text: string;
  tool_calls: ReplayToolCallRecord[];
  final_active_month: string | null;
  final_branch: string;
  final_verification_status: string;
  final_consent_status: string;
  initial_complaint_count: number;
  final_complaint_count: number;
  confirmed_demo_reference: string | null;
  policy_violations: string[];
  expected_action_check: ReplayExpectedActionCheck;
  elapsed_ms: number;
  pre_turn_digest: string;
  simulated_fixture_run: boolean;
}

export interface ReplayFirstDivergence {
  type: ReplayDivergenceType;
  index: number | null;
  stage: string | null;
  tool_name?: string;
  diff_keys?: string[];
  detail: string;
  value_a: unknown;
  value_b: unknown;
}

export interface ReplayComparisonInvariants {
  same_pre_turn_digest: boolean;
  same_caller_input: boolean;
  same_fixture_clock: boolean;
  same_model_id: boolean;
  same_sampling_settings: boolean;
  only_prompt_version_varies: boolean;
  original_snapshot_unmutated: boolean;
  original_complaint_count_before: number;
  original_complaint_count_after: number;
  pre_turn_digest_a: string;
  pre_turn_digest_b: string;
}

export interface ReplayComparisonResponse {
  comparable: true;
  status: "compared";
  run_mode: ReplayRunMode;
  execution_order: ReplayExecutionOrder;
  snapshot_id: string;
  snapshot_label: string;
  schema_version: string;
  fixture_id: string;
  fixture_revision: string;
  caller_turn_text: string;
  caller_language: string;
  model_id: string;
  sampling_settings: Record<string, unknown>;
  contains_audio: false;
  uses_test_variant: boolean;
  run_a: ReplayRunResult;
  run_b: ReplayRunResult;
  first_divergence: ReplayFirstDivergence;
  behavior_match: boolean;
  behavior_passed: boolean;
  expected_action_passed: boolean;
  wording_differs: boolean;
  invariants: ReplayComparisonInvariants;
  disclosure: string;
}

export interface ReplayNonComparableResponse {
  comparable: false;
  status: "non_comparable" | "blocked";
  code: string;
  message: string;
  reasons?: Array<{ code: string; field: string; message: string }>;
  run_mode?: ReplayRunMode;
  mistral_authorizes_sarvam?: boolean;
}

export type ReplayCompareOutcome =
  | { ok: true; data: ReplayComparisonResponse }
  | { ok: false; status: number; error: ReplayNonComparableResponse };
