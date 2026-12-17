/**
 * VeriDesk Frontend State Store (TASK 024A.1)
 *
 * Preserves all 11 canonical UI states, exact TASK 016C backend stage mapping,
 * abstention vs. risk-veto separation, backend duration extraction, challenge
 * record extraction, and human-readable status/reason formatting.
 */

export const PROGRESS_STEPS = [
  { key: 'preparing', label: 'Loading facts & company' },
  { key: 'verifying', label: 'Checking official sources' },
  { key: 'statistics', label: 'Reviewing past track record' },
  { key: 'analyzing', label: '3 analysts reviewing' },
  { key: 'challenging', label: 'Analysts checking each other' },
  { key: 'adjudicating', label: 'Writing clear summary' },
  { key: 'risk', label: 'Checking risk safety limits' },
  { key: 'finalizing', label: 'Finishing report' },
];

/**
 * Preserves every backend stage identifier from TASK 016C and maps it to the
 * corresponding 0-based index in PROGRESS_STEPS.
 */
const BACKEND_STAGE_MAP = {
  queued: 0,
  ingesting: 0,
  compliance: 1,
  verifying: 1,
  quant: 2,
  analyzing: 3,
  committee_initial: 3,
  challenging: 4,
  committee_challenge: 4,
  adjudicating: 5,
  judge: 5,
  risk: 6,
  validating: 7,
  records: 7,
  education: 7,
  complete: 7,
  completed: 7,
};

export function mapBackendStageToIndex(stage) {
  const key = String(stage || '').toLowerCase();
  if (Object.prototype.hasOwnProperty.call(BACKEND_STAGE_MAP, key)) {
    return BACKEND_STAGE_MAP[key];
  }
  return -1;
}

export function formatStageLabel(stage) {
  const idx = mapBackendStageToIndex(stage);
  if (idx >= 0 && PROGRESS_STEPS[idx]) {
    return PROGRESS_STEPS[idx].label;
  }
  return 'In progress';
}

export function formatRunStatusLabel(status) {
  const key = String(status || '').toLowerCase();
  const labels = {
    initial_empty: 'Ready to begin',
    ready: 'Ready',
    queued: 'Queued',
    running: 'In progress',
    complete: 'Completed',
    completed: 'Completed',
    partial: 'Partially completed',
    abstained: 'Forecast abstained',
    risk_vetoed: 'Allocation restricted by risk engine',
    failed: 'Could not complete',
    shock_comparison_completed: 'Comparison ready',
    shock_comparison_unavailable: 'Comparison unavailable',
  };
  return labels[key] || 'In progress';
}

export function formatRiskStateLabel(riskState, vetoed = false) {
  const key = String(riskState || '').toLowerCase();
  const labels = {
    normal: 'Within policy limits',
    veto: 'Allocation vetoed',
    vetoed: 'Allocation vetoed',
    risk_off: 'Risk-off protection active',
    risk_off_drawdown_latch: 'Drawdown protection active',
  };
  if (labels[key]) return labels[key];
  return vetoed ? 'Allocation restricted' : 'Within policy limits';
}

export function formatEvidenceStatusLabel(status) {
  const key = String(status || '').toLowerCase();
  const labels = {
    verified: 'Verified',
    admitted: 'Admitted',
    unverified: 'Unverified allegation',
    quarantined: 'Quarantined',
    excluded: 'Excluded',
    suspicious: 'Suspicious content',
    contradicted: 'Contradicted',
    rejected: 'Rejected',
    insufficient: 'Insufficient support',
    hypothetical: 'Hypothetical scenario',
  };
  return labels[key] || (status ? String(status) : 'Unclassified');
}

/**
 * Formats technical snake_case reason codes into readable human-facing sentences
 * while callers retain exact technical codes inside expandable audit details.
 */
export function formatReasonCode(raw) {
  if (raw === null || raw === undefined) return '';
  const text = String(raw).trim();
  if (!text) return '';

  const known = {
    unverified_external_allegation: 'Unverified external allegation excluded from admitted evidence.',
    future_nse_trading_calendar_unverified: 'Forward forecast unavailable: future NSE exchange trading calendar is unverified.',
    undefined_abstained_forecast: 'Probability delta undefined because the prospective forecast is abstained.',
    verified_rbi_official_circular: 'Verified against official Reserve Bank of India (RBI) circular.',
    rbi_excluded_from_unpaid_ai_transfer: 'RBI circular text excluded from unpaid Gemini transfer (AI committee not reassessed).',
    historical_event_assessment: 'Historical event assessment (RBI circular date is on or before the baseline cutoff).',
    post_cutoff_intervention: 'Valid post-cutoff intervention replay (RBI circular date is after the baseline cutoff).',
    unavailable_no_validated_exposure_model: 'Quantitative NIM/rupee impact unavailable without a validated balance-sheet exposure model.',
    verified_sec_edgar_form_20f: 'Verified against official SEC EDGAR Form 20-F filing.',
    verified_gdelt_metadata_summary: 'Verified GDELT 2.0 narrative metadata summary (no article scraping).',
    rbi_official_verification_failed: 'Official RBI circular verification failed; submission quarantined.',
    submitted_text_contradicts_official_rbi_circular: 'Submitted text contradicts the official Reserve Bank of India (RBI) circular and was rejected.',
    submitted_text_lacks_verifiable_rbi_policy_facts: 'Submitted text could not be verified against official RBI policy facts and remains unverified.',
    raw_replay_inputs_unavailable: 'Full numerical replay invariance is unavailable because raw NSE prices are not retained (ephemeral-only rights).',
    insufficient_historical_sample: 'Historical probability unavailable: fewer than 12 valid non-overlapping 20-session windows.',
    unavailable_for_as_of_cutoff: 'Source filing unavailable on or before the requested historical as-of cutoff.',
    restricted_context_ai_research: 'Restricted AI research context (rights-cleared filings/metadata only; NSE & RBI excluded).',
    deterministic_only: 'Deterministic local analysis only (AI committee skipped).',
    unverified_allegation: 'Unverified allegation excluded from admitted evidence.',
    unverified_submitted_text: 'Submitted text could not be independently verified and was excluded.',
    excluded_unverified: 'Unverified submission was excluded by Compliance.',
    prompt_injection_detected: 'Potential prompt-injection pattern detected and quarantined.',
    injection_signal_detected: 'Suspicious instruction-like text detected and quarantined.',
    duplicate_origin_cluster: 'Repeated narrative from the same origin cluster was deduplicated.',
    hypothetical_scenario_excluded: 'Recognized as a hypothetical scenario; excluded from verified claims.',
    no_macro_exposure_model: 'No validated macro exposure model exists; quantitative impact is unavailable.',
    numerical_invariance_held: 'Deterministic forecast and risk outputs matched the baseline exactly.',
    unchanged_admitted_snapshot: 'Admitted evidence snapshot remained unchanged from baseline.',
    event_contract_mismatch: 'Baseline and replay forecast event contracts differed and cannot be subtracted.',
    child_run_incomplete: 'Event replay did not complete fully; baseline decision remains unchanged.',
    controlled_replay_unchanged: 'Controlled replay preserved the frozen baseline quantitative inputs.',
  };

  const lower = text.toLowerCase();
  if (known[lower]) return known[lower];

  // If it looks like a snake_case or kebab-case identifier with no spaces, humanize it cleanly
  if (!/\s/.test(text) && /[_-]/.test(text)) {
    const words = text.replace(/[_-]+/g, ' ').trim();
    return words.charAt(0).toUpperCase() + words.slice(1);
  }
  return text;
}

/**
 * Extracts actual backend execution duration in seconds from run telemetry or timestamps.
 * Returns null if the backend did not supply duration or start/end timestamps.
 */
export function extractBackendDurationSeconds(run) {
  if (!run || typeof run !== 'object') return null;

  const msCandidates = [
    run.usage?.duration_ms,
    run.usage?.latency_ms,
    run.usage?.elapsed_ms,
    run.usage_json?.duration_ms,
    run.usage_json?.latency_ms,
    run.manifest?.duration_ms,
    run.manifest?.elapsed_ms,
    run.duration_ms,
    run.elapsed_ms,
    run.latency_ms,
  ];
  for (const val of msCandidates) {
    if (typeof val === 'number' && Number.isFinite(val) && val >= 0) {
      return val / 1000;
    }
  }

  const secCandidates = [
    run.usage?.duration_s,
    run.usage?.elapsed_s,
    run.duration_seconds,
    run.elapsed_seconds,
  ];
  for (const val of secCandidates) {
    if (typeof val === 'number' && Number.isFinite(val) && val >= 0) {
      return val;
    }
  }

  const startStr = run.started_at || run.manifest?.started_at || run.created_at;
  const endStr = run.completed_at || run.finished_at || run.manifest?.completed_at;
  if (startStr && endStr) {
    const startMs = Date.parse(startStr);
    const endMs = Date.parse(endStr);
    if (Number.isFinite(startMs) && Number.isFinite(endMs) && endMs >= startMs) {
      return (endMs - startMs) / 1000;
    }
  }

  return null;
}

/**
 * Extracts actual validated ring cross-examination challenge records from all
 * backend locations without fabricating any missing entries:
 * 1) run.arguments entries with challenge/cross-exam phase or target_argument_id/objection
 * 2) run.challenges (if present)
 * 3) run.manifest.challenges (if present)
 */
export function extractChallengeRecords(run) {
  if (!run || typeof run !== 'object') return [];
  const collected = [];
  const seen = new Set();

  const pushUnique = (item) => {
    if (!item || typeof item !== 'object') return;
    const key =
      item.argument_id ||
      item.challenge_id ||
      item.id ||
      `${item.role || item.challenger_role || ''}:${item.phase || ''}:${item.target_argument_id || ''}:${item.objection || ''}`;
    if (!seen.has(key)) {
      seen.add(key);
      collected.push(item);
    }
  };

  if (Array.isArray(run.arguments)) {
    for (const a of run.arguments) {
      const payload = a?.validated_payload || a?.payload || a || {};
      const phase = String(a?.phase || payload.phase || '').toLowerCase();
      const isChallenge =
        /challenge|cross|rebut/i.test(phase) ||
        Boolean(a?.target_argument_id) ||
        Boolean(payload.target_argument_id) ||
        Boolean(payload.objection);
      if (isChallenge) {
        pushUnique(a);
      }
    }
  }

  if (Array.isArray(run.challenges)) {
    for (const c of run.challenges) pushUnique(c);
  }

  if (Array.isArray(run.manifest?.challenges)) {
    for (const c of run.manifest.challenges) pushUnique(c);
  }

  return collected;
}

export const TERMINAL_RUN_STATUSES = new Set(['complete', 'completed', 'partial', 'abstained', 'failed']);

export function createInitialState() {
  return {
    uiState: 'initial_empty',
    activeTab: 'overview',
    readiness: null,
    readinessOk: false,
    sessionAuthenticated: false,
    sessionAuthKind: null,
    sessionMode: 'fixture',
    companies: [],
    selectedCompanyId: '',
    requestedExecutionMode: 'offline',
    allowProviderFallback: false,
    replayRunId: '',
    evidenceFilter: 'all',

    // Active baseline (root) run
    activeRunId: null,
    activeRun: null,
    activeRunStartedAt: null,
    activeRunEndedAt: null,
    evidenceList: [],
    runClaims: [],

    // Journey 1: Claim-first verifier state (5 states: empty|loading|blocked|completed|failed)
    claimState: 'empty',
    claimResult: null,
    claimError: null,
    claimExecutionMode: 'offline',
    claimAllowFallback: false,
    claimReplayId: '',

    // Journey 2: Real EDGAR Filings Explorer state (5 states)
    filingsState: 'empty',
    filingsData: null,
    filingsError: null,

    // Journey 3: Walk-forward calibration & synthetic paper backtest state (5 states)
    calibrationState: 'empty',
    calibrationData: null,
    calibrationError: null,

    // Market Shock child run & comparison
    shockParentRunId: null,
    shockParentRun: null,
    shockChildRunId: null,
    shockChildRun: null,
    shockComparisonState: 'unavailable',
    shockComparison: null,
    shockComparisonReason: null,

    // Actionable banner (only shown when non-empty message exists)
    banner: null,
    lastAuditExport: null,
    lastFocusedElement: null,
  };
}

export function deriveUiState(state) {
  const run = state.activeRun;

  if (state.shockComparisonState === 'completed' && state.shockComparison) {
    return 'shock_comparison_completed';
  }
  if (state.shockChildRunId && state.shockComparisonState === 'unavailable') {
    return 'shock_comparison_unavailable';
  }

  if (!run) {
    if (state.banner && state.banner.level === 'danger') {
      return 'failed';
    }
    return state.sessionAuthenticated && state.selectedCompanyId ? 'ready' : 'initial_empty';
  }

  const status = String(run.status || '').toLowerCase();
  const stage = String(run.stage || '').toLowerCase();

  if (status === 'failed') return 'failed';
  if (status === 'partial') return 'partial';
  if (status === 'abstained') return 'abstained';
  if (status === 'queued' || stage === 'queued') return 'queued';

  if (status !== 'complete' && status !== 'completed') {
    return 'running';
  }

  const forecast = extractPrimaryForecast(run);
  if (
    forecast &&
    (String(forecast.status || '').toLowerCase() === 'abstained' ||
      forecast.p === null ||
      forecast.p === undefined)
  ) {
    return 'abstained';
  }

  const portfolio = run.portfolio;
  if (portfolio && isRiskVetoed(portfolio)) {
    return 'risk_vetoed';
  }

  return 'completed';
}

export function extractPrimaryForecast(run) {
  if (!run) return null;
  if (Array.isArray(run.forecasts) && run.forecasts.length > 0) {
    return run.forecasts[0];
  }
  if (run.forecast && typeof run.forecast === 'object') {
    return run.forecast;
  }
  return null;
}

export function isRiskVetoed(portfolio) {
  if (!portfolio || typeof portfolio !== 'object') return false;
  const riskState = String(portfolio.risk_state || '').toLowerCase();
  if (
    riskState === 'veto' ||
    riskState === 'vetoed' ||
    riskState === 'risk_off' ||
    riskState === 'risk_off_drawdown_latch'
  ) {
    return true;
  }
  if (portfolio.vetoed === true) return true;
  if (Array.isArray(portfolio.breaches) && portfolio.breaches.length > 0) return true;
  if (Array.isArray(portfolio.breaches_json) && portfolio.breaches_json.length > 0) return true;
  return false;
}

export function isParentShockEligible(run) {
  if (!run) return false;
  const status = String(run.status || '').toLowerCase();
  return status === 'complete' || status === 'completed';
}

export function isRunActive(run) {
  if (!run) return false;
  const status = String(run.status || '').toLowerCase();
  return !TERMINAL_RUN_STATUSES.has(status);
}

/**
 * Resolves a claim or calculation reference ID against run decisions and run_claims
 * without ever falling back to an unrelated verified evidence record.
 */
export function resolveClaimReference(refId, { decisions = [], runClaims = [], run = null } = {}) {
  const id = String(refId || '').trim();
  if (!id) {
    return { kind: 'unresolved', refId: id, reason: 'Empty reference identifier.' };
  }

  if (/^calc_/i.test(id)) {
    const forecasts = Array.isArray(run?.forecasts) ? run.forecasts : run?.forecast ? [run.forecast] : [];
    const matchedForecast = forecasts.find((f) => f && (f.calc_id === id || f.calculation_id === id || f.id === id)) || null;
    return {
      kind: 'calculation',
      refId: id,
      calculation: {
        calc_id: id,
        event: matchedForecast?.event || null,
        p: matchedForecast?.p ?? null,
        k: matchedForecast?.k ?? null,
        n: matchedForecast?.n ?? null,
        method_version: matchedForecast?.method_version || null,
        quant_summary: run?.manifest?.quant_summary || null,
      },
    };
  }

  const decisionList = Array.isArray(decisions) ? decisions : [];
  const claimList = Array.isArray(runClaims) ? runClaims : [];

  const decision =
    decisionList.find(
      (d) =>
        d &&
        (d.evidence_id === id ||
          d.claim_id === id ||
          d.id === id ||
          (Array.isArray(d.claim_ids) && d.claim_ids.includes(id))),
    ) || null;

  const claim = claimList.find((c) => c && (c.claim_id === id || c.id === id)) || null;

  const resolvedEvidenceId =
    decision?.evidence_id ||
    (Array.isArray(decision?.evidence_ids) ? decision.evidence_ids[0] : null) ||
    claim?.evidence_id ||
    (Array.isArray(claim?.evidence_ids) ? claim.evidence_ids[0] : null) ||
    null;

  if (resolvedEvidenceId) {
    return {
      kind: 'evidence',
      refId: id,
      evidenceId: String(resolvedEvidenceId),
      decision,
      claim,
    };
  }

  if (decision || claim) {
    return {
      kind: 'unresolved',
      refId: id,
      decision,
      claim,
      reason:
        claim?.reason ||
        decision?.reason ||
        `Reference "${id}" has no linked source passage in this run.`,
    };
  }

  return {
    kind: 'unresolved',
    refId: id,
    reason: `No matching evidence record was found for reference "${id}".`,
  };
}

/**
 * Derives position weight from pos.market_value_paise / portfolio.nav_paise
 * with an explicit zero-NAV guard.
 */
export function derivePositionWeight(pos, navPaise) {
  if (!pos || typeof navPaise !== 'number' || !Number.isFinite(navPaise) || navPaise <= 0) {
    return null;
  }
  const marketValue = pos.market_value_paise ?? pos.notional_paise;
  if (typeof marketValue !== 'number' || !Number.isFinite(marketValue) || marketValue < 0) {
    return null;
  }
  return marketValue / navPaise;
}

/**
 * Formats submitted_evidence.scenario explicitly, never returning "[object Object]".
 */
export function formatSubmittedScenario(scenario) {
  if (scenario === null || scenario === undefined || scenario === '') {
    return null;
  }
  if (typeof scenario === 'string') {
    return scenario.trim() || null;
  }
  if (typeof scenario === 'boolean') {
    return scenario ? 'Hypothetical scenario' : null;
  }
  if (Array.isArray(scenario)) {
    const parts = scenario.map((item) => formatSubmittedScenario(item)).filter(Boolean);
    return parts.length ? parts.join(', ') : null;
  }
  if (typeof scenario === 'object') {
    const preferred =
      scenario.description ||
      scenario.summary ||
      scenario.name ||
      scenario.label ||
      scenario.title ||
      scenario.scenario_name ||
      scenario.type;
    if (preferred && typeof preferred === 'string' && preferred.trim()) {
      return preferred.trim();
    }
    const entries = Object.entries(scenario)
      .filter(([, v]) => v !== null && v !== undefined && v !== '')
      .map(([k, v]) => `${k}: ${typeof v === 'object' ? JSON.stringify(v) : String(v)}`);
    return entries.length ? entries.join(', ') : null;
  }
  return String(scenario);
}

/**
 * Formats a policy fraction (e.g. 0.20 or "0.20") or percentage (e.g. 20) as "20%".
 */
export function formatPolicyPercentage(value) {
  if (value === null || value === undefined || value === '') return null;
  const num = Number(value);
  if (!Number.isFinite(num)) return null;
  const pct = num <= 1 ? num * 100 : num;
  return Number.isInteger(pct) ? `${pct}%` : `${Number(pct.toFixed(1))}%`;
}

/**
 * Classifies an API error into explicit UI state: 'blocked' (403/503 or rights/policy denial)
 * vs 'failed' (sanitized error with optional retryable flag).
 */
export function classifyUiRequestState(err) {
  const status = err?.status;
  const code = String(err?.code || '').toUpperCase();
  if (
    status === 403 ||
    status === 503 ||
    code.includes('SOURCE_RIGHTS_DENIED') ||
    code.startsWith('SOURCE_') ||
    code.includes('REAL_MODE_DISABLED') ||
    code.includes('GUEST_REAL_MODE_DENIED') ||
    code.includes('GUEST_SESSIONS_DISABLED')
  ) {
    return 'blocked';
  }
  return 'failed';
}

const MODE_LABELS = {
  offline: 'Offline (Deterministic)',
  live: 'Live AI',
  replay: 'Pinned Replay',
  legacy_mock: 'Legacy Mock',
};

/**
 * Formats requested_mode vs actual_mode explicitly without masking pending/null or fallback.
 */
export function formatExecutionModeBadge(requestedMode, actualMode, status = '') {
  const req = requestedMode ? String(requestedMode).toLowerCase() : null;
  const act = actualMode ? String(actualMode).toLowerCase() : null;
  const st = String(status || '').toLowerCase();

  const reqLabel = req ? (MODE_LABELS[req] || req) : '—';
  let actLabel = 'Pending';
  let variant = 'neutral';
  let pending = false;

  if (act) {
    actLabel = MODE_LABELS[act] || act;
    variant = act === 'live' ? 'active' : act === 'replay' ? 'ok' : 'neutral';
  } else if (st === 'failed') {
    actLabel = 'None (Failed)';
    variant = 'danger';
  } else {
    pending = true;
    actLabel = 'Pending';
    variant = 'warn';
  }

  const mismatched = Boolean(req && act && req !== act);
  return {
    requested: req,
    actual: act,
    requestedLabel: reqLabel,
    actualLabel: actLabel,
    pending,
    mismatched,
    variant: mismatched ? 'warn' : variant,
  };
}

/**
 * Distinguishes all 4 claim verdicts explicitly (missing evidence != contradicted).
 */
export function formatClaimVerdict(verdict) {
  const key = String(verdict || '').toLowerCase();
  if (key === 'verified') {
    return {
      key: 'verified',
      label: 'Verified',
      variant: 'ok',
      summary: 'Supported by admitted source evidence.',
    };
  }
  if (key === 'contradicted') {
    return {
      key: 'contradicted',
      label: 'Contradicted',
      variant: 'danger',
      summary: 'Refuted by admitted source evidence.',
    };
  }
  if (key === 'suspicious') {
    return {
      key: 'suspicious',
      label: 'Suspicious',
      variant: 'danger',
      summary: 'Quarantined due to instruction-override or hidden formatting signals.',
    };
  }
  return {
    key: 'unverified',
    label: 'Unverified',
    variant: 'warn',
    summary: 'No admitted evidence confirms or refutes this claim (missing evidence is not contradiction).',
  };
}

export function formatCapabilityStatus(capabilities) {
  const caps = capabilities && typeof capabilities === 'object' ? capabilities : {};
  const order = [
    { key: 'filings', label: 'Filings' },
    { key: 'claims', label: 'Claims' },
    { key: 'ai', label: 'Live AI' },
    { key: 'forecasts', label: 'Forecasts' },
    { key: 'backtests', label: 'Backtests' },
  ];
  return order.map((item) => ({
    key: item.key,
    label: item.label,
    enabled: Boolean(caps[item.key]),
  }));
}

export function extractMixedProviderFlag(provenance, usage = null) {
  if (provenance?.mixed_provider_execution === true || usage?.mixed_provider_execution === true) {
    return true;
  }
  const calls = Array.isArray(provenance?.calls) ? provenance.calls : [];
  if (calls.some((c) => c?.fallback_used === true)) return true;
  const providers = new Set(calls.map((c) => c?.provider_id).filter(Boolean));
  return providers.size > 1;
}
