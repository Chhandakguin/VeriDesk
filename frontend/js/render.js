/**
 * VeriDesk Safe DOM Renderer (TASK 015A)
 *
 * SECURITY INVARIANT (SEC-01):
 * Every backend string, evidence excerpt, model argument, and citation is rendered strictly
 * via `.textContent` and `document.createElement()`. `innerHTML` is NEVER used.
 * External citation links are validated against `^https://` before creating `<a>` elements.
 */

import {
  extractPrimaryForecast,
  getDominantCtaKey,
  isParentShockEligible,
  isRiskVetoed,
  mapBackendStageToIndex,
} from './state.js';

const INR_FORMATTER = new Intl.NumberFormat('en-IN', {
  style: 'currency',
  currency: 'INR',
  maximumFractionDigits: 2,
});

function el(id) {
  return document.getElementById(id);
}

function setText(id, value, fallback = '—') {
  const node = el(id);
  if (!node) return;
  if (value === null || value === undefined || value === '') {
    node.textContent = fallback;
  } else {
    node.textContent = String(value);
  }
}

function clearChildren(node) {
  if (!node) return;
  while (node.firstChild) {
    node.removeChild(node.firstChild);
  }
}

function formatPaise(paise) {
  if (typeof paise !== 'number' || !Number.isFinite(paise)) return '—';
  return INR_FORMATTER.format(paise / 100);
}

function formatPercent(ratio) {
  if (typeof ratio !== 'number' || !Number.isFinite(ratio)) return '—';
  return `${(ratio * 100).toFixed(1)}%`;
}

function setBadge(id, text, variant = 'neutral') {
  const node = el(id);
  if (!node) return;
  node.textContent = text;
  node.className = `badge badge--${variant}`;
}

function isSafeHttpsUrl(url) {
  if (typeof url !== 'string') return false;
  try {
    const parsed = new URL(url);
    return parsed.protocol === 'https:';
  } catch {
    return false;
  }
}

function applyDominantCta(state) {
  const dominant = getDominantCtaKey(state);
  const heroBtn = el('hero-run-btn');
  const cmdBtn = el('primary-run-btn');
  const shockBtn = el('submit-shock-btn');
  const retryBtn = el('banner-retry-btn');

  const pairs = [
    ['hero_run', heroBtn],
    ['command_run', cmdBtn],
    ['shock_submit', shockBtn],
    ['retry', retryBtn],
  ];

  for (const [key, btn] of pairs) {
    if (!btn) continue;
    btn.classList.remove('btn-primary', 'btn-outline');
    if (key === dominant && !btn.disabled) {
      btn.classList.add('btn-primary');
    } else {
      btn.classList.add('btn-outline');
    }
  }
}

export function renderReadinessAndProvenance(state) {
  const r = state.readiness;
  const dot = el('readiness-dot');
  const label = el('readiness-label');
  const prov = el('provenance-label');

  if (!r) {
    if (dot) dot.className = 'status-dot status-dot--warn';
    if (label) label.textContent = 'Backend unreachable';
    if (prov) {
      prov.textContent = 'Backend configuration unavailable';
      prov.className = 'badge badge--warn';
    }
    setText('sys-mode-detail', 'Unavailable');
    setText('sys-model-detail', '—');
    setText('sys-budget-detail', '—');
    return;
  }

  const dataMode = r.data_mode || r.mode?.data_mode || 'unknown';
  const modelMode = r.model_mode || r.mode?.model_mode || 'unknown';
  const dataLabel = dataMode === 'fixture' ? 'Demonstration data' : dataMode === 'real' ? 'Real market data' : `Data: ${dataMode}`;
  const modelLabel = modelMode === 'mock' ? 'Simulated AI analysis' : modelMode === 'live' ? 'Live AI analysis' : `Model: ${modelMode}`;

  if (state.readinessOk) {
    if (dot) dot.className = 'status-dot status-dot--ok';
    if (label) label.textContent = 'System ready';
  } else {
    if (dot) dot.className = 'status-dot status-dot--danger';
    if (label) label.textContent = 'Readiness blocked (503)';
  }

  const isSynthetic = dataMode === 'fixture' || modelMode === 'mock';
  if (prov) {
    prov.textContent = `${dataLabel} · ${modelLabel}`;
    prov.className = isSynthetic ? 'badge badge--warn' : 'badge badge--ok';
  }

  setText('sys-mode-detail', `${dataLabel} · ${modelLabel} (DB: ${r.db_ok ? 'OK' : 'Blocked'})`);
  setText('sys-model-detail', r.configured_model || 'Mock adapter');
  if (r.budget) {
    setText(
      'sys-budget-detail',
      `Queue: ${r.queue_pending ?? 0} pending · RPM: ${r.budget.rpm_used ?? 0}/${r.budget.rpm_limit ?? '—'} · RPD: ${r.budget.rpd_used ?? 0}/${r.budget.rpd_limit ?? '—'}`,
    );
  } else {
    setText('sys-budget-detail', `Queue: ${r.queue_pending ?? 0} pending`);
  }
}

export function renderSessionPanel(state) {
  const panel = el('session-panel');
  const toggleBtn = el('session-toggle-btn');
  if (state.sessionAuthenticated) {
    setBadge('session-status-badge', `[✓] Session active (${state.sessionMode})`, 'ok');
    if (toggleBtn) toggleBtn.textContent = 'Session active';
  } else {
    setBadge('session-status-badge', '[!] Not authenticated', 'warn');
    if (toggleBtn) toggleBtn.textContent = 'Session access';
    if (panel) panel.hidden = false;
  }
}

export function renderCompanies(state) {
  const select = el('company-select');
  const helper = el('cmd-helper');
  if (!select) return;

  const prev = state.selectedCompanyId;
  clearChildren(select);

  if (!state.sessionAuthenticated) {
    const opt = document.createElement('option');
    opt.value = '';
    opt.textContent = 'Establish session to load permitted companies…';
    select.appendChild(opt);
    select.disabled = true;
    setText('cmd-helper', 'Authenticate above to retrieve GET /api/v1/companies.');
    return;
  }

  if (!state.companies.length) {
    const opt = document.createElement('option');
    opt.value = '';
    opt.textContent = 'No permitted companies returned by backend';
    select.appendChild(opt);
    select.disabled = true;
    setText('cmd-helper', 'Backend returned an empty company universe.');
    return;
  }

  const placeholder = document.createElement('option');
  placeholder.value = '';
  placeholder.textContent = 'Select session-permitted company…';
  select.appendChild(placeholder);

  for (const c of state.companies) {
    const opt = document.createElement('option');
    const id = c.company_id || c.id || c.ticker || c.symbol || '';
    const symbol = c.ticker || c.symbol || id;
    const name = c.name || c.company_name || '';
    const sector = c.sector ? ` · ${c.sector}` : '';
    const freshness = c.latest_session || c.freshness ? ` [${c.latest_session || c.freshness}]` : '';
    opt.value = id;
    opt.textContent = name ? `${symbol} — ${name}${sector}${freshness}` : `${symbol}${sector}${freshness}`;
    select.appendChild(opt);
  }

  select.disabled = state.uiState === 'queued' || state.uiState === 'running';
  if (prev && state.companies.some((c) => (c.company_id || c.id || c.symbol) === prev)) {
    select.value = prev;
  }

  const selected = state.companies.find((c) => (c.company_id || c.id || c.symbol) === select.value);
  setText('cmd-asof', selected?.as_of || selected?.latest_session || state.activeRun?.as_of || '—');
  setText('cmd-benchmark', selected?.benchmark_id || selected?.benchmark || extractPrimaryForecast(state.activeRun)?.benchmark_id || '—');
  if (helper) {
    helper.textContent = `${state.companies.length} session-permitted subject(s) loaded from backend.`;
  }
}

export function renderBanner(state) {
  const banner = el('global-banner');
  const retryBtn = el('banner-retry-btn');
  if (!banner) return;

  if (!state.banner) {
    banner.hidden = true;
    if (retryBtn) retryBtn.hidden = true;
    return;
  }

  banner.hidden = false;
  banner.className = state.banner.level === 'danger' ? 'banner banner--danger' : 'banner';
  setText('global-banner-title', state.banner.title, 'Notice');
  setText('global-banner-message', state.banner.message, '');
  setText('global-banner-meta', state.banner.meta, '');

  if (retryBtn) {
    retryBtn.hidden = !state.banner.retryable;
    retryBtn.disabled = state.uiState === 'queued' || state.uiState === 'running';
  }
}

export function renderPipeline(state) {
  const run = state.activeRun;
  const stagesEl = el('pipeline-stages');

  setText('tel-run-id', run?.run_id || state.activeRunId || '—');
  setText('tel-status', run?.status || state.uiState || 'Idle');
  setText('tel-stage', run?.stage || '—');
  setText('tel-model', run?.usage?.model_id || run?.manifest?.model_id || run?.model_id || state.readiness?.configured_model || '—');

  const usage = run?.usage || run?.usage_json;
  if (usage && (usage.input_tokens != null || usage.output_tokens != null)) {
    setText('tel-tokens', `${usage.input_tokens ?? 0} in / ${usage.output_tokens ?? 0} out`);
  } else {
    setText('tel-tokens', '—');
  }

  if (state.activeRunStartedAt) {
    const secs = ((Date.now() - state.activeRunStartedAt) / 1000).toFixed(1);
    setText('tel-elapsed', `${secs}s`);
  } else {
    setText('tel-elapsed', '—');
  }

  if (!stagesEl) return;
  const currentStage = String(run?.stage || '').toLowerCase();
  const status = String(run?.status || '').toLowerCase();
  const isDone = status === 'complete' || status === 'completed';
  const activeIdx = isDone ? 8 : mapBackendStageToIndex(currentStage);
  const isHalted = status === 'failed' || status === 'partial';

  const items = stagesEl.querySelectorAll('li[data-stage]');
  items.forEach((li, idx) => {
    li.className = 'stage-step';
    if (!run || activeIdx < 0) return;
    if (idx < activeIdx || (isDone && idx <= activeIdx)) {
      li.classList.add('stage-step--done');
    } else if (idx === activeIdx) {
      li.classList.add(isHalted ? 'stage-step--halted' : 'stage-step--active');
    }
  });
}

export function renderExecutiveSummary(state) {
  const run = state.activeRun;
  const brief = run?.brief;
  const forecast = extractPrimaryForecast(run);

  if (run) {
    const dataMode = run.mode?.data_mode || run.data_mode || state.readiness?.data_mode || 'unknown';
    const modelMode = run.mode?.model_mode || run.model_mode || state.readiness?.model_mode || 'unknown';
    setText('exec-provenance', `Run ${run.run_id || '—'} · as-of ${run.as_of || '—'} · ${dataMode} / ${modelMode}`);
  } else {
    setText('exec-provenance', 'No active research run');
  }

  // Plain-language Investor Brief
  if (brief && typeof brief === 'object') {
    setBadge('brief-status-tag', '[✓] Validated brief', 'ok');
    setText('brief-known', brief.what_is_known || brief.summary || brief.known, '—');
    setText('brief-opposing', brief.strongest_opposing_view || brief.opposing_view, '—');
    setText('brief-uncertain', brief.what_remains_uncertain || brief.uncertainty, '—');
    setText('brief-invalidate', brief.invalidation_conditions || brief.what_could_invalidate, '—');
    if (Array.isArray(brief.glossary) && brief.glossary.length) {
      setText(
        'brief-glossary',
        brief.glossary.map((g) => `${g.term}: ${g.definition}`).join(' · '),
      );
    } else {
      setText('brief-glossary', brief.glossary || 'No glossary terms provided.');
    }
  } else if (typeof brief === 'string' && brief.trim()) {
    setBadge('brief-status-tag', '[✓] Validated brief', 'ok');
    setText('brief-known', brief);
    setText('brief-opposing', '—');
    setText('brief-uncertain', '—');
    setText('brief-invalidate', '—');
    setText('brief-glossary', '—');
  } else {
    setBadge('brief-status-tag', run ? 'Pending commit' : 'Awaiting execution', 'neutral');
    setText('brief-known', run ? 'Investor brief renders after validated run commit.' : 'No verified findings yet. Run the research committee to render admitted evidence.');
    setText('brief-opposing', '—');
    setText('brief-uncertain', '—');
    setText('brief-invalidate', '—');
    setText('brief-glossary', 'Plain-language term definitions returned by Investor Education appear here.');
  }

  // Deterministic Probabilistic Forecast
  const abstainBox = el('forecast-abstain-box');
  const barFill = el('forecast-bar-fill');

  if (!forecast) {
    setBadge('forecast-state-badge', run ? 'Pending' : 'Idle', 'neutral');
    setText('forecast-prob', '—');
    setText('forecast-eligibility-note', 'No active forecast');
    setText('forecast-event', 'Event & horizon: Awaiting backend forecast contract.');
    if (barFill) barFill.style.width = '0%';
    if (abstainBox) abstainBox.hidden = true;
    setText('forecast-sample', '—');
    setText('forecast-date', '—');
    setText('forecast-benchmark', '—');
    setText('forecast-method', '—');
    return;
  }

  const isAbstained =
    String(forecast.status || '').toLowerCase() === 'abstained' ||
    forecast.p === null ||
    forecast.p === undefined;

  setText('forecast-event', forecast.event || 'Event contract returned without description.');
  setText('forecast-sample', forecast.n != null ? `k = ${forecast.k ?? '—'} / n = ${forecast.n}` : '—');
  setText('forecast-date', forecast.target_date || forecast.target_session || '—');
  setText('forecast-benchmark', forecast.benchmark_id || 'Absolute return (no benchmark)');
  setText('forecast-method', forecast.method_version || '—');

  if (isAbstained) {
    setBadge('forecast-state-badge', '[—] Abstained', 'neutral');
    setText('forecast-prob', '—');
    setText('forecast-eligibility-note', 'Forecast abstained (no probability committed)');
    if (barFill) barFill.style.width = '0%';
    if (abstainBox) abstainBox.hidden = false;
    setText('forecast-abstain-reason', forecast.abstain_reason || 'Insufficient eligible historical evidence or calendar data.');
  } else {
    const pNum = Number(forecast.p);
    const pct = Number.isFinite(pNum) ? Math.max(0, Math.min(100, pNum * 100)) : 0;
    const aboveHeuristic = pNum > 0.55;
    setBadge('forecast-state-badge', '[✓] Committed', 'ok');
    setText('forecast-prob', Number.isFinite(pNum) ? `${pct.toFixed(1)}%` : '—');
    setText(
      'forecast-eligibility-note',
      aboveHeuristic
        ? 'Above 55% policy heuristic (subject to risk engine)'
        : 'Committed forecast ≤55% heuristic (portfolio ineligible, NOT abstained)',
    );
    if (barFill) barFill.style.width = `${pct}%`;
    if (abstainBox) abstainBox.hidden = true;
  }
}

function renderClaimChips(containerId, claimIds, onClaimClick) {
  const container = el(containerId);
  if (!container) return;
  clearChildren(container);

  if (!Array.isArray(claimIds) || claimIds.length === 0) {
    const empty = document.createElement('span');
    empty.className = 'text-muted';
    empty.textContent = '0 claims';
    container.appendChild(empty);
    return;
  }

  for (const cid of claimIds) {
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'claim-chip tech-mono';
    btn.textContent = String(cid);
    btn.addEventListener('click', () => onClaimClick(String(cid), btn));
    container.appendChild(btn);
  }
}

export function renderCommittee(state, onClaimClick) {
  const run = state.activeRun;
  const rawArgs = Array.isArray(run?.arguments) ? run.arguments : [];

  const roleMap = [
    { key: 'fundamental', match: /fundamental/i },
    { key: 'market', match: /market/i },
    { key: 'quant', match: /quant/i },
  ];

  for (const { key, match } of roleMap) {
    const arg = rawArgs.find(
      (a) => match.test(String(a.role || '')) && !/challenge/i.test(String(a.phase || '')),
    );
    if (!arg) {
      setBadge(`stance-${key}`, 'Awaiting', 'neutral');
      setText(`findings-${key}`, 'No validated findings yet.');
      setText(`uncertainty-${key}`, '—');
      renderClaimChips(`claims-${key}`, [], onClaimClick);
      continue;
    }

    const payload = arg.validated_payload || arg.payload || arg;
    setBadge(`stance-${key}`, payload.stance || arg.status || 'Submitted', 'ok');
    setText(`findings-${key}`, payload.inference || payload.summary || '—');
    const unc = Array.isArray(payload.uncertainty) ? payload.uncertainty.join(' · ') : payload.uncertainty;
    setText(`uncertainty-${key}`, unc || '—');
    renderClaimChips(`claims-${key}`, payload.supporting_claim_ids || [], onClaimClick);
  }

  // Ring cross-examination
  const challenges = rawArgs.filter((a) => /challenge/i.test(String(a.phase || '')));
  const findChallenge = (roleRegex) => challenges.find((c) => roleRegex.test(String(c.role || '')));

  const pairs = [
    { id: 'cross-f-m', rec: findChallenge(/fundamental/i) },
    { id: 'cross-m-q', rec: findChallenge(/market/i) },
    { id: 'cross-q-f', rec: findChallenge(/quant/i) },
  ];

  for (const { id, rec } of pairs) {
    if (!rec) {
      setText(id, 'No validated challenge recorded yet.');
      setText(`${id}-unresolved`, '');
      continue;
    }
    const p = rec.validated_payload || rec.payload || rec;
    setText(id, p.objection || p.inference || '—');
    const unresolved = p.unresolved_issue || (Array.isArray(p.uncertainty) && p.uncertainty.length ? p.uncertainty.join(' · ') : '');
    setText(`${id}-unresolved`, unresolved ? `Unresolved: ${unresolved}` : '');
  }

  // CRO Adjudication
  const thesisObj = run?.thesis;
  const t = thesisObj?.validated_payload || thesisObj?.payload || thesisObj;
  if (!t) {
    setText('cro-thesis', 'Awaiting committee adjudication.');
    setText('cro-resolutions', '—');
    setText('cro-disagreement', '—');
    renderClaimChips('cro-refs', [], onClaimClick);
    return;
  }

  setText('cro-thesis', t.thesis_inference || t.inference || t.summary || 'Adjudication committed.');
  const resolutions = Array.isArray(t.conflict_resolutions)
    ? t.conflict_resolutions.map((r) => (typeof r === 'string' ? r : r.resolution || JSON.stringify(r))).join(' · ')
    : t.conflict_resolutions;
  setText('cro-resolutions', resolutions || '—');
  const disagreement = Array.isArray(t.remaining_disagreement)
    ? t.remaining_disagreement.join(' · ')
    : t.remaining_disagreement;
  setText('cro-disagreement', disagreement || 'None recorded');
  renderClaimChips('cro-refs', t.accepted_claim_ids || [], onClaimClick);
}

export function renderEvidenceFirewall(state, onInspectEvidence) {
  const tbody = el('firewall-tbody');
  if (!tbody) return;
  clearChildren(tbody);

  const items = Array.isArray(state.evidenceList) ? state.evidenceList : [];
  const admitted = items.filter((i) => String(i.status || i.admission_status || '').toLowerCase() === 'verified' || String(i.admission_status || '').toLowerCase() === 'admitted');
  const excluded = items.filter((i) => !admitted.includes(i));

  setText('fw-admitted-count', admitted.length, '0');
  setText('fw-quarantined-count', excluded.length, '0');

  const visible =
    state.evidenceFilter === 'admitted'
      ? admitted
      : state.evidenceFilter === 'excluded'
        ? excluded
        : items;

  if (!visible.length) {
    const tr = document.createElement('tr');
    const td = document.createElement('td');
    td.colSpan = 4;
    td.className = 'empty-cell';
    td.textContent = items.length ? 'No evidence items match this filter.' : 'No evidence records ingested yet.';
    tr.appendChild(td);
    tbody.appendChild(tr);
    return;
  }

  for (const item of visible) {
    const tr = document.createElement('tr');

    const tdId = document.createElement('td');
    tdId.className = 'tech-mono';
    tdId.textContent = item.claim_id || item.evidence_id || item.id || '—';

    const tdStatus = document.createElement('td');
    const statusText = String(item.status || item.admission_status || 'unknown');
    const badge = document.createElement('span');
    const stLower = statusText.toLowerCase();
    const variant =
      stLower === 'verified' || stLower === 'admitted'
        ? 'ok'
        : stLower === 'suspicious' || stLower === 'contradicted'
          ? 'danger'
          : 'warn';
    badge.className = `badge badge--${variant}`;
    badge.textContent = statusText;
    tdStatus.appendChild(badge);

    const tdReason = document.createElement('td');
    const origin = item.origin_cluster ? `Origin: ${item.origin_cluster} · ` : '';
    tdReason.textContent = `${origin}${item.reason || item.proposition || '—'}`;

    const tdAction = document.createElement('td');
    const evidenceId = item.evidence_id || (Array.isArray(item.evidence_ids) ? item.evidence_ids[0] : null);
    if (evidenceId) {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'btn btn-outline btn-sm';
      btn.textContent = 'Inspect';
      btn.addEventListener('click', () => onInspectEvidence(String(evidenceId), btn));
      tdAction.appendChild(btn);
    } else {
      tdAction.textContent = '—';
    }

    tr.append(tdId, tdStatus, tdReason, tdAction);
    tbody.appendChild(tr);
  }
}

export function renderRiskPanel(state) {
  const portfolio = state.activeRun?.portfolio;
  const vetoCallout = el('risk-veto-callout');
  const allocBar = el('risk-alloc-bar');
  const stressTbody = el('stress-tbody');

  if (!portfolio) {
    setBadge('risk-state-badge', state.activeRun ? 'Pending' : 'Idle', 'neutral');
    if (vetoCallout) vetoCallout.hidden = true;
    setText('risk-nav', '—');
    setText('risk-cash', '—');
    setText('risk-drawdown', '—');
    setText('risk-limits', '—');
    setText('risk-fees', '—');
    setText('risk-stress', '—');
    setText('risk-alloc-label', 'Awaiting risk evaluation');
    if (allocBar) {
      allocBar.style.width = '0%';
      allocBar.className = 'prob-bar-fill';
    }
    setText('risk-policy-hash', '—');
    setText('risk-positions-hash', '—');
    if (stressTbody) {
      clearChildren(stressTbody);
      const tr = document.createElement('tr');
      const td = document.createElement('td');
      td.colSpan = 4;
      td.className = 'empty-cell';
      td.textContent = 'No stress-test evaluation yet.';
      tr.appendChild(td);
      stressTbody.appendChild(tr);
    }
    return;
  }

  const vetoed = isRiskVetoed(portfolio);
  const riskState = String(portfolio.risk_state || (vetoed ? 'vetoed' : 'normal'));
  setBadge(
    'risk-state-badge',
    vetoed ? `[×] ${riskState}` : `[✓] ${riskState}`,
    vetoed ? 'danger' : 'ok',
  );

  if (vetoCallout) {
    vetoCallout.hidden = !vetoed;
    if (vetoed) {
      const breaches = portfolio.breaches || portfolio.breaches_json || [];
      const reason = Array.isArray(breaches) && breaches.length
        ? breaches.map((b) => (typeof b === 'string' ? b : b.reason || JSON.stringify(b))).join(' · ')
        : portfolio.veto_reason || 'Independent Risk Engine restricted or vetoed fresh equity allocation.';
      setText('risk-veto-reason', reason);
    }
  }

  const nav = portfolio.nav_paise;
  const cash = portfolio.cash_paise;
  const cashRatio = typeof nav === 'number' && nav > 0 && typeof cash === 'number' ? cash / nav : null;
  const equityPct = cashRatio !== null ? Math.max(0, Math.min(100, (1 - cashRatio) * 100)) : 0;

  setText('risk-nav', formatPaise(nav));
  setText('risk-cash', cashRatio !== null ? `${formatPaise(cash)} (${formatPercent(cashRatio)})` : formatPaise(cash));
  const drawdownNum = portfolio.drawdown != null ? Number(portfolio.drawdown) : null;
  setText('risk-drawdown', drawdownNum !== null && Number.isFinite(drawdownNum) ? formatPercent(drawdownNum) : '—');

  const constraints = portfolio.constraints || portfolio.constraints_json || {};
  const maxPos = constraints.max_position_pct != null ? `${constraints.max_position_pct}%` : '20%';
  const maxSec = constraints.max_sector_pct != null ? `${constraints.max_sector_pct}%` : '35%';
  setText('risk-limits', `${maxPos} pos / ${maxSec} sec`);
  setText('risk-fees', formatPaise(portfolio.fees_paise));

  const stressObj = portfolio.stress && !Array.isArray(portfolio.stress) ? portfolio.stress : null;
  const stressList = Array.isArray(portfolio.stress)
    ? portfolio.stress
    : Array.isArray(stressObj?.scenarios)
      ? stressObj.scenarios
      : Array.isArray(portfolio.stress_json)
        ? portfolio.stress_json
        : [];

  if (stressObj && stressObj.worst_loss_paise != null) {
    setText(
      'risk-stress',
      `${formatPaise(stressObj.worst_loss_paise)} (${formatPercent(Number(stressObj.worst_loss_pct))})`,
    );
  } else if (stressList.length) {
    const worst = stressList.reduce((acc, cur) =>
      Math.abs(cur.loss_paise || 0) > Math.abs(acc.loss_paise || 0) ? cur : acc,
    );
    setText(
      'risk-stress',
      worst.loss_paise != null
        ? `${formatPaise(worst.loss_paise)} (${formatPercent(Number(worst.loss_pct_of_nav ?? worst.loss_pct ?? worst.loss_fraction))})`
        : '—',
    );
  } else {
    setText('risk-stress', '—');
  }

  setText(
    'risk-alloc-label',
    cashRatio !== null ? `${equityPct.toFixed(1)}% Equity / ${(100 - equityPct).toFixed(1)}% Cash` : '—',
  );
  if (allocBar) {
    allocBar.style.width = `${equityPct}%`;
    allocBar.className = vetoed ? 'prob-bar-fill prob-bar-fill--breach' : 'prob-bar-fill';
  }

  setText('risk-policy-hash', portfolio.policy_hash || '—');
  setText('risk-positions-hash', portfolio.positions_hash || '—');

  if (stressTbody) {
    clearChildren(stressTbody);
    if (!stressList.length) {
      const tr = document.createElement('tr');
      const td = document.createElement('td');
      td.colSpan = 4;
      td.className = 'empty-cell';
      td.textContent = 'No stress-test scenarios returned.';
      tr.appendChild(td);
      stressTbody.appendChild(tr);
    } else {
      for (const s of stressList) {
        const tr = document.createElement('tr');
        const tdName = document.createElement('td');
        tdName.textContent = s.scenario_name || s.scenario || s.name || '—';
        const tdLoss = document.createElement('td');
        tdLoss.textContent = s.loss_paise != null ? formatPaise(s.loss_paise) : '—';
        const tdNav = document.createElement('td');
        tdNav.textContent = s.post_shock_nav_paise != null ? formatPaise(s.post_shock_nav_paise) : '—';
        const tdCheck = document.createElement('td');
        const isBreached = Boolean(s.breached ?? s.breach);
        tdCheck.textContent = isBreached ? '[×] Exceeds 8% budget' : '[✓] Within budget';
        tr.append(tdName, tdLoss, tdNav, tdCheck);
        stressTbody.appendChild(tr);
      }
    }
  }
}

export function renderMarketShock(state) {
  const eligible = isParentShockEligible(state.activeRun);
  const input = el('shock-event-input');
  const hint = el('shock-source-input');
  const submitBtn = el('submit-shock-btn');

  const isChildRunning =
    state.shockChildRun &&
    !['complete', 'completed', 'partial', 'abstained', 'failed'].includes(
      String(state.shockChildRun.status || '').toLowerCase(),
    );

  if (input) input.disabled = !eligible || isChildRunning;
  if (hint) hint.disabled = !eligible || isChildRunning;
  if (submitBtn) {
    const hasText = Boolean(input && input.value.trim().length > 0);
    submitBtn.disabled = !eligible || isChildRunning || !hasText;
  }

  if (state.shockChildRun) {
    setBadge(
      'shock-stage-mirror',
      `Child: ${state.shockChildRun.status || 'running'} (${state.shockChildRun.stage || '—'})`,
      isChildRunning ? 'active' : 'neutral',
    );
  } else {
    setBadge('shock-stage-mirror', 'Child run: Idle', 'neutral');
  }

  const cmp = state.shockComparison;
  if (!cmp) {
    setBadge(
      'cmp-comparable-badge',
      state.shockComparisonState === 'pending' ? 'Running child…' : 'Unavailable',
      'neutral',
    );
    setText('cmp-evidence', '—');
    setText('cmp-prob', '—');
    setText('cmp-stress', '—');
    setText('cmp-thesis', '—');
    setText(
      'cmp-reason-note',
      state.shockComparisonReason || 'Complete a baseline run and submit a shock event to inspect parent-vs-child deltas.',
    );
    setBadge('invariant-status', 'Pending comparison', 'neutral');
    setText('invariant-parent', '—');
    setText('invariant-child', '—');
    setText('invariant-policy', '—');
    setText('invariant-reasons', '—');
    return;
  }

  const comparable = cmp.comparable !== false;
  setBadge(
    'cmp-comparable-badge',
    comparable ? '[✓] Comparable' : '[—] Not comparable',
    comparable ? 'ok' : 'warn',
  );

  const subEv = cmp.submitted_evidence || {};
  const subParts = [subEv.status || subEv.classification || '—'];
  if (subEv.scenario) subParts.push(`Scenario: ${subEv.scenario} (hypothetical)`);
  if (Array.isArray(subEv.reasons) && subEv.reasons.length) subParts.push(subEv.reasons.join(', '));
  setText('cmp-evidence', subParts.join(' · '));

  const pDelta = cmp.forecast?.probability_delta ?? cmp.forecast_delta?.p_delta ?? cmp.p_delta;
  setText(
    'cmp-prob',
    !comparable
      ? 'Not comparable'
      : pDelta != null
        ? `${Number(pDelta) >= 0 ? '+' : ''}${(Number(pDelta) * 100).toFixed(2)} pp`
        : 'Unchanged / unavailable',
  );

  const stressDelta = cmp.stress?.worst_loss_delta_paise ?? cmp.stress_delta?.worst_loss_delta_paise ?? cmp.worst_loss_delta_paise;
  setText('cmp-stress', stressDelta != null ? formatPaise(stressDelta) : 'Unchanged / unavailable');

  const thesisNote =
    cmp.thesis?.child?.thesis_inference ||
    cmp.thesis_comparison?.summary ||
    (cmp.thesis?.judge_gate_disagreement ? 'Judge gate disagreement recorded' : null) ||
    'Recorded in audit';
  setText('cmp-thesis', thesisNote);
  setText(
    'cmp-reason-note',
    Array.isArray(cmp.reasons) && cmp.reasons.length ? cmp.reasons.join(' · ') : (cmp.reason || 'Controlled replay comparison loaded from backend.'),
  );

  const inv = cmp.invariants || cmp.numerical_invariants || {};
  const invHeld = inv.numerical_invariance_held === true || inv.held === true || inv.passed === true;
  const invKnown =
    typeof inv.numerical_invariance_held === 'boolean' ||
    typeof inv.held === 'boolean' ||
    typeof inv.passed === 'boolean';
  setBadge(
    'invariant-status',
    !invKnown ? 'Unavailable' : invHeld ? '[✓] Numerical invariant held' : '[!] Numerical delta detected',
    !invKnown ? 'neutral' : invHeld ? 'ok' : 'warn',
  );

  const snapParent = cmp.hashes?.snapshot_hash?.parent || cmp.hashes?.parent_snapshot_hash || '—';
  const snapChild = cmp.hashes?.snapshot_hash?.child || cmp.hashes?.child_snapshot_hash || '—';
  const featHash = cmp.hashes?.feature_hash?.parent || cmp.hashes?.feature_hash || '—';
  const polHash = cmp.hashes?.policy_hash?.parent || cmp.hashes?.policy_hash || '—';
  setText('invariant-parent', `${cmp.parent_id || '—'} · ${snapParent}`);
  setText('invariant-child', `${cmp.child_id || '—'} · ${snapChild}`);
  setText('invariant-policy', `Feature: ${featHash} · Policy: ${polHash}`);
  const invReasons = Array.isArray(inv.reasons) ? inv.reasons.join(' · ') : (Array.isArray(cmp.reasons) && cmp.reasons.length ? cmp.reasons.join(' · ') : inv.reason);
  setText('invariant-reasons', invReasons || '—');
}

export function renderEvidenceDrawerContent({ loading = false, error = null, detail = null }) {
  const loadingEl = el('drawer-loading');
  const errEl = el('drawer-error');
  if (loadingEl) loadingEl.hidden = !loading;
  if (errEl) {
    errEl.hidden = !error;
    errEl.textContent = error || '';
  }

  if (!detail) {
    if (!loading && !error) {
      setText('drawer-source-id', '—');
      setText('drawer-excerpt', 'Select a claim or evidence record to inspect its verified passage.');
    }
    return;
  }

  setText('drawer-source-id', detail.evidence_id || detail.source_id || '—');
  setText('drawer-excerpt', detail.permitted_excerpt || detail.excerpt || 'Excerpt restricted by source rights; see locator.');
  setText('drawer-locator', detail.passage_locator || detail.canonical_locator || '—');
  setText('drawer-origin', detail.origin_cluster || '—');
  setText('drawer-pub-time', detail.published_at || '—');
  setText('drawer-ret-time', detail.retrieved_at || '—');

  const flags = detail.flags || detail.flags_json;
  if (flags && typeof flags === 'object') {
    setText(
      'drawer-flags',
      Object.entries(flags).map(([k, v]) => `${k}: ${v}`).join(' · '),
    );
  } else {
    setText('drawer-flags', '—');
  }

  setText('drawer-compliance', detail.status || detail.support_status || '—');

  const linkCell = el('drawer-link');
  if (linkCell) {
    clearChildren(linkCell);
    const url = detail.source_url || detail.canonical_locator;
    if (isSafeHttpsUrl(url)) {
      const a = document.createElement('a');
      a.href = url;
      a.target = '_blank';
      a.rel = 'noopener noreferrer';
      a.className = 'source-link';
      a.textContent = url;
      linkCell.appendChild(a);
    } else {
      linkCell.textContent = url || 'No validated HTTPS URL';
    }
  }
}

export function renderAll(state, handlers) {
  renderReadinessAndProvenance(state);
  renderSessionPanel(state);
  renderCompanies(state);
  renderBanner(state);
  renderPipeline(state);
  renderExecutiveSummary(state);
  renderCommittee(state, handlers.onClaimClick);
  renderEvidenceFirewall(state, handlers.onInspectEvidence);
  renderRiskPanel(state);
  renderMarketShock(state);

  const isBusy = state.uiState === 'queued' || state.uiState === 'running';
  const heroBtn = el('hero-run-btn');
  const cmdBtn = el('primary-run-btn');
  const exportBtn = el('export-audit-btn');

  if (heroBtn) heroBtn.disabled = isBusy;
  if (cmdBtn) cmdBtn.disabled = isBusy || !state.sessionAuthenticated || !state.selectedCompanyId;
  if (exportBtn) exportBtn.disabled = !state.activeRunId;

  const isRetry = state.uiState === 'failed' || state.uiState === 'partial';
  setText('hero-run-label', isRetry ? 'Retry research' : 'Run research');
  setText('primary-run-label', isRetry ? 'Retry Research' : 'Run Research Committee');

  applyDominantCta(state);
}
