/**
 * VeriDesk Shared Page Utilities (TASK 024A.1)
 *
 * Handles mobile navigation toggle, dual-mode "Access research" / "Session information"
 * dialog (supported by POST /api/v1/sessions without inventing logout endpoints),
 * URL query parameter synchronization, and Methodology collapsed Technical Details.
 *
 * Never stores credentials, tokens, or sensitive payloads in localStorage/sessionStorage.
 */

import { createSession, getReadiness } from './api.js';

export function getQueryParam(name) {
  const params = new URLSearchParams(window.location.search);
  const val = params.get(name);
  return val && val.trim() ? val.trim() : null;
}

export function setQueryParams(updates) {
  const url = new URL(window.location.href);
  for (const [key, value] of Object.entries(updates)) {
    if (value === null || value === undefined || value === '') {
      url.searchParams.delete(key);
    } else {
      url.searchParams.set(key, String(value));
    }
  }
  window.history.replaceState({}, '', `${url.pathname}${url.search}${url.hash}`);
}

export function initMobileNav() {
  const btn = document.getElementById('mobile-menu-btn');
  const panel = document.getElementById('mobile-nav-panel');
  if (!btn || !panel) return;

  btn.addEventListener('click', () => {
    const expanded = btn.getAttribute('aria-expanded') === 'true';
    btn.setAttribute('aria-expanded', String(!expanded));
    panel.hidden = expanded;
  });

  panel.querySelectorAll('a').forEach((link) => {
    link.addEventListener('click', () => {
      btn.setAttribute('aria-expanded', 'false');
      panel.hidden = true;
    });
  });
}

/**
 * Wires up the accessible "Access research" / "Session information" modal dialog.
 * When unauthenticated, opens the access-code form.
 * When authenticated, opens a Session Information view with an option to switch
 * access code or dataset via POST /api/v1/sessions (no invented logout endpoint).
 */
export function initAuthDialog(options = {}) {
  const dialog = document.getElementById('auth-dialog');
  const titleEl = document.getElementById('auth-dialog-title');
  const openBtn = document.getElementById('auth-open-btn');
  const openMobileBtn = document.getElementById('auth-open-mobile-btn');
  const closeBtn = document.getElementById('auth-close-btn');
  const sessionView = document.getElementById('auth-session-view');
  const formView = document.getElementById('auth-form-view');
  const switchBtn = document.getElementById('auth-switch-btn');
  const form = document.getElementById('auth-form');
  const passcodeInput = document.getElementById('auth-passcode');
  const modeSelect = document.getElementById('auth-mode');
  const errEl = document.getElementById('auth-error');
  const submitBtn = document.getElementById('auth-submit-btn');

  let sessionInfo = {
    authenticated: false,
    mode: options.defaultMode || 'fixture',
    companiesCount: null,
    activeRunId: null,
  };

  if (!dialog) {
    return {
      open: () => {},
      close: () => {},
      setAuthenticated: () => {},
      setDefaultMode: () => {},
      setSessionInfo: () => {},
    };
  }

  const updateSessionInfoDom = () => {
    const statusEl = document.getElementById('session-info-status');
    const modeEl = document.getElementById('session-info-mode');
    const scopeEl = document.getElementById('session-info-scope');
    if (statusEl) {
      statusEl.textContent = sessionInfo.authenticated
        ? 'Active (authenticated via HttpOnly session cookie)'
        : 'Not authenticated';
    }
    if (modeEl) {
      modeEl.textContent =
        sessionInfo.mode === 'real'
          ? 'Rights-cleared market data'
          : 'Fictional demonstration data';
    }
    if (scopeEl) {
      const parts = [];
      if (typeof sessionInfo.companiesCount === 'number') {
        parts.push(`${sessionInfo.companiesCount} permitted company(ies)`);
      }
      if (sessionInfo.activeRunId) {
        parts.push(`Active run: ${sessionInfo.activeRunId}`);
      }
      scopeEl.textContent = parts.length ? parts.join(' · ') : 'Scoped to current browser session';
    }
  };

  const showView = (viewName) => {
    if (sessionView) sessionView.hidden = viewName !== 'session';
    if (formView) formView.hidden = viewName !== 'form';
    if (titleEl) {
      titleEl.textContent = viewName === 'session' ? 'Session information' : 'Access research';
    }
  };

  const open = (forceForm = false) => {
    if (errEl) {
      errEl.hidden = true;
      errEl.textContent = '';
    }
    updateSessionInfoDom();
    const shouldShowSession = Boolean(sessionInfo.authenticated && sessionView && !forceForm);
    showView(shouldShowSession ? 'session' : 'form');
    if (!dialog.open) dialog.showModal();
    if (!shouldShowSession && passcodeInput) {
      passcodeInput.focus();
    }
  };

  const close = () => {
    if (passcodeInput) passcodeInput.value = '';
    if (dialog.open) dialog.close();
  };

  const setAuthenticated = (isAuth) => {
    sessionInfo.authenticated = Boolean(isAuth);
    const label = sessionInfo.authenticated ? 'Session active' : 'Access research';
    if (openBtn) {
      openBtn.textContent = label;
      openBtn.setAttribute('aria-label', sessionInfo.authenticated ? 'View active session information' : 'Access research');
    }
    if (openMobileBtn) {
      openMobileBtn.textContent = label;
    }
    updateSessionInfoDom();
  };

  const setDefaultMode = (mode) => {
    if (mode === 'fixture' || mode === 'real') {
      sessionInfo.mode = mode;
      if (modeSelect) modeSelect.value = mode;
      updateSessionInfoDom();
    }
  };

  const setSessionInfo = (patch = {}) => {
    sessionInfo = { ...sessionInfo, ...patch };
    setAuthenticated(sessionInfo.authenticated);
  };

  if (options.defaultMode) {
    setDefaultMode(options.defaultMode);
  }

  openBtn?.addEventListener('click', () => open(false));
  openMobileBtn?.addEventListener('click', () => open(false));
  closeBtn?.addEventListener('click', close);
  switchBtn?.addEventListener('click', () => {
    showView('form');
    if (passcodeInput) passcodeInput.focus();
  });

  form?.addEventListener('submit', async (event) => {
    event.preventDefault();
    if (!passcodeInput || !passcodeInput.value.trim()) {
      if (errEl) {
        errEl.hidden = false;
        errEl.textContent = 'Please enter the demo access code.';
      }
      return;
    }

    const passcode = passcodeInput.value;
    const mode = modeSelect ? modeSelect.value : 'fixture';

    if (errEl) {
      errEl.hidden = true;
      errEl.textContent = '';
    }
    if (submitBtn) submitBtn.disabled = true;

    try {
      await createSession({ passcode, mode });
      passcodeInput.value = '';
      sessionInfo.mode = mode;
      setAuthenticated(true);
      close();
      if (typeof options.onAuthenticated === 'function') {
        await options.onAuthenticated(mode);
      }
    } catch (err) {
      passcodeInput.value = '';
      if (errEl) {
        errEl.hidden = false;
        errEl.textContent = err?.message || 'Access code could not be verified. Please try again.';
      }
    } finally {
      if (submitBtn) submitBtn.disabled = false;
    }
  });

  return { open, close, setAuthenticated, setDefaultMode, setSessionInfo };
}

export async function initMethodologyTechDetails() {
  const detailsEl = document.getElementById('methodology-tech-details');
  if (!detailsEl) return;

  const setField = (id, value) => {
    const node = document.getElementById(id);
    if (node) node.textContent = value;
  };

  const dot = document.getElementById('tech-readiness-dot');

  try {
    const r = await getReadiness();
    const dataMode = r.data_mode || r.mode?.data_mode || 'unknown';
    const modelMode = r.model_mode || r.mode?.model_mode || 'unknown';
    const dataLabel =
      dataMode === 'fixture' ? 'Fictional demonstration data' : dataMode === 'real' ? 'Real market data' : dataMode;
    const modelLabel =
      modelMode === 'mock' ? 'Simulated AI analysis' : modelMode === 'live' ? 'Live AI analysis' : modelMode;

    if (dot) dot.className = 'status-dot status-dot--ok';
    setField('tech-readiness-status', 'System ready');
    setField('tech-db-status', r.db_ok ? 'Connected' : 'Unavailable');
    setField('tech-data-mode', `${dataLabel} · ${modelLabel}`);
    setField('tech-model-id', r.configured_model || 'Simulated adapter');
    if (r.budget) {
      setField(
        'tech-queue-budget',
        `Queue: ${r.queue_pending ?? 0} pending · RPM: ${r.budget.rpm_used ?? 0}/${r.budget.rpm_limit ?? '—'} · RPD: ${r.budget.rpd_used ?? 0}/${r.budget.rpd_limit ?? '—'}`,
      );
    } else {
      setField('tech-queue-budget', `Queue: ${r.queue_pending ?? 0} pending`);
    }
  } catch (err) {
    if (dot) dot.className = 'status-dot status-dot--warn';
    setField('tech-readiness-status', err?.status === 503 ? 'Readiness checks reported blockers' : 'Backend unreachable');
    setField('tech-db-status', err?.payload?.db_ok ? 'Connected' : 'Unavailable');
    setField('tech-data-mode', 'Unavailable');
    setField('tech-model-id', err?.payload?.configured_model || '—');
    setField('tech-queue-budget', 'Unavailable');
  }
}

document.addEventListener('DOMContentLoaded', () => {
  initMobileNav();
  if (document.body.dataset.page === 'methodology') {
    initMethodologyTechDetails();
  }
});
