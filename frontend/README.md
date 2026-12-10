# VeriDesk Multi-Page Frontend (TASK 024A)

Production-ready, zero-framework multi-page frontend for **VeriDesk** (`Intelligence, verified.`), refactored from the single-page engineering dashboard while preserving 100% of existing FastAPI `/api/v1/*` contracts and TASK 016C compatibility fixes.

## Directory Structure

```text
frontend/
  index.html            # Editorial Homepage (hero, 3 pillars, philosophy, 5-step flow)
  research.html         # Research Workspace (sidebar tabs, contextual progress, drawer, export)
  market-lab.html       # Market Shock Laboratory (baseline strip, untrusted event, comparison)
  methodology.html      # Institutional architecture + collapsed Technical Details
  about.html            # Mission, #data-sources, #research-policy, #limitations
  css/
    tokens.css          # 60-30-10 Midnight Black / Pure White / Lime Green + dual-font tokens
    base.css            # Reset, [hidden] !important fix, typography, buttons, forms, dialogs
    layout.css          # Shared sticky header, mobile nav, editorial layout, shared footer
    home.css            # Full-viewport atmospheric hero, light rays, pillars, workflow
    research.css        # Sidebar tabs, contextual progress, report, committee, evidence, portfolio
    market-lab.css      # Baseline strip, shock form, verdict cards, comparison & hashes
    responsive.css      # Tablet, mobile, drawer, and prefers-reduced-motion rules
  js/
    api.js              # Preserved same-origin /api/v1 client + shockAdapter
    state.js            # 11 UI states, TASK 016C backend stage map, human-readable labels
    shared.js           # Mobile nav, friendly "Access research" modal, URL param helpers
    render.js           # Strictly XSS-safe (.textContent only) Workspace & Market Lab renderers
    research.js         # Research Workspace controller (?run_id= restoration, polling, export)
    market-lab.js       # Market Shock Lab controller (?parent_id=&child_id= restoration)
  assets/
    .gitkeep
  README.md
```

## FastAPI Integration

Mount `frontend/` at `/` using FastAPI `StaticFiles(directory=..., html=True)` **after** registering `/api/v1/*` routes. Because all five pages are direct `.html` files (`index.html`, `research.html`, `market-lab.html`, `methodology.html`, `about.html`) with relative asset paths (`css/*`, `js/*`), direct navigation, browser refresh, and back/forward work natively without SPA rewrite rules.

## Security & State Guarantees

- **XSS-safe rendering (SEC-01):** All backend text is written via `.textContent` and `document.createElement()`. External citation URLs require `^https://`.
- **Cookie-only auth:** Uses `credentials: 'same-origin'` with `POST /api/v1/sessions` (`pw_session` HttpOnly cookie). Zero `localStorage` or `sessionStorage` usage.
- **Cross-page state:** Restores runs via non-sensitive URL query parameters (`?run_id=...`, `?parent_id=...&child_id=...`) and re-fetches authorized state from FastAPI without accidentally triggering new runs on navigation.
- **Empty banner fix:** `[hidden] { display: none !important; }` in `css/base.css` prevents `.banner { display: flex }` from overriding native `[hidden]`, and `renderBanner()` requires a non-empty actionable message.
