/**
 * VeriDesk Market Shock Laboratory Controller (TASK 024A.1)
 *
 * Manages market-lab.html: restores ?parent_id= and optional ?child_id= from URL
 * query parameters without accidentally starting new runs, validates baseline
 * eligibility, submits untrusted events with stable Idempotency-Key, polls child
 * run status, and loads parent-vs-child comparisons.
 */

import {
  ApiError,
  createIdempotencyKey,
  getCompanies,
  getReadiness,
  getRun,
  shockAdapter,
} from './api.js';
import {
  TERMINAL_RUN_STATUSES,
  createInitialState,
  deriveUiState,
  isParentShockEligible,
} from './state.js';
import { renderMarketLabPage } from './render.js';
import {
  getQueryParam,
  initAuthDialog,
  setQueryParams,
} from './shared.js';

const state = createInitialState();
let shockPollTimer = null;
let isSubmittingShock = false;
let pendingShockIdempotencyKey = null;
let pendingShockSignature = null;
let authDialog = null;
let sessionEpoch = 0;

function resetSessionState() {
  sessionEpoch += 1;
  clearTimeout(shockPollTimer);
  shockPollTimer = null;
  isSubmittingShock = false;
  pendingShockIdempotencyKey = null;
  pendingShockSignature = null;
  state.shockParentRunId = null;
  state.shockParentRun = null;
  state.shockChildRunId = null;
  state.shockChildRun = null;
  state.shockComparisonState = 'unavailable';
  state.shockComparison = null;
  state.shockComparisonReason = null;
  state.activeRunId = null;
  state.activeRun = null;
  state.companies = [];
  state.banner = null;
}

function syncSessionInfo() {
  authDialog?.setSessionInfo({
    authenticated: state.sessionAuthenticated,
    mode: state.sessionMode,
    companiesCount: state.companies.length || null,
    activeRunId: state.shockParentRunId,
  });
}

function syncUi() {
  state.uiState = deriveUiState(state);
  syncSessionInfo();
  renderMarketLabPage(state);
}

async function bootstrap() {
  try {
    const readiness = await getReadiness();
    state.readiness = readiness;
    state.readinessOk = true;
    state.sessionMode = readiness.data_mode || 'fixture';
    authDialog?.setDefaultMode(state.sessionMode);
  } catch (err) {
    if (err instanceof ApiError && err.status === 503) {
      state.readiness = err.payload;
      state.readinessOk = false;
    }
  }

  try {
    const res = await getCompanies();
    state.sessionAuthenticated = true;
    state.companies = Array.isArray(res) ? res : res?.companies || res?.items || [];
  } catch (err) {
    if (err instanceof ApiError && (err.status === 401 || err.status === 403)) {
      state.sessionAuthenticated = false;
      state.companies = [];
    }
  }

  const parentId = getQueryParam('parent_id');
  const childId = getQueryParam('child_id');
  state.shockParentRunId = parentId;
  state.shockChildRunId = childId;

  if (state.sessionAuthenticated && parentId) {
    await loadParentAndChild(parentId, childId);
  }

  syncUi();
}

async function loadParentAndChild(parentId, childId) {
  try {
    const parent = await getRun(parentId);
    state.shockParentRun = parent;
    state.activeRunId = parent.run_id || parentId;
    state.activeRun = parent;
    state.banner = null;
  } catch (err) {
    state.shockParentRun = null;
    if (err instanceof ApiError && err.status !== 404) {
      state.banner = {
        level: 'danger',
        title: 'Baseline report could not be loaded',
        message: err.message,
        meta: '',
        retryable: false,
      };
    }
    return;
  }

  if (childId && isParentShockEligible(state.shockParentRun)) {
    try {
      const child = await getRun(childId);
      if (child.parent_id !== parentId) {
        state.shockChildRunId = null;
        state.shockChildRun = null;
        state.shockComparisonState = 'unavailable';
        state.shockComparisonReason = 'Child run does not belong to the selected baseline parent.';
        setQueryParams({ child_id: null });
        return;
      }
      state.shockChildRun = child;
      const status = String(child.status || '').toLowerCase();
      if (TERMINAL_RUN_STATUSES.has(status)) {
        await fetchComparison(childId);
      } else {
        state.shockComparisonState = 'pending';
        pollShockChildRun(childId, 0);
      }
    } catch {
      state.shockChildRun = null;
      state.shockComparisonState = 'unavailable';
    }
  }
}

async function fetchComparison(childRunId) {
  const cmpResult = await shockAdapter.getComparison(childRunId);
  if (state.shockChildRunId !== childRunId) return;
  if (cmpResult.available && cmpResult.data) {
    state.shockComparisonState = 'completed';
    state.shockComparison = cmpResult.data;
    state.shockComparisonReason = null;
  } else {
    state.shockComparisonState = 'unavailable';
    state.shockComparison = null;
    state.shockComparisonReason = cmpResult.reason || 'Comparison is currently unavailable.';
  }
}

async function handleShockSubmit(event) {
  event.preventDefault();
  const input = document.getElementById('shock-event-input');
  const hint = document.getElementById('shock-source-input');
  const errEl = document.getElementById('shock-form-error');

  if (!state.shockParentRunId || !isParentShockEligible(state.shockParentRun) || !input || isSubmittingShock) {
    return;
  }

  const text = input.value;
  if (!text.trim() || text.length > 12000) {
    if (errEl) {
      errEl.hidden = false;
      errEl.textContent = 'Event text must be non-blank and between 1 and 12,000 characters.';
    }
    return;
  }

  isSubmittingShock = true;
  if (errEl) {
    errEl.hidden = true;
    errEl.textContent = '';
  }
  clearTimeout(shockPollTimer);
  state.banner = null;
  state.shockComparisonState = 'pending';
  state.shockComparison = null;
  state.shockComparisonReason = null;

  try {
    const hintVal = hint ? hint.value : null;
    const sig = `${state.shockParentRunId}:${text}:${hintVal || ''}`;
    if (!pendingShockIdempotencyKey || pendingShockSignature !== sig) {
      pendingShockIdempotencyKey = createIdempotencyKey('shock');
      pendingShockSignature = sig;
    }

    const res = await shockAdapter.submitShock(
      state.shockParentRunId,
      { text, sourceHint: hintVal, mode: 'controlled' },
      pendingShockIdempotencyKey,
    );
    pendingShockIdempotencyKey = null;
    pendingShockSignature = null;

    state.shockChildRunId = res.run_id;
    state.shockChildRun = { run_id: res.run_id, status: res.status || 'queued', stage: 'queued' };
    setQueryParams({ parent_id: state.shockParentRunId, child_id: res.run_id });
    syncUi();
    pollShockChildRun(res.run_id, 0);
  } catch (err) {
    state.shockComparisonState = 'unavailable';
    state.shockComparisonReason = err?.message || 'Event submission could not complete.';
    if (errEl) {
      errEl.hidden = false;
      errEl.textContent = err?.message || 'Unable to submit market event.';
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
    state.shockComparisonReason = 'Event replay polling timed out. Refresh to check again.';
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
        await fetchComparison(childRunId);
        syncUi();
        return;
      }

      syncUi();
      pollShockChildRun(childRunId, attempt + 1);
    } catch (err) {
      if (state.shockChildRunId !== childRunId) return;
      state.shockComparisonState = 'unavailable';
      state.shockComparisonReason = err?.message || 'Checking event replay status failed.';
      syncUi();
    }
  }, delayMs);
}

function bindEvents() {
  authDialog = initAuthDialog({
    onAuthenticated: async (mode) => {
      resetSessionState();
      const epoch = sessionEpoch;
      state.sessionAuthenticated = true;
      state.sessionMode = mode;
      try {
        const res = await getCompanies();
        if (epoch !== sessionEpoch) return;
        state.companies = Array.isArray(res) ? res : res?.companies || res?.items || [];
      } catch {
        if (epoch !== sessionEpoch) return;
        state.companies = [];
      }
      const parentId = getQueryParam('parent_id');
      const childId = getQueryParam('child_id');
      if (parentId) {
        state.shockParentRunId = parentId;
        state.shockChildRunId = childId;
        await loadParentAndChild(parentId, childId);
        if (epoch !== sessionEpoch) return;
        if (!state.shockParentRun) {
          state.shockParentRunId = null;
          state.shockChildRunId = null;
          setQueryParams({ parent_id: null, child_id: null });
        }
      }
      syncUi();
    },
  });

  document.getElementById('lab-auth-btn')?.addEventListener('click', () => authDialog?.open(true));

  document.getElementById('shock-event-input')?.addEventListener('input', (e) => {
    const count = e.target.value.length;
    const counter = document.getElementById('shock-char-count');
    if (counter) counter.textContent = `${count.toLocaleString('en-IN')} / 12,000`;
    syncUi();
  });

  document.getElementById('shock-form')?.addEventListener('submit', handleShockSubmit);
}

document.addEventListener('DOMContentLoaded', () => {
  bindEvents();
  bootstrap();
});
