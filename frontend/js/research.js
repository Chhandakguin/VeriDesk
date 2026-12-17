/**
 * VeriDesk Research Workspace Controller (TASK 024A.1)
 *
 * Manages research.html: readiness check, session authentication & info dialog,
 * company discovery, URL ?run_id= restoration (never accidentally triggers a new run),
 * workspace tab switching, idempotent run creation, bounded polling with frozen
 * terminal timing, passage drawer, and audit record export.
 */

import {
  ApiError,
  createIdempotencyKey,
  createRun,
  createSession,
  getCalibration,
  getClaimVerification,
  getCompanies,
  getCurrentSession,
  getEvidenceDetail,
  getFilings,
  getReadiness,
  getRun,
  getRunEvidence,
  getRunExport,
  isAbortError,
  verifyClaim,
} from './api.js';
import {
  TERMINAL_RUN_STATUSES,
  classifyUiRequestState,
  createInitialState,
  deriveUiState,
  resolveClaimReference,
} from './state.js';
import {
  renderEvidenceDrawerContent,
  renderProgressStepsMarkup,
  renderResearchWorkspace,
} from './render.js';
import {
  getQueryParam,
  initAuthDialog,
  setQueryParams,
} from './shared.js';
import { onLanguageChange } from './i18n.js';
import { filterCompanySelect, hydrateTermTips } from './ux.js';

const state = createInitialState();
let activePollTimer = null;
let isSubmittingRun = false;
let pendingRunIdempotencyKey = null;
let pendingRunSignature = null;
let authDialog = null;
let sessionEpoch = 0;

const controllers = new Map();
const opIds = {
  readiness: 0,
  companies: 0,
  restore: 0,
  submit: 0,
  poll: 0,
  evidence: 0,
  drawer: 0,
  audit: 0,
  claim: 0,
  filings: 0,
  calibration: 0,
};
let lastClaimPayload = null;
let pendingClaimIdemKey = null;
let pendingClaimSignature = null;

function nextSignal(key) {
  const prev = controllers.get(key);
  if (prev) prev.abort();
  if (typeof AbortController === 'undefined') return undefined;
  const ctrl = new AbortController();
  controllers.set(key, ctrl);
  return ctrl.signal;
}

function abortAllControllers() {
  for (const ctrl of controllers.values()) {
    ctrl.abort();
  }
  controllers.clear();
}

function resetSessionState() {
  sessionEpoch += 1;
  abortAllControllers();
  for (const k of Object.keys(opIds)) {
    opIds[k] += 1;
  }
  clearTimeout(activePollTimer);
  activePollTimer = null;
  isSubmittingRun = false;
  pendingRunIdempotencyKey = null;
  pendingRunSignature = null;
  state.activeRunId = null;
  state.activeRun = null;
  state.activeRunStartedAt = null;
  state.activeRunEndedAt = null;
  state.evidenceList = [];
  state.runClaims = [];
  state.lastAuditExport = null;
  state.selectedCompanyId = '';
  state.companies = [];
  state.banner = null;
  state.claimState = 'empty';
  state.claimResult = null;
  state.claimError = null;
  state.calibrationState = 'empty';
  state.calibrationData = null;
  state.calibrationError = null;
  renderEvidenceDrawerContent({ loading: false });
  document.getElementById('evidence-drawer')?.close();
  document.getElementById('audit-dialog')?.close();
}

const handlers = {
  onClaimClick: (claimId, triggerBtn) => openEvidenceByClaimId(claimId, triggerBtn),
  onInspectEvidence: (evidenceId, triggerBtn) => openEvidenceDrawer(evidenceId, triggerBtn),
  onSelectClaimReplay: (verificationId) => {
    const adv = document.getElementById('ws-claim-advanced-options');
    const modeSel = document.getElementById('claim-mode-select');
    const replayInput = document.getElementById('claim-replay-id');
    if (adv) adv.open = true;
    if (modeSel) modeSel.value = 'replay';
    if (replayInput) replayInput.value = verificationId;
    syncClaimModeControls();
    replayInput?.focus?.();
  },
  onPrefillClaimFromMetric: (company, metric) => {
    const input = document.getElementById('claim-text-input');
    const compSel = document.getElementById('claim-company-select');
    const counter = document.getElementById('claim-char-count');
    const canonicalNames = {
      interest_income: 'interest income',
      interest_expense: 'interest expense',
      net_interest_income: 'net interest income',
      net_profit: 'net profit',
      eps_basic: 'basic EPS',
      total_assets: 'total assets',
      total_deposits: 'total deposits',
      net_loans: 'net loans',
      shareholders_equity: 'shareholders equity',
    };
    const metricPhrase = canonicalNames[metric?.metric_id] || metric?.label || metric?.metric_id || 'metric';
    const basis = company?.accounting_basis ? ` under ${company.accounting_basis}` : '';
    const statement = `${company?.company_id || 'Bank'} ${metricPhrase} in ${metric?.period || 'FY2026'} was ${metric?.value} ${metric?.unit || ''}${basis}.`;
    if (input) {
      input.value = statement.trim();
      if (counter) counter.textContent = `${input.value.length} / 2,000`;
    }
    if (compSel && company?.company_id) {
      compSel.value = company.company_id;
    }
    setActiveTab('claims');
    input?.focus();
  },
};

function syncSessionInfo() {
  authDialog?.setSessionInfo({
    authenticated: state.sessionAuthenticated,
    authKind: state.sessionAuthKind,
    mode: state.sessionMode,
    companiesCount: state.companies.length,
    activeRunId: state.activeRunId,
  });
}

function syncUi() {
  state.uiState = deriveUiState(state);
  syncSessionInfo();
  renderResearchWorkspace(state, handlers);
}

function setActiveTab(tabName) {
  state.activeTab = tabName;
  document.querySelectorAll('.sidebar-tab[data-tab]').forEach((btn) => {
    const active = btn.dataset.tab === tabName;
    btn.setAttribute('aria-selected', String(active));
    btn.setAttribute('tabindex', active ? '0' : '-1');
  });
  document.querySelectorAll('.workspace-panel[data-panel]').forEach((panel) => {
    panel.hidden = panel.dataset.panel !== tabName;
  });
  if (tabName === 'filings' && state.sessionAuthenticated && state.filingsState === 'empty') {
    loadFilingsExplorer();
  }
  if (tabName === 'portfolio' && state.calibrationState === 'empty' && state.sessionAuthenticated) {
    loadCalibrationData();
  }
}

function setBannerFromError(err, contextLabel) {
  const isApi = err instanceof ApiError;
  state.banner = {
    level: 'danger',
    title: `${contextLabel} could not complete`,
    message: err?.message || 'Unexpected network or server error.',
    meta: isApi
      ? `Code: ${err.code}${err.requestId ? ` · Request: ${err.requestId}` : ''}`
      : 'Check backend connectivity and try again.',
    retryable: isApi ? err.retryable : true,
  };
}

async function bootstrap() {
  const epoch = sessionEpoch;
  const readinessOpId = ++opIds.readiness;
  const readinessSignal = nextSignal('readiness');
  renderProgressStepsMarkup();

  try {
    const readiness = await getReadiness(readinessSignal);
    if (epoch !== sessionEpoch || readinessOpId !== opIds.readiness) return;
    state.readiness = readiness;
    state.readinessOk = true;
    state.sessionMode = readiness.data_mode || 'fixture';
    authDialog?.setDefaultMode(state.sessionMode);
    authDialog?.setGuestEnabled(readiness.guest_sessions_enabled !== false);
  } catch (err) {
    if (epoch !== sessionEpoch || readinessOpId !== opIds.readiness || isAbortError(err)) return;
    if (err instanceof ApiError && err.status === 503) {
      state.readiness = err.payload;
      state.readinessOk = false;
      state.banner = {
        level: 'warn',
        title: 'Research service temporarily unavailable',
        message: Array.isArray(err.payload?.blockers)
          ? err.payload.blockers.join(' · ')
          : err.message,
        meta: '',
        retryable: false,
      };
    } else {
      state.readiness = null;
      state.readinessOk = false;
    }
  }

  try {
    const session = await getCurrentSession(nextSignal('session'));
    if (epoch !== sessionEpoch) return;
    state.sessionAuthenticated = session?.authenticated === true;
    state.sessionAuthKind = state.sessionAuthenticated ? session.auth_kind : null;
    if (state.sessionAuthenticated) {
      state.sessionMode = session.mode;
      await loadCompanies(false, epoch);
    }
  } catch (err) {
    if (epoch !== sessionEpoch || isAbortError(err)) return;
    setBannerFromError(err, 'Checking session');
  }
  if (epoch !== sessionEpoch) return;

  const queryTab = getQueryParam('tab');
  if (queryTab) {
    setActiveTab(queryTab);
  }

  const queryRunId = getQueryParam('run_id');
  if (queryRunId && state.sessionAuthenticated) {
    await restoreRunFromUrl(queryRunId, epoch);
    if (epoch !== sessionEpoch) return;
  }

  if (state.sessionAuthenticated && state.calibrationState === 'empty') {
    loadCalibrationData(epoch);
  }

  syncUi();
}

async function loadCompanies(silentAuthFail = false, expectedEpoch = sessionEpoch) {
  const opId = ++opIds.companies;
  const signal = nextSignal('companies');
  try {
    const res = await getCompanies(signal);
    if (expectedEpoch !== sessionEpoch || opId !== opIds.companies) return;
    state.sessionAuthenticated = true;
    if (res && typeof res.data_mode === 'string') {
      state.sessionMode = res.data_mode;
    }
    state.companies = Array.isArray(res) ? res : res?.companies || res?.items || [];
    if (!state.selectedCompanyId && state.companies.length > 0) {
      const first = state.companies[0];
      state.selectedCompanyId = first.company_id || first.id || first.ticker || first.symbol || '';
    }
  } catch (err) {
    if (expectedEpoch !== sessionEpoch || opId !== opIds.companies || isAbortError(err)) return;
    if (err instanceof ApiError && (err.status === 401 || err.status === 403)) {
      state.sessionAuthenticated = false;
      state.sessionAuthKind = null;
      state.companies = [];
    } else if (!silentAuthFail) {
      setBannerFromError(err, 'Loading companies');
    }
  }
}

async function restoreRunFromUrl(runId, expectedEpoch = sessionEpoch) {
  const opId = ++opIds.restore;
  const signal = nextSignal('restore');
  try {
    const run = await getRun(runId, signal);
    if (expectedEpoch !== sessionEpoch || opId !== opIds.restore) return;
    const resolvedRunId = run.run_id || runId;
    state.activeRunId = resolvedRunId;
    state.activeRun = run;
    state.activeRunStartedAt = null;
    state.activeRunEndedAt = null;
    if (Array.isArray(run.company_ids) && run.company_ids[0]) {
      state.selectedCompanyId = run.company_ids[0];
    }
    const status = String(run.status || '').toLowerCase();
    if (TERMINAL_RUN_STATUSES.has(status)) {
      if (status !== 'failed' && status !== 'partial') {
        state.banner = null;
      }
      await loadRunEvidence(resolvedRunId, expectedEpoch);
      if (expectedEpoch !== sessionEpoch || opId !== opIds.restore) return;
    } else {
      state.activeRunStartedAt = Date.now();
      pollBaselineRun(resolvedRunId, 0, expectedEpoch);
    }
  } catch (err) {
    if (expectedEpoch !== sessionEpoch || opId !== opIds.restore || isAbortError(err)) return;
    if (err instanceof ApiError && err.status === 404) {
      state.banner = {
        level: 'warn',
        title: 'Previous research report not found',
        message: 'This report is unavailable in the current session. Select a company to start a new research run.',
        meta: '',
        retryable: false,
      };
      setQueryParams({ run_id: null });
    } else {
      setBannerFromError(err, 'Loading research report');
    }
  }
}

async function triggerBaselineRun() {
  if (!state.sessionAuthenticated) {
    authDialog?.open(true);
    return;
  }

  if (!state.selectedCompanyId) {
    const select = document.getElementById('company-select');
    if (select) select.focus();
    return;
  }

  if (isSubmittingRun) return;
  isSubmittingRun = true;

  const epoch = sessionEpoch;
  const opId = ++opIds.submit;
  const signal = nextSignal('submit');
  controllers.get('poll')?.abort();
  opIds.poll += 1;

  clearTimeout(activePollTimer);
  activePollTimer = null;
  state.banner = null;
  state.evidenceList = [];
  state.runClaims = [];
  state.activeRunStartedAt = Date.now();
  state.activeRunEndedAt = null;
  setActiveTab('overview');

  try {
    const dataMode = state.sessionMode || state.readiness?.data_mode || 'fixture';
    const runModeSel = document.getElementById('run-mode-select');
    const runFallbackEl = document.getElementById('run-fallback-checkbox');
    const runReplayEl = document.getElementById('run-replay-id');
    const requestedExecutionMode = runModeSel ? runModeSel.value : null;
    const allowProviderFallback =
      requestedExecutionMode === 'live' && runFallbackEl ? Boolean(runFallbackEl.checked) : null;
    const replayRunId =
      requestedExecutionMode === 'replay' && runReplayEl ? runReplayEl.value.trim() || null : null;

    const sig = `${state.selectedCompanyId}:${dataMode}:${requestedExecutionMode || ''}:${replayRunId || ''}`;
    if (!pendingRunIdempotencyKey || pendingRunSignature !== sig) {
      pendingRunIdempotencyKey = createIdempotencyKey('run');
      pendingRunSignature = sig;
    }

    const created = await createRun(
      {
        companyId: state.selectedCompanyId,
        dataMode,
        requestedExecutionMode,
        allowProviderFallback,
        replayRunId,
      },
      pendingRunIdempotencyKey,
      signal,
    );
    if (epoch !== sessionEpoch || opId !== opIds.submit) return;

    pendingRunIdempotencyKey = null;
    pendingRunSignature = null;

    state.activeRunId = created.run_id;
    state.activeRun = {
      run_id: created.run_id,
      company_ids: [state.selectedCompanyId],
      status: created.status || 'queued',
      stage: 'queued',
    };
    setQueryParams({ run_id: created.run_id });
    syncUi();
    pollBaselineRun(created.run_id, 0, epoch);
  } catch (err) {
    if (epoch !== sessionEpoch || opId !== opIds.submit || isAbortError(err)) return;
    setBannerFromError(err, 'Starting research');
    syncUi();
  } finally {
    if (epoch === sessionEpoch && opId === opIds.submit) {
      isSubmittingRun = false;
    }
  }
}

function pollBaselineRun(runId, attempt, expectedEpoch = sessionEpoch) {
  const opId = ++opIds.poll;
  const delayMs = attempt < 20 ? 1500 : 3000;
  if (attempt > 90) {
    if (expectedEpoch !== sessionEpoch || state.activeRunId !== runId) return;
    state.banner = {
      level: 'warn',
      title: 'Research is taking longer than expected',
      message: 'The run has not finished within the polling window. Refresh or try again shortly.',
      meta: '',
      retryable: true,
    };
    syncUi();
    return;
  }

  activePollTimer = setTimeout(async () => {
    if (expectedEpoch !== sessionEpoch || opId !== opIds.poll || state.activeRunId !== runId) return;
    const signal = nextSignal('poll');
    try {
      const run = await getRun(runId, signal);
      if (expectedEpoch !== sessionEpoch || opId !== opIds.poll || state.activeRunId !== runId) return;
      state.activeRun = run;
      const status = String(run.status || '').toLowerCase();

      if (TERMINAL_RUN_STATUSES.has(status)) {
        state.activeRunEndedAt = Date.now();
        if (status === 'failed' || status === 'partial') {
          const firstErr = Array.isArray(run.errors) ? run.errors[0] || null : run.errors || null;
          const metaParts = [];
          if (firstErr?.code) metaParts.push(`Code: ${firstErr.code}`);
          if (firstErr?.request_id) metaParts.push(`Request: ${firstErr.request_id}`);
          state.banner = {
            level: status === 'failed' ? 'danger' : 'warn',
            title: status === 'failed' ? 'Research could not complete' : 'Partial research completed',
            message: firstErr?.message || 'Some research stages could not complete.',
            meta: metaParts.join(' · '),
            retryable: Boolean(firstErr?.retryable === true),
          };
        } else {
          state.banner = null;
        }
        await loadRunEvidence(runId, expectedEpoch);
        if (expectedEpoch !== sessionEpoch || opId !== opIds.poll || state.activeRunId !== runId) return;
        syncUi();
        return;
      }

      syncUi();
      pollBaselineRun(runId, attempt + 1, expectedEpoch);
    } catch (err) {
      if (expectedEpoch !== sessionEpoch || opId !== opIds.poll || state.activeRunId !== runId || isAbortError(err)) {
        return;
      }
      setBannerFromError(err, 'Checking research progress');
      syncUi();
    }
  }, delayMs);
}

async function loadRunEvidence(runId, expectedEpoch = sessionEpoch) {
  const opId = ++opIds.evidence;
  const signal = nextSignal('evidence');
  try {
    const res = await getRunEvidence(runId, { limit: 100, offset: 0 }, signal);
    if (expectedEpoch !== sessionEpoch || opId !== opIds.evidence || state.activeRunId !== runId) return;
    if (Array.isArray(res)) {
      state.evidenceList = res;
      state.runClaims = [];
    } else {
      state.evidenceList = res?.decisions || res?.items || res?.evidence || [];
      state.runClaims = Array.isArray(res?.run_claims) ? res.run_claims : [];
    }
  } catch (err) {
    if (expectedEpoch !== sessionEpoch || opId !== opIds.evidence || state.activeRunId !== runId || isAbortError(err)) {
      return;
    }
    state.evidenceList = [];
    state.runClaims = [];
  }
}

async function openEvidenceByClaimId(claimId, triggerBtn) {
  const drawer = document.getElementById('evidence-drawer');
  if (!drawer || !state.activeRunId) return;

  const resolved = resolveClaimReference(claimId, {
    decisions: state.evidenceList,
    runClaims: state.runClaims,
    run: state.activeRun,
  });

  if (resolved.kind === 'calculation') {
    controllers.get('drawer')?.abort();
    opIds.drawer += 1;
    state.lastFocusedElement = triggerBtn || document.activeElement;
    renderEvidenceDrawerContent({
      loading: false,
      calculation: resolved.calculation,
      refId: resolved.refId,
    });
    if (!drawer.open) drawer.showModal();
    return;
  }

  if (resolved.kind === 'unresolved') {
    controllers.get('drawer')?.abort();
    opIds.drawer += 1;
    state.lastFocusedElement = triggerBtn || document.activeElement;
    renderEvidenceDrawerContent({
      loading: false,
      error: resolved.reason,
      refId: resolved.refId,
    });
    if (!drawer.open) drawer.showModal();
    return;
  }

  await openEvidenceDrawer(resolved.evidenceId, triggerBtn);
}

async function openEvidenceDrawer(evidenceId, triggerBtn) {
  const drawer = document.getElementById('evidence-drawer');
  const runId = state.activeRunId;
  if (!drawer || !runId) return;

  const epoch = sessionEpoch;
  const opId = ++opIds.drawer;
  const signal = nextSignal('drawer');

  state.lastFocusedElement = triggerBtn || document.activeElement;
  renderEvidenceDrawerContent({ loading: true, refId: evidenceId });
  if (!drawer.open) drawer.showModal();

  try {
    const detail = await getEvidenceDetail(runId, evidenceId, signal);
    if (epoch !== sessionEpoch || opId !== opIds.drawer || state.activeRunId !== runId) return;
    renderEvidenceDrawerContent({ loading: false, detail, refId: evidenceId });
  } catch (err) {
    if (epoch !== sessionEpoch || opId !== opIds.drawer || state.activeRunId !== runId || isAbortError(err)) return;
    renderEvidenceDrawerContent({
      loading: false,
      error: err?.message || 'Unable to retrieve evidence passage.',
      refId: evidenceId,
    });
  }
}

async function handleAuditExport() {
  const runId = state.activeRunId;
  if (!runId) return;
  const dialog = document.getElementById('audit-dialog');
  const pre = document.getElementById('audit-json-content');
  const dlBtn = document.getElementById('download-audit-btn');
  if (!dialog || !pre) return;

  const epoch = sessionEpoch;
  const opId = ++opIds.audit;
  const signal = nextSignal('audit');

  pre.textContent = 'Preparing rights-filtered research records…';
  if (dlBtn) dlBtn.hidden = true;
  if (!dialog.open) dialog.showModal();

  try {
    const bundle = await getRunExport(runId, signal);
    if (epoch !== sessionEpoch || opId !== opIds.audit || state.activeRunId !== runId) return;
    state.lastAuditExport = bundle;
    pre.textContent = JSON.stringify(bundle, null, 2);
    if (dlBtn) dlBtn.hidden = false;
  } catch (err) {
    if (epoch !== sessionEpoch || opId !== opIds.audit || state.activeRunId !== runId || isAbortError(err)) return;
    pre.textContent = `Could not export research records: ${err?.message || 'Unknown error'}`;
  }
}

function downloadAuditJson() {
  if (!state.lastAuditExport) return;
  const blob = new Blob([JSON.stringify(state.lastAuditExport, null, 2)], { type: 'application/json' });
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = `veridesk-research-${state.activeRunId || 'record'}.json`;
  document.body.appendChild(a);
  a.click();
  document.body.removeChild(a);
  URL.revokeObjectURL(url);
}

function syncRunModeControls() {
  const modeSel = document.getElementById('run-mode-select');
  const fbWrap = document.getElementById('run-fallback-wrap');
  const repWrap = document.getElementById('run-replay-wrap');
  const mode = modeSel ? modeSel.value : 'offline';
  state.requestedExecutionMode = mode;
  if (fbWrap) fbWrap.hidden = mode !== 'live';
  if (repWrap) repWrap.hidden = mode !== 'replay';
}

function syncClaimModeControls() {
  const modeSel = document.getElementById('claim-mode-select');
  const fbWrap = document.getElementById('claim-fallback-wrap');
  const repWrap = document.getElementById('claim-replay-wrap');
  const mode = modeSel ? modeSel.value : 'offline';
  state.claimExecutionMode = mode;
  if (fbWrap) fbWrap.hidden = mode !== 'live';
  if (repWrap) repWrap.hidden = mode !== 'replay';
}

async function ensureGuestSessionIfNeeded(expectedEpoch = sessionEpoch) {
  if (state.sessionAuthenticated) return true;
  const sess = await createSession({ guest: true, mode: 'fixture' });
  if (expectedEpoch !== sessionEpoch) return false;
  state.sessionAuthenticated = true;
  state.sessionAuthKind = sess?.auth_kind || 'guest';
  state.sessionMode = sess?.mode || 'fixture';
  await loadCompanies(true, expectedEpoch);
  return true;
}

async function loadFilingsExplorer(expectedEpoch = sessionEpoch) {
  const opId = ++opIds.filings;
  const signal = nextSignal('filings');
  state.filingsState = 'loading';
  state.filingsError = null;
  syncUi();

  try {
    const data = await getFilings(signal);
    if (expectedEpoch !== sessionEpoch || opId !== opIds.filings) return;
    state.filingsData = data;
    state.filingsState = 'completed';
    state.filingsError = null;
  } catch (err) {
    if (expectedEpoch !== sessionEpoch || opId !== opIds.filings || isAbortError(err)) return;
    const isApi = err instanceof ApiError;
    state.filingsData = null;
    state.filingsState = classifyUiRequestState(err);
    state.filingsError = {
      status: isApi ? err.status : 0,
      code: isApi ? err.code : 'NETWORK_ERROR',
      message: err?.message || 'Unable to load EDGAR filings.',
      requestId: isApi ? err.requestId : null,
      retryable: isApi ? err.retryable : true,
    };
  }
  syncUi();
}

async function loadCalibrationData(expectedEpoch = sessionEpoch) {
  const opId = ++opIds.calibration;
  const signal = nextSignal('calibration');
  state.calibrationState = 'loading';
  state.calibrationError = null;
  syncUi();

  try {
    const data = await getCalibration(state.selectedCompanyId || null, signal);
    if (expectedEpoch !== sessionEpoch || opId !== opIds.calibration) return;
    state.calibrationData = data;
    state.calibrationState = 'completed';
    state.calibrationError = null;
  } catch (err) {
    if (expectedEpoch !== sessionEpoch || opId !== opIds.calibration || isAbortError(err)) return;
    const isApi = err instanceof ApiError;
    state.calibrationData = null;
    state.calibrationState = classifyUiRequestState(err);
    state.calibrationError = {
      status: isApi ? err.status : 0,
      code: isApi ? err.code : 'NETWORK_ERROR',
      message: err?.message || 'Unable to load calibration data.',
      requestId: isApi ? err.requestId : null,
      retryable: isApi ? err.retryable : true,
    };
  }
  syncUi();
}

async function pollClaimVerification(verificationId, signal, expectedEpoch, opId, attempt = 0) {
  if (attempt > 30) {
    throw new ApiError(504, { code: 'verification_timeout', message: 'Verification polling timed out.', retryable: true });
  }
  await new Promise((r) => setTimeout(r, 800));
  if (expectedEpoch !== sessionEpoch || opId !== opIds.claim) return null;
  const res = await getClaimVerification(verificationId, signal);
  const st = String(res?.status || '').toLowerCase();
  if (st === 'completed' || st === 'failed') return res;
  return pollClaimVerification(verificationId, signal, expectedEpoch, opId, attempt + 1);
}

async function runClaimVerification(payload) {
  const epoch = sessionEpoch;
  const opId = ++opIds.claim;
  const signal = nextSignal('claim');
  lastClaimPayload = payload;
  state.claimState = 'loading';
  state.claimError = null;
  syncUi();

  try {
    const ok = await ensureGuestSessionIfNeeded(epoch);
    if (!ok || epoch !== sessionEpoch || opId !== opIds.claim) return;

    const sig = JSON.stringify(payload);
    if (!pendingClaimIdemKey || pendingClaimSignature !== sig) {
      pendingClaimIdemKey = createIdempotencyKey('clmv');
      pendingClaimSignature = sig;
    }

    let result = await verifyClaim(payload, pendingClaimIdemKey, signal);
    if (epoch !== sessionEpoch || opId !== opIds.claim) return;

    if (result && result.status && !['completed', 'failed'].includes(String(result.status).toLowerCase()) && result.verification_id) {
      result = await pollClaimVerification(result.verification_id, signal, epoch, opId);
      if (!result || epoch !== sessionEpoch || opId !== opIds.claim) return;
    }

    pendingClaimIdemKey = null;
    pendingClaimSignature = null;

    if (String(result?.status || '').toLowerCase() === 'failed') {
      state.claimState = 'failed';
      state.claimResult = null;
      state.claimError = {
        message: result?.error?.message || 'Claim verification failed.',
        code: result?.error?.code || 'VERIFICATION_FAILED',
        retryable: false,
      };
    } else {
      state.claimState = 'completed';
      state.claimResult = result;
      state.claimError = null;
    }
  } catch (err) {
    if (epoch !== sessionEpoch || opId !== opIds.claim || isAbortError(err)) return;
    const isApi = err instanceof ApiError;
    state.claimResult = null;
    state.claimState = classifyUiRequestState(err);
    state.claimError = {
      status: isApi ? err.status : 0,
      code: isApi ? err.code : 'NETWORK_ERROR',
      message: err?.message || 'Unable to verify claim.',
      requestId: isApi ? err.requestId : null,
      retryable: isApi ? err.retryable : true,
    };
  }

  syncUi();
}

async function handleClaimSubmit(event) {
  event.preventDefault();
  const inputEl = document.getElementById('claim-text-input');
  const companyEl = document.getElementById('claim-company-select');
  const asofEl = document.getElementById('claim-asof-input');
  const urlEl = document.getElementById('claim-url-input');
  const modeEl = document.getElementById('claim-mode-select');
  const fallbackEl = document.getElementById('claim-fallback-checkbox');
  const replayEl = document.getElementById('claim-replay-id');
  const formErr = document.getElementById('claim-form-error');

  const claimText = inputEl ? inputEl.value.trim() : '';
  if (claimText.length < 3 || claimText.length > 2000) {
    if (formErr) {
      formErr.hidden = false;
      formErr.textContent = 'Claim text must be between 3 and 2,000 characters.';
    }
    return;
  }

  const executionMode = modeEl ? modeEl.value : 'offline';
  const replayVerificationId = replayEl ? replayEl.value.trim() : '';
  if (executionMode === 'replay' && !replayVerificationId) {
    if (formErr) {
      formErr.hidden = false;
      formErr.textContent = 'Pinned replay mode requires a verification ID.';
    }
    return;
  }

  if (formErr) {
    formErr.hidden = true;
    formErr.textContent = '';
  }

  await runClaimVerification({
    claimText,
    companyId: companyEl && companyEl.value ? companyEl.value : null,
    asOf: asofEl && asofEl.value ? asofEl.value : null,
    sourceUrl: urlEl && urlEl.value.trim() ? urlEl.value.trim() : null,
    executionMode,
    allowProviderFallback: executionMode === 'live' ? Boolean(fallbackEl?.checked) : null,
    replayVerificationId: executionMode === 'replay' ? replayVerificationId : null,
  });
}

function bindEvents() {
  window.addEventListener('veridesk:session-lost', () => {
    if (!state.sessionAuthenticated) return;
    resetSessionState();
    state.sessionAuthenticated = false;
    state.sessionAuthKind = null;
    state.sessionMode = state.readiness?.data_mode || 'fixture';
    state.banner = { level: 'warn', title: 'Session expired', message: 'Start a new guest session or enter an access code to continue.', meta: '', retryable: false };
    syncUi();
  });
  authDialog = initAuthDialog({
    onAuthenticated: async (mode, authKind = 'passcode') => {
      resetSessionState();
      const epoch = sessionEpoch;
      state.sessionAuthenticated = true;
      state.sessionAuthKind = authKind;
      state.sessionMode = mode;
      await loadCompanies(false, epoch);
      if (epoch !== sessionEpoch) return;
      if (state.activeTab === 'filings') loadFilingsExplorer(epoch);
      const queryRunId = getQueryParam('run_id');
      if (queryRunId) {
        await restoreRunFromUrl(queryRunId, epoch);
        if (epoch !== sessionEpoch) return;
        if (!state.activeRun) {
          setQueryParams({ run_id: null });
        }
      }
      loadCalibrationData(epoch);
      syncUi();
    },
  });

  document.getElementById('inline-auth-btn')?.addEventListener('click', () => authDialog?.open(true));
  document.getElementById('inline-guest-btn')?.addEventListener('click', async () => {
    try {
      const sess = await createSession({ guest: true, mode: 'fixture' });
      resetSessionState();
      const epoch = sessionEpoch;
      state.sessionAuthenticated = true;
      state.sessionAuthKind = sess?.auth_kind || 'guest';
      state.sessionMode = sess?.mode || 'fixture';
      await loadCompanies(false, epoch);
      if (epoch !== sessionEpoch) return;
      if (state.activeTab === 'filings') loadFilingsExplorer(epoch);
      loadCalibrationData(epoch);
      syncUi();
    } catch (err) {
      setBannerFromError(err, 'Starting guest session');
      syncUi();
    }
  });

  const tabs = [...document.querySelectorAll('.sidebar-tab[data-tab]')];
  tabs.forEach((btn, idx) => {
    btn.addEventListener('click', () => {
      setActiveTab(btn.dataset.tab || 'overview');
    });
    btn.addEventListener('keydown', (e) => {
      if (!['ArrowDown', 'ArrowUp', 'ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(e.key)) return;
      e.preventDefault();
      let nextIdx = idx;
      if (e.key === 'ArrowDown' || e.key === 'ArrowRight') nextIdx = (idx + 1) % tabs.length;
      if (e.key === 'ArrowUp' || e.key === 'ArrowLeft') nextIdx = (idx - 1 + tabs.length) % tabs.length;
      if (e.key === 'Home') nextIdx = 0;
      if (e.key === 'End') nextIdx = tabs.length - 1;
      const target = tabs[nextIdx];
      if (target) {
        setActiveTab(target.dataset.tab || 'overview');
        target.focus();
      }
    });
  });

  document.querySelectorAll('[data-goto-tab]').forEach((btn) => {
    btn.addEventListener('click', () => {
      setActiveTab(btn.dataset.gotoTab || 'overview');
    });
  });

  document.getElementById('company-select')?.addEventListener('change', (e) => {
    state.selectedCompanyId = e.target.value;
    if (state.sessionAuthenticated) {
      loadCalibrationData();
    }
    syncUi();
  });

  document.getElementById('company-search-input')?.addEventListener('input', (e) => {
    filterCompanySelect(
      document.getElementById('company-select'),
      e.target.value,
      document.getElementById('company-search-status'),
    );
  });

  document.getElementById('claim-company-search-input')?.addEventListener('input', (e) => {
    filterCompanySelect(
      document.getElementById('claim-company-select'),
      e.target.value,
      document.getElementById('claim-company-search-status'),
    );
  });

  document.getElementById('run-mode-select')?.addEventListener('change', syncRunModeControls);
  document.getElementById('claim-mode-select')?.addEventListener('change', syncClaimModeControls);
  syncRunModeControls();
  syncClaimModeControls();

  document.getElementById('claim-text-input')?.addEventListener('input', (e) => {
    const counter = document.getElementById('claim-char-count');
    if (counter) counter.textContent = `${e.target.value.length} / 2,000`;
  });
  document.getElementById('workspace-claim-form')?.addEventListener('submit', handleClaimSubmit);
  document.getElementById('claim-retry-btn')?.addEventListener('click', () => {
    if (lastClaimPayload) runClaimVerification(lastClaimPayload);
  });
  document.querySelectorAll('[data-sample-claim]').forEach((btn) => {
    btn.addEventListener('click', () => {
      const inputEl = document.getElementById('claim-text-input');
      const compEl = document.getElementById('claim-company-select');
      const counter = document.getElementById('claim-char-count');
      if (inputEl) {
        inputEl.value = btn.dataset.sampleClaim || '';
        if (counter) counter.textContent = `${inputEl.value.length} / 2,000`;
        inputEl.focus();
      }
      if (compEl && btn.dataset.sampleCompany !== undefined) {
        compEl.value = btn.dataset.sampleCompany;
      }
    });
  });

  document.getElementById('filings-refresh-btn')?.addEventListener('click', () => loadFilingsExplorer());
  document.getElementById('filings-retry-btn')?.addEventListener('click', () => loadFilingsExplorer());
  document.getElementById('cal-refresh-btn')?.addEventListener('click', () => loadCalibrationData());
  document.getElementById('cal-retry-btn')?.addEventListener('click', () => loadCalibrationData());

  document.getElementById('primary-run-btn')?.addEventListener('click', triggerBaselineRun);
  document.getElementById('banner-retry-btn')?.addEventListener('click', triggerBaselineRun);
  document.getElementById('export-audit-btn')?.addEventListener('click', handleAuditExport);
  document.getElementById('download-audit-btn')?.addEventListener('click', downloadAuditJson);

  document.querySelectorAll('.filter-btn[data-filter]').forEach((btn) => {
    btn.addEventListener('click', () => {
      state.evidenceFilter = btn.dataset.filter || 'all';
      document.querySelectorAll('.filter-btn[data-filter]').forEach((b) => {
        const active = b === btn;
        b.classList.toggle('filter-btn--active', active);
        b.setAttribute('aria-selected', String(active));
      });
      syncUi();
    });
  });

  const drawer = document.getElementById('evidence-drawer');
  document.getElementById('close-drawer-btn')?.addEventListener('click', () => drawer?.close());
  drawer?.addEventListener('close', () => {
    if (state.lastFocusedElement && typeof state.lastFocusedElement.focus === 'function') {
      state.lastFocusedElement.focus();
    }
  });

  const auditDialog = document.getElementById('audit-dialog');
  document.getElementById('close-audit-btn')?.addEventListener('click', () => auditDialog?.close());

  onLanguageChange(() => {
    hydrateTermTips(document);
    syncUi();
  });
}

document.addEventListener('DOMContentLoaded', () => {
  bindEvents();
  bootstrap();
});
