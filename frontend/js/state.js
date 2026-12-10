/**
 * VeriDesk Frontend State Store (TASK 024A.1)
 *
 * Preserves all 11 canonical UI states, exact TASK 016C backend stage mapping,
 * abstention vs. risk-veto separation, backend duration extraction, challenge
 * record extraction, and human-readable status/reason formatting.
 */

export const PROGRESS_STEPS = [
  { key: 'preparing', label: 'Preparing research' },
  { key: 'verifying', label: 'Verifying evidence' },
  { key: 'statistics', label: 'Calculating statistics' },
  { key: 'analyzing', label: 'Independent analysis' },
  { key: 'challenging', label: 'Cross-examination' },
  { key: 'adjudicating', label: 'Research assessment' },
  { key: 'risk', label: 'Risk evaluation' },
  { key: 'finalizing', label: 'Finalizing report' },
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
    sessionMode: 'fixture',
    companies: [],
    selectedCompanyId: '',
    evidenceFilter: 'all',

    // Active baseline (root) run
    activeRunId: null,
    activeRun: null,
    activeRunStartedAt: null,
    activeRunEndedAt: null,
    evidenceList: [],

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
