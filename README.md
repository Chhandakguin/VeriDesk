# VeriDesk

**Intelligence, verified.** VeriDesk is an educational financial research and paper simulation prototype for PromptWaves 2026.

**V2 demo:** [veridesk-pitch-2026.onrender.com](https://veridesk-pitch-2026.onrender.com/) · [System readiness](https://veridesk-pitch-2026.onrender.com/api/v1/readiness)
**Preserved V1 demo:** [veridesk.onrender.com](https://veridesk.onrender.com/) · [Historical V1 video walkthrough](https://youtu.be/TqKhQHmYbXw)

The V2 public service offers three paths:

1. **Verify a financial claim.** Start a passcode-free guest session and check a claim against admitted evidence in offline mode. Missing support returns **Unverified**. Suspicious instructions are flagged separately.
2. **Inspect real bank filings.** Explore 17 reconciled FY2026 Form 20-F facts from ICICI Bank and HDFC Bank. Each verified row carries the SEC accession, acceptance time, accounting basis, currency, period, table and row locator, and permitted excerpt. ICICI shareholders’ equity remains explicitly unverified.
3. **Explore research and risk.** Run a fictional company through the research committee, walk-forward calibration, a ₹100,000 paper portfolio and a controlled Market Shock replay. These results use **synthetic fixture data**, not real-market forecasts or investments.

The public service currently reports `DATA_MODE=fixture`, `MODEL_MODE=mock`, `real_mode_available=false`, `capabilities.ai=false`, `filings=true` and `claims=true`. Its bank facts come from hash-pinned local JSON snapshots; the public runtime does not fetch SEC filings. Real equity prices and real financial-data AI transfer remain blocked by source rights. Earlier Gemini and Groq feasibility probes do not mean public live AI is enabled.

## API and security

- `GET /api/v1/readiness` reports separate filing, claim, AI, forecast and backtest capabilities. Forecast and backtest scope is fictional fixtures only.
- `POST /api/v1/sessions` accepts `{"guest":true,"mode":"fixture"}` and sets a session-scoped `HttpOnly; Secure; SameSite=Strict` cookie. Legacy passcode sessions remain supported.
- `GET /api/v1/filings` lists the two admitted filing snapshots for an authenticated session.
- `POST /api/v1/claims/verify` with an `Idempotency-Key` verifies a claim; `GET /api/v1/claims/verify/{verification_id}` is scoped to its owning session.
- Run, evidence, comparison and export endpoints recheck current source rights. Display and export are separate permissions. Arbitrary URL fetching is disabled in the public service.

Production uses the isolated [V2 Render blueprint](deploy/render.v2.yaml). The root `render.yaml` and V1 service remain separate. Render's free tier uses ephemeral SQLite storage, so sessions and runs may disappear after restart or redeploy; public run IDs are not durable records.

## Local development

Use Python 3.12+ and Node.js. Create an isolated environment and install pinned dependencies:

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.lock
```

Set secrets in an ignored local `.env` or deployment dashboard. Never commit credentials. For local fixture/mock operation, configure a dedicated `SESSION_SECRET`. Production V2 requires a distinct `V2_SESSION_SECRET` that does not reuse the V1 secret. Then start:

```powershell
.\.venv\Scripts\python.exe -m uvicorn backend.app.main:app --host 127.0.0.1 --port 8000 --workers 1
```

Run the offline regression suites:

```powershell
.\.venv\Scripts\python.exe -B -m pytest -q --basetemp .venv/pytest-local
node --test tests/test_frontend_js.mjs
```

The M6-0A local regression passed **251 non-browser Python, 11 JavaScript and 6 Playwright tests**. The first Playwright run, concurrent with Python, had one button-readiness timeout; that test passed alone and all six passed on a sequential rerun. Browser tests use local fixtures and require Chrome or Edge. Validate the deployed service separately after each release.

## Rights, limitations and release status

The two bank filings are sourced from [SEC EDGAR](https://www.sec.gov/edgar/search/) and exposed as limited financial facts and permitted short excerpts with attribution. Original filing hashes and SEC acceptance timestamps are recorded in the snapshot manifest. The rights register controls retrieval, storage, excerpts, derived data, display, export and AI transfer independently. Public availability of a filing does not grant permission to transfer it to an AI provider or redistribute unrelated third-party content. Historical V1 local work also referenced NSE MCP, GDELT and RBI sources; those references do not grant V2 public redistribution or AI-transfer rights.

On 16 December 2026, production checks confirmed readiness, all 17 filing values, offline claim verification, session isolation and all three functional Playwright journeys at desktop and two mobile widths. That browser validation recorded unauthenticated `/api/v1/companies` 401 console errors before guest sign-in. A local fix is pending deployment; the production `/api/v1/sessions/current` endpoint still returned 404 when checked for this README review. See the private production validation record for exact evidence.

VeriDesk does **not** provide personalized investment advice, SEBI-registered recommendations, guaranteed returns or brokerage execution. All portfolio allocations are hypothetical. Hindi and Bengali UI translations remain provisional until human review. Live 7+1 committee capture and genuine replay, broader company coverage, public market-price rights, external research and commercial validation, organizer clarification, and a new three-minute demo remain outstanding requirements.

Real markets carry risk of capital loss. User CSV/PDF upload, multi-company portfolio batching and live trade ledgers are not implemented. Real-market Market Shock runs cannot claim complete numerical replay invariance without frozen raw price inputs; the public service disables real mode. Evidence and prompt-injection checks do not guarantee resistance to every attack or future forecast accuracy. Historical V1 live Gemini fixture runs succeeded, but three earlier public live attempts ended partially after repeated HTTP 503 responses; those results do not establish a live V2 runtime.

This repository remains private. A public source release needs contributor and license review and a root `LICENSE`/`NOTICE` decision.

## AI development disclosure

For the PromptWaves 2026 AI-use disclosure (`SUB-04`), the project used these development tools:

- **ChatGPT:** architecture, requirements traceability, planning and independent review.
- **Codex:** backend implementation support, security review and production validation.
- **Antigravity Swarm / Antigravity Hydrogen:** backend engineering, API/frontend integration, Investor Education and automated tests.
- **Gemini:** product UX, design system, multi-page frontend planning and release documentation.
- **Google Stitch:** design-time visual exploration; no runtime Stitch dependency.

Historical V1 live fixture tests used the Google Gemini Developer API (`google-genai` SDK, `gemini-3.5-flash-lite`). Gemini and Groq were also tested with bounded synthetic inputs during V2 feasibility work. Public V2 runtime currently uses deterministic verification and simulated committee responses (`MODEL_MODE=mock`); it does not call those providers for public claims or runs.
