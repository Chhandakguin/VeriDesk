/**
 * VeriDesk Home Page Controller (M2-6 — Claim-First Entry & Guest Onboarding)
 *
 * Powers index.html: readiness capability pills, 1-click passcode-free guest session
 * establishment, and the Claim-First Quick Verifier with 5 explicit UI states.
 */

import {
  ApiError,
  createIdempotencyKey,
  createSession,
  getClaimVerification,
  getCurrentSession,
  getReadiness,
  isAbortError,
  verifyClaim,
} from './api.js';
import { onLanguageChange } from './i18n.js';
import { renderClaimVerifier, renderReadinessCapabilities } from './render.js';
import { classifyUiRequestState, createInitialState } from './state.js';
import { bindCompanySearch, hydrateTermTips } from './ux.js';

const state = createInitialState();
let inFlightCtrl = null;
let lastClaimPayload = null;
let pendingIdemKey = null;
let pendingSig = null;

function nextSignal() {
  if (inFlightCtrl) inFlightCtrl.abort();
  if (typeof AbortController === 'undefined') return undefined;
  inFlightCtrl = new AbortController();
  return inFlightCtrl.signal;
}

function syncModeOptions() {
  const modeSel = document.getElementById('claim-mode-select');
  const fallbackWrap = document.getElementById('claim-fallback-wrap');
  const replayWrap = document.getElementById('claim-replay-wrap');
  const mode = modeSel ? modeSel.value : 'offline';
  state.claimExecutionMode = mode;
  if (fallbackWrap) fallbackWrap.hidden = mode !== 'live';
  if (replayWrap) replayWrap.hidden = mode !== 'replay';
}

function updateGuestBanner() {
  const guestBtn = document.getElementById('home-guest-btn');
  const sessionPill = document.getElementById('home-session-pill');
  if (guestBtn) {
    guestBtn.hidden = state.sessionAuthenticated;
  }
  if (sessionPill) {
    sessionPill.hidden = !state.sessionAuthenticated;
    sessionPill.textContent =
      state.sessionAuthKind === 'guest'
        ? 'Guest session active (fixture)'
        : `Session active (${state.sessionMode})`;
  }
}

function renderHome() {
  updateGuestBanner();
  renderReadinessCapabilities(state);
  renderClaimVerifier(state, {
    onSelectClaimReplay: (verificationId) => {
      const adv = document.getElementById('claim-advanced-options');
      const modeSel = document.getElementById('claim-mode-select');
      const replayInput = document.getElementById('claim-replay-id');
      if (adv) adv.open = true;
      if (modeSel) modeSel.value = 'replay';
      if (replayInput) replayInput.value = verificationId;
      syncModeOptions();
      replayInput?.focus?.();
    },
  });
}

async function ensureGuestSession() {
  if (state.sessionAuthenticated) return true;
  const sess = await createSession({ guest: true, mode: 'fixture' });
  state.sessionAuthenticated = true;
  state.sessionAuthKind = sess?.auth_kind || 'guest';
  state.sessionMode = sess?.mode || 'fixture';
  updateGuestBanner();
  return true;
}

async function pollVerification(verificationId, signal, attempt = 0) {
  if (attempt > 30) {
    throw new ApiError(504, { code: 'verification_timeout', message: 'Verification polling timed out.', retryable: true });
  }
  await new Promise((r) => setTimeout(r, 800));
  const res = await getClaimVerification(verificationId, signal);
  const st = String(res?.status || '').toLowerCase();
  if (st === 'completed' || st === 'failed') {
    return res;
  }
  return pollVerification(verificationId, signal, attempt + 1);
}

async function runClaimVerification(payload) {
  const signal = nextSignal();
  lastClaimPayload = payload;
  state.claimState = 'loading';
  state.claimError = null;
  renderHome();

  try {
    await ensureGuestSession();
    const sig = JSON.stringify(payload);
    if (!pendingIdemKey || pendingSig !== sig) {
      pendingIdemKey = createIdempotencyKey('clmv');
      pendingSig = sig;
    }

    let result = await verifyClaim(payload, pendingIdemKey, signal);
    if (result && result.status && !['completed', 'failed'].includes(String(result.status).toLowerCase()) && result.verification_id) {
      result = await pollVerification(result.verification_id, signal);
    }
    pendingIdemKey = null;
    pendingSig = null;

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
    if (isAbortError(err)) return;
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

  renderHome();
}

async function handleSubmit(event) {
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

async function bootstrapHome() {
  try {
    const readiness = await getReadiness();
    state.readiness = readiness;
    state.readinessOk = true;
  } catch (err) {
    if (err instanceof ApiError && err.status === 503) {
      state.readiness = err.payload;
      state.readinessOk = false;
    }
  }

  try {
    const session = await getCurrentSession();
    state.sessionAuthenticated = session?.authenticated === true;
    state.sessionAuthKind = state.sessionAuthenticated ? session.auth_kind : null;
    state.sessionMode = state.sessionAuthenticated ? session.mode : 'fixture';
  } catch {
    state.sessionAuthenticated = false;
    state.sessionAuthKind = null;
  }

  renderHome();
}

function bindHomeEvents() {
  window.addEventListener('veridesk:session-lost', () => {
    state.sessionAuthenticated = false;
    state.sessionAuthKind = null;
    state.sessionMode = 'fixture';
    updateGuestBanner();
  });
  syncModeOptions();

  bindCompanySearch(
    document.getElementById('claim-company-search-input'),
    document.getElementById('claim-company-select'),
    document.getElementById('claim-company-search-status'),
  );

  document.getElementById('claim-mode-select')?.addEventListener('change', syncModeOptions);

  document.getElementById('claim-text-input')?.addEventListener('input', (e) => {
    const counter = document.getElementById('claim-char-count');
    if (counter) counter.textContent = `${e.target.value.length} / 2,000`;
  });

  document.getElementById('home-claim-form')?.addEventListener('submit', handleSubmit);

  document.getElementById('claim-retry-btn')?.addEventListener('click', () => {
    if (lastClaimPayload) runClaimVerification(lastClaimPayload);
  });

  document.getElementById('home-guest-btn')?.addEventListener('click', async () => {
    try {
      await ensureGuestSession();
      renderHome();
    } catch (err) {
      state.claimState = classifyUiRequestState(err);
      state.claimError = { message: err?.message || 'Guest session unavailable.', code: err?.code };
      renderHome();
    }
  });

  document.querySelectorAll('[data-sample-claim]').forEach((btn) => {
    btn.addEventListener('click', () => {
      const inputEl = document.getElementById('claim-text-input');
      const companyEl = document.getElementById('claim-company-select');
      const counter = document.getElementById('claim-char-count');
      if (inputEl) {
        inputEl.value = btn.dataset.sampleClaim || '';
        if (counter) counter.textContent = `${inputEl.value.length} / 2,000`;
        inputEl.focus();
      }
      if (companyEl && btn.dataset.sampleCompany !== undefined) {
        companyEl.value = btn.dataset.sampleCompany;
      }
    });
  });

  onLanguageChange(() => {
    hydrateTermTips(document);
    renderHome();
  });
}

document.addEventListener('DOMContentLoaded', () => {
  bindHomeEvents();
  bootstrapHome();
});
