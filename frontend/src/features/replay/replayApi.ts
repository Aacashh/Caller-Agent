/**
 * REST client for Ticket #9 text-only replay snapshots and side-by-side prompt comparison.
 */

import type {
  ReplayCompareOutcome,
  ReplayComparisonResponse,
  ReplayCreateSnapshotPayload,
  ReplayExecutionOrder,
  ReplayNonComparableResponse,
  ReplayPromptsResponse,
  ReplayRunMode,
  ReplaySnapshotRecord,
} from "../../contracts/protocol.ts";

export async function fetchReplayPrompts(): Promise<ReplayPromptsResponse> {
  const res = await fetch("/api/replay/prompts", { cache: "no-store" });
  if (!res.ok) {
    throw new Error(`Failed to fetch replay prompts (${res.status})`);
  }
  const data = (await res.json()) as Partial<ReplayPromptsResponse>;
  return {
    prompts: Array.isArray(data.prompts) ? data.prompts : [],
    run_modes: Array.isArray(data.run_modes) ? data.run_modes : [],
    sarvam_key_present: Boolean(data.sarvam_key_present),
    mistral_key_present: Boolean(data.mistral_key_present),
    mistral_authorizes_sarvam: false,
    audio_supported: false,
  };
}

export async function fetchReplaySnapshots(): Promise<ReplaySnapshotRecord[]> {
  const res = await fetch("/api/replay/snapshots", { cache: "no-store" });
  if (!res.ok) {
    throw new Error(`Failed to fetch replay snapshots (${res.status})`);
  }
  const data = (await res.json()) as { snapshots?: ReplaySnapshotRecord[] };
  return Array.isArray(data.snapshots) ? data.snapshots : [];
}

export async function createReplaySnapshot(
  payload: ReplayCreateSnapshotPayload,
): Promise<ReplaySnapshotRecord> {
  const res = await fetch("/api/replay/snapshots", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  if (!res.ok) {
    const errBody = (await res.json().catch(() => ({}))) as { detail?: string };
    throw new Error(errBody.detail ?? `Failed to save snapshot (${res.status})`);
  }
  return (await res.json()) as ReplaySnapshotRecord;
}

export async function seedDemoReplaySnapshots(): Promise<ReplaySnapshotRecord[]> {
  const res = await fetch("/api/replay/snapshots/seed", { method: "POST" });
  if (!res.ok) {
    throw new Error(`Failed to seed demo snapshots (${res.status})`);
  }
  const data = (await res.json()) as { snapshots?: ReplaySnapshotRecord[] };
  return Array.isArray(data.snapshots) ? data.snapshots : [];
}

export async function deleteReplaySnapshot(snapshotId: string): Promise<void> {
  const res = await fetch(`/api/replay/snapshots/${encodeURIComponent(snapshotId)}`, {
    method: "DELETE",
  });
  if (!res.ok) {
    const errBody = (await res.json().catch(() => ({}))) as { detail?: string };
    throw new Error(errBody.detail ?? `Failed to delete snapshot (${res.status})`);
  }
}

export async function runReplayComparison(params: {
  snapshotId?: string;
  snapshot?: Record<string, unknown>;
  promptA: string;
  promptB: string;
  runMode: ReplayRunMode;
  executionOrder?: ReplayExecutionOrder;
}): Promise<ReplayCompareOutcome> {
  const res = await fetch("/api/replay/compare", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      snapshot_id: params.snapshotId ?? null,
      snapshot: params.snapshot ?? null,
      prompt_a: params.promptA,
      prompt_b: params.promptB,
      run_mode: params.runMode,
      execution_order: params.executionOrder ?? "a_then_b",
    }),
  });
  const body = (await res.json().catch(() => ({}))) as Record<string, unknown>;
  if (res.ok) {
    return { ok: true, data: body as unknown as ReplayComparisonResponse };
  }
  const fallback: ReplayNonComparableResponse = {
    comparable: false,
    status: body.status === "blocked" ? "blocked" : "non_comparable",
    code: typeof body.code === "string" ? body.code : `http_${res.status}`,
    message:
      typeof body.message === "string"
        ? body.message
        : typeof body.detail === "string"
          ? body.detail
          : `Replay comparison failed (${res.status}).`,
    reasons: Array.isArray(body.reasons)
      ? (body.reasons as Array<{ code: string; field: string; message: string }>)
      : undefined,
    run_mode: body.run_mode === "live" || body.run_mode === "fixture" ? body.run_mode : undefined,
    mistral_authorizes_sarvam:
      typeof body.mistral_authorizes_sarvam === "boolean"
        ? body.mistral_authorizes_sarvam
        : undefined,
  };
  return { ok: false, status: res.status, error: fallback };
}
