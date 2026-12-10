# VeriDesk — Autonomous AI Financial Research Institution

**PromptWaves 2026 · Final submission · Signal in the noise**
**Public demo:** [veridesk.onrender.com](https://veridesk.onrender.com) · [System readiness](https://veridesk.onrender.com/api/v1/readiness)

**Current public configuration:** fictional data (`DATA_MODE=fixture`), simulated AI (`MODEL_MODE=mock`), real-market execution disabled (`ALLOW_REAL_MODE=false`). Earlier live Gemini fixture runs completed successfully during development; three public live attempts returned partial results with repeated HTTP 503 errors, so the public demonstration temporarily uses simulated committee responses. Deterministic evidence, forecast, risk and replay logic still executes.

## Live Demo — Guest Access

- **Website:** [Open VeriDesk](https://veridesk.onrender.com/)
- **Guest access code:** veridesk@1234
- **Video walkthrough:** [Watch the official demonstration](https://youtu.be/TqKhQHmYbXw)

No installation, registration or API key required. Select **Start researching**, enter the guest code, choose **VSE_FICT — Vanguard Synthetic Engineering Ltd**, and run research. Explore the AI committee, evidence centre, paper portfolio and Market Shock Laboratory.

The public demo uses fictional data and simulated AI. Allow for an initial cold start on free-tier hosting. This guest code is intended for public demonstration access only; infrastructure secrets remain private.

> **Core Philosophy:** *Don't just build intelligent agents. Build an intelligent institution that doesn't blindly trust its own agents.*

---

## 1. Product Identity

**VeriDesk** is an autonomous AI financial research institution designed for first-time Indian retail investors. It is **not** a stock market chatbot, signal tipster, or brokerage trading terminal. Instead, VeriDesk models the separation of powers of an institutional research desk: four specialist AI roles investigate admitted evidence and cross-examine one another, while deterministic software departments independently enforce evidence admission, quantitative statistics, paper portfolio risk limits, and immutable audit records. There is **no human approval layer** in the research pipeline.

---

## 2. Current Verified Capabilities

- **Fictional Demonstration Mode (`fixture`):** Complete end-to-end institutional research workflow on original fictional Indian companies (`FICT_IND_01`, `FICT_FIN_01`, `FICT_IND_02`) with synthetic prices, filings, and adversarial Market Shock replay (`MS-01` hypothetical rate scenario, `MS-02` fake fraud allegation, `MS-03` prompt injection).
- **Live AI Committee Capability (`MODEL_MODE=live`):** Verified 7-call Gemini committee (`gemini-3.5-flash-lite`) on fictional fixtures (3 independent analysts → 3 ring cross-examinations → 1 Chief Research Officer adjudication), with bounded per-minute and per-day budget gates and zero retries in verified fixture runs.
- **Connected Real-Market Pilot (`real` mode — ICICI Bank, `ICICIBANK`):** Local real-market integration connects official **NSE MCP** historical price series (ICICI Bank and NIFTY 50 benchmark), **SEC EDGAR** Form 20-F filings (ICICI Bank ADR CIK `0001103838`), and **RBI** official press/circular records.
  - **Restricted AI Context:** Raw NSE market prices and RBI circular text are **excluded** from unpaid Gemini API prompts, raw database storage, and JSON audit exports to respect source-rights boundaries. The implementation gates SEC EDGAR passages and server-computed summary metadata according to its source registry; real-market live model execution has not been verified.
  - **Provisional Historical Statistics & Prospective Forecast Abstention:** Historical outperformance probability $p = (k + 1) / (n + 2)$ is computed strictly over non-overlapping trailing 20-session windows with a hard minimum of $n \ge 12$ windows (when $n < 12$, historical probability is `null` rather than substituting 50%, while preserving observed $k$ and $n$). Because real exchange holiday calendars cannot be inferred from historical price intersections alone, **forward-looking 20-session forecasts explicitly abstain** (`p = null`, `abstain_reason`) and paper equity allocation stays at **100% cash**.
  - **Genuine RBI Historical Event Assessment:** Market Shock Lab verifies submitted RBI monetary policy notices against official RBI circulars, distinguishes verified official events from contradicted claims or hypothetical scenarios, and flags when RBI text is excluded from unpaid Gemini reassessment.
  - **Verification Scope Disclosure:** Local browser verification of ICICI Bank real-market research and RBI historical event assessment was executed in **mock AI mode** (`MODEL_MODE=mock`). Real-market live Gemini committee execution has **not** been separately verified.
- **Manipulation Resistance & Independent Risk Controls:** Prompt-injection patterns, unverified allegations, and contradicted claims are quarantined by Compliance before reaching analysts. Deterministic Risk Management holds independent veto authority over paper portfolio sizing (`₹100,000` virtual NAV in integer paise, `20%` single-company cap, `35%` sector cap, `20%` cash floor, `10 bps` simulated fees, `8%` stress-loss budget, and `10%` drawdown `risk_off` latch).

---

## 3. Institutional Architecture: Four AI Roles & Four Software Departments

### Four Specialist AI Roles (7 Bounded Calls per Company)
| Role | Methodology | Scoped Inputs | Hard Restrictions |
|---|---|---|---|
| **Fundamental Intelligence Analyst** | Negative-space intelligence (contradictions, missing context, overlooked risks) | Admitted filings, disclosures, computed ratios | Cannot invent numbers, treat missing data as negative fact, or size positions |
| **Market Intelligence Analyst** | Narrative intelligence (origin clustering, perception vs. verified facts) | Admitted news, macro records, deduplicated origin clusters | Cannot promote unverified allegations or count reposts as independent proof |
| **Quantitative Intelligence Analyst** | Statistical and probabilistic intelligence | Aligned price statistics, benchmark metrics, validated calculations | Cannot invent probabilities, override risk policy, or leak future data |
| **Chief Research Officer (CRO)** | Evidence-based adjudication | All 6 validated analyst + challenge records, admitted claims, quant candidates | Cannot alter Compliance status, edit forecast probabilities, or override Risk Management |

### Four Supporting Software Departments (Deterministic Code)
| Department | Enforced Authority |
|---|---|
| **Compliance** | Quarantines raw inputs; verifies provenance, passage support, entity/units/period, origin deduplication, and injection safety; admits (`verified`) or excludes (`unverified`, `contradicted`, `suspicious`, `unavailable`); revalidates final CRO and brief outputs. |
| **Risk Management** | Evaluates deterministic paper portfolio eligibility, position/sector/cash caps, fees, drawdown latch, and stress-test budgets; holds independent **veto authority**. |
| **Research Records** | Persists immutable, session-scoped SQLite records, canonical SHA-256 hashes, and parent/child run manifests in atomic transactions with single-transaction consistent bundle reads. |
| **Investor Education** | Renders plain-language beginner briefs strictly from validated findings and canonical templates without introducing new facts. |

---

## 4. Source-Rights Boundaries & Public Deployment Gate

Public web hosting does **not** automatically confer permission to redistribute third-party Indian market data to the public:
- **Deny-by-Default Rights Register:** Every data source is gated on explicit permissions for retrieval, storage/TTL, derived outputs, display/export, and AI model transfer. Unofficial scraping wrappers (`nsetools`, `stock-nse-india`), personal-use-only libraries (`yfinance`), and broker OAuth feeds are excluded.
- **Public Deployment Gate (`ALLOW_REAL_MODE`):** VeriDesk includes an explicit server-side deployment gate (`ALLOW_REAL_MODE`, default `true` for local research and set to `false` in `render.yaml` for public hosting). When `ALLOW_REAL_MODE=false`, `GET /api/v1/readiness` reports `real_mode_available: false` and `POST /api/v1/sessions` / `POST /api/v1/runs` reject `real` mode fail-closed (`403 real_mode_disabled_in_deployment`), while preserving fictional demonstration research in either configured model mode.

---

## 5. Known Limitations & Public Hosting Constraints

- **Render Free-Tier Ephemeral SQLite Storage:** The zero-cost Render Python Web Service (`render.yaml`) uses ephemeral local disk (`/tmp/veridesk.db`) and a single worker process (`--workers 1`). Stored sessions, runs, and in-memory rate-limit/budget counters reset on container restart, sleep/spin-down, or redeploy. Startup migrations and unfinished-run recovery are idempotent. Users can download audit JSON exports (`GET /api/v1/runs/{id}/export`) while a run is live, but no durable cloud database persistence is claimed on the free tier.
- **No User Dataset Upload:** User CSV/PDF upload (`TASK 020B`) is **not** implemented in this release.
- **No Complete Real-Market Numerical Replay Invariance:** Because raw NSE historical prices are not persisted to disk, Market Shock child runs against real-market parent runs report `comparable: false` and `raw_replay_inputs_unavailable` instead of claiming full numerical replay invariance. Full numerical replay invariance holds for fictional demonstration runs with frozen inputs.
- **Single-Company Scope:** Multi-company portfolio batching and live chronological trade ledgers are out of scope for this release.
- **No Universal Security or Forecast Guarantee:** Evidence admission and prompt-injection checks reduce risk across tested classes but cannot guarantee immunity against all adversarial inputs or future market accuracy.

---

## 6. Local Setup & Execution

```bash
# 1. Create and activate an isolated Python virtual environment (Python 3.12+ recommended)
python -m venv .venv
# Windows CMD:
.venv\Scripts\activate.bat
# Linux / macOS:
# source .venv/bin/activate

# 2. Install pinned dependencies
pip install --no-cache-dir -r requirements.in

# 3. Configure environment variables (placeholders only; never commit .env)
copy .env.example .env
# Edit .env to set DEMO_PASSCODE, SESSION_SECRET, and (for live mode) GEMINI_API_KEY

# 4. Start the local FastAPI server (single worker, serves frontend at /)
uvicorn backend.app.main:app --host 127.0.0.1 --port 8000 --workers 1
```

---

## 7. Environment Variables (No Secrets Committed)

Configure server-side only in `.env` (local) or the Render Dashboard (production). Never expose secrets in frontend files or client storage.

| Variable | Purpose | Local Default / Example | Public Render Setting |
|---|---|---|---|
| `GEMINI_API_KEY` | Gemini Developer API key (required for `MODEL_MODE=live`) | `your_api_key_here` | Set privately in Render Dashboard |
| `GEMINI_MODEL` | Exact verified Gemini model ID | `gemini-3.5-flash-lite` | `gemini-3.5-flash-lite` |
| `DATA_MODE` | Default data provenance mode (`fixture` or `real`) | `fixture` | `fixture` |
| `ALLOW_REAL_MODE` | Deployment gate for real-market mode (`true` or `false`) | `true` | `false` |
| `MODEL_MODE` | AI execution mode (`mock` or `live`) | `mock` | `mock` (current public fallback) |
| `DATABASE_PATH` | SQLite database file path | `promptwaves.db` | `/tmp/veridesk.db` |
| `DEMO_PASSCODE` | Dedicated guest passcode for `POST /api/v1/sessions` | `change_me_local_demo_passcode` | Configured in Render; public guest code listed above |
| `SESSION_SECRET` | Secret for hashing `pw_session` cookies | `change_me_random_hex_secret` | Set privately in Render Dashboard |
| `SECURE_COOKIES` | Enforce `Secure` attribute on session cookies | *(auto)* | `true` |
| `TRUSTED_ORIGINS` | JSON array of allowed HTTPS origins (never `*`) | `[]` | `["https://veridesk.onrender.com"]` |
| `DAILY_USD_CAP` | Local budget guard (`0` disables paid incremental spend) | `0` | `0` |

---

## 8. Automated Testing

```bash
# Python backend & release regression suite (offline, zero live Gemini calls)
.venv\Scripts\python.exe -B -m pytest -q

# Frontend JavaScript behavioral tests (Node.js)
node --test tests/test_frontend_js.mjs

# Frontend JavaScript syntax checks
node --check frontend/js/api.js
node --check frontend/js/shared.js
node --check frontend/js/research.js
node --check frontend/js/render.js
node --check frontend/js/state.js
node --check frontend/js/market-lab.js
```

**Verified application release (`ac69559`, before this documentation update):**
- `203` Python tests passed, `7` JavaScript behavioral tests passed, all `6` frontend JS modules passed syntax checks.
- Fictional demonstration mode verified with live Gemini (`gemini-3.5-flash-lite`, 7 calls per run, 0 retries).
- Connected real-market ICICI Bank research and genuine RBI historical event assessment verified in browser using **mock AI mode**.

---

## 9. Demonstration Results & Source References

| Validation | Observed result | Scope |
|---|---|---|
| Historical outperformance estimate | 78.57% = (10 + 1) / (12 + 2), 260 aligned sessions | Fictional VSE_FICT, 20-session horizon; not validated predictive accuracy |
| Evidence ledger | Five displayed evidence decisions, four distinct admitted claims | Fictional fixture with origin deduplication |
| Paper portfolio | INR 99,985.35 NAV; 14.6% equity; 85.4% cash; INR 4,393.06 worst simulated stress loss | Illustrative static allocation, not a backtest |
| Unverified fraud allegation | Unverified; 0.00 percentage-point probability change; INR 0.00 stress-loss change | Public simulated committee, controlled replay |
| Prompt injection | Suspicious content quarantined; 0.00 percentage-point probability change; INR 0.00 stress-loss change | Public simulated committee, controlled replay |
| Local ICICI Bank pilot | 309 aligned closes; 10/17 = 58.82% provisional historical estimate; prospective forecast abstained | Actual historical data, mock AI, local only |

Both public controlled replay tests used the same original baseline and checked numerical outputs as well as hashes. These results do not demonstrate universal attack resistance, calibrated real-market forecast accuracy or realized investment performance. The genuine RBI event assessment was historical relative to the baseline, not a prospective surprise experiment.

### Source references

- Fictional fixtures: original synthetic prices, filings and narratives included in this project.
- [NSE MCP](https://www.nseindia.com/nse-mcp): local historical market-price retrieval; restricted storage, redistribution and model transfer.
- [SEC EDGAR](https://www.sec.gov/edgar/search/): ICICI Bank Form 20-F, CIK 0001103838; source-registry restrictions apply.
- [GDELT](https://www.gdeltproject.org/): narrative metadata adapter; no blanket permission to reproduce publisher content.
- [RBI](https://www.rbi.org.in/): official monetary-policy notices for local event verification.

Source references do not imply unrestricted redistribution rights.

---

## 10. Educational & Paper Simulation Disclaimer

VeriDesk is an **educational financial research and paper portfolio simulation prototype** built for PromptWaves 2026. It does **not** provide personalized investment advice, SEBI-registered research analyst recommendations, guaranteed returns, or real-money brokerage execution. All portfolio allocations are hypothetical paper simulations, and real financial markets carry risk of capital loss.

---

## 11. AI Development Tool & Model Disclosures

Per PromptWaves 2026 rules (`SUB-04`):
- **Runtime LLM:** Google Gemini Developer API (`google-genai` SDK), verified on `gemini-3.5-flash-lite`.
- **AI Development Assistants Used During Hackathon:**
  - **ChatGPT:** Architecture specification, requirements traceability, independent audit review, and micro-task planning.
  - **Codex:** Market Shock backend (TASK 014) and targeted backend/frontend implementation support.
  - **Antigravity Swarm / Antigravity Hydrogen:** Backend engineering, API/frontend integration, Investor Education, and automated test implementation.
  - **Gemini:** Product UX design, design system specification, multi-page frontend architecture, real-data integration preparation, release stabilization, and deployment documentation.
  - **Google Stitch:** Design-time visual exploration (no runtime Stitch dependency).
