/**
 * VeriDesk Frontend State Store (TASK 015A)
 *
 * Tracks all 11 required UI states without any hardcoded financial results:
 * initial_empty | ready | queued | running | completed | partial | failed |
 * abstained | risk_vetoed | shock_comparison_unavailable | shock_comparison_completed
 */

export const PIPELINE_STAGES = [
  'queued',
  'ingesting',
  'verifying',
  'analyzing',
  'challenging',
  'adjudicating',
  'validating',
  'risk',
  'complete',
];

const BACKEND_STAGE_MAP = {
  queued: 0,
  ingesting: 1,
  compliance: 2,
  verifying: 2,
  quant: 2,
  analyzing: 3,
  committee_initial: 3,
  challenging: 4,
  committee_challenge: 4,
  adjudicating: 5,
  judge: 5,
  validating: 6,
  records: 6,
  education: 6,
  risk: 7,
  complete: 8,
  completed: 8,
};

export function mapBackendStageToIndex(stage) {
  const key = String(stage || '').toLowerCase();
  if (Object.prototype.hasOwnProperty.call(BACKEND_STAGE_MAP, key)) {
    return BACKEND_STAGE_MAP[key];
  }
  return PIPELINE_STAGES.indexOf(key);
}

export const TERMINAL_RUN_STATUSES = new Set(['complete', 'completed', 'partial', 'abstained', 'failed']);

export function createInitialState() {
  return {
    uiState: 'initial_empty',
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
    evidenceList: [],

    // Market Shock child run & comparison (TASK 014 boundary)
    shockChildRunId: null,
    shockChildRun: null,
    shockComparisonState: 'unavailable', // 'unavailable' | 'pending' | 'completed'
    shockComparison: null,
    shockComparisonReason: null,

    // Global banner / retryable error tracking
    banner: null, // { level: 'warn'|'danger', title, message, meta, retryable }
    lastAuditExport: null,
    lastFocusedElement: null,
  };
}

/**
 * Derives the canonical UI state from readiness, session, run, forecast, risk, and shock records.
 * Explicitly separates forecast abstention from portfolio ineligibility / risk veto.
 */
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

  // Distinguish forecast abstention from independent risk veto
  const forecast = extractPrimaryForecast(run);
  if (forecast && (String(forecast.status || '').toLowerCase() === 'abstained' || forecast.p === null || forecast.p === undefined)) {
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
  if (riskState === 'veto' || riskState === 'vetoed' || riskState === 'risk_off' || riskState === 'risk_off_drawdown_latch') {
    return true;
  }
  if (portfolio.vetoed === true) return true;
  if (Array.isArray(portfolio.breaches) && portfolio.breaches.length > 0) return true;
  if (Array.isArray(portfolio.breaches_json) && portfolio.breaches_json.length > 0) return true;
  return false;
}

/**
 * Determines which single button (if any) receives the solid Lime Green (#C6F432) focal style.
 * Enforces the strict single-dominant-CTA rule.
 */
export function getDominantCtaKey(state) {
  const ui = state.uiState;

  if (ui === 'queued' || ui === 'running') {
    return null;
  }
  if (ui === 'failed' || ui === 'partial') {
    return state.banner && state.banner.retryable ? 'retry' : 'hero_run';
  }
  if (
    ui === 'completed' ||
    ui === 'abstained' ||
    ui === 'risk_vetoed' ||
    ui === 'shock_comparison_completed' ||
    ui === 'shock_comparison_unavailable'
  ) {
    const canShock = Boolean(state.activeRunId && isParentShockEligible(state.activeRun));
    return canShock ? 'shock_submit' : 'command_run';
  }
  if (ui === 'ready') {
    return 'command_run';
  }
  return 'hero_run';
}

export function isParentShockEligible(run) {
  if (!run) return false;
  const status = String(run.status || '').toLowerCase();
  return status === 'complete' || status === 'completed';
}
