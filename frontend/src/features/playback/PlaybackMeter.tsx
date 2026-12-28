import type { AudioFormat } from "../../contracts/protocol.ts";
import "./playback.css";
import type { PlaybackSnapshot } from "./playbackTiming.ts";

export { INITIAL_PLAYBACK, type PlaybackSnapshot } from "./playbackTiming.ts";

interface PlaybackMeterProps {
  audioFormat: AudioFormat | null;
  nativeSampleRate: number;
  inboundFramesSent: number;
  inboundSamplesSent: number;
  playback: PlaybackSnapshot;
}

function fmtMs(value: number | null): string {
  return value !== null ? `${value.toFixed(1)} ms` : "—";
}

export function PlaybackMeter({
  audioFormat,
  nativeSampleRate,
  inboundFramesSent,
  inboundSamplesSent,
  playback,
}: PlaybackMeterProps) {
  const sampleRate = audioFormat?.sample_rate_hz ?? 16000;
  const renderedMs = (playback.renderedSampleOffset / sampleRate) * 1000;
  const expectedMs = (playback.expectedSamples / sampleRate) * 1000;
  const progressPct =
    playback.expectedSamples > 0
      ? Math.min(100, (playback.renderedSampleOffset / playback.expectedSamples) * 100)
      : playback.renderedSampleOffset > 0
        ? 100
        : 0;

  return (
    <section className="card" aria-label="Audio and playback position">
      <div className="card-header">
        <h2>Duplex Audio &amp; Playback</h2>
        <span className={`pill pill-pb-${playback.status}`} data-testid="playback-status">
          {playback.status.toUpperCase()}
        </span>
      </div>

      <div className="stat-grid">
        <div className="stat-box">
          <span className="meta-label">Negotiated Format</span>
          <code className="mono-value">
            {audioFormat
              ? `${audioFormat.encoding} · ${audioFormat.channels}ch · ${audioFormat.sample_rate_hz} Hz · ${audioFormat.frame_ms} ms`
              : "Not negotiated"}
          </code>
        </div>
        <div className="stat-box">
          <span className="meta-label">AudioContext Rate</span>
          <code className="mono-value">
            {nativeSampleRate > 0 ? `${nativeSampleRate} Hz` : "—"}
          </code>
        </div>
        <div className="stat-box">
          <span className="meta-label">Inbound Captured</span>
          <code className="mono-value" data-testid="inbound-counters">
            {inboundFramesSent} frames / {inboundSamplesSent} samples
          </code>
        </div>
        <div className="stat-box">
          <span className="meta-label">Playback Generation</span>
          <code className="mono-value" data-testid="playback-generation">
            gen {playback.playbackGeneration}
          </code>
        </div>
      </div>

      <div className="meter-block">
        <div className="meter-labels">
          <span>Rendered Playback Position</span>
          <code className="mono-value" data-testid="rendered-position">
            {playback.renderedSampleOffset} samples ({renderedMs.toFixed(1)} ms)
            {playback.expectedSamples > 0 ? ` / ${playback.expectedSamples} (${expectedMs.toFixed(0)} ms)` : ""}
          </code>
        </div>
        <div
          className="progress-track"
          role="progressbar"
          aria-valuenow={Math.round(progressPct)}
          aria-valuemin={0}
          aria-valuemax={100}
        >
          <div className="progress-fill" style={{ width: `${progressPct}%` }} />
        </div>
        <div className="meter-sublabels">
          <span>
            First rendered sample:{" "}
            <strong data-testid="first-rendered-ms">{fmtMs(playback.firstRenderedOffsetMs)}</strong>
          </span>
          <span>Session total rendered: {playback.totalRenderedSamples} samples</span>
        </div>
      </div>

      {/* Ticket #3: Explicit separation between server-received audio and browser-rendered playback */}
      <div className="timing-section" aria-label="Received vs rendered audio timing">
        <div className="timing-header">
          <strong>Received vs Rendered Timing</strong>
          <span className="timing-distinction-badge">RECEIVED ≠ AUDIBLE</span>
        </div>
        <div className="timing-grid">
          <div className="timing-card">
            <span className="timing-label">1. Request Start (tts.requested)</span>
            <span className="timing-value" data-testid="tts-request-ms">
              {fmtMs(playback.requestOffsetMs)}
            </span>
            <span className="timing-delta">
              Chars: {playback.charCount ?? "—"}
            </span>
          </div>
          <div className="timing-card timing-card-received">
            <span className="timing-label">2. First Audio Received</span>
            <span className="timing-value" data-testid="tts-first-received-ms">
              {fmtMs(playback.firstAudioReceivedOffsetMs)}
            </span>
            <span className="timing-delta" data-testid="tts-ttfa-ms">
              TTFA (req→recv): {fmtMs(playback.ttfaMs)}
            </span>
          </div>
          <div className="timing-card timing-card-rendered">
            <span className="timing-label">3. First Rendered (Audible Ack)</span>
            <span className="timing-value" data-testid="playback-first-rendered-ms">
              {fmtMs(playback.firstRenderedOffsetMs)}
            </span>
            <span className="timing-delta" data-testid="receive-to-render-ms">
              Buffer gap (recv→render): {fmtMs(playback.receiveToRenderMs)}
            </span>
          </div>
          <div className="timing-card">
            <span className="timing-label">4. Final Position ({playback.status})</span>
            <span className="timing-value" data-testid="final-rendered-ms">
              {fmtMs(playback.finalRenderedOffsetMs)}
            </span>
            <span className="timing-delta" data-testid="request-to-render-ms">
              Total req→render: {fmtMs(playback.requestToRenderMs)}
            </span>
          </div>
        </div>
        <div className="tts-meta-row">
          <span>
            Model: <code data-testid="tts-model">{playback.model ?? "—"}</code>
          </span>
          <span>
            Voice: <code data-testid="tts-voice">{playback.voice ?? "—"}</code>
          </span>
          <span>
            Format: <code data-testid="tts-sample-format">{playback.sampleFormat ?? "—"}</code>
          </span>
          <span>
            Char count: <code data-testid="tts-char-count">{playback.charCount ?? "—"}</code>
          </span>
        </div>
        <p className="timing-caption">
          <code>tts.first_audio_received</code> records server arrival from the TTS adapter.{" "}
          <code>playback.started</code> records when browser AudioWorklet actually renders sample 1 via{" "}
          <code>playback.ack</code>.
        </p>
      </div>
    </section>
  );
}
