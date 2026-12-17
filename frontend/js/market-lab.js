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
  createSession,
  getCompanies,
  getCurrentSession,
  getReadiness,
  getRun,
  isAbortError,
  shockAdapter,
} from './api.js';
import {
  TERMINAL_RUN_STATUSES,
  createInitialState,
  deriveUiState,
  isParentShockEligible,
} from './state.js';
import { renderExecutionModeAndProvenance, renderMarketLabPage } from './render.js';
import { hydrateTermTips } from './ux.js';
import {
  getQueryParam,
  initAuthDialog,
  setQueryParams,
} from './shared.js';
import { onLanguageChange } from './i18n.js';

const state = createInitialState();
let shockPollTimer = null;
let isSubmittingShock = false;
let pendingShockIdempotencyKey = null;
let pendingShockSignature = null;
let authDialog = null;
let sessionEpoch = 0;

const controllers = new Map();
const opIds = {
  readiness: 0,
  companies: 0,
  restore: 0,
  submit: 0,
  poll: 0,
  comparison: 0,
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
    authKind: state.sessionAuthKind,
    mode: state.sessionMode,
    companiesCount: state.companies.length || null,
    activeRunId: state.shockParentRunId,
  });
}

function syncUi() {
  state.uiState = deriveUiState(state);
  syncSessionInfo();
  renderMarketLabPage(state);
  if (state.shockParentRun) {
    renderExecutionModeAndProvenance(state.shockParentRun);
  }
  const guestBtn = document.getElementById('lab-guest-btn');
  if (guestBtn) {
    guestBtn.hidden = state.sessionAuthenticated || state.readiness?.guest_sessions_enabled === false;
  }
}

async function bootstrap() {
  const epoch = sessionEpoch;
  const readinessOpId = ++opIds.readiness;
  const readinessSignal = nextSignal('readiness');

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
    }
  }

  try {
    const session = await getCurrentSession(nextSignal('session'));
    if (epoch !== sessionEpoch) return;
    state.sessionAuthenticated = session?.authenticated === true;
    state.sessionAuthKind = state.sessionAuthenticated ? session.auth_kind : null;
    if (state.sessionAuthenticated) {
      state.sessionMode = session.mode;
      const res = await getCompanies(nextSignal('companies'));
      if (epoch !== sessionEpoch) return;
      state.companies = Array.isArray(res) ? res : res?.companies || res?.items || [];
    }
  } catch (err) {
    if (epoch !== sessionEpoch || isAbortError(err)) return;
    if (err instanceof ApiError && (err.status === 401 || err.status === 403)) {
      state.sessionAuthenticated = false;
      state.sessionAuthKind = null;
      state.companies = [];
    }
  }

  if (epoch !== sessionEpoch) return;

  const parentId = getQueryParam('parent_id');
  const childId = getQueryParam('child_id');
  state.shockParentRunId = parentId;
  state.shockChildRunId = childId;

  if (state.sessionAuthenticated && parentId) {
    await loadParentAndChild(parentId, childId, epoch);
    if (epoch !== sessionEpoch) return;
  }

  syncUi();
}

async function loadParentAndChild(parentId, childId, expectedEpoch = sessionEpoch) {
  const opId = ++opIds.restore;
  const parentSignal = nextSignal('restore');
  try {
    const parent = await getRun(parentId, parentSignal);
    if (expectedEpoch !== sessionEpoch || opId !== opIds.restore || state.shockParentRunId !== parentId) return;
    state.shockParentRun = parent;
    state.activeRunId = parent.run_id || parentId;
    state.activeRun = parent;
    state.banner = null;
  } catch (err) {
    if (expectedEpoch !== sessionEpoch || opId !== opIds.restore || state.shockParentRunId !== parentId || isAbortError(err)) {
      return;
    }
    state.shockParentRun = null;
    if (err instanceof ApiError && err.status === 404) {
      state.shockParentRunId = null;
      state.shockChildRunId = null;
      setQueryParams({ parent_id: null, child_id: null });
      state.banner = {
        level: 'warn',
        title: 'Baseline report not found',
        message: 'This report is unavailable in the current session. Open a new research report to continue.',
        meta: '',
        retryable: false,
      };
    } else {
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
    const childSignal = nextSignal('restore');
    try {
      const child = await getRun(childId, childSignal);
      if (
        expectedEpoch !== sessionEpoch ||
        opId !== opIds.restore ||
        state.shockParentRunId !== parentId ||
        state.shockChildRunId !== childId
      ) {
        return;
      }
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
        await fetchComparison(childId, expectedEpoch);
      } else {
        state.shockComparisonState = 'pending';
        pollShockChildRun(childId, 0, expectedEpoch);
      }
    } catch (err) {
      if (
        expectedEpoch !== sessionEpoch ||
        opId !== opIds.restore ||
        state.shockParentRunId !== parentId ||
        state.shockChildRunId !== childId ||
        isAbortError(err)
      ) {
        return;
      }
      state.shockChildRun = null;
      state.shockComparisonState = 'unavailable';
      if (err instanceof ApiError && err.status === 404) {
        state.shockChildRunId = null;
        state.shockComparisonReason = 'The replay report is unavailable in this session.';
        setQueryParams({ child_id: null });
      } else {
        state.shockComparisonReason = err?.message || 'The replay report could not be loaded.';
      }
    }
  }
}

async function fetchComparison(childRunId, expectedEpoch = sessionEpoch) {
  const opId = ++opIds.comparison;
  const parentRunId = state.shockParentRunId;
  const signal = nextSignal('comparison');
  try {
    const cmpResult = await shockAdapter.getComparison(childRunId, signal);
    if (
      expectedEpoch !== sessionEpoch ||
      opId !== opIds.comparison ||
      state.shockParentRunId !== parentRunId ||
      state.shockChildRunId !== childRunId
    ) {
      return;
    }
    if (cmpResult.available && cmpResult.data) {
      state.shockComparisonState = 'completed';
      state.shockComparison = cmpResult.data;
      state.shockComparisonReason = null;
    } else {
      state.shockComparisonState = 'unavailable';
      state.shockComparison = null;
      state.shockComparisonReason = cmpResult.reason || 'Comparison is currently unavailable.';
    }
  } catch (err) {
    if (
      expectedEpoch !== sessionEpoch ||
      opId !== opIds.comparison ||
      state.shockParentRunId !== parentRunId ||
      state.shockChildRunId !== childRunId ||
      isAbortError(err)
    ) {
      return;
    }
    state.shockComparisonState = 'unavailable';
    state.shockComparison = null;
    state.shockComparisonReason = err?.message || 'Comparison could not be retrieved.';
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

  const epoch = sessionEpoch;
  const opId = ++opIds.submit;
  const parentRunId = state.shockParentRunId;
  const signal = nextSignal('submit');
  controllers.get('poll')?.abort();
  controllers.get('comparison')?.abort();
  opIds.poll += 1;
  opIds.comparison += 1;

  isSubmittingShock = true;
  if (errEl) {
    errEl.hidden = true;
    errEl.textContent = '';
  }
  clearTimeout(shockPollTimer);
  shockPollTimer = null;
  state.banner = null;
  state.shockComparisonState = 'pending';
  state.shockComparison = null;
  state.shockComparisonReason = null;

  try {
    const hintVal = hint ? hint.value : null;
    const sig = `${parentRunId}:${text}:${hintVal || ''}`;
    if (!pendingShockIdempotencyKey || pendingShockSignature !== sig) {
      pendingShockIdempotencyKey = createIdempotencyKey('shock');
      pendingShockSignature = sig;
    }

    const res = await shockAdapter.submitShock(
      parentRunId,
      { text, sourceHint: hintVal, mode: 'controlled' },
      pendingShockIdempotencyKey,
      signal,
    );
    if (epoch !== sessionEpoch || opId !== opIds.submit || state.shockParentRunId !== parentRunId) return;

    pendingShockIdempotencyKey = null;
    pendingShockSignature = null;

    state.shockChildRunId = res.run_id;
    state.shockChildRun = { run_id: res.run_id, status: res.status || 'queued', stage: 'queued' };
    setQueryParams({ parent_id: parentRunId, child_id: res.run_id });
    syncUi();
    pollShockChildRun(res.run_id, 0, epoch);
  } catch (err) {
    if (
      epoch !== sessionEpoch ||
      opId !== opIds.submit ||
      state.shockParentRunId !== parentRunId ||
      isAbortError(err)
    ) {
      return;
    }
    state.shockComparisonState = 'unavailable';
    state.shockComparisonReason = err?.message || 'Event submission could not complete.';
    if (errEl) {
      errEl.hidden = false;
      errEl.textContent = err?.message || 'Unable to submit market event.';
    }
    syncUi();
  } finally {
    if (epoch === sessionEpoch && opId === opIds.submit) {
      isSubmittingShock = false;
    }
  }
}

function pollShockChildRun(childRunId, attempt, expectedEpoch = sessionEpoch) {
  const opId = ++opIds.poll;
  const parentRunId = state.shockParentRunId;
  const delayMs = attempt < 20 ? 1500 : 3000;
  if (attempt > 90) {
    if (
      expectedEpoch !== sessionEpoch ||
      state.shockParentRunId !== parentRunId ||
      state.shockChildRunId !== childRunId
    ) {
      return;
    }
    state.shockComparisonState = 'unavailable';
    state.shockComparisonReason = 'Event replay polling timed out. Refresh to check again.';
    syncUi();
    return;
  }

  shockPollTimer = setTimeout(async () => {
    if (
      expectedEpoch !== sessionEpoch ||
      opId !== opIds.poll ||
      state.shockParentRunId !== parentRunId ||
      state.shockChildRunId !== childRunId
    ) {
      return;
    }
    const signal = nextSignal('poll');
    try {
      const child = await getRun(childRunId, signal);
      if (
        expectedEpoch !== sessionEpoch ||
        opId !== opIds.poll ||
        state.shockParentRunId !== parentRunId ||
        state.shockChildRunId !== childRunId
      ) {
        return;
      }
      state.shockChildRun = child;
      const status = String(child.status || '').toLowerCase();

      if (TERMINAL_RUN_STATUSES.has(status)) {
        await fetchComparison(childRunId, expectedEpoch);
        if (
          expectedEpoch !== sessionEpoch ||
          opId !== opIds.poll ||
          state.shockParentRunId !== parentRunId ||
          state.shockChildRunId !== childRunId
        ) {
          return;
        }
        syncUi();
        return;
      }

      syncUi();
      pollShockChildRun(childRunId, attempt + 1, expectedEpoch);
    } catch (err) {
      if (
        expectedEpoch !== sessionEpoch ||
        opId !== opIds.poll ||
        state.shockParentRunId !== parentRunId ||
        state.shockChildRunId !== childRunId ||
        isAbortError(err)
      ) {
        return;
      }
      state.shockComparisonState = 'unavailable';
      state.shockComparisonReason = err?.message || 'Checking event replay status failed.';
      syncUi();
    }
  }, delayMs);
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
      const companiesOpId = ++opIds.companies;
      const companiesSignal = nextSignal('companies');
      try {
        const res = await getCompanies(companiesSignal);
        if (epoch !== sessionEpoch || companiesOpId !== opIds.companies) return;
        state.companies = Array.isArray(res) ? res : res?.companies || res?.items || [];
      } catch (err) {
        if (epoch !== sessionEpoch || companiesOpId !== opIds.companies || isAbortError(err)) return;
        state.companies = [];
      }
      const parentId = getQueryParam('parent_id');
      const childId = getQueryParam('child_id');
      if (parentId) {
        state.shockParentRunId = parentId;
        state.shockChildRunId = childId;
        await loadParentAndChild(parentId, childId, epoch);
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
  document.getElementById('lab-guest-btn')?.addEventListener('click', async () => {
    try {
      const sess = await createSession({ guest: true, mode: 'fixture' });
      resetSessionState();
      const epoch = sessionEpoch;
      state.sessionAuthenticated = true;
      state.sessionAuthKind = sess?.auth_kind || 'guest';
      state.sessionMode = sess?.mode || 'fixture';
      const res = await getCompanies(nextSignal('companies'));
      if (epoch !== sessionEpoch) return;
      state.companies = Array.isArray(res) ? res : res?.companies || res?.items || [];
      syncUi();
    } catch (err) {
      state.banner = {
        level: 'danger',
        title: 'Guest session could not start',
        message: err?.message || 'Unable to start guest session.',
        meta: '',
        retryable: false,
      };
      syncUi();
    }
  });

  document.getElementById('shock-event-input')?.addEventListener('input', (e) => {
    const count = e.target.value.length;
    const counter = document.getElementById('shock-char-count');
    if (counter) counter.textContent = `${count.toLocaleString('en-IN')} / 12,000`;
    syncUi();
  });

  document.getElementById('shock-form')?.addEventListener('submit', handleShockSubmit);
  onLanguageChange(() => {
    hydrateTermTips(document);
    syncUi();
  });
}

document.addEventListener('DOMContentLoaded', () => {
  bindEvents();
  bootstrap();
});
