/**
 * VeriDesk Application Controller (TASK 015A)
 *
 * Orchestrates readiness checks, HttpOnly session establishment, company discovery,
 * run creation with Idempotency-Key, bounded polling with backoff, evidence inspection,
 * audit export, and isolated Market Shock submission/comparison.
 */

import {
  ApiError,
  createIdempotencyKey,
  createRun,
  createSession,
  getCompanies,
  getEvidenceDetail,
  getReadiness,
  getRun,
  getRunEvidence,
  getRunExport,
  shockAdapter,
} from './api.js';
import {
  TERMINAL_RUN_STATUSES,
  createInitialState,
  deriveUiState,
} from './state.js';
import {
  renderAll,
  renderEvidenceDrawerContent,
} from './render.js';

const state = createInitialState();
let activePollTimer = null;
let shockPollTimer = null;
let isSubmittingRun = false;
let isSubmittingShock = false;
let pendingRunIdempotencyKey = null;
let pendingRunSignature = null;
let pendingShockIdempotencyKey = null;
let pendingShockSignature = null;

const handlers = {
  onClaimClick: (claimId, triggerBtn) => openEvidenceByClaimId(claimId, triggerBtn),
  onInspectEvidence: (evidenceId, triggerBtn) => openEvidenceDrawer(evidenceId, triggerBtn),
};

function syncUi() {
  state.uiState = deriveUiState(state);
  renderAll(state, handlers);
}

function setBannerFromError(err, contextLabel) {
  const isApi = err instanceof ApiError;
  state.banner = {
    level: 'danger',
    title: `${contextLabel} failed`,
    message: err?.message || 'Unexpected network or server error.',
    meta: isApi
      ? `code=${err.code} · stage=${err.stage || 'n/a'} · request_id=${err.requestId || 'n/a'}`
      : 'Check backend connectivity and same-origin configuration.',
    retryable: isApi ? err.retryable : true,
  };
}

async function bootstrap() {
  try {
    const readiness = await getReadiness();
    state.readiness = readiness;
    state.readinessOk = true;
    state.sessionMode = readiness.data_mode || 'fixture';
    const modeSelect = document.getElementById('session-mode');
    if (modeSelect && (state.sessionMode === 'fixture' || state.sessionMode === 'real')) {
      modeSelect.value = state.sessionMode;
    }
  } catch (err) {
    if (err instanceof ApiError && err.status === 503) {
      state.readiness = err.payload;
      state.readinessOk = false;
      state.banner = {
        level: 'warn',
        title: 'Backend readiness blocked (503)',
        message: Array.isArray(err.payload?.blockers)
          ? err.payload.blockers.join(' · ')
          : err.message,
        meta: `mode=${err.payload?.data_mode || 'unknown'} / ${err.payload?.model_mode || 'unknown'}`,
        retryable: false,
      };
    } else {
      state.readiness = null;
      state.readinessOk = false;
    }
  }

  // Probe whether an HttpOnly session cookie is already present
  await loadCompanies(true);
  syncUi();
}

async function loadCompanies(silentAuthFail = false) {
  try {
    const res = await getCompanies();
    state.sessionAuthenticated = true;
    state.companies = Array.isArray(res) ? res : (res?.companies || res?.items || []);
    const sessionPanel = document.getElementById('session-panel');
    if (sessionPanel) sessionPanel.hidden = true;
    if (!state.selectedCompanyId && state.companies.length > 0) {
      state.selectedCompanyId = state.companies[0].company_id || state.companies[0].id || state.companies[0].ticker || state.companies[0].symbol || '';
    }
  } catch (err) {
    if (err instanceof ApiError && (err.status === 401 || err.status === 403)) {
      state.sessionAuthenticated = false;
      state.companies = [];
      if (!silentAuthFail) {
        const errEl = document.getElementById('session-error');
        if (errEl) {
          errEl.hidden = false;
          errEl.textContent = 'Session expired or unauthorized. Please re-authenticate.';
        }
      }
    } else if (!silentAuthFail) {
      setBannerFromError(err, 'Company discovery');
    }
  }
}

async function handleSessionSubmit(event) {
  event.preventDefault();
  const passcodeInput = document.getElementById('session-passcode');
  const modeSelect = document.getElementById('session-mode');
  const errEl = document.getElementById('session-error');
  const submitBtn = document.getElementById('session-submit-btn');

  if (!passcodeInput || !passcodeInput.value.trim()) return;
  const passcode = passcodeInput.value;
  const mode = modeSelect ? modeSelect.value : 'fixture';

  if (errEl) errEl.hidden = true;
  if (submitBtn) submitBtn.disabled = true;

  try {
    await createSession({ passcode, mode });
    passcodeInput.value = ''; // Never retain passcode in DOM or storage
    state.sessionMode = mode;
    state.banner = null;
    await loadCompanies(false);
  } catch (err) {
    passcodeInput.value = '';
    if (errEl) {
      errEl.hidden = false;
      errEl.textContent = err?.message || 'Authentication failed.';
    }
  } finally {
    if (submitBtn) submitBtn.disabled = false;
    syncUi();
  }
}

async function triggerBaselineRun() {
  if (!state.sessionAuthenticated) {
    const panel = document.getElementById('session-panel');
    if (panel) {
      panel.hidden = false;
      panel.scrollIntoView({ behavior: 'smooth', block: 'center' });
    }
    const input = document.getElementById('session-passcode');
    if (input) input.focus();
    return;
  }

  if (!state.selectedCompanyId) {
    const select = document.getElementById('company-select');
    if (select) {
      select.scrollIntoView({ behavior: 'smooth', block: 'center' });
      select.focus();
    }
    return;
  }

  if (isSubmittingRun) return;
  isSubmittingRun = true;

  clearTimeout(activePollTimer);
  state.banner = null;
  state.evidenceList = [];
  state.shockChildRunId = null;
  state.shockChildRun = null;
  state.shockComparisonState = 'unavailable';
  state.shockComparison = null;
  state.shockComparisonReason = null;
  state.activeRunStartedAt = Date.now();

  try {
    const dataMode = state.readiness?.data_mode || state.sessionMode || 'fixture';
    const sig = `${state.selectedCompanyId}:${dataMode}`;
    if (!pendingRunIdempotencyKey || pendingRunSignature !== sig) {
      pendingRunIdempotencyKey = createIdempotencyKey('run');
      pendingRunSignature = sig;
    }
    const created = await createRun(
      { companyId: state.selectedCompanyId, dataMode },
      pendingRunIdempotencyKey,
    );
    pendingRunIdempotencyKey = null;
    pendingRunSignature = null;
    state.activeRunId = created.run_id;
    state.activeRun = { run_id: created.run_id, status: created.status || 'queued', stage: 'queued' };
    syncUi();
    pollBaselineRun(created.run_id, 0);
  } catch (err) {
    setBannerFromError(err, 'Research run creation');
    syncUi();
  } finally {
    isSubmittingRun = false;
  }
}

function pollBaselineRun(runId, attempt) {
  const delayMs = attempt < 20 ? 1500 : 3000;
  if (attempt > 90) {
    state.banner = {
      level: 'warn',
      title: 'Polling timeout reached',
      message: 'The run did not reach a terminal state within the client polling window.',
      meta: `run_id=${runId}`,
      retryable: true,
    };
    syncUi();
    return;
  }

  activePollTimer = setTimeout(async () => {
    try {
      const run = await getRun(runId);
      if (state.activeRunId !== runId) return;
      state.activeRun = run;
      const status = String(run.status || '').toLowerCase();

      if (TERMINAL_RUN_STATUSES.has(status)) {
        if (status === 'failed' || status === 'partial') {
          const firstErr = Array.isArray(run.errors) ? (run.errors[0] || null) : (run.errors || null);
          state.banner = {
            level: status === 'failed' ? 'danger' : 'warn',
            title: status === 'failed' ? 'Research run failed' : 'Partial research run',
            message: firstErr?.message || `Run ended with status "${status}" at stage "${run.stage || 'unknown'}".`,
            meta: `run_id=${runId} · code=${firstErr?.code || status}`,
            retryable: Boolean(firstErr?.retryable ?? true),
          };
        }
        await loadRunEvidence(runId);
        if (state.activeRunId !== runId) return;
        syncUi();
        return;
      }

      syncUi();
      pollBaselineRun(runId, attempt + 1);
    } catch (err) {
      if (state.activeRunId !== runId) return;
      setBannerFromError(err, 'Run status polling');
      syncUi();
    }
  }, delayMs);
}

async function loadRunEvidence(runId) {
  try {
    const res = await getRunEvidence(runId, { limit: 100, offset: 0 });
    state.evidenceList = Array.isArray(res) ? res : (res?.decisions || res?.items || res?.evidence || res?.run_claims || []);
  } catch {
    state.evidenceList = [];
  }
}

async function openEvidenceByClaimId(claimId, triggerBtn) {
  const match = state.evidenceList.find(
    (item) => item.claim_id === claimId || item.id === claimId || item.evidence_id === claimId,
  );
  const firstVerified = state.evidenceList.find((item) => item.status === 'verified' && item.evidence_id);
  const evidenceId = match?.evidence_id || (Array.isArray(match?.evidence_ids) ? match.evidence_ids[0] : null) || firstVerified?.evidence_id || claimId;
  await openEvidenceDrawer(String(evidenceId), triggerBtn);
}

async function openEvidenceDrawer(evidenceId, triggerBtn) {
  const drawer = document.getElementById('evidence-drawer');
  if (!drawer || !state.activeRunId) return;

  state.lastFocusedElement = triggerBtn || document.activeElement;
  renderEvidenceDrawerContent({ loading: true });
  if (!drawer.open) drawer.showModal();

  try {
    const detail = await getEvidenceDetail(state.activeRunId, evidenceId);
    renderEvidenceDrawerContent({ loading: false, detail });
  } catch (err) {
    renderEvidenceDrawerContent({
      loading: false,
      error: err?.message || 'Unable to retrieve evidence passage from backend.',
    });
  }
}

async function handleAuditExport() {
  if (!state.activeRunId) return;
  const dialog = document.getElementById('audit-dialog');
  const pre = document.getElementById('audit-json-content');
  const dlBtn = document.getElementById('download-audit-btn');
  if (!dialog || !pre) return;

  pre.textContent = 'Fetching rights-filtered audit bundle…';
  if (dlBtn) dlBtn.hidden = true;
  if (!dialog.open) dialog.showModal();

  try {
    const bundle = await getRunExport(state.activeRunId);
    state.lastAuditExport = bundle;
    pre.textContent = JSON.stringify(bundle, null, 2);
    if (dlBtn) dlBtn.hidden = false;
  } catch (err) {
    pre.textContent = `Audit export failed: ${err?.message || 'Unknown error'}`;
  }
}

function downloadAuditJson() {
  if (!state.lastAuditExport) return;
  const blob = new Blob([JSON.stringify(state.lastAuditExport, null, 2)], { type: 'application/json' });
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = `veridesk-audit-${state.activeRunId || 'run'}.json`;
  document.body.appendChild(a);
  a.click();
  document.body.removeChild(a);
  URL.revokeObjectURL(url);
}

async function handleShockSubmit(event) {
  event.preventDefault();
  const input = document.getElementById('shock-event-input');
  const hint = document.getElementById('shock-source-input');
  const errEl = document.getElementById('shock-form-error');

  if (!state.activeRunId || !input || isSubmittingShock) return;
  const text = input.value;
  if (!text.trim() || text.length > 12000) {
    if (errEl) {
      errEl.hidden = false;
      errEl.textContent = 'Shock text must be non-blank and between 1 and 12,000 characters.';
    }
    return;
  }

  isSubmittingShock = true;
  if (errEl) errEl.hidden = true;
  clearTimeout(shockPollTimer);
  state.shockComparisonState = 'pending';
  state.shockComparison = null;
  state.shockComparisonReason = null;

  try {
    const hintVal = hint ? hint.value : null;
    const sig = `${state.activeRunId}:${text}:${hintVal || ''}`;
    if (!pendingShockIdempotencyKey || pendingShockSignature !== sig) {
      pendingShockIdempotencyKey = createIdempotencyKey('shock');
      pendingShockSignature = sig;
    }
    const res = await shockAdapter.submitShock(
      state.activeRunId,
      { text, sourceHint: hintVal, mode: 'controlled' },
      pendingShockIdempotencyKey,
    );
    pendingShockIdempotencyKey = null;
    pendingShockSignature = null;
    state.shockChildRunId = res.run_id;
    state.shockChildRun = { run_id: res.run_id, status: res.status || 'queued', stage: 'queued' };
    syncUi();
    pollShockChildRun(res.run_id, 0);
  } catch (err) {
    state.shockComparisonState = 'unavailable';
    state.shockComparisonReason = err?.message || 'Shock submission unavailable.';
    if (errEl) {
      errEl.hidden = false;
      errEl.textContent = err?.message || 'Unable to submit Market Shock (check TASK 014 backend status).';
    }
    syncUi();
  } finally {
    isSubmittingShock = false;
  }
}

function pollShockChildRun(childRunId, attempt) {
  const delayMs = attempt < 20 ? 1500 : 3000;
  if (attempt > 90) {
    state.shockComparisonState = 'unavailable';
    state.shockComparisonReason = 'Shock child run polling timed out.';
    syncUi();
    return;
  }

  shockPollTimer = setTimeout(async () => {
    try {
      const child = await getRun(childRunId);
      if (state.shockChildRunId !== childRunId) return;
      state.shockChildRun = child;
      const status = String(child.status || '').toLowerCase();

      if (TERMINAL_RUN_STATUSES.has(status)) {
        const cmpResult = await shockAdapter.getComparison(childRunId);
        if (state.shockChildRunId !== childRunId) return;
        if (cmpResult.available && cmpResult.data) {
          state.shockComparisonState = 'completed';
          state.shockComparison = cmpResult.data;
          state.shockComparisonReason = null;
        } else {
          state.shockComparisonState = 'unavailable';
          state.shockComparison = null;
          state.shockComparisonReason = cmpResult.reason || 'Comparison endpoint unavailable.';
        }
        syncUi();
        return;
      }

      syncUi();
      pollShockChildRun(childRunId, attempt + 1);
    } catch (err) {
      if (state.shockChildRunId !== childRunId) return;
      state.shockComparisonState = 'unavailable';
      state.shockComparisonReason = err?.message || 'Shock status polling failed.';
      syncUi();
    }
  }, delayMs);
}

function bindEvents() {
  document.getElementById('session-toggle-btn')?.addEventListener('click', () => {
    const panel = document.getElementById('session-panel');
    if (panel) panel.hidden = !panel.hidden;
  });

  document.getElementById('session-form')?.addEventListener('submit', handleSessionSubmit);

  document.getElementById('company-select')?.addEventListener('change', (e) => {
    state.selectedCompanyId = e.target.value;
    syncUi();
  });

  document.getElementById('hero-run-btn')?.addEventListener('click', triggerBaselineRun);
  document.getElementById('primary-run-btn')?.addEventListener('click', triggerBaselineRun);
  document.getElementById('banner-retry-btn')?.addEventListener('click', triggerBaselineRun);

  document.getElementById('export-audit-btn')?.addEventListener('click', handleAuditExport);
  document.getElementById('download-audit-btn')?.addEventListener('click', downloadAuditJson);

  document.getElementById('shock-event-input')?.addEventListener('input', (e) => {
    const count = e.target.value.length;
    const counter = document.getElementById('shock-char-count');
    if (counter) counter.textContent = `${count.toLocaleString('en-IN')} / 12,000`;
    syncUi();
  });

  document.getElementById('shock-form')?.addEventListener('submit', handleShockSubmit);

  document.querySelectorAll('.tab-btn[data-filter]').forEach((btn) => {
    btn.addEventListener('click', () => {
      state.evidenceFilter = btn.dataset.filter || 'all';
      document.querySelectorAll('.tab-btn[data-filter]').forEach((b) => {
        const active = b === btn;
        b.classList.toggle('tab-btn--active', active);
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
