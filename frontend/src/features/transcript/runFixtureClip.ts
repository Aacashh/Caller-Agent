/**
 * Offline synthetic EN/HI/HX fixture runner exercising the real /ws/call interface (Ticket #2).
 *
 * Generates deterministic mono pcm_s16le audio locally in memory and streams CA01 binary frames
 * through the exact same CallClient WebSocket boundary as live browser calls.
 */

import {
  CallClient,
  DEFAULT_AUDIO_FORMAT_REQUEST,
} from "../../client/callClient.ts";
import type {
  CallEvent,
  ErrorMessage,
  SessionRejectedMessage,
  SttCatalogResponse,
  SttFixtureDescriptor,
} from "../../contracts/protocol.ts";

export async function fetchSttCatalog(): Promise<SttCatalogResponse> {
  const res = await fetch("/api/stt/catalog", { cache: "no-store" });
  if (!res.ok) {
    throw new Error(`STT catalog request failed (${res.status})`);
  }
  return (await res.json()) as SttCatalogResponse;
}

export function generateSyntheticFixturePcm(
  durationMs: number,
  sampleRateHz: number,
  frequencyHz: number,
): Uint8Array {
  const totalSamples = Math.max(1, Math.floor((sampleRateHz * durationMs) / 1000));
  const buffer = new ArrayBuffer(totalSamples * 2);
  const view = new DataView(buffer);
  for (let i = 0; i < totalSamples; i += 1) {
    const sample = Math.sin(2 * Math.PI * frequencyHz * (i / sampleRateHz)) * 0.2;
    view.setInt16(i * 2, Math.round(sample * 32767), true);
  }
  return new Uint8Array(buffer);
}

export async function runSttFixtureClip(
  fixture: SttFixtureDescriptor,
  handlers: {
    onEvent: (event: CallEvent) => void;
    onError: (msg: ErrorMessage) => void;
    onRejected: (msg: SessionRejectedMessage) => void;
  },
): Promise<void> {
  let resolveTurnDone: (() => void) | null = null;
  const turnDonePromise = new Promise<void>((resolve) => {
    resolveTurnDone = resolve;
  });

  const client = new CallClient({
    onEvent: (event) => {
      handlers.onEvent(event);
      if (event.type === "tts.audio_completed" || event.type === "session.ended") {
        resolveTurnDone?.();
      }
    },
    onAudioFrame: () => {
      // Fixture transcript run intentionally keeps playback silent / discards canned frames.
    },
    onRejected: (msg) => {
      handlers.onRejected(msg);
      resolveTurnDone?.();
    },
    onError: (msg) => {
      handlers.onError(msg);
      if (msg.fatal) {
        resolveTurnDone?.();
      }
    },
    onClose: () => {
      resolveTurnDone?.();
    },
  });

  try {
    await client.connectAndStart(DEFAULT_AUDIO_FORMAT_REQUEST, "fixture", {
      providers: {
        stt: "fixture-saaras-v4",
        stt_mode: fixture.mode,
        turn_mode: "manual_test",
      },
      fixtureId: fixture.fixture_id,
    });

    const pcm = generateSyntheticFixturePcm(
      fixture.duration_ms,
      DEFAULT_AUDIO_FORMAT_REQUEST.sample_rate_hz,
      fixture.frequency_hz,
    );
    const bytesPerFrame =
      (DEFAULT_AUDIO_FORMAT_REQUEST.sample_rate_hz * DEFAULT_AUDIO_FORMAT_REQUEST.frame_ms * 2) /
      1000;

    let sampleOffset = 0;
    for (let pos = 0; pos < pcm.byteLength; pos += bytesPerFrame) {
      const end = Math.min(pcm.byteLength, pos + bytesPerFrame);
      const chunk = pcm.slice(pos, end);
      client.sendInboundAudio(chunk, sampleOffset, true);
      sampleOffset += chunk.byteLength / 2;
      await new Promise((r) => window.setTimeout(r, 12));
    }

    client.endTurn();
    await Promise.race([
      turnDonePromise,
      new Promise<void>((r) => window.setTimeout(r, 2500)),
    ]);
    await client.endSessionAndWait("fixture_complete", 400);
  } finally {
    client.close();
  }
}
