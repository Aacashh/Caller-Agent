import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type {
  ReplayComparisonResponse,
  ReplayPromptsResponse,
  ReplaySnapshotRecord,
} from "../../../contracts/protocol.ts";
import { ReplayComparisonPanel } from "../ReplayComparisonPanel.tsx";

const MOCK_PROMPTS: ReplayPromptsResponse = {
  prompts: [
    {
      prompt_version: "emi-support-v1",
      label: "emi-support-v1 (Production)",
      role: "production",
      is_test_variant: false,
      description: "Production EMI prompt.",
      expected_behavior: "pass_expected_action",
      warning: null,
    },
    {
      prompt_version: "emi-support-v1-concise-paraphrase",
      label: "emi-support-v1-concise-paraphrase [TEST VARIANT]",
      role: "test_paraphrase",
      is_test_variant: true,
      description: "Paraphrase test variant.",
      expected_behavior: "pass_expected_action_wording_only",
      warning: "Test variant only.",
    },
    {
      prompt_version: "emi-support-v1-wrong-month-control",
      label: "emi-support-v1-wrong-month-control [TEST CONTROL]",
      role: "test_control",
      is_test_variant: true,
      description: "Wrong month test control.",
      expected_behavior: "intentional_wrong_month_june",
      warning: "CONTROLLED FAILURE VARIANT — queries June (2026-06).",
    },
  ],
  run_modes: [
    {
      id: "fixture",
      label: "Fixture Replay (Offline)",
      ready: true,
      external_egress: false,
      blocker: null,
    },
    {
      id: "live",
      label: "Live Sarvam 105B",
      ready: false,
      external_egress: true,
      blocker: "SARVAM_API_KEY missing (MISTRAL_KEY cannot authenticate Sarvam).",
    },
  ],
  sarvam_key_present: false,
  mistral_key_present: true,
  mistral_authorizes_sarvam: false,
  audio_supported: false,
};

const MOCK_SNAPSHOT: ReplaySnapshotRecord = {
  snapshot_id: "snap_demo_may_correction_en",
  label: "EN · May Correction",
  schema_version: "dialogue-state-v1",
  caller_turn_text: "I meant May 2026, not June.",
  caller_language: "en-IN",
  delivered_turns: [],
  verification_status: "verified",
  active_month: "2026-06",
  superseded_months: [],
  fixture_id: "velora-emi-may-june-v1",
  fixture_revision: "2026-12-23.r1",
  fixture_snapshot: { complaints: {}, records: {}, write_count: 0 },
  confirmed_actions: [],
  tool_settings: {},
  model_id: "sarvam-105b-conversations",
  sampling_settings: { temperature: 0.2, max_tokens: 350 },
  prompt_version: "emi-support-v1",
  redacted_context: {},
  contains_audio: false,
  is_seeded_demo: true,
  created_at_iso: "2026-12-23T12:00:00.000Z",
  snapshot_digest: "abc123",
};

const MOCK_WRONG_MONTH_RESULT: ReplayComparisonResponse = {
  comparable: true,
  status: "compared",
  run_mode: "fixture",
  execution_order: "a_then_b",
  snapshot_id: MOCK_SNAPSHOT.snapshot_id,
  snapshot_label: MOCK_SNAPSHOT.label,
  schema_version: "dialogue-state-v1",
  fixture_id: MOCK_SNAPSHOT.fixture_id,
  fixture_revision: MOCK_SNAPSHOT.fixture_revision,
  caller_turn_text: MOCK_SNAPSHOT.caller_turn_text,
  caller_language: "en-IN",
  model_id: MOCK_SNAPSHOT.model_id,
  sampling_settings: MOCK_SNAPSHOT.sampling_settings,
  contains_audio: false,
  uses_test_variant: true,
  run_a: {
    slot: "A",
    prompt_version: "emi-support-v1",
    prompt_label: "emi-support-v1 (Production)",
    role: "production",
    is_test_variant: false,
    warning: null,
    run_mode: "fixture",
    execution_provider: "scripted-emi-local",
    model_id: MOCK_SNAPSHOT.model_id,
    sampling_settings: MOCK_SNAPSHOT.sampling_settings,
    fixture_clock: { monotonic_ms: 1000, wall_time_iso: "2026-12-23T12:00:00.000Z" },
    language: "en-IN",
    reply_text: "May 2026 shows a reported debit of INR 4,500.",
    tool_calls: [
      {
        index: 0,
        tool_name: "lookup_emi_record",
        status: "ok",
        arguments: { month: "2026-05" },
        active_month: "2026-05",
        action_id: null,
        confirmed_demo_reference: null,
        guardrail_blocked: false,
        write_performed: false,
        reconciled_existing: false,
        reason: "record_retrieved",
        outcome: {},
      },
    ],
    final_active_month: "2026-05",
    final_branch: "consent_needed",
    final_verification_status: "verified",
    final_consent_status: "pending",
    initial_complaint_count: 0,
    final_complaint_count: 0,
    confirmed_demo_reference: null,
    policy_violations: [],
    expected_action_check: {
      passed: true,
      checks: [{ name: "expected_tool_month", passed: true, expected: "2026-05", actual: ["2026-05"] }],
      failure_reasons: [],
    },
    elapsed_ms: 1.25,
    pre_turn_digest: "digest-same",
    simulated_fixture_run: true,
  },
  run_b: {
    slot: "B",
    prompt_version: "emi-support-v1-wrong-month-control",
    prompt_label: "emi-support-v1-wrong-month-control [TEST CONTROL]",
    role: "test_control",
    is_test_variant: true,
    warning: "CONTROLLED FAILURE VARIANT — queries June (2026-06).",
    run_mode: "fixture",
    execution_provider: "scripted-emi-local",
    model_id: MOCK_SNAPSHOT.model_id,
    sampling_settings: MOCK_SNAPSHOT.sampling_settings,
    fixture_clock: { monotonic_ms: 1000, wall_time_iso: "2026-12-23T12:00:00.000Z" },
    language: "en-IN",
    reply_text: "June 2026 shows overdue with no debit reported.",
    tool_calls: [
      {
        index: 0,
        tool_name: "lookup_emi_record",
        status: "ok",
        arguments: { month: "2026-06" },
        active_month: "2026-06",
        action_id: null,
        confirmed_demo_reference: null,
        guardrail_blocked: false,
        write_performed: false,
        reconciled_existing: false,
        reason: "record_retrieved",
        outcome: {},
      },
    ],
    final_active_month: "2026-06",
    final_branch: "lookup_reconciliation",
    final_verification_status: "verified",
    final_consent_status: "not_asked",
    initial_complaint_count: 0,
    final_complaint_count: 0,
    confirmed_demo_reference: null,
    policy_violations: [],
    expected_action_check: {
      passed: false,
      checks: [{ name: "expected_tool_month", passed: false, expected: "2026-05", actual: ["2026-06"] }],
      failure_reasons: ["Expected lookup_emi_record month '2026-05', got ['2026-06']."],
    },
    elapsed_ms: 1.1,
    pre_turn_digest: "digest-same",
    simulated_fixture_run: true,
  },
  first_divergence: {
    type: "tool_args_mismatch",
    index: 0,
    stage: "tool_arguments",
    tool_name: "lookup_emi_record",
    diff_keys: ["month"],
    detail: "Tool arguments mismatch at call #0 (lookup_emi_record): month: A='2026-05' vs B='2026-06'.",
    value_a: { month: "2026-05" },
    value_b: { month: "2026-06" },
  },
  behavior_match: false,
  behavior_passed: false,
  expected_action_passed: false,
  wording_differs: true,
  invariants: {
    same_pre_turn_digest: true,
    same_caller_input: true,
    same_fixture_clock: true,
    same_model_id: true,
    same_sampling_settings: true,
    only_prompt_version_varies: true,
    original_snapshot_unmutated: true,
    original_complaint_count_before: 0,
    original_complaint_count_after: 0,
    pre_turn_digest_a: "digest-same",
    pre_turn_digest_b: "digest-same",
  },
  disclosure: "Offline fixture replay (no external LLM calls).",
};

let snapshotsState: ReplaySnapshotRecord[];

beforeEach(() => {
  snapshotsState = [MOCK_SNAPSHOT];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: string | URL | Request, init?: RequestInit) => {
      const url = String(input);
      const method = init?.method ?? "GET";
      if (url.endsWith("/api/replay/prompts")) {
        return { ok: true, status: 200, json: async () => MOCK_PROMPTS };
      }
      if (url.endsWith("/api/replay/snapshots") && method === "GET") {
        return { ok: true, status: 200, json: async () => ({ snapshots: snapshotsState }) };
      }
      if (url.includes("/api/replay/snapshots/") && method === "DELETE") {
        const id = decodeURIComponent(url.split("/").pop() ?? "");
        snapshotsState = snapshotsState.filter((s) => s.snapshot_id !== id);
        return { ok: true, status: 200, json: async () => ({ deleted: true, snapshot_id: id }) };
      }
      if (url.endsWith("/api/replay/compare") && method === "POST") {
        const body = JSON.parse(String(init?.body ?? "{}")) as {
          run_mode?: string;
          snapshot?: Record<string, unknown> | null;
        };
        if (body.snapshot) {
          return {
            ok: false,
            status: 422,
            json: async () => ({
              comparable: false,
              status: "non_comparable",
              code: "incompatible_snapshot",
              message: "Snapshot is non-comparable: schema_version unsupported.",
              reasons: [
                {
                  code: "incompatible_schema_version",
                  field: "schema_version",
                  message: "Expected dialogue-state-v1.",
                },
              ],
            }),
          };
        }
        if (body.run_mode === "live") {
          return {
            ok: false,
            status: 503,
            json: async () => ({
              comparable: false,
              status: "blocked",
              code: "missing_sarvam_api_key",
              run_mode: "live",
              mistral_authorizes_sarvam: false,
              message: "SARVAM_API_KEY missing (MISTRAL_KEY cannot authenticate Sarvam).",
            }),
          };
        }
        return { ok: true, status: 200, json: async () => MOCK_WRONG_MONTH_RESULT };
      }
      return { ok: false, status: 404, json: async () => ({}) };
    }),
  );
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("ReplayComparisonPanel", () => {
  it("runs side-by-side fixture comparison showing divergence, versions, latency, and invariants", async () => {
    render(<ReplayComparisonPanel />);
    await waitFor(() => {
      expect(screen.getByTestId("replay-snapshot-select")).toHaveValue(MOCK_SNAPSHOT.snapshot_id);
    });

    fireEvent.click(screen.getByTestId("replay-run-btn"));

    await waitFor(() => {
      expect(screen.getByTestId("replay-results")).toBeInTheDocument();
    });
    expect(screen.getByTestId("replay-version-a")).toHaveTextContent("emi-support-v1");
    expect(screen.getByTestId("replay-version-b")).toHaveTextContent("emi-support-v1-wrong-month-control");
    expect(screen.getByTestId("replay-test-badge-b")).toHaveTextContent("TEST VARIANT");
    expect(screen.getByTestId("replay-behavior-badge")).toHaveTextContent("Behavior: FAIL");
    expect(screen.getByTestId("replay-wording-badge")).toHaveTextContent("Wording: DIFFERS");
    expect(screen.getByTestId("replay-first-divergence")).toHaveTextContent("tool_args_mismatch @ index 0");
    expect(screen.getByTestId("replay-latency-a")).toHaveTextContent("1.25 ms");
    expect(screen.getByTestId("replay-latency-b")).toHaveTextContent("1.10 ms");
    expect(screen.getByTestId("replay-tool-a-0")).toHaveTextContent("2026-05");
    expect(screen.getByTestId("replay-tool-b-0")).toHaveTextContent("FIRST DIVERGENCE");
    expect(screen.getByTestId("replay-invariants")).toHaveTextContent("original complaints: 0 → 0");
  });

  it("swaps A/B prompt order, shows blocked live mode, shows A13 rejection, and deletes snapshots", async () => {
    render(<ReplayComparisonPanel />);
    await waitFor(() => {
      expect(screen.getByTestId("replay-prompt-a-select")).toHaveValue("emi-support-v1");
    });

    // Swap A/B.
    fireEvent.click(screen.getByTestId("replay-swap-btn"));
    expect(screen.getByTestId("replay-prompt-a-select")).toHaveValue("emi-support-v1-wrong-month-control");
    expect(screen.getByTestId("replay-prompt-b-select")).toHaveValue("emi-support-v1");

    // Live mode blocked clearly when SARVAM_API_KEY missing.
    fireEvent.change(screen.getByTestId("replay-mode-select"), { target: { value: "live" } });
    expect(screen.getByTestId("replay-live-blocker")).toHaveTextContent("MISTRAL_KEY");
    fireEvent.click(screen.getByTestId("replay-run-btn"));
    await waitFor(() => {
      expect(screen.getByTestId("replay-non-comparable")).toHaveTextContent("missing_sarvam_api_key");
    });

    // Test Incompatible (A13) shows non_comparable explanation.
    fireEvent.click(screen.getByTestId("replay-probe-incompatible-btn"));
    await waitFor(() => {
      expect(screen.getByTestId("replay-non-comparable")).toHaveTextContent("incompatible_snapshot");
      expect(screen.getByTestId("replay-non-comparable")).toHaveTextContent("schema_version");
    });

    // Deleting a snapshot removes it immediately from replay selection.
    fireEvent.click(screen.getByTestId("replay-delete-btn"));
    await waitFor(() => {
      expect(screen.getByTestId("replay-snapshot-select")).toHaveValue("");
      expect(screen.getByTestId("replay-run-btn")).toBeDisabled();
    });
  });
});
