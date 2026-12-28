import type {
  SttCatalogResponse,
  SttFixtureDescriptor,
  SttProviderId,
} from "../../contracts/protocol.ts";
import type { TranscriptState } from "./transcriptReducer.ts";
import "./transcript.css";

interface TranscriptPanelProps {
  selectedProvider: SttProviderId;
  catalog: SttCatalogResponse | null;
  transcript: TranscriptState;
  isCallActive: boolean;
  selectedFixtureId: string;
  fixtureRunning: boolean;
  onSelectProvider: (provider: SttProviderId) => void;
  onSelectFixture: (fixtureId: string) => void;
  onRunFixtureClip: (fixture: SttFixtureDescriptor) => void;
  onSwitchToFixture: () => void;
  onDismissError: () => void;
}

const FALLBACK_PROVIDERS: Array<{ id: SttProviderId; label: string; ready: boolean; blocker: string | null }> = [
  { id: "noop-local", label: "Noop Local (Ticket #1 default)", ready: true, blocker: null },
  { id: "fixture-saaras-v4", label: "Fixture Saaras v4 (Offline EN/HI/HX)", ready: true, blocker: null },
  {
    id: "saaras-v4",
    label: "Sarvam Saaras v4 (Live Realtime Codemix)",
    ready: false,
    blocker: "Missing SARVAM_API_KEY (MISTRAL_KEY cannot authenticate Sarvam)",
  },
];

function formatMs(value: number | null): string {
  return value !== null ? `${value.toFixed(1)} ms` : "—";
}

export function TranscriptPanel({
  selectedProvider,
  catalog,
  transcript,
  isCallActive,
  selectedFixtureId,
  fixtureRunning,
  onSelectProvider,
  onSelectFixture,
  onRunFixtureClip,
  onSwitchToFixture,
  onDismissError,
}: TranscriptPanelProps) {
  const providers = catalog?.providers ?? FALLBACK_PROVIDERS;
  const fixtures = catalog?.fixtures ?? [];
  const activeFixture =
    fixtures.find((f) => f.fixture_id === selectedFixtureId) ?? fixtures[0] ?? null;
  const selectedDescriptor = providers.find((p) => p.id === selectedProvider);
  const sarvamKeyPresent = catalog?.sarvam_key_present ?? false;

  return (
    <section className="card transcript-card" aria-label="Live STT transcript">
      <div className="card-header">
        <div>
          <h2>Transcript (Saaras v4)</h2>
          <p className="subtle">
            One row per turn · provisional partials settle into an idempotent final transcript.
          </p>
        </div>
        <span
          className={
            selectedProvider === "saaras-v4" && sarvamKeyPresent
              ? "live-label-pill"
              : "fixture-label-pill"
          }
          data-testid="stt-mode-badge"
        >
          {selectedProvider === "saaras-v4"
            ? sarvamKeyPresent
              ? "LIVE · SAARAS V4"
              : "LIVE · BLOCKED"
            : selectedProvider === "fixture-saaras-v4"
              ? "FIXTURE · OFFLINE"
              : "NOOP LOCAL"}
        </span>
      </div>

      <div className="transcript-controls">
        <label className="transcript-field">
          <span className="meta-label">STT Provider</span>
          <select
            aria-label="STT provider"
            className="transcript-select"
            value={selectedProvider}
            disabled={isCallActive || fixtureRunning}
            onChange={(e) => onSelectProvider(e.target.value as SttProviderId)}
          >
            {providers.map((p) => (
              <option key={p.id} value={p.id}>
                {p.label} {p.ready ? "— Ready" : "— Missing key"}
              </option>
            ))}
          </select>
        </label>
        <div className="mono-value" data-testid="transcript-session-id">
          Session: {transcript.displaySessionId ?? "—"}
        </div>
      </div>

      {selectedProvider === "saaras-v4" && selectedDescriptor && !selectedDescriptor.ready && (
        <div className="alert alert-warning" role="alert" data-testid="stt-credential-blocker">
          <strong>Live Saaras v4 blocked:</strong>{" "}
          {selectedDescriptor.blocker ??
            "SARVAM_API_KEY is not configured. MISTRAL_KEY cannot authenticate Sarvam."}
          <div className="transcript-recovery-actions">
            <button type="button" className="btn btn-secondary btn-sm" onClick={onSwitchToFixture}>
              Switch to Offline Fixture
            </button>
          </div>
        </div>
      )}

      {transcript.error && (
        <div className="alert alert-error" role="alert" data-testid="stt-error-banner">
          <div className="alert-title-row">
            <strong>STT status ({transcript.error.code}):</strong>
            <button type="button" className="btn-link" onClick={onDismissError}>
              Dismiss
            </button>
          </div>
          <p>{transcript.error.message}</p>
          <div className="transcript-recovery-actions">
            <span className="mono">
              {transcript.error.recoverable ? "Recoverable" : "Fatal"}
            </span>
            <button type="button" className="btn btn-secondary btn-sm" onClick={onSwitchToFixture}>
              Switch to Offline Fixture
            </button>
          </div>
        </div>
      )}

      {fixtures.length > 0 && (
        <div className="transcript-fixture-bar" data-testid="stt-fixture-bar">
          <span className="fixture-label-pill">FIXTURE · OFFLINE</span>
          <select
            aria-label="Synthetic STT fixture clip"
            className="transcript-select"
            value={activeFixture?.fixture_id ?? ""}
            disabled={isCallActive || fixtureRunning}
            onChange={(e) => onSelectFixture(e.target.value)}
          >
            {fixtures.map((f) => (
              <option key={f.fixture_id} value={f.fixture_id}>
                [{f.code}] {f.label}
              </option>
            ))}
          </select>
          <button
            type="button"
            className="btn btn-accent btn-sm"
            disabled={isCallActive || fixtureRunning || !activeFixture}
            onClick={() => activeFixture && onRunFixtureClip(activeFixture)}
          >
            {fixtureRunning ? "Running Fixture..." : "Run Fixture Clip (Offline)"}
          </button>
        </div>
      )}

      {transcript.rows.length === 0 ? (
        <div className="empty-state" data-testid="transcript-empty">
          No transcript turns yet. Run an offline EN/HI/HX fixture clip or start a live call with
          Saaras v4.
        </div>
      ) : (
        <div className="transcript-rows" data-testid="transcript-rows">
          {transcript.rows.map((row) => (
            <article
              key={`${row.sessionId}:${row.turnId}`}
              className={`transcript-row transcript-row-${row.status}`}
              data-testid={`transcript-row-${row.turnId}`}
              data-status={row.status}
              data-session-id={row.sessionId}
            >
              <div className="transcript-row-header">
                <div className="transcript-badges">
                  <code className="mono">{row.turnId}</code>
                  <span className={`tr-badge tr-badge-${row.status}`}>
                    {row.status === "provisional"
                      ? "PROVISIONAL"
                      : row.status === "final"
                        ? "FINAL"
                        : row.status === "error"
                          ? "ERROR / DISCONNECTED"
                          : "UNAVAILABLE"}
                  </span>
                  <span className={row.fixture ? "fixture-label-pill" : "live-label-pill"}>
                    {row.fixture ? "FIXTURE" : "LIVE"}
                  </span>
                  {row.partialsAvailable === false && (
                    <span className="tr-badge tr-badge-unavailable" data-testid={`partials-unavailable-${row.turnId}`}>
                      PARTIALS UNAVAILABLE
                    </span>
                  )}
                  {row.duplicatesIgnored > 0 && (
                    <span className="tr-badge" data-testid={`dedup-count-${row.turnId}`}>
                      {row.duplicatesIgnored} dup ignored
                    </span>
                  )}
                </div>
                <span className="mono">{row.language ?? "lang: —"}</span>
              </div>

              {row.text !== null ? (
                <p
                  className={`transcript-text ${row.status === "provisional" ? "transcript-text-provisional" : ""}`}
                  dir="auto"
                  lang={row.language ?? undefined}
                  data-testid={`transcript-text-${row.turnId}`}
                >
                  {row.text}
                </p>
              ) : (
                <p className="transcript-text transcript-text-empty">
                  {row.errorMessage ?? "No transcript returned for this turn."}
                </p>
              )}

              <div className="transcript-meta">
                <span>provider: {row.provider}</span>
                {row.model && <span>model: {row.model}</span>}
                {row.mode && <span>mode: {row.mode}</span>}
                {row.script && <span>script: {row.script}</span>}
                <span>
                  first partial:{" "}
                  {row.partialsAvailable === false ? "unavailable" : formatMs(row.firstPartialMs)}
                </span>
                <span>final: {formatMs(row.finalMs)}</span>
                <span>billable: {formatMs(row.billableAudioMs)}</span>
                <span>committed: {row.commitCount}</span>
              </div>

              {row.expectedMeaning && (
                <p className="transcript-meaning">Expected meaning: {row.expectedMeaning}</p>
              )}
            </article>
          ))}
        </div>
      )}
    </section>
  );
}
