import { useMemo, useState, type FormEvent } from "react";
import type {
  CallEvent,
  DialogueProviderDescriptor,
  DialogueProviderId,
} from "../../contracts/protocol.ts";
import type { CallPhase } from "../call/CallControls.tsx";
import "./dialogue.css";

export interface DialoguePanelProps {
  events: CallEvent[];
  phase: CallPhase;
  activeSessionId: string | null;
  dialogueProviders: DialogueProviderDescriptor[];
  selectedProvider: DialogueProviderId;
  selectedFixtureId: string;
  onSelectProvider: (provider: DialogueProviderId) => void;
  onSelectFixtureId: (fixtureId: string) => void;
  onSendTextTurn: (text: string) => void;
}

interface DialogueMessage {
  eventId: string;
  turnId: string | null;
  role: "user" | "assistant";
  text: string;
  language: string | null;
  promptVersion: string | null;
  activeBranch: string | null;
  confirmedReference: string | null;
}

interface ToolOutcomeItem {
  eventId: string;
  turnId: string | null;
  toolName: string;
  status: string;
  guardrailBlocked: boolean;
  reason: string | null;
  activeMonth: string | null;
  actionId: string | null;
  confirmedReference: string | null;
  writePerformed: boolean;
  reconciledExisting: boolean;
}

const DEFAULT_PROVIDERS: DialogueProviderDescriptor[] = [
  {
    id: "canned-local",
    label: "Canned Test Reply (Ticket #1 Local)",
    ready: true,
    external_egress: false,
    tool_calling: false,
    blocker: null,
  },
  {
    id: "scripted-emi-local",
    label: "Scripted EMI Fixture Double (Offline)",
    ready: true,
    external_egress: false,
    tool_calling: true,
    blocker: null,
  },
  {
    id: "sarvam-105b-conversations",
    label: "Sarvam 105B Conversations (Live)",
    ready: false,
    external_egress: true,
    tool_calling: true,
    blocker: "Sarvam backend credential missing (Mistral credentials cannot authenticate Sarvam).",
  },
];

const FIXTURE_OPTIONS: Array<{ id: string; label: string }> = [
  { id: "velora-emi-may-june-v1", label: "May unposted / June overdue (normal confirm)" },
  { id: "velora-emi-lost-ack-v1", label: "Lost ack → reconcile on retry" },
  { id: "velora-emi-pending-v1", label: "Pending complaint (no reference)" },
  { id: "velora-emi-fail-v1", label: "Failed complaint (no reference)" },
];

const QUICK_PROMPTS: Array<{ label: string; text: string }> = [
  { label: "EN: Report May", text: "My May EMI was debited but still shows overdue." },
  { label: "HX: Verify + June", text: "synth-aarav-01 kavach June check karo" },
  { label: "HI: Correct May", text: "मैं जून की नहीं, मई की किस्त की बात कर रहा हूँ।" },
  { label: "EN: Consent Yes", text: "Yes, please file the simulated complaint." },
  { label: "HX: Consent No", text: "Nahi, complaint mat karo." },
];

export function DialoguePanel({
  events,
  phase,
  activeSessionId,
  dialogueProviders,
  selectedProvider,
  selectedFixtureId,
  onSelectProvider,
  onSelectFixtureId,
  onSendTextTurn,
}: DialoguePanelProps) {
  const [draft, setDraft] = useState("");
  const providers = dialogueProviders.length > 0 ? dialogueProviders : DEFAULT_PROVIDERS;
  const activeDescriptor = providers.find((p) => p.id === selectedProvider);
  const canEditSelection = phase === "idle";
  const canSendText = phase === "live";

  // Scope derived dialogue state strictly to the current active/latest session.
  const derived = useMemo(() => {
    const scopedEvents = activeSessionId
      ? events.filter((ev) => ev.session_id === activeSessionId)
      : events;

    const messages: DialogueMessage[] = [];
    const tools: ToolOutcomeItem[] = [];
    let promptVersion: string | null = null;
    let activeMonth: string | null = null;
    let activeBranch: string | null = null;
    let verificationStatus: string | null = null;
    let consentStatus: string | null = null;
    let actionId: string | null = null;
    let confirmedReference: string | null = null;

    for (const ev of scopedEvents) {
      if (ev.type === "turn.input_text") {
        messages.push({
          eventId: ev.event_id,
          turnId: ev.turn_id,
          role: "user",
          text: String(ev.payload.text ?? ""),
          language: ev.language,
          promptVersion: null,
          activeBranch: null,
          confirmedReference: null,
        });
      } else if (ev.type === "tool.outcome") {
        const ref = ev.payload.confirmed_demo_reference
          ? String(ev.payload.confirmed_demo_reference)
          : null;
        tools.push({
          eventId: ev.event_id,
          turnId: ev.turn_id,
          toolName: String(ev.payload.tool_name ?? "unknown"),
          status: String(ev.payload.status ?? "unknown"),
          guardrailBlocked: Boolean(ev.payload.guardrail_blocked),
          reason: ev.payload.reason ? String(ev.payload.reason) : null,
          activeMonth: ev.payload.active_month ? String(ev.payload.active_month) : null,
          actionId: ev.payload.action_id ? String(ev.payload.action_id) : null,
          confirmedReference: ref,
          writePerformed: Boolean(ev.payload.write_performed),
          reconciledExisting: Boolean(ev.payload.reconciled_existing),
        });
        if (ev.payload.active_month) {
          activeMonth = String(ev.payload.active_month);
        }
        if (ev.payload.action_id) {
          actionId = String(ev.payload.action_id);
        }
        if (ref) {
          confirmedReference = ref;
        }
        if (ev.payload.prompt_version) {
          promptVersion = String(ev.payload.prompt_version);
        }
      } else if (ev.type === "llm.reply_text") {
        const meta = (ev.payload.metadata as Record<string, unknown> | undefined) ?? {};
        const pv = ev.payload.prompt_version ? String(ev.payload.prompt_version) : null;
        const am = ev.payload.active_month ? String(ev.payload.active_month) : null;
        const branch =
          (ev.payload.active_branch as string | undefined) ??
          (meta.active_branch as string | undefined) ??
          null;
        const ver =
          (ev.payload.verification_status as string | undefined) ??
          (meta.verification_status as string | undefined) ??
          null;
        const consent =
          (ev.payload.consent_status as string | undefined) ??
          (meta.consent_status as string | undefined) ??
          null;
        const aid =
          (ev.payload.action_id as string | undefined) ??
          (meta.action_id as string | undefined) ??
          null;
        const ref =
          (ev.payload.confirmed_demo_reference as string | undefined) ??
          (meta.confirmed_demo_reference as string | undefined) ??
          null;

        if (pv) promptVersion = pv;
        if (am) activeMonth = am;
        if (branch) activeBranch = branch;
        if (ver) verificationStatus = ver;
        if (consent) consentStatus = consent;
        if (aid) actionId = aid;
        if (ref) confirmedReference = ref;

        messages.push({
          eventId: ev.event_id,
          turnId: ev.turn_id,
          role: "assistant",
          text: String(ev.payload.text ?? ""),
          language: ev.language,
          promptVersion: pv,
          activeBranch: branch,
          confirmedReference: ref,
        });
      }
    }

    return {
      messages,
      tools,
      promptVersion,
      activeMonth,
      activeBranch,
      verificationStatus,
      consentStatus,
      actionId,
      confirmedReference,
    };
  }, [events, activeSessionId]);

  const handleSubmit = (e: FormEvent) => {
    e.preventDefault();
    const trimmed = draft.trim();
    if (!trimmed || !canSendText) return;
    onSendTextTurn(trimmed);
    setDraft("");
  };

  return (
    <section className="card" aria-label="EMI dialogue and tool outcomes" data-testid="dialogue-panel">
      <div className="card-header">
        <div>
          <h2>EMI Dispute Dialogue (Ticket #4)</h2>
          <p className="subtle">
            Simulated verification, month-scoped lookup, explicit consent, and redacted tool outcomes.
          </p>
        </div>
        <span className="pill" data-testid="dialogue-prompt-version">
          {derived.promptVersion ?? "no turns"}
        </span>
      </div>

      <div className="dialogue-config-grid">
        <label className="dialogue-field">
          <span className="meta-label">Dialogue Provider</span>
          <select
            aria-label="Dialogue provider"
            data-testid="dialogue-provider-select"
            className="filter-select"
            value={selectedProvider}
            disabled={!canEditSelection}
            onChange={(e) => onSelectProvider(e.target.value as DialogueProviderId)}
          >
            {providers.map((p) => (
              <option key={p.id} value={p.id}>
                {p.label} {p.ready ? "" : "(blocked)"}
              </option>
            ))}
          </select>
        </label>

        {selectedProvider !== "canned-local" && (
          <label className="dialogue-field">
            <span className="meta-label">Fixture Scenario</span>
            <select
              aria-label="EMI fixture scenario"
              data-testid="dialogue-fixture-select"
              className="filter-select"
              value={selectedFixtureId}
              disabled={!canEditSelection}
              onChange={(e) => onSelectFixtureId(e.target.value)}
            >
              {FIXTURE_OPTIONS.map((opt) => (
                <option key={opt.id} value={opt.id}>
                  {opt.label}
                </option>
              ))}
            </select>
          </label>
        )}
      </div>

      {activeDescriptor && !activeDescriptor.ready && activeDescriptor.blocker && (
        <div className="alert alert-warning" role="alert" data-testid="dialogue-provider-blocker">
          <strong>Provider blocked:</strong> {activeDescriptor.blocker}
        </div>
      )}

      <div className="stat-grid dialogue-state-grid">
        <div className="stat-box">
          <span className="meta-label">Active Month</span>
          <span className="mono-value" data-testid="dialogue-active-month">
            {derived.activeMonth ?? "—"}
          </span>
        </div>
        <div className="stat-box">
          <span className="meta-label">Branch / Verify</span>
          <span className="mono-value" data-testid="dialogue-branch">
            {derived.activeBranch ?? "—"} ({derived.verificationStatus ?? "unverified"})
          </span>
        </div>
        <div className="stat-box">
          <span className="meta-label">Action ID</span>
          <span className="mono-value" data-testid="dialogue-action-id">
            {derived.actionId ?? "—"}
          </span>
        </div>
        <div className="stat-box">
          <span className="meta-label">Confirmed Demo Ref</span>
          <span className="mono-value" data-testid="dialogue-confirmed-ref">
            {derived.confirmedReference ?? "None confirmed yet"}
          </span>
        </div>
      </div>

      <form onSubmit={handleSubmit} className="dialogue-composer">
        <input
          type="text"
          aria-label="Text turn input"
          data-testid="dialogue-text-input"
          className="dialogue-input"
          placeholder={
            canSendText
              ? "Report unposted EMI, verify (synth-aarav-01 kavach), or confirm complaint..."
              : "Start a call first to send text turns"
          }
          value={draft}
          disabled={!canSendText}
          onChange={(e) => setDraft(e.target.value)}
        />
        <button
          type="submit"
          className="btn btn-accent"
          disabled={!canSendText || draft.trim().length === 0}
        >
          Send Text Turn
        </button>
      </form>

      <div className="quick-chip-row">
        {QUICK_PROMPTS.map((chip) => (
          <button
            key={chip.label}
            type="button"
            className="btn btn-ghost btn-sm"
            disabled={!canSendText}
            onClick={() => onSendTextTurn(chip.text)}
          >
            {chip.label}
          </button>
        ))}
      </div>

      {derived.messages.length > 0 && (
        <div className="dialogue-log" data-testid="dialogue-messages">
          {derived.messages.map((msg) => (
            <div key={msg.eventId} className={`dialogue-msg dialogue-msg-${msg.role}`}>
              <div className="dialogue-msg-meta">
                <span>{msg.role === "user" ? "Caller (text)" : "Assistant"}</span>
                <span className="mono">
                  {msg.language ?? "—"}
                  {msg.activeBranch ? ` · ${msg.activeBranch}` : ""}
                  {msg.promptVersion ? ` · ${msg.promptVersion}` : ""}
                </span>
              </div>
              <p className="dialogue-msg-text">{msg.text}</p>
              {msg.confirmedReference && (
                <span className="chip chip-ok" data-testid="message-confirmed-ref">
                  Confirmed: {msg.confirmedReference}
                </span>
              )}
            </div>
          ))}
        </div>
      )}

      {derived.tools.length > 0 && (
        <div className="dialogue-tools" data-testid="dialogue-tool-outcomes">
          <h3>Tool Outcomes &amp; Policy Guardrails (redacted)</h3>
          <div className="tool-list">
            {derived.tools.map((tool) => (
              <div
                key={tool.eventId}
                className={`tool-row ${tool.guardrailBlocked ? "tool-row-blocked" : ""}`}
              >
                <div className="tool-row-top">
                  <span className="mono">{tool.toolName}</span>
                  <span className="evidence-tag">
                    {tool.guardrailBlocked ? `BLOCKED: ${tool.status}` : tool.status}
                  </span>
                </div>
                <div className="tool-row-meta mono">
                  <span>month: {tool.activeMonth ?? "—"}</span>
                  <span>action: {tool.actionId ?? "—"}</span>
                  <span>ref: {tool.confirmedReference ?? "none"}</span>
                  <span>write: {tool.writePerformed ? "yes" : "no"}</span>
                  {tool.reconciledExisting && <span>reconciled: yes</span>}
                  {tool.reason && <span>reason: {tool.reason}</span>}
                </div>
              </div>
            ))}
          </div>
        </div>
      )}
    </section>
  );
}
