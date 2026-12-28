import { useEffect, useState, type ReactNode } from "react";
import { StudioIcon, type StudioIconName } from "./StudioIcon.tsx";
import { fetchKnowledgeCatalog } from "./studioApi.ts";
import {
  FALLBACK_GUARDRAILS,
  FALLBACK_KNOWLEDGE_CATALOG,
  type KnowledgeCatalog,
} from "./studioUtils.ts";

interface ArchitectureStage {
  id: string;
  icon: StudioIconName;
  title: string;
  summary: string;
  details: string[];
}

const CALL_PATH: ArchitectureStage[] = [
  {
    id: "browser",
    icon: "browser",
    title: "Browser audio",
    summary: "Capture the caller’s microphone",
    details: [
      "An AudioWorklet captures the microphone and converts frames to the negotiated PCM format.",
      "The browser meters input and output in real time and keeps raw audio in memory.",
    ],
  },
  {
    id: "transport",
    icon: "network",
    title: "Call service",
    summary: "Stream audio and manage turns",
    details: [
      "FastAPI accepts one active call over the local /ws/call WebSocket. Binary frames carry audio, while JSON messages carry controls and events.",
      "In automatic mode, the turn detector waits longer for incomplete phrases. A takeover interrupts playback and invalidates stale work.",
    ],
  },
  {
    id: "pipeline",
    icon: "branch",
    title: "Voice pipeline",
    summary: "Recognize, decide and synthesize",
    details: [
      "The configured pipeline transcribes the caller, selects dialogue and tools, and produces speech. The offline fixture uses synthetic inputs and scripted results.",
      "Dialogue can look up guidance, verify a synthetic account, reconcile a debit or route a handoff. Complaint creation checks consent and request identity.",
    ],
  },
  {
    id: "playback",
    icon: "volume",
    title: "Caller playback",
    summary: "Play the reply and report timing",
    details: [
      "The browser renders returned audio. Playback generation IDs prevent obsolete frames from playing after an interruption.",
      "The playback acknowledgment records when the first audio was rendered for the caller.",
    ],
  },
];

const SERVICE_CONTROLS: ArchitectureStage[] = [
  {
    id: "guardrails",
    icon: "shield",
    title: "Policy & safeguards",
    summary: "Apply checks around tools and replies",
    details: [],
  },
  {
    id: "observability",
    icon: "database",
    title: "Trace recording",
    summary: "Inspect redacted call and turn events",
    details: [
      "The service writes redacted events to SQLite and appends per-call data to a local JSONL log.",
      "The background exporter sends traces to local Arize Phoenix when configured. Trace History shows saved calls and turn timing.",
    ],
  },
];

const REFERENCES = [
  { title: "Velora Finserve demo rules", description: "Applications, repayment and disputes", url: "https://github.com/Aacashh/Caller-Agent/blob/main/docs/velora-finserve/business-rules.md" },
  { title: "Simulation safeguards", description: "Privacy and escalation", url: "https://github.com/Aacashh/Caller-Agent/blob/main/docs/velora-finserve/legal-and-compliance.md" },
  { title: "Reference guide", description: "Handling conflicting records", url: "https://github.com/Aacashh/Caller-Agent/blob/main/docs/velora-finserve/sources-and-conflicts.md" },
  {
    title: "RBI Digital Lending Directions",
    description: "Requirements for regulated digital lenders",
    url: "https://rbi.org.in/scripts/FS_Notification.aspx?Id=12848&Mode=0&fn=14",
  },
  {
    title: "RBI Complaint Management System",
    description: "Integrated Ombudsman scheme and complaint portal",
    url: "https://cms.rbi.org.in/",
  },
];

function StageDetails({ stage, children }: { stage: ArchitectureStage; children?: ReactNode }) {
  return (
    <details className="architecture-stage">
      <summary>
        <span className="studio-icon-tile"><StudioIcon name={stage.icon} size={20} /></span>
        <span className="architecture-stage-copy">
          <strong>{stage.title}</strong>
          <span>{stage.summary}</span>
        </span>
        <span className="disclosure-chevron"><StudioIcon name="chevron" size={16} /></span>
      </summary>
      <div className="architecture-stage-details">
        {stage.details.length > 0 && (
          <ul>{stage.details.map((detail) => <li key={detail}>{detail}</li>)}</ul>
        )}
        {children}
      </div>
    </details>
  );
}

function LinkLabel({ url, catalog }: { url: string; catalog: KnowledgeCatalog }) {
  const normalizedUrl = url.replace(/\/$/, "");
  const name = REFERENCES.find((source) => source.url.replace(/\/$/, "") === normalizedUrl)?.title
    ?? catalog.sources.find((source) => source.url.replace(/\/$/, "") === normalizedUrl)?.title
    ?? url.replace(/^https?:\/\//, "");
  return (
    <a className="studio-link-btn" href={url} target="_blank" rel="noreferrer">
      {name}<StudioIcon name="external" size={14} />
    </a>
  );
}

export function SystemDesignTab() {
  const [catalog, setCatalog] = useState<KnowledgeCatalog>(FALLBACK_KNOWLEDGE_CATALOG);
  const [knowledgeState, setKnowledgeState] = useState<"loading" | "live" | "fallback">("loading");

  useEffect(() => {
    let cancelled = false;
    void fetchKnowledgeCatalog().then(({ catalog: next, live }) => {
      if (cancelled) return;
      setCatalog(next);
      setKnowledgeState(live ? "live" : "fallback");
    });
    return () => {
      cancelled = true;
    };
  }, []);

  const guardrails = catalog.guardrails.length > 0 ? catalog.guardrails : FALLBACK_GUARDRAILS;
  const topics = Object.entries(catalog.topics);
  const conflicts = knowledgeState === "live" ? catalog.conflicts : [];

  return (
    <div className="system-tab-wrap" data-testid="system-design-tab">
      <header className="studio-page-heading">
        <h1>System <em>design</em></h1>
        <p>Follow audio through an inbound call and see where policy and traces fit.</p>
      </header>

      <section className="studio-card architecture-card" aria-labelledby="architecture-heading">
        <div className="panel-header-row">
          <div>
            <h2 className="panel-title" id="architecture-heading">Call architecture</h2>
            <p className="panel-subtitle">Expand a stage to see how it works.</p>
          </div>
        </div>
        <ol className="architecture-path" aria-label="Audio path">
          {CALL_PATH.map((stage, index) => (
            <li key={stage.id}>
              <StageDetails stage={stage} />
              {index < CALL_PATH.length - 1 && (
                <span className="architecture-arrow" aria-hidden="true"><StudioIcon name="arrowRight" size={17} /></span>
              )}
            </li>
          ))}
        </ol>
        <div className="architecture-support">
          <span className="architecture-support-label">Alongside the audio path</span>
          <div className="architecture-support-grid">
            <StageDetails stage={SERVICE_CONTROLS[0]}>
              <ul className="safeguard-list">
                {guardrails.map((rule) => (
                  <li key={rule.id}>
                    <strong>{rule.title}</strong>
                    <p>{rule.mechanism}</p>
                  </li>
                ))}
              </ul>
            </StageDetails>
            <StageDetails stage={SERVICE_CONTROLS[1]} />
          </div>
        </div>
      </section>

      <section className="studio-card references-card" aria-labelledby="references-heading">
        <div className="panel-header-row">
          <div>
            <h2 className="panel-title" id="references-heading">Legal &amp; product references</h2>
            <p className="panel-subtitle">{catalog.entity.legal_name}</p>
          </div>
        </div>
        <ul className="reference-list">
          {REFERENCES.map((reference) => (
            <li key={reference.url}>
              <a href={reference.url} target="_blank" rel="noreferrer">
                <StudioIcon name="file" size={19} />
                <span><strong>{reference.title}</strong><small>{reference.description}</small></span>
                <StudioIcon name="external" size={17} />
              </a>
            </li>
          ))}
        </ul>
      </section>

      <section className="studio-card knowledge-card" aria-labelledby="knowledge-heading">
        <div className="panel-header-row">
          <div>
            <h2 className="panel-title" id="knowledge-heading">Demo knowledge</h2>
            <p className="panel-subtitle">{catalog.version}{catalog.captured_date ? " · " + catalog.captured_date : ""}</p>
          </div>
          <span className="muted-text" role="status">
            {knowledgeState === "loading" ? "Loading catalog…" : knowledgeState === "live" ? "Backend catalog" : "Built-in catalog"}
          </span>
        </div>
        <div className="knowledge-topics">
          {topics.map(([key, topic]) => (
            <details key={key} className="knowledge-topic">
              <summary><strong>{topic.title}</strong><span className="disclosure-chevron"><StudioIcon name="chevron" size={16} /></span></summary>
              <div className="knowledge-topic-body">
                {topic.summary && <p>{topic.summary}</p>}
                {topic.business_rules && topic.business_rules.length > 0 && (
                  <ul>{topic.business_rules.map((rule) => <li key={rule}>{rule}</li>)}</ul>
                )}
                {topic.guidance?.["en-IN"] && <p>{topic.guidance["en-IN"]}</p>}
                {topic.source_urls && topic.source_urls.length > 0 && (
                  <div className="knowledge-source-links">
                    {Array.from(new Set(topic.source_urls)).map((url) => <LinkLabel key={url} url={url} catalog={catalog} />)}
                  </div>
                )}
              </div>
            </details>
          ))}
          {conflicts.length > 0 && (
            <details className="knowledge-topic">
              <summary><strong>Conflicting source information</strong><span className="disclosure-chevron"><StudioIcon name="chevron" size={16} /></span></summary>
              <ul className="knowledge-topic-body conflict-rules">
                {conflicts.map((conflict, index) => (
                  <li key={conflict.topic + "-" + index}>
                    <strong>{conflict.topic.replaceAll("_", " ")}</strong>
                    <p>{conflict.summary}</p>
                    <p>{conflict.agent_rule}</p>
                  </li>
                ))}
              </ul>
            </details>
          )}
        </div>
      </section>
    </div>
  );
}
