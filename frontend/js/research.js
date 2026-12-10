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
  getCompanies,
  getEvidenceDetail,
  getReadiness,
  getRun,
  getRunEvidence,
  getRunExport,
  isAbortError,
} from './api.js';
import {
  TERMINAL_RUN_STATUSES,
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
};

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
  renderEvidenceDrawerContent({ loading: false });
  document.getElementById('evidence-drawer')?.close();
  document.getElementById('audit-dialog')?.close();
}

const handlers = {
  onClaimClick: (claimId, triggerBtn) => openEvidenceByClaimId(claimId, triggerBtn),
  onInspectEvidence: (evidenceId, triggerBtn) => openEvidenceDrawer(evidenceId, triggerBtn),
};

function syncSessionInfo() {
  authDialog?.setSessionInfo({
    authenticated: state.sessionAuthenticated,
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
  });
  document.querySelectorAll('.workspace-panel[data-panel]').forEach((panel) => {
    panel.hidden = panel.dataset.panel !== tabName;
  });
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

  await loadCompanies(true, epoch);
  if (epoch !== sessionEpoch) return;

  const queryRunId = getQueryParam('run_id');
  if (queryRunId && state.sessionAuthenticated) {
    await restoreRunFromUrl(queryRunId, epoch);
    if (epoch !== sessionEpoch) return;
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
    const sig = `${state.selectedCompanyId}:${dataMode}`;
    if (!pendingRunIdempotencyKey || pendingRunSignature !== sig) {
      pendingRunIdempotencyKey = createIdempotencyKey('run');
      pendingRunSignature = sig;
    }

    const created = await createRun(
      { companyId: state.selectedCompanyId, dataMode },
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
          state.banner = {
            level: status === 'failed' ? 'danger' : 'warn',
            title: status === 'failed' ? 'Research could not complete' : 'Partial research completed',
            message: firstErr?.message || 'Some research stages could not complete.',
            meta: '',
            retryable: Boolean(firstErr?.retryable ?? true),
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

function bindEvents() {
  authDialog = initAuthDialog({
    onAuthenticated: async (mode) => {
      resetSessionState();
      const epoch = sessionEpoch;
      state.sessionAuthenticated = true;
      state.sessionMode = mode;
      await loadCompanies(false, epoch);
      if (epoch !== sessionEpoch) return;
      const queryRunId = getQueryParam('run_id');
      if (queryRunId) {
        await restoreRunFromUrl(queryRunId, epoch);
        if (epoch !== sessionEpoch) return;
        if (!state.activeRun) {
          setQueryParams({ run_id: null });
        }
      }
      syncUi();
    },
  });

  document.getElementById('inline-auth-btn')?.addEventListener('click', () => authDialog?.open(true));

  document.querySelectorAll('.sidebar-tab[data-tab]').forEach((btn) => {
    btn.addEventListener('click', () => {
      setActiveTab(btn.dataset.tab || 'overview');
    });
  });

  document.querySelectorAll('[data-goto-tab]').forEach((btn) => {
    btn.addEventListener('click', () => {
      setActiveTab(btn.dataset.gotoTab || 'overview');
    });
  });

  document.getElementById('company-select')?.addEventListener('change', (e) => {
    state.selectedCompanyId = e.target.value;
    syncUi();
  });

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
}

document.addEventListener('DOMContentLoaded', () => {
  bindEvents();
  bootstrap();
});
