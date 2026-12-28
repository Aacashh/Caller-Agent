/**
 * Documented Wave 2 UI extension slot metadata (#2 STT, #3 TTS, #4 Dialogue, #5 Inspector).
 *
 * Each Wave 2 ticket mounts its dedicated panel under frontend/src/features/<name>/
 * consuming the shared CallEvent stream from App.tsx without modifying core audio/WS code.
 */

export interface ExtensionSlotDescriptor {
  id: "transcript" | "speech" | "dialogue" | "inspector";
  ticket: string;
  title: string;
  modulePath: string;
  consumes: string[];
  status: string;
}

export const WAVE_2_EXTENSION_SLOTS: ExtensionSlotDescriptor[] = [
  {
    id: "transcript",
    ticket: "#2",
    title: "Live Transcript (Saaras v4)",
    modulePath: "src/features/transcript/",
    consumes: ["stt.partial", "stt.final", "turn.started", "turn.ended"],
    status: "Pending Wave 2",
  },
  {
    id: "speech",
    ticket: "#3",
    title: "Speech Synthesis (Bulbul v4 Flash)",
    modulePath: "src/features/playback/",
    consumes: ["tts.audio_started", "tts.audio_completed", "playback.started", "playback.cancelled"],
    status: "Canned chime active",
  },
  {
    id: "dialogue",
    ticket: "#4",
    title: "EMI Dialogue & Tools (Sarvam 105B)",
    modulePath: "src/features/dialogue/",
    consumes: ["turn.input_text", "stt.final", "llm.reply_text"],
    status: "Canned reply active",
  },
  {
    id: "inspector",
    ticket: "#5",
    title: "Turn Inspector & Phoenix Trace",
    modulePath: "src/features/inspector/",
    consumes: ["All CallEvent records ordered by sequence"],
    status: "Pending Wave 2",
  },
];
