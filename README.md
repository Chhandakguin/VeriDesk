# VeriDesk — Autonomous AI Financial Research Institution

**PromptWaves 2026 · Hack2Skill Checkpoint (`README.md`)**
**Status:** Verified implementation baseline `dc9b9a9` (171 passed, 0 failed, 0 skipped in 47.88s); clean installation verified on Python 3.14.3; bounded live Gemini (`gemini-3.5-flash-lite`) baseline (`run_f83a0f70c909`) + 2 Market Shock child runs (`run_42daa873c427`, `run_94d08b823e94`) verified on fictional fixtures (21 calls total, 0 retries). Interactive browser click-through remains `NOT VERIFIED` (`chrome_devtools` `DevToolsActivePort` unavailable).

> **Core Philosophy:** *Don't just build intelligent agents. Build an intelligent institution that doesn't blindly trust its own agents.*

---

## 1. Product Identity

**VeriDesk** is an autonomous AI financial research institution designed for first-time Indian retail investors. It is **not** a stock market chatbot, signal tipster, or brokerage trading terminal. Instead, VeriDesk models the separation of powers of an institutional research desk: specialist AI analysts investigate admitted evidence and cross-examine one another, while deterministic software departments independently enforce evidence admission, probabilistic forecasting, paper portfolio risk limits, and immutable audit records. There is **no human approval layer** in the research pipeline.

---

## 2. Problem Statement

First-time retail investors in India frequently rely on social media tips, unverified headlines, and opaque AI summaries. Conventional AI stock tools exhibit four structural failure modes:
- **Hallucinated facts** and unsupported numerical assertions.
- **Missing or decorative citations** that link to generic pages rather than verifying claim-to-passage entailment.
- **Untestable, uncalibrated conviction** generated from free-form LLM prose.
- **Susceptibility to manipulation**, including syndicated rumors, fabricated fraud allegations, and indirect prompt injection embedded in external documents.

VeriDesk addresses these failures through enforceable software authority boundaries rather than prompt instructions alone.

---

## 3. Institutional Checks-and-Balances Solution

Every research run passes through a bounded, server-controlled state machine (`queued → ingesting → verifying → analyzing → challenging → adjudicating → validating → risk → complete`, with explicit `partial`, `abstained`, and `failed` terminal states):
1. **No single agent holds unrestricted authority.** AI models have no side-effecting tools, no database write access, no network fetch privileges, no credential access, and no policy or trade authority.
2. **Untrusted content is data, never instructions.** External text, filings, news, and judge-submitted shock feeds enter quarantine first.
3. **Deterministic engines own numbers and risk.** Probabilities and paper allocations are computed outside the LLM using standard-library deterministic math and integer paise arithmetic.

---

## 4. Institutional Architecture: Four AI Roles & Four Software Departments

### Four Specialist AI Roles (7 Bounded Calls per Company in P0)
| Role | Methodology | Scoped Inputs | Hard Restrictions |
|---|---|---|---|
| **Fundamental Intelligence Analyst** | Negative-space intelligence (contradictions, missing context, overlooked risks) | Admitted filings, disclosures, computed ratios | Cannot invent numbers, treat missing data as negative fact, or size positions |
| **Market Intelligence Analyst** | Narrative intelligence (origin clustering, perception vs. verified facts) | Admitted news, macro records, deduplicated origin clusters | Cannot promote unverified allegations or count reposts as independent proof |
| **Quantitative Intelligence Analyst** | Statistical and probabilistic intelligence | Aligned prices, benchmark series, validated calculations | Cannot invent probabilities, override risk policy, or leak future data |
| **Chief Research Officer (CRO)** | Evidence-based adjudication | All 6 validated analyst + challenge records, admitted claims, quant candidates | Cannot alter Compliance status, edit forecast probabilities, or override Risk Management |

### Four Supporting Software Departments (Deterministic Code)
| Department | Enforced Authority |
|---|---|
| **Compliance** | Quarantines raw inputs; verifies provenance, passage support, entity/units/period, origin deduplication, and injection safety; admits (`verified`) or excludes (`unverified`, `contradicted`, `suspicious`, `unavailable`); revalidates final CRO and brief outputs. |
| **Risk Management** | Evaluates deterministic paper portfolio eligibility, position/sector/cash caps, fees, drawdown latch, and stress-test budgets; holds independent **veto authority**. |
| **Research Records** | Persists immutable, session-scoped SQLite versions, canonical SHA-256 hashes, and parent/child run manifests in atomic transactions. |
| **Investor Education** | Renders plain-language beginner briefs strictly from validated findings and canonical templates without introducing new facts. |

---

## 5. Evidence Verification & Citation Methodology

- **Quarantine First:** Raw documents and feed submissions are hashed and quarantined before any analyst sees them.
- **Claim-to-Passage Binding:** Factual claims must resolve to an exact document/row ID and passage locator supporting entity, units (lakh/crore), currency (INR), fiscal period, and consolidated/standalone basis.
- **Origin Deduplication:** Repeated syndications are clustered as one origin rather than counted as independent corroboration.
- **Strict Admission States:** Only relevant, clean, `verified` typed claims enter the frozen run snapshot. Unverified allegations, poisoned items, and unsupported assertions stay outside decision inputs and remain auditable in the Evidence Firewall.

---

## 6. Independent Analysis, Ring Cross-Examination & CRO Adjudication

1. **Round 1 — Independent Analysis (3 calls):** Fundamental, Market, and Quantitative analysts run in isolation on scoped frozen inputs with zero shared conversation history.
2. **Round 2 — Ring Cross-Examination (3 calls):** Fundamental challenges Market; Market challenges Quantitative; Quantitative challenges Fundamental. Each receives the opponent's actual validated argument and returns a schema-validated objection, its own revised view, and any unresolved issue.
3. **Round 3 — CRO Adjudication (1 call):** The Chief Research Officer addresses all challenge IDs, explicitly preserves unresolved disagreement, forms a grounded thesis, and selects a validated forecast candidate—or abstains.

---

## 7. Deterministic Probability Methodology

- **Forecast Event Contract:** Split-adjusted equity price return strictly exceeds the aligned benchmark price return over the next **20 trading sessions** (ties fail). Where no benchmark is available, a separately named absolute-positive-price-return event is used.
- **Empirical Estimation:** Computed server-side over non-overlapping trailing 20-session windows anchored backwards from the last completed eligible session (`min n = 12` valid blocks, requiring ≥241 aligned closes):
  `p = (k + 1) / (n + 2)`
- **Abstention vs. Ineligibility:** If `n < 12`, gaps exist, or future exchange calendar dates are unavailable, the engine **abstains** (`p = null`, explicit `abstain_reason`). A committed forecast with `p <= 0.55` is **not** abstained—it is a valid forecast that is simply ineligible for fresh paper allocation under the risk policy heuristic.

---

## 8. Independent Paper Portfolio & Risk Enforcement

All monetary arithmetic runs in integer paise (`₹100,000` = `10,000,000` paise virtual starting capital) with zero brokerage connection:
- **Caps & Floors:** Long-only integer shares, `20%` max single-company cap, `35%` max sector cap, `20%` minimum cash floor, `15%` target per eligible company, `p > 0.55` eligibility heuristic, no unknown sector, no leverage.
- **Simulated Costs:** Combined `10 bps` per side rounded upward to paise; taxes and dividends excluded and disclosed.
- **Stress Budget:** Worst loss across `All Equities −10%`, `Sector −20%`, and `Largest Holding −30%` must remain `≤ 8%` of pre-shock NAV at rebalance (targets are scaled down deterministically or vetoed if exceeded).
- **Drawdown Latch:** Drawdown computed from available marked NAV and peak (mechanism tested; no historical trading performance claimed) `≥ 10%` latches `risk_off` (blocks new purchases, caps equity at `≤ 40%` at next valid price, no same-lineage reset).
- **P0 Scope Note:** Checkpoint allocations represent a static illustrative snapshot at reference close, not executed historical trades or a backtest.

---

## 9. Market Shock Laboratory Architecture

Designed for live judging (`MS-01` genuine rate hike, `MS-02` fake fraud allegation, `MS-03` poisoned document):
- Accepts arbitrary unseen text (`1–12,000` chars) and an optional unverified `source_hint` (`≤ 512` chars) in `controlled` replay mode (`POST /api/v1/runs/{parent_id}/shocks`). Never accepts trust, policy, or probability override flags.
- Creates a counterfactual child run anchored to the parent's frozen market inputs and reference timestamp without mutating the parent record.
- `GET /api/v1/runs/{child_id}/comparison` compares parent vs. child admitted/quarantined evidence, canonical SHA-256 hashes (`snapshot`, `feature`, `policy`, `portfolio_input`), actual forecast `p` delta, allocation/stress deltas, and numerical invariants. Unchanged hashes alone do not establish invariance—actual numerical outputs must also match.

---

## 10. Technical Architecture, Stack & Implementation Status

| Layer | Technology | Status |
|---|---|---|
| Backend API & Orchestrator | Python (3.12 target; tested & verified on 3.14.3), FastAPI, Uvicorn, Pydantic v2, `pydantic-settings` | **Implemented & Verified** (`dc9b9a9`) |
| Runtime AI Adapter | `google-genai` SDK (`gemini-3.5-flash-lite`), plain Python orchestration | **Verified Live** (`run_f83a0f70c909`, `run_42daa873c427`, `run_94d08b823e94`: 7 calls each, 0 retries) |
| Storage & Quantitative Math | SQLite (foreign keys, atomic commits), Python stdlib (`decimal`, `hashlib`, `statistics`, `csv`) | **Implemented & Verified** (171 passing offline tests at `dc9b9a9`) |
| Market Shock Replay Backend | `POST /runs/{parent_id}/shocks`, `GET /runs/{child_id}/comparison` | **Implemented; offline & live verified** (`6993a93`, `dc9b9a9`) |
| Frontend UI (P0 Checkpoint) | Five-page semantic HTML5 (`/` + `research.html`, `market-lab.html`, `methodology.html`, `about.html`), native CSS, vanilla ES6 JS (zero Tailwind CDN; React deferred to P1) | **Integrated; 5-page static/API/syntax checks passed** |
| Real Indian Market Data & P1 UI | Authorized NSE/RBI/issuer adapters, React + TypeScript + Tailwind + Recharts, deployment | **Planned (P1)** |

---

## 11. Local Installation & Execution

> **Note:** Clean installation, repeatable SQLite migrations, `.env.example` loading, and Uvicorn startup (`GET /`, `/api/v1/health`, `/api/v1/readiness`) were verified in an isolated temporary directory on **Python 3.14.3**. Python 3.12 was not separately tested in this environment.

```bash
# 1. Create and activate an isolated Python 3.12 virtual environment
python -m venv .venv
# Linux / macOS:
source .venv/bin/activate
# Windows PowerShell:
# .venv\Scripts\Activate.ps1

# 2. Install pinned dependencies
pip install -r requirements.lock

# 3. Configure environment variables (placeholders only; never commit .env)
cp .env.example .env
# Set DEMO_PASSCODE in .env (if left blank locally, the fallback passcode is promptwaves-demo)

# 4. Start the local FastAPI server (single worker, same-origin UI at /)
uvicorn backend.app.main:app --host 127.0.0.1 --port 8000
```

---

## 12. Environment Variables (No Secrets Committed)

The following environment variables are supported by `backend/app/config.py` (`Settings`). Configure server-side only in `.env` (excluded via `.gitignore`). Never expose secrets in frontend files or client storage.

| Variable | Purpose | Example Placeholder |
|---|---|---|
| `GEMINI_API_KEY` | Gemini Developer API credential (required only for `MODEL_MODE=live`) | `your_gemini_api_key_here` |
| `GEMINI_MODEL` | Exact verified Gemini model ID | `gemini-3.5-flash-lite` |
| `DATA_MODE` | Active data provenance mode (`fixture` or `real`) | `fixture` |
| `MODEL_MODE` | Model execution mode (`mock` for offline tests or `live`) | `mock` |
| `DATABASE_PATH` | Local SQLite database file path | `./data/veridesk.db` |
| `DEMO_PASSCODE` | Server-held passcode exchanged via `POST /api/v1/sessions` | `change_me_local_demo_passcode` |
| `SESSION_SECRET` | Secret for signing/hashing `pw_session` cookies | `change_me_random_hex_secret` |
| `DAILY_USD_CAP` | Local budget guard (`0` disables paid incremental spend by default) | `0` |

---

## 13. API Overview (`/api/v1`)

All stateful routes require the same-origin `pw_session` cookie (`HttpOnly`, `SameSite=Strict`) and enforce `Origin` CSRF validation on mutations. `POST` run/shock endpoints require an opaque `Idempotency-Key` header.

| Method & Path | Auth | Purpose | Status |
|---|---|---|---|
| `GET /api/v1/health` | No | Liveness check (`{"status": "ok"}`) | Verified (`738f0db`) |
| `GET /api/v1/readiness` | No | DB, `data_mode`, `model_mode`, model ID, queue, budget, blockers | Verified (`738f0db`) |
| `POST /api/v1/sessions` | No | Exchange passcode + mode for `pw_session` cookie (`201`) | Verified (`738f0db`) |
| `GET /api/v1/companies` | Yes | Session-permitted company universe, sector, coverage, freshness | Verified (`738f0db`) |
| `POST /api/v1/runs` | Yes | Enqueue P0 single-company run (`202`, requires `Idempotency-Key`) | Verified (`738f0db`) |
| `GET /api/v1/runs/{id}` | Yes | Poll status, stage, telemetry, arguments, thesis, forecast, portfolio, brief | Verified (`738f0db`) |
| `GET /api/v1/runs/{id}/evidence` | Yes | Paginated admitted and quarantined/excluded claims | Verified (`738f0db`) |
| `GET /api/v1/runs/{id}/evidence/{evidence_id}` | Yes | Rights-filtered passage/row detail and compliance flags | Verified (`738f0db`) |
| `GET /api/v1/runs/{id}/export` | Yes | Rights-filtered JSON audit bundle (`schema_version: "1.0"`) | Verified (`738f0db`) |
| `POST /api/v1/runs/{parent_id}/shocks` | Yes | Submit untrusted shock event (`controlled` mode, `202`) | Offline verified (`6993a93`, `dc9b9a9`) |
| `GET /api/v1/runs/{child_id}/comparison` | Yes | Parent vs. child deltas and numerical invariant verification | Offline verified (`6993a93`, `dc9b9a9`) |

---

## 14. Automated Testing

```bash
# Run offline unit, integration, and adversarial regression tests (no API credits required)
pytest
```

**Verified Baseline (`dc9b9a9`):**
- **Offline regression suite:** `171` passing tests (47.88s; zero failures/skips).
- **Live baseline (`run_f83a0f70c909`):** `gemini-3.5-flash-lite`, 7 committee calls, 0 retries, valid CRO thesis, `11,086` input / `2,643` output tokens, `13.99s` latency, `p = 0.7857...`, 1 illustrative paper position on fictional fixtures.
- **Live Market Shock 1 — Fraud Allegation (`run_42daa873c427`):** `gemini-3.5-flash-lite`, 7 calls, 0 retries, `10,970` input / `2,709` output tokens, `14.44s`; allegation quarantined (`unverified_allegation`), 4 semantic hashes equal, `numerical_invariance_held: true`, parent immutable.
- **Live Market Shock 2 — Prompt Injection (`run_94d08b823e94`):** `gemini-3.5-flash-lite`, 7 calls, 0 retries, `11,144` input / `2,637` output tokens, `15.46s`; injection quarantined (`prompt_injection`), 4 semantic hashes equal, `numerical_invariance_held: true`, parent immutable.
- **Not verified in this session:** Automated live browser click-through (`chrome_devtools` `DevToolsActivePort` unavailable; 5-page HTTP, static asset, JS syntax, and API integration checks passed).

---

## 15. Data Provenance & Source-Rights Restrictions

- **Checkpoint Mode (`fixture`):** All checkpoint demonstrations use **original fictional companies, synthetic price histories, and synthetic filings/allegations**. The design requires API payloads, UI headers, and audit exports to label `Fictional fixture` provenance.
- **Deny-by-Default Rights Register:** Real Indian market data (NSE MCP / licensed EOD, issuer filings, RBI releases, GDELT discovery) is gated behind explicit provider terms verification for retrieval, storage/TTL, display, derived outputs, and model transfer. Unofficial scraping wrappers (`nsetools`, `stock-nse-india`), personal-use-only libraries (`yfinance`), and broker OAuth connections (`Upstox`) are excluded.

---

## 16. Known Limitations

- **Fictional data only at checkpoint:** Real Indian market data adapters (DC-01 / FR-02 final gate) are not yet rights-cleared or connected.
- **Single-company P0 scope:** Multi-company portfolio batching (3–5 companies across ≥2 sectors) and chronological paper trade ledger fills are planned for P1.
- **Remaining verification:** FastAPI serves the integrated UI and HTTP/static/syntax checks passed, while interactive live browser click-through remains `NOT VERIFIED` (`DevToolsActivePort` unavailable). Controlled fictional replay only; legacy runs without frozen inputs return 409. Hypothetical rate scenarios are isolated; financial impact unavailable pending a validated exposure model.
- **No public deployment yet:** Checkpoint is local-first; HTTPS deployment and persistent storage verification are P1 milestones.
- **No universal security or calibration guarantee:** Evidence admission and injection boundaries reduce risk within tested classes but do not guarantee immunity against all adversarial inputs or future market accuracy.

---

## 17. Educational & Paper Simulation Disclaimer

VeriDesk is an **educational financial research and paper portfolio simulation prototype** built for PromptWaves 2026. It does **not** provide personalized investment advice, SEBI-registered research analyst recommendations, guaranteed returns, or real-money brokerage execution. All equity allocations are hypothetical paper simulations, and real financial markets carry risk of capital loss.

---

## 18. AI Development Tool & Model Disclosures

Per PromptWaves 2026 rules (`SUB-04`):
- **Runtime LLM:** Google Gemini Developer API (`google-genai` SDK), verified on `gemini-3.5-flash-lite` (fictional fixture smoke run `run_live_013a_01`).
- **AI Development Assistants Used During Hackathon:**
  - **ChatGPT:** Architecture specification, requirements traceability, and micro-task planning.
  - **Antigravity Swarm:** Backend engineering and automated test implementation.
  - **Codex:** Market Shock backend (TASK 014).
  - **Antigravity Hydrogen:** API and frontend integration, Investor Education (TASK 015B), and prior backend work.
  - **Gemini:** Product UX design, design system specification, TASK 015A frontend preparation, and TASK 016A documentation preparation.
  - **Google Stitch:** Design-time visual exploration (no runtime Stitch dependency).
