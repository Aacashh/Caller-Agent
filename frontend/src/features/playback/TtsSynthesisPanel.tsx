import { useEffect, useState } from "react";
import type { TtsProviderDescriptor, TtsSampleReply } from "../../contracts/protocol.ts";
import "./playback.css";
import {
  DEFAULT_TTS_PROVIDERS,
  DEFAULT_TTS_SAMPLES,
  type PlaybackSnapshot,
} from "./playbackTiming.ts";

interface TtsSynthesisPanelProps {
  isLive: boolean;
  playback: PlaybackSnapshot;
  providers?: TtsProviderDescriptor[];
  samples?: TtsSampleReply[];
  onSynthesize: (params: {
    text: string;
    language: string;
    provider: string;
    voice: string;
  }) => void;
  onStopPlayback: () => void;
  onDismissError: () => void;
}

export function TtsSynthesisPanel({
  isLive,
  playback,
  providers = DEFAULT_TTS_PROVIDERS,
  samples = DEFAULT_TTS_SAMPLES,
  onSynthesize,
  onStopPlayback,
  onDismissError,
}: TtsSynthesisPanelProps) {
  const effectiveProviders = providers.length > 0 ? providers : DEFAULT_TTS_PROVIDERS;
  const effectiveSamples = samples.length > 0 ? samples : DEFAULT_TTS_SAMPLES;

  const [selectedProvider, setSelectedProvider] = useState<string>(
    effectiveProviders[0]?.provider_id ?? "fixture-bulbul-v4",
  );
  const [selectedLanguage, setSelectedLanguage] = useState<string>(
    effectiveSamples[0]?.language_mode ?? "en-IN",
  );
  const [text, setText] = useState<string>(effectiveSamples[0]?.text ?? "");
  const [voice, setVoice] = useState<string>(
    effectiveProviders[0]?.default_voice ?? "simran_en_customer",
  );

  const activeDescriptor =
    effectiveProviders.find((p) => p.provider_id === selectedProvider) ?? effectiveProviders[0];

  useEffect(() => {
    if (activeDescriptor && activeDescriptor.default_voice) {
      setVoice(activeDescriptor.default_voice);
    }
  }, [activeDescriptor?.provider_id, activeDescriptor?.default_voice]);

  const isBusySpeaking = playback.status === "synthesizing" || playback.status === "playing";
  const trimmedText = text.trim();
  const canSpeak = isLive && trimmedText.length > 0 && trimmedText.length <= 2000;

  const handleSelectSample = (sample: TtsSampleReply) => {
    setSelectedLanguage(sample.language_mode);
    setText(sample.text);
  };

  const handleSpeak = () => {
    if (!canSpeak) return;
    onSynthesize({
      text: trimmedText,
      language: selectedLanguage,
      provider: selectedProvider,
      voice: voice.trim() || activeDescriptor?.default_voice || "simran_en_customer",
    });
  };

  const handleSwitchToFixture = () => {
    setSelectedProvider("fixture-bulbul-v4");
    onDismissError();
  };

  return (
    <section className="card" aria-label="TTS synthesis test controls">
      <div className="card-header">
        <div>
          <h2>Speech Synthesis Test (Bulbul v4 Flash)</h2>
          <p className="subtle">
            Ticket #3 · Enter a synthetic reply to hear it via CA01 playback and stop mid-stream.
          </p>
        </div>
        <span className="pill" data-testid="tts-active-provider">
          {activeDescriptor?.uses_external_network ? "LIVE API" : "OFFLINE"}
        </span>
      </div>

      <div className="tts-field-row">
        <label className="tts-field">
          <span className="tts-label-row">Provider</span>
          <select
            className="tts-input"
            aria-label="TTS Provider"
            data-testid="tts-provider-select"
            value={selectedProvider}
            onChange={(e) => setSelectedProvider(e.target.value)}
          >
            {effectiveProviders.map((provider) => (
              <option key={provider.provider_id} value={provider.provider_id}>
                {provider.label}
              </option>
            ))}
          </select>
        </label>

        <label className="tts-field">
          <span className="tts-label-row">Voice Persona</span>
          <input
            type="text"
            className="tts-input mono"
            aria-label="TTS Voice Persona"
            data-testid="tts-voice-input"
            value={voice}
            onChange={(e) => setVoice(e.target.value)}
            placeholder="simran_en_customer"
          />
        </label>
      </div>

      {activeDescriptor?.uses_external_network && (
        <div
          className={`tts-readiness-note ${activeDescriptor.available ? "tts-readiness-ok" : ""}`}
          data-testid="tts-readiness-note"
        >
          {activeDescriptor.available
            ? "SARVAM_API_KEY detected on backend (never sent to browser)."
            : (activeDescriptor.blocking_reason ??
              "SARVAM_API_KEY missing on backend. MISTRAL_KEY cannot authenticate Sarvam.")}
        </div>
      )}

      <div className="tts-sample-row" role="group" aria-label="Language sample presets">
        {effectiveSamples.map((sample) => (
          <button
            key={sample.id}
            type="button"
            className={`tts-sample-btn ${
              selectedLanguage === sample.language_mode ? "tts-sample-btn-active" : ""
            }`}
            data-testid={`tts-sample-${sample.language_mode}`}
            onClick={() => handleSelectSample(sample)}
          >
            {sample.language_label} · {sample.month_token} / {sample.amount_token}
          </button>
        ))}
      </div>

      <label className="tts-field">
        <span className="tts-label-row">
          <span>Synthetic Test Reply ({selectedLanguage})</span>
          <code data-testid="tts-input-char-count">{text.length} / 2000 chars</code>
        </span>
        <textarea
          className="tts-textarea"
          aria-label="Synthetic reply text"
          data-testid="tts-text-input"
          maxLength={2000}
          value={text}
          onChange={(e) => setText(e.target.value)}
          placeholder="Enter a short synthetic reply to synthesize..."
        />
      </label>

      <div className="tts-actions">
        <button
          type="button"
          className="btn btn-accent"
          data-testid="tts-speak-btn"
          disabled={!canSpeak}
          onClick={handleSpeak}
        >
          Speak Reply
        </button>
        <button
          type="button"
          className="btn btn-warning"
          data-testid="tts-stop-btn"
          disabled={!isLive || !isBusySpeaking}
          onClick={onStopPlayback}
        >
          Stop Speaking
        </button>
      </div>

      {playback.lastError && (
        <div className="alert alert-error" role="alert" data-testid="tts-error-banner">
          <div className="alert-title-row">
            <strong>TTS error ({playback.lastError.code})</strong>
            <button type="button" className="btn-link" onClick={onDismissError}>
              Dismiss
            </button>
          </div>
          <p>{playback.lastError.message}</p>
          {playback.lastError.mistralAuthorizesSarvam === false && (
            <p className="subtle">MISTRAL_KEY cannot authenticate Sarvam APIs.</p>
          )}
          {selectedProvider !== "fixture-bulbul-v4" && (
            <button
              type="button"
              className="btn btn-secondary btn-sm"
              data-testid="tts-switch-fixture-btn"
              onClick={handleSwitchToFixture}
            >
              Switch to Offline Fixture
            </button>
          )}
        </div>
      )}
    </section>
  );
}
