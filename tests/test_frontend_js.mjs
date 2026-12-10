import test from 'node:test';
import assert from 'node:assert/strict';

/**
 * Minimal in-memory DOM harness for testing VeriDesk frontend modules in Node
 * without external dependencies.
 */
function createDomHarness() {
  const elements = new Map();

  class FakeElement {
    constructor(tagName = 'div', id = '') {
      this.tagName = tagName.toUpperCase();
      this.id = id;
      this.className = '';
      this.hidden = false;
      this.disabled = false;
      this.open = false;
      this.value = '';
      this.href = '';
      this.target = '';
      this.rel = '';
      this.title = '';
      this.type = '';
      this.colSpan = 1;
      this.style = {};
      this.dataset = {};
      this.attributes = new Map();
      this.children = [];
      this.listeners = new Map();
      this._textContent = '';
      this.classList = {
        add: (...cls) => {
          const set = new Set(this.className.split(/\s+/).filter(Boolean));
          cls.forEach((c) => set.add(c));
          this.className = [...set].join(' ');
        },
        remove: (...cls) => {
          const set = new Set(this.className.split(/\s+/).filter(Boolean));
          cls.forEach((c) => set.delete(c));
          this.className = [...set].join(' ');
        },
        toggle: (c, force) => {
          const set = new Set(this.className.split(/\s+/).filter(Boolean));
          const has = set.has(c);
          const next = force !== undefined ? Boolean(force) : !has;
          if (next) set.add(c);
          else set.delete(c);
          this.className = [...set].join(' ');
        },
      };
    }

    get firstChild() {
      return this.children[0] || null;
    }

    get textContent() {
      if (this.children.length === 0) return this._textContent;
      return this._textContent + this.children.map((c) => c.textContent).join('');
    }

    set textContent(val) {
      this._textContent = val == null ? '' : String(val);
      this.children = [];
    }

    appendChild(child) {
      this.children.push(child);
      return child;
    }

    append(...nodes) {
      for (const n of nodes) this.appendChild(n);
    }

    removeChild(child) {
      const idx = this.children.indexOf(child);
      if (idx >= 0) this.children.splice(idx, 1);
      return child;
    }

    setAttribute(k, v) {
      this.attributes.set(k, String(v));
      if (k === 'id') {
        this.id = String(v);
        elements.set(this.id, this);
      }
    }

    getAttribute(k) {
      return this.attributes.get(k) ?? null;
    }

    addEventListener(type, fn) {
      if (!this.listeners.has(type)) this.listeners.set(type, []);
      this.listeners.get(type).push(fn);
    }

    async dispatchEvent(type, event = {}) {
      const handlers = this.listeners.get(type) || [];
      for (const fn of handlers) {
        await fn({ target: this, preventDefault: () => {}, ...event });
      }
    }

    querySelectorAll() {
      return [];
    }

    showModal() {
      this.open = true;
    }

    close() {
      this.open = false;
    }

    focus() {}
  }

  const register = (id, tag = 'div') => {
    const el = new FakeElement(tag, id);
    elements.set(id, el);
    return el;
  };

  const docListeners = new Map();
  globalThis.document = {
    body: { dataset: {} },
    activeElement: null,
    getElementById: (id) => elements.get(id) || null,
    createElement: (tag) => new FakeElement(tag),
    querySelectorAll: () => [],
    addEventListener: (type, fn) => {
      if (!docListeners.has(type)) docListeners.set(type, []);
      docListeners.get(type).push(fn);
    },
    async dispatchDomContentLoaded() {
      for (const fn of docListeners.get('DOMContentLoaded') || []) {
        await fn();
      }
    },
  };

  globalThis.window = {
    location: { href: 'http://localhost/research.html', search: '', pathname: '/research.html', hash: '' },
    history: { replaceState: (_s, _t, url) => { globalThis.window.location.href = `http://localhost${url}`; } },
  };

  return { elements, register, FakeElement };
}

const { register } = createDomHarness();

const {
  resolveClaimReference,
  derivePositionWeight,
  formatSubmittedScenario,
  formatPolicyPercentage,
} = await import('../frontend/js/state.js');

const {
  renderEvidenceDrawerContent,
  renderOverviewSnapshot,
  renderCommitteeTab,
  renderPortfolioTab,
  renderMarketLabPage,
} = await import('../frontend/js/render.js');

test('F3: resolveClaimReference resolves exact claim/evidence without unrelated fallback', () => {
  const decisions = [
    { evidence_id: 'ev_unrelated_verified', claim_id: 'cl_other', status: 'verified' },
    { evidence_id: 'ev_match_1', claim_id: 'cl_1', status: 'verified' },
  ];
  const runClaims = [
    { claim_id: 'cl_1', admission_status: 'verified', evidence_id: 'ev_match_1' },
    { claim_id: 'cl_quarantined', admission_status: 'quarantined', reason: 'unverified_external_allegation' },
  ];

  // Exact match
  const exact = resolveClaimReference('cl_1', { decisions, runClaims });
  assert.equal(exact.kind, 'evidence');
  assert.equal(exact.evidenceId, 'ev_match_1');

  // Calculation reference is distinguished from source passage
  const calc = resolveClaimReference('calc_forecast_20d', {
    decisions,
    runClaims,
    run: { forecasts: [{ calc_id: 'calc_forecast_20d', p: 0.61, k: 8, n: 12, event: '20d > 0%' }] },
  });
  assert.equal(calc.kind, 'calculation');
  assert.equal(calc.calculation.calc_id, 'calc_forecast_20d');
  assert.equal(calc.calculation.p, 0.61);

  // Unresolved reference MUST NOT fall back to ev_unrelated_verified
  const missing = resolveClaimReference('cl_nonexistent', { decisions, runClaims });
  assert.equal(missing.kind, 'unresolved');
  assert.equal(missing.evidenceId, undefined);
  assert.match(missing.reason, /No matching evidence record/i);

  // Quarantined claim without evidence_id is unresolved with its reason
  const quarantined = resolveClaimReference('cl_quarantined', { decisions, runClaims });
  assert.equal(quarantined.kind, 'unresolved');
  assert.equal(quarantined.reason, 'unverified_external_allegation');
});

test('F3: renderEvidenceDrawerContent clears stale passage during loading and error', () => {
  for (const id of [
    'drawer-loading',
    'drawer-error',
    'drawer-source-id',
    'drawer-excerpt',
    'drawer-locator',
    'drawer-origin',
    'drawer-pub-time',
    'drawer-ret-time',
    'drawer-flags',
    'drawer-compliance',
    'drawer-link',
  ]) {
    register(id);
  }

  // 1. Render a full detail first
  renderEvidenceDrawerContent({
    loading: false,
    detail: {
      evidence_id: 'ev_old',
      permitted_excerpt: 'Old sensitive passage text',
      passage_locator: 'page 4',
      origin_cluster: 'cluster_a',
      published_at: '2026-01-01',
      retrieved_at: '2026-01-02',
      status: 'verified',
      source_url: 'https://example.com/old',
    },
  });
  assert.equal(globalThis.document.getElementById('drawer-excerpt').textContent, 'Old sensitive passage text');
  assert.equal(globalThis.document.getElementById('drawer-locator').textContent, 'page 4');

  // 2. Transition to loading -> old passage and metadata must be cleared immediately
  renderEvidenceDrawerContent({ loading: true, refId: 'ev_new' });
  assert.equal(globalThis.document.getElementById('drawer-loading').hidden, false);
  assert.notEqual(globalThis.document.getElementById('drawer-excerpt').textContent, 'Old sensitive passage text');
  assert.equal(globalThis.document.getElementById('drawer-locator').textContent, '—');
  assert.equal(globalThis.document.getElementById('drawer-origin').textContent, '—');
  assert.equal(globalThis.document.getElementById('drawer-link').textContent, '—');

  // 3. Transition to error -> old passage remains cleared
  renderEvidenceDrawerContent({ loading: false, error: 'Not found', refId: 'cl_missing' });
  assert.equal(globalThis.document.getElementById('drawer-error').hidden, false);
  assert.equal(globalThis.document.getElementById('drawer-error').textContent, 'Not found');
  assert.notEqual(globalThis.document.getElementById('drawer-excerpt').textContent, 'Old sensitive passage text');
  assert.equal(globalThis.document.getElementById('drawer-locator').textContent, '—');
});

test('F5: derivePositionWeight enforces zero-NAV guard and renders quantity + run.policy', () => {
  assert.equal(derivePositionWeight({ market_value_paise: 2000000 }, 10000000), 0.2);
  assert.equal(derivePositionWeight({ market_value_paise: 2000000 }, 0), null);
  assert.equal(derivePositionWeight({ market_value_paise: 2000000 }, -500), null);
  assert.equal(derivePositionWeight({ market_value_paise: 2000000 }, null), null);
  assert.equal(formatPolicyPercentage(0.2), '20%');
  assert.equal(formatPolicyPercentage('0.08'), '8%');

  for (const id of [
    'portfolio-empty',
    'portfolio-content',
    'risk-veto-callout',
    'risk-abstain-callout',
    'risk-alloc-bar',
    'stress-tbody',
    'positions-tbody',
    'risk-state-badge',
    'risk-nav',
    'risk-cash',
    'risk-drawdown',
    'risk-limits',
    'risk-fees',
    'risk-stress',
    'risk-alloc-label',
    'risk-policy-hash',
    'risk-positions-hash',
  ]) {
    register(id);
  }

  renderPortfolioTab({
    activeRun: {
      status: 'completed',
      policy: {
        max_position_pct: 0.25,
        max_sector_pct: 0.4,
        stress_max_loss_pct: 0.12,
      },
      forecasts: [{ status: 'committed', p: 0.62 }],
      portfolio: {
        risk_state: 'normal',
        nav_paise: 10000000,
        cash_paise: 8500000,
        drawdown: 0,
        fees_paise: 1500,
        policy_hash: 'ph_1',
        positions_hash: 'posh_1',
        positions: [
          { company_id: 'CMP_A', quantity: 150, market_value_paise: 1500000 },
        ],
        stress: {
          worst_loss_paise: 450000,
          worst_loss_pct: 0.045,
          scenarios: [
            { scenario_name: 'Broad -10%', loss_paise: 150000, post_shock_nav_paise: 9850000, breached: false },
          ],
        },
      },
    },
  });

  assert.equal(globalThis.document.getElementById('risk-limits').textContent, '25% pos / 40% sec');
  const posRows = globalThis.document.getElementById('positions-tbody').children;
  assert.equal(posRows.length, 1);
  assert.equal(posRows[0].children[1].textContent, '150'); // pos.quantity
  assert.equal(posRows[0].children[3].textContent, '15.0%'); // derived from 1500000 / 10000000

  const stressRows = globalThis.document.getElementById('stress-tbody').children;
  assert.equal(stressRows[0].children[3].textContent, 'Within 12% budget');

  // Zero-NAV guard in DOM rendering
  renderPortfolioTab({
    activeRun: {
      status: 'completed',
      forecasts: [{ status: 'committed', p: 0.62 }],
      portfolio: {
        risk_state: 'normal',
        nav_paise: 0,
        cash_paise: 0,
        drawdown: 0,
        fees_paise: 0,
        positions: [{ company_id: 'CMP_A', quantity: 10, market_value_paise: 0 }],
        stress: { scenarios: [] },
      },
    },
  });
  const zeroNavRows = globalThis.document.getElementById('positions-tbody').children;
  assert.equal(zeroNavRows[0].children[3].textContent, '—');
});

test('F5: formatSubmittedScenario and renderMarketLabPage never render [object Object]', () => {
  assert.equal(formatSubmittedScenario({ description: 'Oil shock +20%', is_hypothetical: true }), 'Oil shock +20%');
  assert.equal(formatSubmittedScenario({ severity: 'high', factor: 2 }), 'severity: high, factor: 2');
  assert.equal(formatSubmittedScenario(null), null);

  for (const id of [
    'lab-no-baseline',
    'lab-workspace-content',
    'lab-baseline-company',
    'lab-baseline-asof',
    'lab-baseline-prob',
    'lab-back-to-report',
    'shock-event-input',
    'shock-source-input',
    'submit-shock-btn',
    'submit-shock-label',
    'lab-child-progress',
    'lab-results-empty',
    'lab-results-ready',
    'cmp-comparable-badge',
    'lab-verdict-card',
    'cmp-verdict-badge',
    'cmp-evidence-detail',
    'cmp-prob',
    'cmp-stress',
    'cmp-thesis',
    'cmp-reason-note',
    'invariant-status',
    'invariant-summary',
    'invariant-parent',
    'invariant-child',
    'invariant-policy',
    'invariant-reasons',
  ]) {
    register(id);
  }

  renderMarketLabPage({
    sessionAuthenticated: true,
    shockParentRunId: 'run_parent_1',
    shockParentRun: { run_id: 'run_parent_1', status: 'completed', company_ids: ['CMP_A'], as_of: '2026-12-10' },
    shockChildRunId: 'run_child_1',
    shockChildRun: { run_id: 'run_child_1', status: 'completed' },
    shockComparison: {
      comparable: true,
      submitted_evidence: {
        status: 'hypothetical',
        scenario: { description: 'Hypothetical tariff hike', is_hypothetical: true },
        reasons: ['hypothetical_scenario_excluded'],
      },
      invariants: { numerical_invariance_held: true },
    },
  });

  const detailText = globalThis.document.getElementById('cmp-evidence-detail').textContent;
  assert.match(detailText, /Hypothetical scenario: Hypothetical tariff hike/);
  assert.doesNotMatch(detailText, /\[object Object\]/);
});

test('F5: renderOverviewSnapshot uses run.company_ids and renderCommitteeTab labels CRO thesis as interpretation', () => {
  for (const id of [
    'overview-empty-state',
    'overview-run-summary',
    'overview-subject',
    'overview-asof',
    'overview-status-badge',
    'snap-forecast',
    'snap-forecast-sub',
    'snap-evidence',
    'snap-evidence-sub',
    'snap-risk',
    'snap-risk-sub',
    'ov-tel-run-id',
    'ov-tel-model',
    'ov-tel-tokens',
    'ov-tel-elapsed',
    'committee-empty',
    'committee-content',
    'cro-thesis',
    'cro-resolutions',
    'cro-disagreement',
    'cro-refs',
  ]) {
    register(id);
  }

  renderOverviewSnapshot({
    uiState: 'completed',
    selectedCompanyId: 'CMP_DROPDOWN_OTHER',
    companies: [
      { company_id: 'CMP_RUN_ACTUAL', ticker: 'ACME', name: 'Acme Ltd' },
      { company_id: 'CMP_DROPDOWN_OTHER', ticker: 'OTHER', name: 'Other Corp' },
    ],
    activeRun: {
      run_id: 'run_1',
      status: 'completed',
      company_ids: ['CMP_RUN_ACTUAL'],
    },
    evidenceList: [],
  });
  assert.equal(globalThis.document.getElementById('overview-subject').textContent, 'ACME — Acme Ltd');

  renderCommitteeTab(
    {
      activeRun: {
        status: 'completed',
        arguments: [],
        thesis: { thesis_inference: 'Demand remains resilient.', accepted_claim_ids: [] },
      },
      evidenceList: [],
      runClaims: [],
    },
    () => {},
  );
  assert.match(globalThis.document.getElementById('cro-thesis').textContent, /^Interpretation \(CRO synthesis\):/);
});

test('F4: sessionEpoch async race isolates stale responses in both resolution orders', async () => {
  // Fresh DOM harness for research.js controller test
  const h = createDomHarness();
  for (const id of [
    'auth-dialog',
    'auth-dialog-title',
    'auth-open-btn',
    'auth-open-mobile-btn',
    'auth-close-btn',
    'auth-session-view',
    'auth-form-view',
    'auth-switch-btn',
    'auth-form',
    'auth-passcode',
    'auth-mode',
    'auth-error',
    'auth-submit-btn',
    'company-select',
    'primary-run-btn',
    'primary-run-label',
    'export-audit-btn',
    'global-banner',
    'global-banner-title',
    'global-banner-message',
    'global-banner-meta',
    'banner-retry-btn',
    'progress-card',
    'progress-stages',
    'evidence-drawer',
    'audit-dialog',
  ]) {
    h.register(id);
  }

  let deferredRun1;
  let deferredCompanies2;
  let callCount = 0;

  globalThis.fetch = (url, init = {}) => {
    const path = String(url);
    if (path.endsWith('/readiness')) {
      return Promise.resolve({ ok: true, status: 200, text: async () => JSON.stringify({ data_mode: 'fixture' }) });
    }
    if (path.endsWith('/sessions')) {
      return Promise.resolve({ ok: true, status: 201, text: async () => JSON.stringify({ ok: true }) });
    }
    if (path.endsWith('/companies')) {
      callCount += 1;
      if (callCount === 1) {
        return Promise.resolve({
          ok: true,
          status: 200,
          text: async () => JSON.stringify({ companies: [{ company_id: 'CMP_OLD', ticker: 'OLD' }] }),
        });
      }
      if (callCount === 2) {
        // Second auth call: slow companies response
        return new Promise((resolve, reject) => {
          deferredCompanies2 = { resolve, reject, signal: init.signal };
        });
      }
      return Promise.resolve({
        ok: true,
        status: 200,
        text: async () => JSON.stringify({ companies: [{ company_id: 'CMP_NEW', ticker: 'NEW' }] }),
      });
    }
    if (path.endsWith('/runs')) {
      return new Promise((resolve, reject) => {
        deferredRun1 = { resolve, reject, signal: init.signal };
      });
    }
    return Promise.resolve({ ok: true, status: 200, text: async () => '{}' });
  };

  await import(`../frontend/js/research.js?race=${Date.now()}`);
  await globalThis.document.dispatchDomContentLoaded();
  await new Promise((r) => setTimeout(r, 20));

  // Start a slow POST /runs in session 1
  const runBtn = h.elements.get('primary-run-btn');
  await runBtn.dispatchEvent('click');
  assert.ok(deferredRun1, 'Expected createRun fetch to be in flight');

  // Switch session while createRun is still in flight -> aborts & increments sessionEpoch
  const passcodeInput = h.elements.get('auth-passcode');
  const authForm = h.elements.get('auth-form');
  passcodeInput.value = 'demo-code-2';
  const authPromise2 = authForm.dispatchEvent('submit');
  await new Promise((r) => setTimeout(r, 10));

  assert.equal(deferredRun1.signal.aborted, true, 'Old createRun signal must be aborted on session switch');

  // Order A: Old createRun resolves AFTER session switch (even if fetch ignored abort)
  deferredRun1.resolve({
    ok: true,
    status: 202,
    text: async () => JSON.stringify({ run_id: 'run_stale_1', status: 'queued' }),
  });
  await new Promise((r) => setTimeout(r, 10));
  assert.equal(h.elements.get('export-audit-btn').disabled, true, 'Stale run_1 must not activate in session 2');
  assert.doesNotMatch(globalThis.window.location.href, /run_stale_1/);

  // Order B: Switch session a 3rd time while session 2's getCompanies is still in flight,
  // resolve session 3 first, then resolve stale session 2's getCompanies
  passcodeInput.value = 'demo-code-3';
  await authForm.dispatchEvent('submit');
  await new Promise((r) => setTimeout(r, 10));
  assert.equal(h.elements.get('company-select').value, 'CMP_NEW');

  deferredCompanies2.resolve({
    ok: true,
    status: 200,
    text: async () => JSON.stringify({ companies: [{ company_id: 'CMP_STALE_2', ticker: 'STALE2' }] }),
  });
  await authPromise2;
  await new Promise((r) => setTimeout(r, 10));
  assert.equal(h.elements.get('company-select').value, 'CMP_NEW', 'Stale session 2 companies must not overwrite session 3');
});
