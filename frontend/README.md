# VeriDesk Frontend Foundation (TASK 015A)

Production-ready, zero-framework static frontend prepared for **TASK 015B** integration into FastAPI (`backend/app/main.py`).

## Directory Structure

```text
frontend/
  index.html          # Semantic HTML5 shell preserving approved Stitch identity
  css/
    tokens.css        # 60-30-10 Midnight Black / Pure White / Lime Green tokens
    styles.css        # Native CSS layout, atmospheric hero, institutional modules
    responsive.css    # Desktop, tablet, mobile, and prefers-reduced-motion rules
  js/
    api.js            # Same-origin /api/v1 client + isolated TASK 014 shockAdapter
    state.js          # 11 UI states, abstention vs risk-veto, single-CTA dominance
    render.js         # Strictly XSS-safe DOM rendering (.textContent only)
    app.js            # Bootstrapping, session auth, polling, drawer, export
  assets/
    .gitkeep
  README.md
```

## Key Security & Architectural Guarantees

- **Zero Tailwind CDN or runtime frontend dependencies:** Pure semantic HTML5, native CSS custom properties, and ES modules (`<script type="module">`).
- **Zero fabricated data:** All prototype fixtures (`AURORA-IND`, `58%`, `₹10,00,000`, fake hashes, and design-preview state switchers) have been removed.
- **XSS-safe rendering (SEC-01):** All backend text is rendered via `.textContent` and `document.createElement()`. External source links require `^https://`.
- **Cookie-only auth:** Uses `credentials: 'same-origin'` with `POST /api/v1/sessions` (`pw_session` HttpOnly cookie). Never persists passcodes or secrets in `localStorage`.
- **Isolated TASK 014 boundary:** `shockAdapter.submitShock` and `shockAdapter.getComparison` are isolated in `js/api.js` and degrade cleanly to `"Shock comparison unavailable"` until TASK 014 routes are mounted.

## Integration Note for Codex (TASK 015B)

Mount this `frontend/` directory via FastAPI `StaticFiles(directory=..., html=True)` at `/` **after** registering `/api/v1/*` routes so same-origin relative API calls (`/api/v1/...`) and `SameSite=Strict` cookies work seamlessly without CORS configuration.
