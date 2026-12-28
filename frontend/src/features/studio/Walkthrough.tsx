import { useEffect, useState } from "react";
import type { CallEvent } from "../../contracts/protocol.ts";
import { LangGraphFlow } from "./LangGraphFlow.tsx";
import { models, rateText, stages, pricingVersion } from "./catalog.ts";

const titles = ["Report an overdue EMI", "Verify the demo account", "Correct June to May", "Confirm the complaint"];

export function RateGuide() {
  return <div className="live-tab-wrap">
    <header className="studio-page-heading"><h1>Model <em>rates</em></h1>
      <p>Standard API estimates as of {pricingVersion}. Local compute and taxes excluded.</p></header>
    {stages.map((stage,i) => <section key={stage} className="studio-card">
      <h2 className="panel-title">{["Transcription","Dialogue and tools","Speech synthesis"][i]}</h2>
      {Object.values(models).filter(m => m.stage === stage && m.provider !== "fixture").map(m =>
        <div className="guide-row" key={m.label}><strong>{m.label}</strong><span>{rateText(m)}</span></div>)}
    </section>)}
    <p>Check current pricing at <a href="https://docs.mistral.ai/inference/pricing">Mistral</a> and <a href="https://www.sarvam.ai/api-pricing">Sarvam</a>.</p>
  </div>;
}

export function Walkthrough() {
  const [events, setEvents] = useState<CallEvent[]>([]);
  const [failed, setFailed] = useState(false);
  const [step, setStep] = useState(0);
  useEffect(() => {
    fetch("/sample/walkthrough.json").then(r => r.json()).then(rows => setEvents(
      rows.map((row: Partial<CallEvent>, i: number) => ({
        ...row, session_id: "guided-sample", sequence: i + 1, event_id: "sample-" + i,
        evidence_type: "observed", config_generation: 1, playback_generation: 0,
        monotonic_offset_ms: 0, wall_time_iso: "", trace_id: null, span_id: null, parent_event_id: null,
      }))
    )).catch(() => setFailed(true));
  }, []);
  const replies = events.filter(e => e.type === "llm.reply_text");
  const reply = replies[step];
  const caller = events.find(e => e.turn_id === reply?.turn_id && e.type === "stt.final");
  return <div className="live-tab-wrap">
    <header className="studio-page-heading">
      <h1>Sample <em>call</em></h1>
      <p>Follow a simulated borrower from an overdue EMI to a confirmed demo complaint.</p>
    </header>
    {reply ? <div className="studio-workspace-grid">
      <section className="studio-card guide-call">
        <div className="turn-stepper">{titles.map((title,i) => <button type="button" key={title}
          aria-label={title} aria-pressed={step === i} className={"turn-chip" + (step === i ? " turn-chip-active" : "")}
          onClick={() => setStep(i)}>{i+1}</button>)}</div>
        <h2 className="panel-title">{titles[step]}</h2>
        <div aria-live="polite" className="guide-dialogue">
          {[caller, reply].map((event,i) => <div key={i} className={"chat-bubble-row " + (i ? "is-assistant" : "is-caller")}>
            <div className="chat-bubble"><span className="bubble-role">{i ? "Velora AI" : "Caller"}</span>
              <p>{String(event?.payload.text)}</p></div></div>)}
        </div>
        <audio controls preload="metadata" key={step} src={`/sample/reply-${step+1}.mp3`} aria-label="Play assistant reply" />
        <p className="panel-subtitle">Scripted example with a local Piper introduction and Voxtral replies. No microphone or live account access.</p>
        <div className="guide-row">
          <button type="button" className="studio-btn" disabled={!step} onClick={() => setStep(step-1)}>Back</button>
          <button type="button" className="studio-btn studio-btn-accent" onClick={() => setStep((step+1)%titles.length)}>
            {step === 3 ? "Start again" : "Next turn →"}</button>
        </div>
      </section>
      <LangGraphFlow key={step} events={events.slice(0,reply.sequence)} isProviderLive={false} activeTurnId={null} isCallLive={false} playbackStatus="idle" />
    </div> : <p role="status">{failed ? "The sample could not load. Refresh to try again." : "Loading sample…"}</p>}
  </div>;
}
