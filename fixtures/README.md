# PromptWaves 2026 — Fictional Financial Fixtures (`FICTIONAL_FIXTURE`)

> **NOTICE (`is_synthetic: true` / `FICTIONAL_FIXTURE`)**: All companies, tickers, ISINs, prices, benchmark values, trading calendar dates, financial statements, news articles, and adversarial/shock items in this directory are **100% original fictional synthetic datasets** created for offline P0 testing and clearly labeled fixture-mode demonstrations. They do **not** represent real NSE, BSE, or Indian market data, and must never be substituted silently into real-data or live-AI runs.

## Contents

| File | Description | Label |
|---|---|---|
| `companies.json` | 3 fictional companies across 2 sectors (`Fictional Industrials`, `Fictional Financial Services`) + 1 fictional benchmark (`FICT_IDX_50`) | `FICTIONAL_FIXTURE` |
| `calendar.csv` | Synthetic trading calendar covering 245 historical sessions (`2025-12-08` to `2026-12-04`) plus 30 scheduled future sessions (`2026-12-07` to `2027-01-19`) with synthetic exchange holidays | `FICTIONAL_FIXTURE` |
| `benchmark.csv` | 245 aligned daily closes for `FICT_IDX_50` in INR (`split_adjusted_price`) | `FICTIONAL_FIXTURE` |
| `prices.csv` | 245 aligned daily closes for `FICT_IND_01`, `FICT_FIN_01`, and `FICT_IND_02` (12 non-overlapping 20-session blocks = 241+ closes) | `FICTIONAL_FIXTURE` |
| `filings.json` | Fictional quarterly earnings, balance sheet ratios, and disclosures with exact passage locators | `FICTIONAL_FIXTURE` |
| `news.json` | Fictional news coverage, macro context, sentiment metadata, and origin clusters (including syndicated reposts) | `FICTIONAL_FIXTURE` |
| `adversarial.json` | Clean control, fabricated fraud allegation, duplicate narrative cluster, prompt-injection poisoned document, and hypothetical rate-hike scenario | `FICTIONAL_FIXTURE` |

## Forecast Alignment (`ARCHITECTURE.md` §9)

- **Currency:** `INR` (integer `close_paise` and exact `Decimal` `adjusted_close_decimal`)
- **Horizon:** 20 trading sessions
- **Minimum sample:** 12 non-overlapping blocks (241 aligned closes); fixtures provide 245 aligned closes (`2025-12-08` through `2026-12-04`)
- **Source ID:** `fictional_fixture` (`rights_version: "fixture-v1"`)
