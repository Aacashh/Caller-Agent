"""Isolated synthetic Velora Finserve EMI borrower fixtures and source-backed knowledge seed.

All borrower records, loan references, and complaint IDs are strictly synthetic.
Every call session clones its own EMIFixtureStore so concurrent or replayed runs
never share mutable state (required by Ticket #4 and Ticket #9 snapshot replay).
"""

from __future__ import annotations

import copy
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

FIXTURE_ID_DEFAULT = "velora-emi-may-june-v1"
FIXTURE_ID_LOST_ACK = "velora-emi-lost-ack-v1"
FIXTURE_ID_PENDING = "velora-emi-pending-v1"
FIXTURE_ID_FAIL = "velora-emi-fail-v1"
FIXTURE_REVISION = "2026-12-23.r1"
KNOWLEDGE_VERSION = "velora-seed-v1"
VELORA_KNOWLEDGE_JSON_PATH: Path = Path(__file__).resolve().parent / "velora_knowledge.json"

SUPPORTED_FIXTURE_IDS: frozenset[str] = frozenset(
    {
        FIXTURE_ID_DEFAULT,
        FIXTURE_ID_LOST_ACK,
        FIXTURE_ID_PENDING,
        FIXTURE_ID_FAIL,
    }
)

ComplaintStatus = Literal["pending", "confirmed", "failed"]

SYNTHETIC_BORROWER_ALIAS = "synth-aarav-01"
VALID_SIMULATED_CHALLENGES: frozenset[str] = frozenset(
    {"pass", "passed", "verified", "kavach", "sim-ok", "ok-sim"}
)

# Source-backed demo knowledge seed derived directly from SPEC.md.
VELORA_KNOWLEDGE_SEED: dict[str, dict[str, Any]] = {
    "app_access": {
        "source_id": "velora-app-access-v1",
        "topic": "app_access",
        "category": "support",
        "title": "App access",
        "review_status": "synthetic",
        "product_scope": "velora_cash",
        "version": KNOWLEDGE_VERSION,
        "source_urls": ["https://github.com/Aacashh/Caller-Agent/blob/main/docs/velora-finserve/business-rules.md"],
        "guidance": {
            "en-IN": "Please restart the demo app. If it still fails, tell me the error without sharing passwords or codes.",
            "hi-IN": "डेमो ऐप फिर से खोलें। समस्या रहे तो पासवर्ड या कोड बताए बिना त्रुटि का संदेश बताइए।",
            "hi-Latn": "Demo app dobara kholiye. Agar problem rahe, password ya code ke bina error message batayein.",
        },
    },
    "emi_reconciliation": {
        "source_id": "velora-seed-emi-reconciliation",
        "topic": "emi_reconciliation",
        "version": KNOWLEDGE_VERSION,
        "product_scope": "velora_cash_emi",
        "review_status": "seed_verified",
        "source_urls": ["https://github.com/Aacashh/Caller-Agent/blob/main/docs/velora-finserve/business-rules.md"],
        "sections": ["Demo guidance"],
        "guidance": {
            "en-IN": (
                "For a reported debit with no confirmed posting, request reconciliation "
                "using the debit details and wait for posting confirmation rather than "
                "making a second payment. Refund timelines are not guaranteed. Refer to "
                "the app repayment section for schedules/statements and the Key Fact "
                "Statement (KFS) for charges."
            ),
            "hi-IN": (
                "यदि किस्त कटने की सूचना है पर पोस्टिंग पक्की नहीं हुई है, तो दोबारा भुगतान "
                "करने की बजाय रिकंसिलिएशन का अनुरोध करें और पुष्टि की प्रतीक्षा करें। रिफंड की "
                "कोई पक्की तारीख तय नहीं होती। शेड्यूल व स्टेटमेंट के लिए ऐप का रीपेमेंट सेक्शन "
                "और शुल्कों के लिए Key Fact Statement (KFS) देखें।"
            ),
            "hi-Latn": (
                "Agar debit report hua hai par posting confirm nahi hui hai, to doosri "
                "payment karne ke bajay reconciliation karwayein aur posting confirmation ka "
                "wait karein. Refund ki koi guaranteed date nahi hoti. Schedule aur statement "
                "ke liye app ka repayment section aur charges ke liye KFS check karein."
            ),
        },
    },
    "grievance_escalation": {
        "source_id": "velora-seed-support-escalation",
        "topic": "grievance_escalation",
        "version": KNOWLEDGE_VERSION,
        "product_scope": "support_and_grievance",
        "review_status": "seed_verified",
        "source_urls": ["https://github.com/Aacashh/Caller-Agent/blob/main/docs/velora-finserve/legal-and-compliance.md"],
        "sections": ["Demo guidance"],
        "guidance": {
            "en-IN": (
                "Official support channels are in-app chat and "
                "grievanceredressal@velorafinserve.example. The 15-day no-response window "
                "covers formal escalation only and does not guarantee resolution. "
                "This local demo creates simulated references only and submits no real request."
            ),
            "hi-IN": (
                "आधिकारिक सहायता के लिए इन-ऐप चैट और grievanceredressal@velorafinserve.example "
                "उपलब्ध हैं। 15 दिन तक उत्तर न मिलने की शर्त केवल औपचारिक एस्केलेशन के लिए है, "
                "यह समाधान की गारंटी नहीं देती। यह लोकल डेमो कोई असली शिकायत सबमिट नहीं करता।"
            ),
            "hi-Latn": (
                "Official support ke liye in-app chat aur grievanceredressal@velorafinserve.example "
                "use karein. 15-day no-response rule sirf formal escalation ke liye hai, "
                "resolution guarantee nahi karta. Yeh local demo koi real request submit nahi karta."
            ),
        },
    },
    "loan_application": {
        "source_id": "velora-seed-loan-application",
        "topic": "loan_application",
        "version": KNOWLEDGE_VERSION,
        "product_scope": "velora_cash_application",
        "review_status": "seed_verified",
        "source_urls": ["https://github.com/Aacashh/Caller-Agent/blob/main/docs/velora-finserve/business-rules.md"],
        "sections": ["Demo guidance"],
        "conflicts": [
            "App listing and website differ on age and tenure; defer to the actual in-app offer."
        ],
        "guidance": {
            "en-IN": (
                "New applications go through in-app identity checks, offer review, KFS "
                "review, AutoPay setup, and e-signing. Approval, loan amount, tenure, and "
                "disbursal time depend on the actual offer shown in your app; the website "
                "and app listing differ on age and tenure."
            ),
            "hi-IN": (
                "नए आवेदन के लिए ऐप में पहचान जांच, ऑफर समीक्षा, KFS, AutoPay सेटअप और "
                "ई-साइनिंग होती है। स्वीकृति, राशि, अवधि और डिस्बर्सल समय आपके ऐप के वास्तविक "
                "ऑफर पर निर्भर करते हैं; वेबसाइट और ऐप लिस्टिंग में आयु और अवधि अलग-अलग दिखती है।"
            ),
            "hi-Latn": (
                "Naye loan ke liye app mein identity check, offer review, KFS, AutoPay aur "
                "e-signing hoti hai. Approval, loan amount, tenure aur disbursal time app ke "
                "actual offer par depend karte hain; site aur app listing mein age aur tenure "
                "different mention hain."
            ),
        },
    },
    "charges_kfs": {
        "source_id": "velora-seed-charges-kfs",
        "topic": "charges_kfs",
        "version": KNOWLEDGE_VERSION,
        "product_scope": "velora_cash_charges",
        "review_status": "seed_verified",
        "source_urls": ["https://github.com/Aacashh/Caller-Agent/blob/main/docs/velora-finserve/business-rules.md"],
        "sections": ["Demo guidance"],
        "guidance": {
            "en-IN": (
                "Exact fees, late charges, and early-closure terms vary by loan offer. "
                "Check your Key Fact Statement (KFS) and the app repayment section for "
                "authoritative figures."
            ),
            "hi-IN": (
                "शुल्क, लेट चार्ज और समय-पूर्व समाप्ति की शर्तें लोन ऑफर के अनुसार अलग हो सकती हैं। "
                "सटीक जानकारी के लिए अपना Key Fact Statement (KFS) और ऐप का रीपेमेंट सेक्शन देखें।"
            ),
            "hi-Latn": (
                "Exact fees, late charges aur early-closure terms loan offer ke hisaab se "
                "vary karte hain. Confirm details ke liye apna KFS aur app repayment section dekhein."
            ),
        },
    },
    "refund_date": {
        "source_id": "velora-seed-refund-uncertainty",
        "topic": "refund_date",
        "version": KNOWLEDGE_VERSION,
        "product_scope": "velora_cash_emi",
        "review_status": "seed_verified",
        "source_urls": ["https://github.com/Aacashh/Caller-Agent/blob/main/docs/velora-finserve/business-rules.md"],
        "sections": ["Demo guidance"],
        "guidance": {
            "en-IN": (
                "A specific refund or posting date cannot be guaranteed. Once reconciled, "
                "follow status in the app repayment section or contact in-app chat / "
                "grievanceredressal@velorafinserve.example."
            ),
            "hi-IN": (
                "रिफंड या पोस्टिंग की कोई निश्चित तारीख की गारंटी नहीं दी जा सकती। रिकंसिलिएशन के बाद "
                "ऐप के रीपेमेंट सेक्शन में स्थिति देखें या इन-ऐप चैट / "
                "grievanceredressal@velorafinserve.example पर संपर्क करें।"
            ),
            "hi-Latn": (
                "Koi specific refund ya posting date guarantee nahi ki ja sakti. Reconciliation "
                "ke baad app repayment section mein status check karein ya in-app chat / "
                "grievanceredressal@velorafinserve.example par contact karein."
            ),
        },
    },
}


BACKEND_ENFORCED_GUARDRAILS: tuple[dict[str, Any], ...] = (
    {
        "id": "credential-isolation",
        "title": "Credential Isolation",
        "layer": "config / adapters",
        "enforcement": (
            "Provider keys (SARVAM_API_KEY / SARVAM_KEY, MISTRAL_KEY) load strictly on the "
            "backend, are surfaced only as booleans, are blocked from child Phoenix processes, "
            "and MISTRAL_KEY never authorizes Sarvam."
        ),
        "mechanism": (
            "Backend-only dotenv loader, boolean-only ProviderAvailability flags, "
            "Phoenix child-env blocklist (SARVAM_KEY, *_KEY, *_SECRET, *_TOKEN), and explicit "
            "provider-specific key resolution."
        ),
        "guarantee": (
            "Zero raw API keys ever reach the browser, event bus, SQLite, or child observability "
            "processes; MISTRAL_KEY can never authenticate Sarvam."
        ),
        "module": "backend/app/config.py",
        "status": "enforced",
    },
    {
        "id": "otp-pii-redaction",
        "title": "OTP / PIN / PII Redaction",
        "layer": "dialogue + observability",
        "enforcement": (
            "Sanitizes English, Hindi, Hinglish, and Devanagari OTP/PIN digits, Bearer/Basic "
            "tokens, and API keys before dialogue state, SQLite, call_traces.jsonl, OTLP export, "
            "and UI payloads."
        ),
        "mechanism": (
            "Defense-in-depth regex and key-based scrubber (sanitize_payload_deep / "
            "sanitize_text_deep) applied pre-state, pre-SQLite, pre-JSONL, and pre-OTLP export "
            "while preserving non-secret numeric token counters and public model IDs."
        ),
        "guarantee": (
            "Volunteered OTPs, PINs, auth headers, and API keys are replaced with [REDACTED] "
            "across stored events, traces, exported JSON, and error messages."
        ),
        "module": "backend/app/observability/redaction_guard.py",
        "status": "enforced",
    },
    {
        "id": "verification-gate",
        "title": "Simulated Verification Gate",
        "layer": "tool executor",
        "enforcement": (
            "EMIToolExecutor denies lookup_emi_record and reconcile_or_create_complaint until "
            "simulated verification succeeds, and rejects any volunteered OTP/PIN as a challenge."
        ),
        "mechanism": (
            "Imperative verification_status check inside EMIToolExecutor outside the system "
            "prompt; sensitive credentials immediately mark verification_status='failed'."
        ),
        "guarantee": (
            "No protected EMI record lookup or complaint write executes before the simulated "
            "account challenge passes cleanly."
        ),
        "module": "backend/app/adapters/dialogue/tools/emi_tools.py",
        "status": "enforced",
    },
    {
        "id": "stale-lookup-superseding",
        "title": "Stale Lookup Superseding",
        "layer": "orchestrator",
        "enforcement": (
            "Monotonic lookup generations discard late June responses after a caller corrects "
            "to May before slow updates or dialogue state can be polluted."
        ),
        "mechanism": (
            "LookupCoordinator increments lookup_generation on each new/corrected lookup and "
            "gates delayed updates and late completions strictly against the current generation."
        ),
        "guarantee": (
            "Late responses for superseded months are discarded before dialogue state mutation "
            "and never spoken or displayed as the active EMI record."
        ),
        "module": "backend/app/orchestrator/session_manager.py",
        "status": "enforced",
    },
    {
        "id": "consent-and-idempotency",
        "title": "Explicit Consent & Idempotent Writes",
        "layer": "tool executor + fixture store",
        "enforcement": (
            "Requires backend-classified explicit caller consent for new complaint writes, "
            "reconciles by stable action_id before retrying lost acks, and exposes demo "
            "references strictly after confirmation."
        ),
        "mechanism": (
            "Backend EN/HI/Hinglish consent classifier overrides model-supplied explicit_consent, "
            "and EMIFixtureStore keys complaint records by stable action_id across retries."
        ),
        "guarantee": (
            "At most one simulated complaint is created per disputed month, zero writes occur on "
            "declined/ambiguous intent, and demo references surface only once confirmed."
        ),
        "module": "backend/app/adapters/dialogue/tools/emi_tools.py",
        "status": "enforced",
    },
    {
        "id": "outbound-policy-sanitizer",
        "title": "Outbound Policy & Speakable Text Sanitizer",
        "layer": "dialogue + TTS boundary",
        "enforcement": (
            "Validates replies against unconfirmed references, guaranteed refund dates, and "
            "duplicate-payment nudges, and strips markup/JSON/tool identifiers before TTS."
        ),
        "mechanism": (
            "validate_reply_policy() replaces non-compliant replies with safe localized fallbacks; "
            "extract_speakable_text() strips XML tags, fenced code, JSON, markdown, and tool IDs."
        ),
        "guarantee": (
            "Spoken audio and displayed replies stay grounded, avoid policy violations, and never "
            "read internal reasoning, JSON blobs, or tool identifiers aloud."
        ),
        "module": "backend/app/orchestrator/presets.py",
        "status": "enforced",
    },
    {
        "id": "loopback-transient-audio",
        "title": "Loopback & Transient Audio Boundary",
        "layer": "FastAPI + WebSocket",
        "enforcement": (
            "Binds strictly to loopback hosts (127.0.0.1 / localhost / ::1) with origin "
            "allowlisting, single-session locking, and zero raw audio persisted on disk."
        ),
        "mechanism": (
            "Settings.validate_loopback() checks bind host, CORS origins, and Phoenix URL; "
            "HTTP/WS middleware rejects disallowed origins; SessionManager enforces one active call; "
            "audio buffers stay in memory and Phoenix clients bypass system HTTP proxies."
        ),
        "guarantee": (
            "Local calls, traces, and APIs never leave loopback or persist raw caller audio "
            "without explicit consent."
        ),
        "module": "backend/app/main.py",
        "status": "enforced",
    },
)

DEFAULT_VELORA_ENTITY: dict[str, Any] = {
    "legal_name": "Velora Finserve (fictional)",
    "website": "https://github.com/Aacashh/Caller-Agent/blob/main/docs/velora-finserve/business-rules.md",
    "grievance_officer": {
        "email": "grievanceredressal@velorafinserve.example",
        "escalation_timeline": "15-day no-response window covers formal escalation only.",
    },
    "rbi_ombudsman_url": "https://cms.rbi.org.in",
}

_KNOWLEDGE_CACHE: dict[tuple[str, int | None], dict[str, Any]] = {}


def _normalize_topic_entry(
    topic_key: str,
    raw_entry: dict[str, Any],
    *,
    fallback_version: str,
    seed_entry: dict[str, Any] | None = None,
) -> dict[str, Any]:
    merged = copy.deepcopy(seed_entry) if seed_entry is not None else {}
    raw_guidance = raw_entry.get("guidance") if isinstance(raw_entry.get("guidance"), dict) else {}
    base_guidance = dict(merged.get("guidance") or {})
    for lang_k, text_v in raw_guidance.items():
        if isinstance(text_v, str) and text_v.strip():
            base_guidance[str(lang_k)] = text_v
    if not base_guidance:
        base_guidance = {"en-IN": ""}
    merged.update(
        {
            "source_id": str(raw_entry.get("source_id") or merged.get("source_id") or f"velora-{topic_key}"),
            "topic": str(raw_entry.get("topic") or topic_key),
            "version": str(raw_entry.get("version") or fallback_version),
            "category": str(raw_entry.get("category") or merged.get("category") or "compliance"),
            "title": str(raw_entry.get("title") or merged.get("title") or topic_key.replace("_", " ").title()),
            "product_scope": str(raw_entry.get("product_scope") or merged.get("product_scope") or "velora_cash"),
            "review_status": str(raw_entry.get("review_status") or merged.get("review_status") or "seed_verified"),
            "source_urls": list(raw_entry.get("source_urls") or merged.get("source_urls") or []),
            "sections": list(raw_entry.get("sections") or merged.get("sections") or []),
            "business_rules": list(raw_entry.get("business_rules") or merged.get("business_rules") or []),
            "conflicts": list(raw_entry.get("conflicts") if raw_entry.get("conflicts") is not None else (merged.get("conflicts") or [])),
            "guidance": base_guidance,
        }
    )
    return merged


def _build_seed_catalog() -> dict[str, Any]:
    topics = {
        key: _normalize_topic_entry(key, val, fallback_version=KNOWLEDGE_VERSION, seed_entry=val)
        for key, val in VELORA_KNOWLEDGE_SEED.items()
    }
    return {
        "version": KNOWLEDGE_VERSION,
        "captured_date": None,
        "loaded_from_file": False,
        "entity": copy.deepcopy(DEFAULT_VELORA_ENTITY),
        "topics": topics,
        "conflicts": [
            {
                "topic": "loan_application",
                "summary": "App listing and website differ on age and tenure; defer to the actual in-app offer.",
                "sources": ["https://github.com/Aacashh/Caller-Agent/blob/main/docs/velora-finserve/sources-and-conflicts.md"],
                "agent_rule": "Defer to the actual in-app loan offer and Key Fact Statement (KFS).",
            }
        ],
        "sources": [],
    }


def load_velora_knowledge_catalog(path: Path | None = None) -> dict[str, Any]:
    """Load velora_knowledge.json if present (mtime-cached), falling back safely to seed."""
    target = (path or VELORA_KNOWLEDGE_JSON_PATH).resolve()
    mtime_ns: int | None = None
    if target.is_file():
        try:
            mtime_ns = target.stat().st_mtime_ns
        except OSError:
            mtime_ns = None

    cache_key = (str(target), mtime_ns)
    cached = _KNOWLEDGE_CACHE.get(cache_key)
    if cached is not None:
        return cached

    catalog = _build_seed_catalog()
    if mtime_ns is not None:
        try:
            raw = json.loads(target.read_text(encoding="utf-8"))
            if isinstance(raw, dict) and isinstance(raw.get("topics"), dict):
                loaded_version = str(raw.get("version") or KNOWLEDGE_VERSION)
                merged_topics = dict(catalog["topics"])
                for key, raw_topic in raw["topics"].items():
                    if not isinstance(raw_topic, dict):
                        continue
                    seed_entry = VELORA_KNOWLEDGE_SEED.get(key)
                    merged_topics[str(key)] = _normalize_topic_entry(
                        str(key),
                        raw_topic,
                        fallback_version=loaded_version,
                        seed_entry=seed_entry,
                    )
                catalog = {
                    "version": loaded_version,
                    "captured_date": raw.get("captured_date"),
                    "loaded_from_file": True,
                    "entity": (
                        copy.deepcopy(raw["entity"])
                        if isinstance(raw.get("entity"), dict)
                        else copy.deepcopy(DEFAULT_VELORA_ENTITY)
                    ),
                    "topics": merged_topics,
                    "conflicts": (
                        copy.deepcopy(raw["conflicts"])
                        if isinstance(raw.get("conflicts"), list)
                        else list(catalog["conflicts"])
                    ),
                    "sources": (
                        copy.deepcopy(raw["sources"])
                        if isinstance(raw.get("sources"), list)
                        else []
                    ),
                }
        except (OSError, json.JSONDecodeError, TypeError, ValueError):
            # Safely fall back to built-in seed catalog on missing/malformed JSON.
            catalog = _build_seed_catalog()

    # Keep cache bounded to latest entry per path.
    for old_key in [k for k in _KNOWLEDGE_CACHE if k[0] == str(target)]:
        _KNOWLEDGE_CACHE.pop(old_key, None)
    _KNOWLEDGE_CACHE[cache_key] = catalog
    return catalog


def get_public_knowledge_catalog(path: Path | None = None) -> dict[str, Any]:
    """Return the public Velora Finserve knowledge catalog plus backend-enforced guardrails."""
    catalog = copy.deepcopy(load_velora_knowledge_catalog(path))
    catalog["seed_version"] = KNOWLEDGE_VERSION
    catalog["topic_count"] = len(catalog["topics"])
    catalog["guardrails"] = [copy.deepcopy(g) for g in BACKEND_ENFORCED_GUARDRAILS]
    return catalog


def default_emi_records() -> dict[str, dict[str, Any]]:
    """Return a fresh copy of the synthetic May/June EMI ledger."""
    return {
        "2026-05": {
            "month": "2026-05",
            "month_label": "May 2026",
            "loan_ref": "SIM-LOAN-402",
            "due_amount_inr": 4500,
            "due_date": "2026-05-05",
            "status": "unposted_debit_reported",
            "app_display_status": "overdue",
            "debit_reported": True,
            "debit_date": "2026-05-05",
            "debit_amount_inr": 4500,
            "posting_status": "not_confirmed",
            "posting_confirmed": False,
            "evidence_note": (
                "Synthetic May 2026 EMI shows a reported debit of INR 4,500 on 2026-05-05, "
                "with no confirmed posting yet while the app still displays overdue."
            ),
            "source_id": "fixture-emi-2026-05",
        },
        "2026-06": {
            "month": "2026-06",
            "month_label": "June 2026",
            "loan_ref": "SIM-LOAN-402",
            "due_amount_inr": 4500,
            "due_date": "2026-06-05",
            "status": "overdue",
            "app_display_status": "overdue",
            "debit_reported": False,
            "debit_date": None,
            "debit_amount_inr": None,
            "posting_status": "unpaid",
            "posting_confirmed": False,
            "evidence_note": (
                "Synthetic June 2026 EMI is marked overdue with no debit reported in this record."
            ),
            "source_id": "fixture-emi-2026-06",
        },
    }


@dataclass(slots=True)
class ComplaintRecord:
    """Single simulated complaint tracked with explicit pending/confirmed/failed lifecycle."""

    action_id: str
    month: str
    summary: str
    status: ComplaintStatus
    demo_reference: str | None = None
    failure_reason: str | None = None
    attempts: int = 1
    lost_ack_simulated: bool = False

    def to_public_dict(self) -> dict[str, Any]:
        return {
            "action_id": self.action_id,
            "month": self.month,
            "summary": self.summary,
            "status": self.status,
            # Demo reference is surfaced strictly after confirmation.
            "demo_reference": self.demo_reference if self.status == "confirmed" else None,
            "failure_reason": self.failure_reason,
            "attempts": self.attempts,
            "lost_ack_simulated": self.lost_ack_simulated,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ComplaintRecord":
        status: ComplaintStatus = data["status"]
        ref = data.get("demo_reference") if status == "confirmed" else None
        return cls(
            action_id=str(data["action_id"]),
            month=str(data["month"]),
            summary=str(data["summary"]),
            status=status,
            demo_reference=ref,
            failure_reason=data.get("failure_reason"),
            attempts=int(data.get("attempts", 1)),
            lost_ack_simulated=bool(data.get("lost_ack_simulated", False)),
        )


@dataclass(slots=True)
class EMIFixtureStore:
    """Per-run isolated synthetic ledger and idempotent complaint store."""

    fixture_id: str = FIXTURE_ID_DEFAULT
    fixture_revision: str = FIXTURE_REVISION
    borrower_alias: str = SYNTHETIC_BORROWER_ALIAS
    loan_ref: str = "SIM-LOAN-402"
    records: dict[str, dict[str, Any]] = field(default_factory=default_emi_records)
    complaints: dict[str, ComplaintRecord] = field(default_factory=dict)
    write_count: int = 0
    simulate_lost_ack_once: bool = False
    simulate_complaint_status: ComplaintStatus = "confirmed"
    _lost_ack_triggered_ids: set[str] = field(default_factory=set)

    @classmethod
    def for_fixture_id(cls, fixture_id: str | None) -> "EMIFixtureStore":
        resolved = fixture_id or FIXTURE_ID_DEFAULT
        if resolved == FIXTURE_ID_LOST_ACK:
            return cls(
                fixture_id=resolved,
                simulate_lost_ack_once=True,
                simulate_complaint_status="confirmed",
            )
        if resolved == FIXTURE_ID_PENDING:
            return cls(
                fixture_id=resolved,
                simulate_complaint_status="pending",
            )
        if resolved == FIXTURE_ID_FAIL:
            return cls(
                fixture_id=resolved,
                simulate_complaint_status="failed",
            )
        return cls(fixture_id=resolved)

    def verify_challenge(self, fixture_alias: str, challenge_result: str) -> dict[str, Any]:
        norm_alias = fixture_alias.strip().lower()
        norm_result = challenge_result.strip().lower()
        alias_ok = norm_alias in {self.borrower_alias, "aarav", "aarav demo", "aarav-demo"}
        challenge_ok = norm_result in VALID_SIMULATED_CHALLENGES
        if alias_ok and challenge_ok:
            return {
                "verified": True,
                "fixture_alias": self.borrower_alias,
                "loan_ref": self.loan_ref,
                "reason": "simulated_challenge_passed",
            }
        return {
            "verified": False,
            "fixture_alias": None,
            "loan_ref": None,
            "reason": "simulated_challenge_failed",
        }

    def lookup_month(self, month: str) -> dict[str, Any] | None:
        record = self.records.get(month)
        return copy.deepcopy(record) if record is not None else None

    def get_complaint(self, action_id: str) -> ComplaintRecord | None:
        record = self.complaints.get(action_id)
        return record

    def _allocate_reference(self, month: str) -> str:
        compact_month = month.replace("-", "")
        confirmed_seq = sum(1 for c in self.complaints.values() if c.status == "confirmed") + 1
        return f"DEMO-EMI-{compact_month}-{confirmed_seq:03d}"

    def submit_or_reconcile_complaint(
        self,
        *,
        action_id: str,
        month: str,
        summary: str,
    ) -> dict[str, Any]:
        """Create at most one complaint per stable action_id; reconcile before retrying."""
        existing = self.complaints.get(action_id)
        if existing is not None:
            existing.attempts += 1
            return {
                "reconciled_existing": True,
                "write_performed": False,
                "ack_lost": False,
                "complaint": existing.to_public_dict(),
            }

        target_status = self.simulate_complaint_status
        ref: str | None = None
        failure_reason: str | None = None
        if target_status == "confirmed":
            ref = self._allocate_reference(month)
        elif target_status == "failed":
            failure_reason = "simulated_backend_write_failed"

        record = ComplaintRecord(
            action_id=action_id,
            month=month,
            summary=summary,
            status=target_status,
            demo_reference=ref,
            failure_reason=failure_reason,
            attempts=1,
            lost_ack_simulated=False,
        )
        self.complaints[action_id] = record
        self.write_count += 1

        if self.simulate_lost_ack_once and action_id not in self._lost_ack_triggered_ids:
            self._lost_ack_triggered_ids.add(action_id)
            record.lost_ack_simulated = True
            return {
                "reconciled_existing": False,
                "write_performed": True,
                "ack_lost": True,
                "complaint": {
                    "action_id": action_id,
                    "month": month,
                    "summary": summary,
                    "status": "pending",
                    "demo_reference": None,
                    "failure_reason": "acknowledgment_lost_reconcile_required",
                    "attempts": 1,
                    "lost_ack_simulated": True,
                },
            }

        return {
            "reconciled_existing": False,
            "write_performed": True,
            "ack_lost": False,
            "complaint": record.to_public_dict(),
        }

    def lookup_knowledge(self, topic: str, language: str = "en-IN") -> dict[str, Any]:
        catalog = load_velora_knowledge_catalog()
        topics = catalog["topics"]
        entry = topics.get(topic) or topics.get("emi_reconciliation") or VELORA_KNOWLEDGE_SEED["emi_reconciliation"]
        guidance_map = entry.get("guidance") or {}
        lang_key = language if language in guidance_map else "en-IN"
        return {
            "source_id": entry["source_id"],
            "topic": entry["topic"],
            "version": entry["version"],
            "category": entry.get("category", "compliance"),
            "title": entry.get("title", entry["topic"]),
            "product_scope": entry["product_scope"],
            "review_status": entry.get("review_status", "seed_verified"),
            "source_urls": list(entry.get("source_urls", [])),
            "sections": list(entry.get("sections", [])),
            "business_rules": list(entry.get("business_rules", [])),
            "conflicts": list(entry.get("conflicts", [])),
            "guidance_text": guidance_map.get(lang_key, ""),
            "language": lang_key,
        }

    def to_dict(self) -> dict[str, Any]:
        return {
            "fixture_id": self.fixture_id,
            "fixture_revision": self.fixture_revision,
            "borrower_alias": self.borrower_alias,
            "loan_ref": self.loan_ref,
            "records": copy.deepcopy(self.records),
            "complaints": {
                action_id: {
                    "action_id": rec.action_id,
                    "month": rec.month,
                    "summary": rec.summary,
                    "status": rec.status,
                    "demo_reference": rec.demo_reference,
                    "failure_reason": rec.failure_reason,
                    "attempts": rec.attempts,
                    "lost_ack_simulated": rec.lost_ack_simulated,
                }
                for action_id, rec in self.complaints.items()
            },
            "write_count": self.write_count,
            "simulate_lost_ack_once": self.simulate_lost_ack_once,
            "simulate_complaint_status": self.simulate_complaint_status,
            "lost_ack_triggered_ids": sorted(self._lost_ack_triggered_ids),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "EMIFixtureStore":
        complaints = {
            aid: ComplaintRecord.from_dict(raw)
            for aid, raw in dict(data.get("complaints", {})).items()
        }
        return cls(
            fixture_id=str(data.get("fixture_id", FIXTURE_ID_DEFAULT)),
            fixture_revision=str(data.get("fixture_revision", FIXTURE_REVISION)),
            borrower_alias=str(data.get("borrower_alias", SYNTHETIC_BORROWER_ALIAS)),
            loan_ref=str(data.get("loan_ref", "SIM-LOAN-402")),
            records=copy.deepcopy(dict(data.get("records", default_emi_records()))),
            complaints=complaints,
            write_count=int(data.get("write_count", 0)),
            simulate_lost_ack_once=bool(data.get("simulate_lost_ack_once", False)),
            simulate_complaint_status=data.get("simulate_complaint_status", "confirmed"),
            _lost_ack_triggered_ids=set(data.get("lost_ack_triggered_ids", [])),
        )

    def clone(self) -> "EMIFixtureStore":
        return EMIFixtureStore.from_dict(self.to_dict())
