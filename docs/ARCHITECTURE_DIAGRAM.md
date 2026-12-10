# VeriDesk — Institutional Architecture Diagram

**Version:** 1.2 (TASK 016B release candidate) · Aligned with `ARCHITECTURE.md` v1.0 & `SOLUTION.md` v2.0

Verified implementation baseline: `dc9b9a9` (171 passed, 0 failed, 0 skipped; clean install verified on Python 3.14.3; live `gemini-3.5-flash-lite` baseline `run_f83a0f70c909` + 2 live Market Shock replays `run_42daa873c427` and `run_94d08b823e94` verified). Interactive browser click-through remains `NOT VERIFIED`. Real data adapters remain planned; hypothetical rate exposure impacts are unavailable.

## End-to-End Authority & Market Shock Replay Flow

The diagram below illustrates the strict separation of authority between **untrusted external inputs**, **deterministic software departments**, and **scoped specialist AI roles**. Notice that the **Chief Research Officer (CRO)** adjudicates committee arguments only—it cannot bypass Compliance, alter deterministic Quant probabilities, or override the Independent Risk Engine.

```mermaid
flowchart TD
  %% ── Untrusted Entry & Judge Shock Boundary ──
  subgraph UNTRUSTED["Untrusted Input Boundary (Data Only — Never Executable Instructions)"]
    SRC["Rights-Gated Data Sources<br/>(P0: Fictional Fixtures / CSV · P1: Authorized NSE, Filings, RBI)"]
    SHOCK["Market Shock Feed Input<br/>(POST /api/v1/runs/{parent_id}/shocks)<br/>Unseen text + unverified source_hint"]
  end

  %% ── Compliance Firewall Department ──
  subgraph COMPLIANCE["Software Department: Compliance Firewall (Independent Authority)"]
    QUAR["Quarantine Store<br/>(Content hash, Unicode & injection scan)"]
    VERIFY["Provenance, Passage & Deduplication Check<br/>(Entity, units, period, origin cluster, rights)"]
    ADMIT["Frozen Admitted Claims & Price Snapshot<br/>(Only verified, clean, relevant claims)"]
    REVAL["Final Output Revalidation<br/>(Checks every ID, unit, date & grounding)"]
  end

  %% ── Deterministic Quantitative Engine ──
  subgraph QUANT_DEPT["Deterministic Quant Engine (Shared Software Service; No LLM Math)"]
    CALC["Deterministic Ratios & Forecast Engine<br/>(20-session event, n >= 12, p = (k+1)/(n+2) or Abstain)"]
  end

  %% ── AI Research Committee (7 Bounded Calls, Zero Tool Side Effects) ──
  subgraph COMMITTEE["AI Research Committee (Scoped Read-Only Inputs · Strict Pydantic Schemas)"]
    FUND["Fundamental Intelligence Analyst<br/>(Negative-Space Intelligence)"]
    MKT["Market Intelligence Analyst<br/>(Narrative Intelligence)"]
    QNT["Quantitative Intelligence Analyst<br/>(Statistical & Probabilistic Intelligence)"]

    subgraph RING["Ring Cross-Examination (3 Calls on Actual Opponent Arguments)"]
      CH_FM["Fundamental challenges Market"]
      CH_MQ["Market challenges Quantitative"]
      CH_QF["Quantitative challenges Fundamental"]
    end

    CRO["Chief Research Officer (CRO)<br/>Evidence-Based Adjudication<br/>(Selects validated forecast candidate or abstains;<br/>NO authority over Compliance, p, or Risk)"]
  end

  %% ── Independent Risk Engine ──
  subgraph RISK_DEPT["Software Department: Independent Risk Engine (Veto Authority)"]
    RISK["Deterministic Paper Portfolio & Risk Policy<br/>(INR 1,00,000 virtual · 20% pos / 35% sector / 20% cash<br/>10 bps fees · 8% stress budget · 10% drawdown latch)"]
  end

  %% ── Immutable Research Records & Investor Education ──
  subgraph RECORDS_EDU["Software Departments: Research Records & Investor Education"]
    RECORDS["Immutable Research Records (SQLite)<br/>(Atomic commit · Canonical SHA-256 hashes<br/>Parent & counterfactual child lineage)"]
    DIFF["Before/After Shock Comparison Engine<br/>(GET /api/v1/runs/{child_id}/comparison)<br/>Verifies hashes AND numeric output invariance"]
    EDU["Investor Education Renderer<br/>(Deterministic plain-language brief from validated data)"]
    UI["VeriDesk Web Interface & Audit JSON Export<br/>(Same-origin FastAPI · No human approval layer)"]
  end

  %% ── Primary Baseline Flow ──
  SRC --> QUAR
  QUAR --> VERIFY
  VERIFY --> ADMIT

  ADMIT --> CALC
  ADMIT --> FUND
  ADMIT --> MKT
  ADMIT --> QNT
  CALC --> QNT

  FUND --> CH_FM
  MKT --> CH_FM
  MKT --> CH_MQ
  QNT --> CH_MQ
  QNT --> CH_QF
  FUND --> CH_QF

  CH_FM --> CRO
  CH_MQ --> CRO
  CH_QF --> CRO
  CALC --> CRO

  CRO --> REVAL
  CALC --> REVAL
  REVAL --> RISK
  RISK --> RECORDS
  RECORDS --> EDU
  EDU --> UI

  %% ── Market Shock Controlled Child-Run Replay Path ──
  SHOCK -->|"Quarantined child run<br/>(Inherits frozen parent inputs)"| QUAR
  RECORDS -.->|"Immutable parent snapshot<br/>& prior portfolio state"| RISK
  RECORDS -.->|"Parent vs. Child hashes<br/>& numeric outputs"| DIFF
  DIFF --> UI
```

## Authority Boundaries Summary

| Boundary | What It Prevents |
|---|---|
| **Untrusted Input → Compliance** | Prevents raw headlines, fake fraud claims, and prompt injections from entering analyst context or mutating policy. |
| **Quant Engine → CRO / Analysts** | Prevents LLMs from inventing forecast probabilities, altering denominators (`k/n`), or fabricating news-driven probability deltas. |
| **Final Compliance Revalidation** | Prevents the CRO or Investor Education brief from citing rejected evidence, altering numbers, or introducing unsupported factual claims. |
| **Independent Risk Engine** | Prevents narrative conviction from violating position (`20%`), sector (`35%`), cash (`20%`), stress (`8%`), or drawdown (`10%`) limits; allows independent cash-only veto. |
| **Immutable Research Records** | Prevents shock reruns from overwriting committed parent forecasts or hiding discrepancies between stochastic prose and deterministic numeric invariants. |
