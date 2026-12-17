/**
 * VeriDesk Safe DOM Renderer (TASK 024A.1)
 *
 * SECURITY INVARIANT (SEC-01):
 * Every backend string, evidence excerpt, model argument, and citation is rendered strictly
 * via `.textContent` and `document.createElement()`. `innerHTML` is NEVER used.
 * External citation links are validated against `^https://` before creating `<a>` elements.
 */

import {
  PROGRESS_STEPS,
  derivePositionWeight,
  extractBackendDurationSeconds,
  extractChallengeRecords,
  extractMixedProviderFlag,
  extractPrimaryForecast,
  formatCapabilityStatus,
  formatClaimVerdict,
  formatEvidenceStatusLabel,
  formatExecutionModeBadge,
  formatPolicyPercentage,
  formatReasonCode,
  formatRiskStateLabel,
  formatRunStatusLabel,
  formatStageLabel,
  formatSubmittedScenario,
  isParentShockEligible,
  isRiskVetoed,
  isRunActive,
  mapBackendStageToIndex,
} from './state.js';
import { t } from './i18n.js';
import {
  filterCompanySelect,
  formatDescriptiveSourceLabel,
  formatHumanDate,
  formatIndianCurrencyCompact,
  formatNaturalFrequency,
  formatPaiseCompact,
  humanizeClaimReason,
} from './ux.js';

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
  const rupees = paise / 100;
  if (Math.abs(rupees) >= 1e5) {
    return formatPaiseCompact(paise).combined;
  }
  return INR_FORMATTER.format(paise / 100);
}

function formatFilingMetricValue(value, unit) {
  if (value === null || value === undefined || value === '') return { primary: '—', exact: null };
  const rawStr = String(value);
  const unitStr = String(unit || '').trim();
  const num = Number(value);
  if (unitStr.toUpperCase() === 'INR' && Number.isFinite(num) && Math.abs(num) >= 1e5) {
    const formatted = formatIndianCurrencyCompact(num, { exactDecimals: 0 });
    return {
      primary: formatted.compact,
      exact: `${Number(num).toLocaleString('en-IN')} INR`,
    };
  }
  return {
    primary: `${rawStr} ${unitStr}`.trim(),
    exact: null,
  };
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

function extractCompanyLabel(companies, companyId) {
  if (!companyId) return 'Selected company';
  const match = (companies || []).find(
    (c) => (c.company_id || c.id || c.ticker || c.symbol) === companyId,
  );
  if (!match) return companyId;
  const symbol = match.ticker || match.symbol || companyId;
  const name = match.name || match.company_name || '';
  return name ? `${symbol} — ${name}` : symbol;
}

/**
 * Formats actual execution duration cleanly:
 * 1. Backend telemetry/timestamps (preferred)
 * 2. Frozen client duration on terminal state (activeRunEndedAt - activeRunStartedAt)
 * 3. Live client duration ONLY while run is actively executing
 * 4. "Unavailable" if restored from URL without backend duration telemetry
 */
function formatRunElapsed(state) {
  const run = state.activeRun;
  const backendSecs = extractBackendDurationSeconds(run);
  if (backendSecs !== null) {
    return `${backendSecs.toFixed(1)}s`;
  }
  if (run && !isRunActive(run)) {
    if (state.activeRunStartedAt && state.activeRunEndedAt && state.activeRunEndedAt >= state.activeRunStartedAt) {
      return `${((state.activeRunEndedAt - state.activeRunStartedAt) / 1000).toFixed(1)}s`;
    }
    return 'Unavailable';
  }
  if (state.activeRunStartedAt) {
    return `${((Date.now() - state.activeRunStartedAt) / 1000).toFixed(1)}s`;
  }
  return '—';
}

/* ── Shared Actionable Banner (Strictly hidden unless non-empty message) ─── */

export function renderBanner(state) {
  const banner = el('global-banner');
  const retryBtn = el('banner-retry-btn');
  if (!banner) return;

  const hasMessage = Boolean(
    state.banner &&
      ((state.banner.title && String(state.banner.title).trim()) ||
        (state.banner.message && String(state.banner.message).trim())),
  );

  if (!hasMessage) {
    banner.hidden = true;
    if (retryBtn) retryBtn.hidden = true;
    return;
  }

  banner.hidden = false;
  banner.className = state.banner.level === 'danger' ? 'banner banner--danger' : 'banner';
  setText('global-banner-title', state.banner.title, 'Notice');
  setText('global-banner-message', state.banner.message, '');

  const metaEl = el('global-banner-meta');
  if (metaEl) {
    const hasMeta = Boolean(state.banner.meta && String(state.banner.meta).trim());
    metaEl.hidden = !hasMeta;
    metaEl.textContent = hasMeta ? String(state.banner.meta) : '';
  }

  if (retryBtn) {
    retryBtn.hidden = !state.banner.retryable;
    retryBtn.disabled = state.uiState === 'queued' || state.uiState === 'running';
  }
}

/* ── Contextual Provenance Notice ─────────────────────────────────────────── */

export function renderProvenanceNotice(state) {
  const dataEl = el('provenance-data-text');
  const modelEl = el('provenance-model-text');
  const run = state.activeRun || state.shockParentRun;
  const r = state.readiness;

  const dataMode = run?.mode?.data_mode || run?.data_mode || r?.data_mode || r?.mode?.data_mode || null;
  const modelMode = run?.mode?.model_mode || run?.model_mode || r?.model_mode || r?.mode?.model_mode || null;

  if (dataEl) {
    if (dataMode === 'fixture') {
      dataEl.textContent = t('provenance.fixture');
    } else if (dataMode === 'real') {
      dataEl.textContent = t('provenance.real');
    } else {
      dataEl.textContent = t('provenance.default');
    }
  }

  if (modelEl) {
    const ctxMode = run?.manifest?.research_context_mode;
    if (ctxMode === 'deterministic_only') {
      modelEl.textContent = t('provenance.ai_det');
    } else if (ctxMode === 'restricted_context_ai_research') {
      const modeTag = modelMode === 'live' ? 'Live' : 'Simulated';
      modelEl.textContent = `AI analysis: ${modeTag} · Restricted context (SEC filings only; NSE/RBI excluded).`;
    } else if (modelMode === 'mock') {
      modelEl.textContent = t('provenance.ai_simulated');
    } else if (modelMode === 'live') {
      modelEl.textContent = t('provenance.ai_live');
    } else {
      modelEl.textContent = '';
    }
  }

  renderReadinessCapabilities(state);
}

export function renderReadinessCapabilities(state) {
  const bar = el('readiness-capabilities-bar');
  if (!bar) return;
  clearChildren(bar);

  const caps = state.readiness?.capabilities;
  if (!caps) {
    bar.hidden = true;
    return;
  }

  bar.hidden = false;
  const items = formatCapabilityStatus(caps);
  for (const item of items) {
    const pill = document.createElement('span');
    pill.className = item.enabled ? 'badge badge--ok' : 'badge badge--neutral';
    pill.textContent = `${item.label}: ${item.enabled ? 'Ready' : 'Disabled'}`;
    bar.appendChild(pill);
  }
}

/* ── Research Workspace Renderers ─────────────────────────────────────────── */

export function renderCompanies(state) {
  const select = el('company-select');
  const authPrompt = el('workspace-auth-prompt');
  if (!select) return;

  const prev = state.selectedCompanyId;
  clearChildren(select);

  if (authPrompt) {
    authPrompt.hidden = state.sessionAuthenticated;
  }

  if (!state.sessionAuthenticated) {
    const opt = document.createElement('option');
    opt.value = '';
    opt.textContent = 'Start free guest access to choose a company…';
    select.appendChild(opt);
    select.disabled = true;
    setText('cmd-asof', '—');
    setText('cmd-benchmark', '—');
    return;
  }

  if (!state.companies.length) {
    const opt = document.createElement('option');
    opt.value = '';
    opt.textContent = 'No permitted companies available';
    select.appendChild(opt);
    select.disabled = true;
    setText('cmd-asof', '—');
    setText('cmd-benchmark', '—');
    return;
  }

  const placeholder = document.createElement('option');
  placeholder.value = '';
  placeholder.textContent = 'Select a company…';
  select.appendChild(placeholder);

  const realCompanies = [];
  const practiceCompanies = [];
  for (const c of state.companies) {
    const id = c.company_id || c.id || c.ticker || c.symbol || '';
    const isReal =
      !c.is_synthetic &&
      !/^FICT_/i.test(id) &&
      (String(c.data_origin || '').toLowerCase() === 'real' ||
        /^(ICICIBANK|HDFCBANK)$/i.test(id) ||
        c.has_filings === true);
    if (isReal) realCompanies.push(c);
    else practiceCompanies.push(c);
  }

  const appendCompanyOption = (parent, c, groupTag) => {
    const opt = document.createElement('option');
    const id = c.company_id || c.id || c.ticker || c.symbol || '';
    const symbol = c.ticker || c.symbol || id;
    const name = c.name || c.company_name || '';
    const sector = c.sector ? ` · ${c.sector}` : '';
    const badgeTag = groupTag === 'real' ? 'Real SEC filings' : 'Practice data';
    opt.value = id;
    if (opt.dataset) opt.dataset.companyGroup = `${groupTag} ${badgeTag}`;
    opt.textContent = name
      ? `${symbol} — ${name}${sector} (${badgeTag})`
      : `${symbol}${sector} (${badgeTag})`;
    parent.appendChild(opt);
  };

  if (realCompanies.length > 0) {
    const realGroup = document.createElement('optgroup');
    realGroup.label = t('claim.group_real');
    realCompanies.forEach((c) => appendCompanyOption(realGroup, c, 'real'));
    select.appendChild(realGroup);
  }
  if (practiceCompanies.length > 0) {
    const practiceGroup = document.createElement('optgroup');
    practiceGroup.label = t('claim.group_practice');
    practiceCompanies.forEach((c) => appendCompanyOption(practiceGroup, c, 'practice'));
    select.appendChild(practiceGroup);
  }

  select.disabled = state.uiState === 'queued' || state.uiState === 'running';
  if (prev && state.companies.some((c) => (c.company_id || c.id || c.ticker || c.symbol) === prev)) {
    select.value = prev;
  }

  const searchInput = el('company-search-input');
  if (searchInput && searchInput.value) {
    filterCompanySelect(select, searchInput.value, el('company-search-status'));
  }

  const selected = state.companies.find(
    (c) => (c.company_id || c.id || c.ticker || c.symbol) === select.value,
  );
  setText('cmd-asof', selected?.as_of || selected?.latest_session || state.activeRun?.as_of || '—');
  setText(
    'cmd-benchmark',
    selected?.benchmark_id || selected?.benchmark || extractPrimaryForecast(state.activeRun)?.benchmark_id || '—',
  );
}

export function renderContextualProgress(state) {
  const card = el('progress-card');
  const stagesEl = el('progress-stages');
  if (!card) return;

  const run = state.activeRun;
  if (!run) {
    card.hidden = true;
    return;
  }

  const status = String(run.status || '').toLowerCase();
  const active = isRunActive(run);
  const halted = status === 'failed' || status === 'partial';

  card.hidden = !active && !halted;
  if (card.hidden) return;

  setText('progress-title', active ? formatStageLabel(run.stage) : formatRunStatusLabel(status));
  setBadge(
    'progress-status-badge',
    formatRunStatusLabel(status),
    halted ? (status === 'failed' ? 'danger' : 'warn') : 'active',
  );

  setText('tel-run-id', run.run_id || state.activeRunId || '—');
  setText('tel-status', formatRunStatusLabel(status));
  setText('tel-stage', formatStageLabel(run.stage));
  setText(
    'tel-model',
    run.usage?.model_id || run.manifest?.model_id || run.model_id || state.readiness?.configured_model || '—',
  );
  const usage = run.usage || run.usage_json;
  if (usage && (usage.input_tokens != null || usage.output_tokens != null)) {
    setText('tel-tokens', `${usage.input_tokens ?? 0} in / ${usage.output_tokens ?? 0} out`);
  } else {
    setText('tel-tokens', '—');
  }
  setText('tel-elapsed', formatRunElapsed(state));

  if (!stagesEl) return;
  const activeIdx = mapBackendStageToIndex(run.stage);
  const items = stagesEl.querySelectorAll('li[data-step-index]');
  items.forEach((li) => {
    const idx = Number(li.dataset.stepIndex);
    li.className = 'stage-step';
    if (activeIdx < 0) return;
    if (idx < activeIdx) {
      li.classList.add('stage-step--done');
    } else if (idx === activeIdx) {
      li.classList.add(halted ? 'stage-step--halted' : 'stage-step--active');
    }
  });
}

export function renderOverviewSnapshot(state) {
  const emptyCard = el('overview-empty-state');
  const readyCard = el('overview-run-summary');
  const run = state.activeRun;
  const hasResult = Boolean(run && !isRunActive(run));

  if (emptyCard) emptyCard.hidden = Boolean(run);
  if (readyCard) readyCard.hidden = !hasResult;

  // Keep cross-page Market Lab links synchronized with eligible baseline run
  const eligible = isParentShockEligible(run);
  const labHref = eligible && run?.run_id ? `market-lab.html?parent_id=${encodeURIComponent(run.run_id)}` : 'market-lab.html';
  for (const id of ['overview-market-lab-link', 'sidebar-market-lab-link', 'nav-market-lab-link', 'mobile-market-lab-link']) {
    const link = el(id);
    if (link) link.href = labHref;
  }
  const ovLabLink = el('overview-market-lab-link');
  if (ovLabLink) ovLabLink.hidden = !eligible;

  if (!hasResult) return;

  const forecast = extractPrimaryForecast(run);
  const portfolio = run.portfolio;
  const companyId = Array.isArray(run.company_ids) && run.company_ids.length > 0 ? run.company_ids[0] : run.company_id || null;

  setText('overview-subject', extractCompanyLabel(state.companies, companyId));
  setText('overview-asof', run.as_of ? `Data as of ${run.as_of}` : 'Completed research report');
  setBadge(
    'overview-status-badge',
    formatRunStatusLabel(state.uiState),
    state.uiState === 'failed'
      ? 'danger'
      : state.uiState === 'partial' || state.uiState === 'risk_vetoed'
        ? 'warn'
        : state.uiState === 'abstained'
          ? 'neutral'
          : 'ok',
  );

  if (forecast && String(forecast.status || '').toLowerCase() !== 'abstained' && forecast.p != null) {
    setText('snap-forecast', `${(Number(forecast.p) * 100).toFixed(1)}%`);
    setText(
      'snap-forecast-sub',
      formatNaturalFrequency(Number(forecast.p), forecast.k, forecast.n),
    );
  } else {
    const hist = run.manifest?.historical_estimate;
    setText('snap-forecast', 'Not available');
    setText(
      'snap-forecast-sub',
      hist && hist.n != null
        ? hist.p != null
          ? `${formatNaturalFrequency(Number(hist.p), hist.k, hist.n)} (${hist.status === 'provisional' ? 'past estimate only' : 'historical only'})`
          : `Stopped · Too few past windows (${hist.k}/${hist.n}; needs at least ${hist.min_required_windows || 12})`
        : 'No probability estimate given',
    );
  }

  const items = Array.isArray(state.evidenceList) ? state.evidenceList : [];
  const admittedCount = items.filter(
    (i) =>
      String(i.status || i.admission_status || '').toLowerCase() === 'verified' ||
      String(i.admission_status || '').toLowerCase() === 'admitted',
  ).length;
  setText('snap-evidence', `${admittedCount} verified`);
  setText('snap-evidence-sub', `${items.length - admittedCount} excluded or quarantined`);

  if (portfolio) {
    const vetoed = isRiskVetoed(portfolio);
    setText('snap-risk', formatRiskStateLabel(portfolio.risk_state, vetoed));
    setText('snap-risk-sub', portfolio.nav_paise != null ? `Virtual NAV ${formatPaise(portfolio.nav_paise)}` : 'Paper simulation');
  } else {
    setText('snap-risk', 'Unavailable');
    setText('snap-risk-sub', 'No portfolio record returned');
  }

  setText('ov-tel-run-id', run.run_id || state.activeRunId || '—');
  setText(
    'ov-tel-model',
    run.usage?.model_id || run.manifest?.model_id || run.model_id || state.readiness?.configured_model || '—',
  );
  const usage = run.usage || run.usage_json;
  setText(
    'ov-tel-tokens',
    usage && (usage.input_tokens != null || usage.output_tokens != null)
      ? `${usage.input_tokens ?? 0} in / ${usage.output_tokens ?? 0} out`
      : '—',
  );
  setText('ov-tel-elapsed', formatRunElapsed(state));
  renderExecutionModeAndProvenance(run);
}

export function renderExecutionModeAndProvenance(run) {
  if (!run) return;
  const reqMode = run.requested_mode || run.manifest?.requested_mode || null;
  const actMode = run.actual_mode !== undefined ? run.actual_mode : run.manifest?.actual_mode;
  const info = formatExecutionModeBadge(reqMode, actMode, run.status);

  if (el('ov-requested-mode')) {
    setBadge('ov-requested-mode', `${t('mode.requested')}: ${info.requestedLabel}`, 'neutral');
  }
  if (el('ov-actual-mode')) {
    setBadge('ov-actual-mode', `${t('mode.actual')}: ${info.actualLabel}`, info.variant);
  }

  const provenance = run.provenance || run.manifest?.provenance || {};
  const mixed = extractMixedProviderFlag(provenance, run.usage);
  const mixedEl = el('ov-mixed-provider-badge');
  if (mixedEl) {
    mixedEl.hidden = !mixed;
    if (mixed) {
      setBadge('ov-mixed-provider-badge', 'Mixed-provider execution', 'warn');
    }
  }

  const tbody = el('ov-provenance-tbody');
  if (tbody) {
    clearChildren(tbody);
    const calls = Array.isArray(provenance.calls) ? provenance.calls : [];
    if (!calls.length) {
      const tr = document.createElement('tr');
      const td = document.createElement('td');
      td.colSpan = 6;
      td.className = 'empty-cell';
      td.textContent = 'No external AI provider calls recorded (offline/deterministic or replay).';
      tr.appendChild(td);
      tbody.appendChild(tr);
    } else {
      for (const c of calls) {
        const tr = document.createElement('tr');
        const tdRole = document.createElement('td');
        tdRole.textContent = `${c.role || '—'} (${c.stage || '—'})`;
        const tdProv = document.createElement('td');
        tdProv.className = 'tech-mono';
        tdProv.textContent = `${c.provider_id || '—'}${c.fallback_used ? ' [fallback]' : ''}`;
        const tdModel = document.createElement('td');
        tdModel.className = 'tech-mono';
        tdModel.textContent = c.model_returned || c.model_requested || '—';
        const tdStatus = document.createElement('td');
        tdStatus.textContent = c.status || '—';
        const tdTok = document.createElement('td');
        tdTok.className = 'num';
        tdTok.textContent = `${c.input_tokens ?? 0} / ${c.output_tokens ?? 0}`;
        const tdLat = document.createElement('td');
        tdLat.className = 'num';
        tdLat.textContent = typeof c.latency_ms === 'number' ? `${Math.round(c.latency_ms)} ms` : '—';
        tr.append(tdRole, tdProv, tdModel, tdStatus, tdTok, tdLat);
        tbody.appendChild(tr);
      }
    }
  }
}

function renderGlossary(glossary) {
  const container = el('brief-glossary');
  if (!container) return;
  clearChildren(container);

  if (Array.isArray(glossary) && glossary.length > 0) {
    const ul = document.createElement('ul');
    ul.className = 'glossary-list';
    for (const g of glossary) {
      const li = document.createElement('li');
      li.className = 'glossary-item';

      const term = document.createElement('span');
      term.className = 'glossary-term';
      term.textContent = g.term || g.name || 'Term';

      const def = document.createElement('p');
      def.className = 'glossary-def';
      def.textContent = g.definition || g.description || g.meaning || '—';

      li.append(term, def);
      ul.appendChild(li);
    }
    container.appendChild(ul);
    return;
  }

  if (typeof glossary === 'string' && glossary.trim()) {
    // Split semicolon or middle-dot delimited plain-text glossaries into readable entries if present
    const parts = glossary.split(/\s*[·;]\s*/).filter(Boolean);
    if (parts.length > 1) {
      const ul = document.createElement('ul');
      ul.className = 'glossary-list';
      for (const p of parts) {
        const li = document.createElement('li');
        li.className = 'glossary-item';
        const colonIdx = p.indexOf(':');
        if (colonIdx > 0) {
          const term = document.createElement('span');
          term.className = 'glossary-term';
          term.textContent = p.slice(0, colonIdx).trim();
          const def = document.createElement('p');
          def.className = 'glossary-def';
          def.textContent = p.slice(colonIdx + 1).trim();
          li.append(term, def);
        } else {
          const def = document.createElement('p');
          def.className = 'glossary-def';
          def.textContent = p.trim();
          li.appendChild(def);
        }
        ul.appendChild(li);
      }
      container.appendChild(ul);
      return;
    }
    container.textContent = glossary;
    return;
  }

  container.textContent = 'No glossary definitions provided.';
}

export function renderReportTab(state) {
  const empty = el('report-empty');
  const content = el('report-content');
  const run = state.activeRun;
  const hasResult = Boolean(run && !isRunActive(run));

  if (empty) empty.hidden = hasResult;
  if (content) content.hidden = !hasResult;
  if (!hasResult) return;

  const brief = run.brief;
  const forecast = extractPrimaryForecast(run);

  if (brief && typeof brief === 'object') {
    setBadge('brief-status-tag', 'Verified brief', 'ok');
    const factsText = brief.verified_facts || brief.facts || null;
    const interpText = brief.interpretation || brief.thesis_interpretation || brief.cro_interpretation || null;
    let knownDisplay = '—';
    if (factsText && interpText) {
      knownDisplay = `Verified facts: ${factsText} | CRO interpretation: ${interpText}`;
    } else if (factsText) {
      knownDisplay = `Verified facts: ${factsText}`;
    } else if (interpText) {
      knownDisplay = `CRO interpretation: ${interpText}`;
    } else {
      const rawKnown = brief.what_is_known || brief.summary || brief.known;
      if (rawKnown && run.thesis) {
        knownDisplay = `CRO interpretation & verified summary: ${rawKnown}`;
      } else {
        knownDisplay = rawKnown || '—';
      }
    }
    setText('brief-known', knownDisplay, '—');
    setText('brief-opposing', brief.strongest_opposing_view || brief.opposing_view, '—');
    setText('brief-uncertain', brief.what_remains_uncertain || brief.uncertainty, '—');
    setText('brief-invalidate', brief.invalidation_conditions || brief.what_could_invalidate, '—');
    renderGlossary(brief.glossary);
  } else if (typeof brief === 'string' && brief.trim()) {
    setBadge('brief-status-tag', 'Verified brief', 'ok');
    setText('brief-known', brief);
    setText('brief-opposing', '—');
    setText('brief-uncertain', '—');
    setText('brief-invalidate', '—');
    renderGlossary(null);
  } else {
    setBadge('brief-status-tag', 'Not returned', 'neutral');
    setText('brief-known', 'No plain-language brief was returned for this run.');
    setText('brief-opposing', '—');
    setText('brief-uncertain', '—');
    setText('brief-invalidate', '—');
    renderGlossary(null);
  }

  const abstainBox = el('forecast-abstain-box');
  const barFill = el('forecast-bar-fill');

  if (!forecast) {
    setBadge('forecast-state-badge', 'Unavailable', 'neutral');
    setText('forecast-prob', '—');
    setText('forecast-eligibility-note', 'No forecast contract returned.');
    setText('forecast-event', '—');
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
    const hist = run.manifest?.historical_estimate;
    setBadge('forecast-state-badge', 'Forward forecast unavailable', 'neutral');
    setText('forecast-prob', 'Abstained');
    setText(
      'forecast-frequency',
      hist && hist.n != null && hist.p != null
        ? `Past record only: ${formatNaturalFrequency(Number(hist.p), hist.k, hist.n)}`
        : 'VeriDesk did not guess because verified forward data is missing.',
    );
    setText(
      'forecast-eligibility-note',
      hist && hist.n != null
        ? hist.p != null
          ? `${hist.status === 'provisional' ? 'Provisional historical outperformance estimate' : 'Historical outperformance estimate'} (${formatNaturalFrequency(Number(hist.p), hist.k, hist.n)} — exchange calendar unverified; non-prospective): ${hist.p_pct || hist.p} (k=${hist.k}/n=${hist.n}, ${hist.sample_range || '—'})`
          : `Historical probability unavailable: insufficient sample (k=${hist.k}/n=${hist.n}; minimum ${hist.min_required_windows || 12} non-overlapping windows required, ${hist.sample_range || '—'})`
        : 'No forward probability committed',
    );
    if (barFill) barFill.style.width = '0%';
    if (abstainBox) abstainBox.hidden = false;
    setText(
      'forecast-abstain-reason',
      formatReasonCode(forecast.abstain_reason) || 'Insufficient eligible historical evidence or calendar data.',
    );
  } else {
    const pNum = Number(forecast.p);
    const pct = Number.isFinite(pNum) ? Math.max(0, Math.min(100, pNum * 100)) : 0;
    const rawMinP = run.policy?.eligibility_min_p ?? run.policy?.min_eligibility_probability;
    const threshold = rawMinP != null ? Number(rawMinP) : null;
    const thresholdLabel = threshold !== null && Number.isFinite(threshold) ? formatPolicyPercentage(threshold) : null;
    setBadge('forecast-state-badge', 'Estimate ready', 'ok');
    setText('forecast-prob', Number.isFinite(pNum) ? `${pct.toFixed(1)}%` : '—');
    setText('forecast-frequency', Number.isFinite(pNum) ? formatNaturalFrequency(pNum, forecast.k, forecast.n) : '—');
    if (threshold !== null && Number.isFinite(threshold) && thresholdLabel) {
      const aboveHeuristic = pNum > threshold;
      setText(
        'forecast-eligibility-note',
        aboveHeuristic
          ? `${formatNaturalFrequency(pNum)} — Above the ${thresholdLabel} safety threshold checked by the risk engine.`
          : `${formatNaturalFrequency(pNum)} — At or below the ${thresholdLabel} safety threshold, so practice allocation stays paused.`,
      );
    } else {
      setText('forecast-eligibility-note', `${formatNaturalFrequency(pNum)} — Eligibility evaluated independently by risk engine.`);
    }
    if (barFill) barFill.style.width = `${pct}%`;
    if (abstainBox) abstainBox.hidden = true;
  }
}

function renderClaimChips(containerId, claimIds, evidenceList, onClaimClick, runClaims = []) {
  const container = el(containerId);
  if (!container) return;
  clearChildren(container);

  if (!Array.isArray(claimIds) || claimIds.length === 0) {
    const empty = document.createElement('span');
    empty.className = 'body-subtle';
    empty.textContent = 'No linked evidence claims';
    container.appendChild(empty);
    return;
  }

  const allRecords = [...(evidenceList || []), ...(runClaims || [])];
  for (const cid of claimIds) {
    const cidStr = String(cid);
    const match = allRecords.find(
      (item) => item.claim_id === cidStr || item.id === cidStr || item.evidence_id === cidStr,
    );
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'claim-chip tech-mono';
    btn.textContent = cidStr;
    if (match?.proposition || match?.claim_text) {
      btn.title = String(match.proposition || match.claim_text);
    }
    btn.addEventListener('click', () => onClaimClick(cidStr, btn));
    container.appendChild(btn);
  }
}

export function renderCommitteeTab(state, onClaimClick) {
  const empty = el('committee-empty');
  const content = el('committee-content');
  const run = state.activeRun;
  const hasResult = Boolean(run && !isRunActive(run));

  if (empty) empty.hidden = hasResult;
  if (content) content.hidden = !hasResult;
  if (!hasResult) return;

  const rawArgs = Array.isArray(run.arguments) ? run.arguments : [];
  const challenges = extractChallengeRecords(run);
  const challengeSet = new Set(challenges);
  const initialArgs = rawArgs.filter((a) => !challengeSet.has(a));

  const roleMap = [
    { key: 'fundamental', match: /fundamental/i },
    { key: 'market', match: /market/i },
    { key: 'quant', match: /quant/i },
  ];

  const initialArgById = new Map();
  for (const a of initialArgs) {
    const aid = a.argument_id || a.id || a.validated_payload?.argument_id;
    if (aid) initialArgById.set(String(aid), a);
  }

  for (const { key, match } of roleMap) {
    const arg = initialArgs.find((a) => match.test(String(a.role || '')));
    if (!arg) {
      setBadge(`stance-${key}`, 'Unavailable', 'neutral');
      setText(`findings-${key}`, 'No validated findings returned.');
      setText(`uncertainty-${key}`, '—');
      renderClaimChips(`claims-${key}`, [], state.evidenceList, onClaimClick);
      continue;
    }

    const payload = arg.validated_payload || arg.payload || arg;
    setBadge(`stance-${key}`, payload.stance || arg.status || 'Submitted', 'ok');
    setText(`findings-${key}`, payload.inference || payload.summary || '—');
    const unc = Array.isArray(payload.uncertainty) ? payload.uncertainty.join(' · ') : payload.uncertainty;
    setText(`uncertainty-${key}`, unc || '—');
    renderClaimChips(`claims-${key}`, payload.supporting_claim_ids || [], state.evidenceList, onClaimClick, state.runClaims);
  }

  // Ring cross-examination: match by challenger role OR target_argument_id's target role
  const findChallenge = (challengerRegex, targetRegex) => {
    const byChallenger = challenges.find((c) => {
      const p = c.validated_payload || c.payload || c;
      const roleStr = String(
        c.role || c.challenger_role || c.challenger || c.source_role || p.role || p.challenger_role || '',
      );
      return challengerRegex.test(roleStr);
    });
    if (byChallenger) return byChallenger;

    return challenges.find((c) => {
      const p = c.validated_payload || c.payload || c;
      const targetId = c.target_argument_id || p.target_argument_id;
      if (targetId && initialArgById.has(String(targetId))) {
        const targetArg = initialArgById.get(String(targetId));
        return targetRegex.test(String(targetArg.role || ''));
      }
      const targetRoleStr = String(c.target_role || p.target_role || '');
      return targetRegex.test(targetRoleStr);
    });
  };

  const pairs = [
    { id: 'cross-f-m', rec: findChallenge(/fundamental/i, /market/i) },
    { id: 'cross-m-q', rec: findChallenge(/market/i, /quant/i) },
    { id: 'cross-q-f', rec: findChallenge(/quant/i, /fundamental/i) },
  ];

  for (const { id, rec } of pairs) {
    if (!rec) {
      setText(id, 'Challenge record was not returned in this run payload.');
      setText(`${id}-unresolved`, '');
      continue;
    }
    const p = rec.validated_payload || rec.payload || rec;
    const objection = p.objection || p.challenge || p.inference || p.summary || '—';
    const revision = p.response_to_objection_or_revision;
    setText(id, revision ? `${objection} — Revision: ${revision}` : objection);
    const unresolved =
      p.unresolved_issue ||
      (Array.isArray(p.uncertainty) && p.uncertainty.length ? p.uncertainty.join(' · ') : '');
    setText(`${id}-unresolved`, unresolved ? `Unresolved: ${unresolved}` : '');
  }

  // CRO Adjudication
  const thesisObj = run.thesis;
  const t = thesisObj?.validated_payload || thesisObj?.payload || thesisObj;
  if (!t) {
    setText('cro-thesis', 'No research assessment returned.');
    setText('cro-resolutions', '—');
    setText('cro-disagreement', '—');
    renderClaimChips('cro-refs', [], state.evidenceList, onClaimClick, state.runClaims);
    return;
  }

  const rawThesisText = t.thesis_inference || t.inference || t.summary || 'Assessment committed.';
  const formattedThesis = /^interpretation\b/i.test(String(rawThesisText).trim())
    ? rawThesisText
    : `Interpretation (CRO synthesis): ${rawThesisText}`;
  setText('cro-thesis', formattedThesis);
  const resolutions = Array.isArray(t.conflict_resolutions)
    ? t.conflict_resolutions.map((r) => (typeof r === 'string' ? r : r.resolution || JSON.stringify(r))).join(' · ')
    : t.conflict_resolutions;
  setText('cro-resolutions', resolutions || '—');
  const disagreement = Array.isArray(t.remaining_disagreement)
    ? t.remaining_disagreement.join(' · ')
    : t.remaining_disagreement;
  setText('cro-disagreement', disagreement || 'None recorded');
  renderClaimChips('cro-refs', t.accepted_claim_ids || [], state.evidenceList, onClaimClick, state.runClaims);
}

export function renderEvidenceTab(state, onInspectEvidence) {
  const empty = el('evidence-empty');
  const content = el('evidence-content');
  const tbody = el('firewall-tbody');
  const run = state.activeRun;
  const hasResult = Boolean(run && !isRunActive(run));

  if (empty) empty.hidden = hasResult;
  if (content) content.hidden = !hasResult;
  if (!hasResult || !tbody) return;

  clearChildren(tbody);
  const items = Array.isArray(state.evidenceList) ? state.evidenceList : [];
  const admitted = items.filter(
    (i) =>
      String(i.status || i.admission_status || '').toLowerCase() === 'verified' ||
      String(i.admission_status || '').toLowerCase() === 'admitted',
  );
  const excluded = items.filter((i) => !admitted.includes(i));

  setText('fw-admitted-count', admitted.length, '0');
  setText('fw-quarantined-count', excluded.length, '0');
  setText('tab-evidence-count', items.length > 0 ? String(items.length) : '');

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
    td.textContent = items.length ? 'No evidence items match this filter.' : 'No evidence records returned for this run.';
    tr.appendChild(td);
    tbody.appendChild(tr);
    return;
  }

  for (const item of visible) {
    const tr = document.createElement('tr');

    // Column 1: Readable claim description primary, technical audit ID + origin secondary
    const tdClaim = document.createElement('td');
    const rawId = item.claim_id || item.evidence_id || item.id || '—';
    const readableDesc = item.proposition || item.claim_text || item.summary || null;

    const descEl = document.createElement('p');
    descEl.className = 'evidence-desc';
    descEl.textContent = readableDesc || `Claim ${rawId}`;
    tdClaim.appendChild(descEl);

    const metaParts = [`Ref: ${rawId}`];
    if (item.origin_cluster) metaParts.push(`Origin: ${item.origin_cluster}`);
    if (item.period) metaParts.push(`Period: ${item.period}`);
    const metaEl = document.createElement('p');
    metaEl.className = 'evidence-meta tech-mono';
    metaEl.textContent = metaParts.join(' · ');
    tdClaim.appendChild(metaEl);

    // Column 2: Verification badge
    const tdStatus = document.createElement('td');
    const rawStatus = String(item.status || item.admission_status || '');
    const stLower = rawStatus.toLowerCase();
    const badge = document.createElement('span');
    const variant =
      stLower === 'verified' || stLower === 'admitted'
        ? 'ok'
        : stLower === 'suspicious' || stLower === 'contradicted'
          ? 'danger'
          : 'warn';
    badge.className = `badge badge--${variant}`;
    badge.textContent = formatEvidenceStatusLabel(rawStatus);
    tdStatus.appendChild(badge);

    // Column 3: Human-readable reason
    const tdReason = document.createElement('td');
    tdReason.textContent = item.reason ? formatReasonCode(item.reason) : 'Verified against admitted source passage.';

    // Column 4: Clickable source passage inspector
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

    tr.append(tdClaim, tdStatus, tdReason, tdAction);
    tbody.appendChild(tr);
  }
}

export function renderPortfolioTab(state) {
  const empty = el('portfolio-empty');
  const content = el('portfolio-content');
  const run = state.activeRun;
  const hasResult = Boolean(run && !isRunActive(run));

  if (empty) empty.hidden = hasResult;
  if (content) content.hidden = !hasResult;
  if (!hasResult) return;

  const portfolio = run.portfolio;
  const forecast = extractPrimaryForecast(run);
  const vetoCallout = el('risk-veto-callout');
  const abstainCallout = el('risk-abstain-callout');
  const allocBar = el('risk-alloc-bar');
  const stressTbody = el('stress-tbody');
  const posTbody = el('positions-tbody');

  const isAbstained = Boolean(
    forecast &&
      (String(forecast.status || '').toLowerCase() === 'abstained' ||
        forecast.p === null ||
        forecast.p === undefined),
  );
  if (abstainCallout) {
    abstainCallout.hidden = !isAbstained;
  }

  if (!portfolio) {
    setBadge('risk-state-badge', 'Unavailable', 'neutral');
    if (vetoCallout) vetoCallout.hidden = true;
    setText('risk-nav', '—');
    setText('risk-cash', '—');
    setText('risk-drawdown', '—');
    setText('risk-limits', '—');
    setText('risk-fees', '—');
    setText('risk-stress', '—');
    setText('risk-alloc-label', 'Unavailable');
    if (allocBar) allocBar.style.width = '0%';
    setText('risk-policy-hash', '—');
    setText('risk-positions-hash', '—');
    return;
  }

  const vetoed = isRiskVetoed(portfolio);
  setBadge(
    'risk-state-badge',
    formatRiskStateLabel(portfolio.risk_state, vetoed),
    vetoed ? 'danger' : 'ok',
  );

  if (vetoCallout) {
    vetoCallout.hidden = !vetoed;
    if (vetoed) {
      const breaches = portfolio.breaches || portfolio.breaches_json || [];
      const reason =
        Array.isArray(breaches) && breaches.length
          ? breaches.map((b) => (typeof b === 'string' ? formatReasonCode(b) : formatReasonCode(b.reason || JSON.stringify(b)))).join(' · ')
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

  const policy = run.policy || {};
  const constraints = portfolio.constraints || portfolio.constraints_json || {};
  const maxPos = formatPolicyPercentage(
    policy.max_position_pct ?? policy.max_position_weight ?? constraints.max_position_pct ?? constraints.max_position_weight,
  );
  const maxSec = formatPolicyPercentage(
    policy.max_sector_pct ?? policy.max_sector_weight ?? constraints.max_sector_pct ?? constraints.max_sector_weight,
  );
  setText('risk-limits', maxPos && maxSec ? `${maxPos} pos / ${maxSec} sec` : maxPos || maxSec || '—');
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

  if (posTbody) {
    clearChildren(posTbody);
    const positions = Array.isArray(portfolio.positions)
      ? portfolio.positions
      : Array.isArray(portfolio.positions_json)
        ? portfolio.positions_json
        : [];
    if (!positions.length) {
      const tr = document.createElement('tr');
      const td = document.createElement('td');
      td.colSpan = 4;
      td.className = 'empty-cell';
      td.textContent = 'No illustrative equity positions allocated (100% virtual cash).';
      tr.appendChild(td);
      posTbody.appendChild(tr);
    } else {
      for (const pos of positions) {
        const tr = document.createElement('tr');
        const tdComp = document.createElement('td');
        tdComp.textContent = pos.company_id || pos.ticker || pos.symbol || '—';
        const tdShares = document.createElement('td');
        tdShares.className = 'num';
        const qty = pos.quantity ?? pos.shares;
        tdShares.textContent = qty != null ? String(qty) : '—';
        const tdVal = document.createElement('td');
        tdVal.className = 'num';
        tdVal.textContent = pos.market_value_paise != null ? formatPaise(pos.market_value_paise) : formatPaise(pos.notional_paise);
        const tdWeight = document.createElement('td');
        tdWeight.className = 'num';
        const derivedWeight = derivePositionWeight(pos, nav);
        tdWeight.textContent = derivedWeight !== null ? formatPercent(derivedWeight) : '—';
        tr.append(tdComp, tdShares, tdVal, tdWeight);
        posTbody.appendChild(tr);
      }
    }
  }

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
        tdLoss.className = 'num';
        tdLoss.textContent = s.loss_paise != null ? formatPaise(s.loss_paise) : '—';
        const tdNav = document.createElement('td');
        tdNav.className = 'num';
        tdNav.textContent = s.post_shock_nav_paise != null ? formatPaise(s.post_shock_nav_paise) : '—';
        const tdCheck = document.createElement('td');
        const isBreached = Boolean(s.breached ?? s.breach);
        const stressBudgetPct = formatPolicyPercentage(
          policy.stress_max_loss_pct ?? policy.stress_budget_max_loss ?? stressObj?.budget_max_loss_pct,
        );
        const budgetLabel = stressBudgetPct ? `${stressBudgetPct} budget` : 'stress budget';
        tdCheck.textContent = isBreached ? `Exceeds ${budgetLabel}` : `Within ${budgetLabel}`;
        tr.append(tdName, tdLoss, tdNav, tdCheck);
        stressTbody.appendChild(tr);
      }
    }
  }
}

function clearEvidenceDrawerFields() {
  setText('drawer-source-id', '—');
  setText('drawer-excerpt', '—');
  setText('drawer-locator', '—');
  setText('drawer-origin', '—');
  setText('drawer-pub-time', '—');
  setText('drawer-ret-time', '—');
  setText('drawer-flags', '—');
  setText('drawer-compliance', '—');
  const linkCell = el('drawer-link');
  if (linkCell) {
    clearChildren(linkCell);
    linkCell.textContent = '—';
  }
}

export function renderEvidenceDrawerContent({
  loading = false,
  error = null,
  detail = null,
  calculation = null,
  refId = null,
} = {}) {
  const loadingEl = el('drawer-loading');
  const errEl = el('drawer-error');
  if (loadingEl) loadingEl.hidden = !loading;
  if (errEl) {
    errEl.hidden = !error;
    errEl.textContent = error || '';
  }

  // Always clear stale drawer fields before rendering loading, error, calculation, or new detail.
  clearEvidenceDrawerFields();

  if (calculation) {
    setText('drawer-source-id', calculation.calc_id || refId || '—');
    const summaryParts = ['Deterministic quantitative calculation reference (not a source passage).'];
    if (calculation.event) summaryParts.push(`Event: ${calculation.event}`);
    if (calculation.p != null) {
      summaryParts.push(`Probability: ${(Number(calculation.p) * 100).toFixed(1)}%`);
    }
    if (calculation.k != null && calculation.n != null) {
      summaryParts.push(`Sample: k=${calculation.k} / n=${calculation.n}`);
    }
    setText('drawer-excerpt', summaryParts.join(' '));
    setText('drawer-locator', calculation.method_version || 'Deterministic quant engine');
    setText('drawer-compliance', 'Calculation reference');
    return;
  }

  if (!detail) {
    if (refId) {
      setText('drawer-source-id', refId);
    }
    if (loading) {
      setText('drawer-excerpt', 'Loading permitted passage…');
    } else if (error) {
      setText('drawer-excerpt', 'No verified source passage available for this reference.');
    } else {
      setText('drawer-excerpt', 'Select an evidence item or claim reference to inspect its verified passage.');
    }
    return;
  }

  setText('drawer-source-id', detail.evidence_id || detail.source_id || '—');
  setText(
    'drawer-excerpt',
    detail.permitted_excerpt || detail.excerpt || 'Excerpt restricted by source rights; see locator.',
  );
  setText('drawer-locator', detail.passage_locator || detail.canonical_locator || '—');
  setText('drawer-origin', detail.origin_cluster || '—');
  setText('drawer-pub-time', detail.published_at || '—');
  setText('drawer-ret-time', detail.retrieved_at || '—');

  const flags = detail.flags || detail.flags_json;
  if (flags && typeof flags === 'object') {
    setText(
      'drawer-flags',
      Object.entries(flags)
        .map(([k, v]) => `${k}: ${v}`)
        .join(' · '),
    );
  } else {
    setText('drawer-flags', '—');
  }

  setText('drawer-compliance', formatEvidenceStatusLabel(detail.status || detail.support_status));

  const linkCell = el('drawer-link');
  if (linkCell) {
    clearChildren(linkCell);
    const url = detail.source_url || detail.canonical_locator;
    if (isSafeHttpsUrl(url)) {
      const a = document.createElement('a');
      a.href = url;
      a.target = '_blank';
      a.rel = 'noopener noreferrer';
      a.className = 'text-link';
      a.textContent = url;
      linkCell.appendChild(a);
    } else {
      linkCell.textContent = url || 'No validated HTTPS URL';
    }
  }
}

export function renderResearchWorkspace(state, handlers) {
  renderBanner(state);
  renderProvenanceNotice(state);
  renderCompanies(state);
  renderContextualProgress(state);
  renderOverviewSnapshot(state);
  renderReportTab(state);
  renderCommitteeTab(state, handlers.onClaimClick);
  renderEvidenceTab(state, handlers.onInspectEvidence);
  renderPortfolioTab(state);
  renderClaimVerifier(state, handlers);
  renderFilingsExplorer(state, handlers);
  renderCalibrationSection(state);

  const isBusy = state.uiState === 'queued' || state.uiState === 'running';
  const startBtn = el('primary-run-btn');
  const exportBtn = el('export-audit-btn');

  if (startBtn) {
    startBtn.disabled = isBusy || !state.sessionAuthenticated || !state.selectedCompanyId;
    // Always preserve dominant Lime Green primary CTA when a new run can be started
    startBtn.classList.add('btn-primary');
    startBtn.classList.remove('btn-outline');
    const isRetry = state.uiState === 'failed' || state.uiState === 'partial';
    setText('primary-run-label', isBusy ? t('research.run_busy') : isRetry ? t('btn.retry') : t('research.run_btn'));
  }
  if (exportBtn) {
    exportBtn.disabled = !state.activeRunId || isBusy;
  }
}

/* ── Journey 1: Claim-First Verifier Renderer (5 Explicit States) ─────────── */

function renderCitationCard(ref) {
  const card = document.createElement('article');
  card.className = 'sub-panel citation-card';

  const head = document.createElement('div');
  head.className = 'citation-head';

  const metaLeft = document.createElement('div');
  metaLeft.className = 'citation-badges';

  const relBadge = document.createElement('span');
  relBadge.className = ref.relationship === 'contradicts' ? 'badge badge--danger' : 'badge badge--ok';
  relBadge.textContent = ref.relationship === 'contradicts' ? t('claim.contradicts') : t('claim.supports');
  metaLeft.appendChild(relBadge);

  if (ref.accounting_basis) {
    const basisBadge = document.createElement('span');
    basisBadge.className = 'badge badge--neutral';
    basisBadge.textContent = ref.accounting_basis;
    metaLeft.appendChild(basisBadge);
  }

  head.appendChild(metaLeft);

  if (ref.source_id) {
    const srcTag = document.createElement('span');
    srcTag.className = 'body-subtle';
    srcTag.textContent =
      String(ref.source_id).toLowerCase() === 'sec_edgar'
        ? 'SEC EDGAR Filing'
        : String(ref.source_id).replace(/_/g, ' ');
    head.appendChild(srcTag);
  }
  card.appendChild(head);

  if (ref.attribution_text) {
    const attr = document.createElement('p');
    attr.className = 'body-copy';
    attr.textContent = ref.attribution_text;
    card.appendChild(attr);
  }

  if (ref.excerpts_redacted) {
    const redNotice = document.createElement('p');
    redNotice.className = 'body-subtle';
    redNotice.textContent = 'Excerpt redacted by source rights policy (metadata & locator remain inspectable).';
    card.appendChild(redNotice);
  }

  const foot = document.createElement('div');
  foot.className = 'citation-foot';

  const metaParts = [];
  if (ref.published_at) metaParts.push(`Filed: ${formatHumanDate(ref.published_at)}`);
  if (ref.consolidation_scope) metaParts.push(`Scope: ${ref.consolidation_scope}`);
  if (metaParts.length) {
    const metaEl = document.createElement('p');
    metaEl.className = 'body-subtle';
    metaEl.textContent = metaParts.join(' · ');
    foot.appendChild(metaEl);
  }

  if (ref.canonical_locator) {
    if (isSafeHttpsUrl(ref.canonical_locator)) {
      const link = document.createElement('a');
      link.href = ref.canonical_locator;
      link.target = '_blank';
      link.rel = 'noopener noreferrer';
      link.className = 'source-link-pill mt-1';
      link.textContent = formatDescriptiveSourceLabel(ref.canonical_locator, ref.source_id);
      foot.appendChild(link);
    } else {
      const locText = document.createElement('span');
      locText.className = 'body-subtle';
      locText.textContent = 'Source link unavailable for preview';
      foot.appendChild(locText);
    }
  }
  card.appendChild(foot);

  // Move raw locators, table row extracts & UTC timestamps into expandable filing details
  if (ref.passage_locator || ref.permitted_excerpt || ref.published_at || ref.retrieved_at || ref.source_id) {
    const details = document.createElement('details');
    details.className = 'disclosure-box mt-2';

    const summary = document.createElement('summary');
    summary.className = 'disclosure-summary';
    summary.textContent = 'Filing section & excerpt';

    const content = document.createElement('div');
    content.className = 'disclosure-content';

    if (ref.passage_locator) {
      const loc = document.createElement('p');
      loc.className = 'body-subtle';
      loc.textContent = `Locator: ${ref.passage_locator}`;
      content.appendChild(loc);
    }

    if (!ref.excerpts_redacted && ref.permitted_excerpt) {
      const excerpt = document.createElement('blockquote');
      excerpt.className = 'excerpt-quote mt-2';
      excerpt.textContent = ref.permitted_excerpt;
      content.appendChild(excerpt);
    }

    const techTimes = [];
    if (ref.source_id) techTimes.push(`Source ID: ${ref.source_id}`);
    if (ref.published_at) techTimes.push(`Published: ${ref.published_at}`);
    if (ref.retrieved_at) techTimes.push(`Retrieved: ${ref.retrieved_at}`);
    if (techTimes.length) {
      const techP = document.createElement('p');
      techP.className = 'body-subtle tech-mono mt-2';
      techP.textContent = techTimes.join(' · ');
      content.appendChild(techP);
    }

    details.appendChild(summary);
    details.appendChild(content);
    card.appendChild(details);
  }

  return card;
}

export function renderClaimVerifier(state, handlers = {}) {
  const emptyEl = el('claim-empty');
  const loadingEl = el('claim-loading');
  const blockedEl = el('claim-blocked');
  const failedEl = el('claim-failed');
  const resultsEl = el('claim-results');
  const submitBtn = el('claim-submit-btn');
  const submitLabel = el('claim-submit-label');

  if (!emptyEl && !loadingEl && !resultsEl) return;

  const uiState = state.claimState || 'empty';
  const isBusy = uiState === 'loading';

  if (submitBtn) submitBtn.disabled = isBusy;
  if (submitLabel) submitLabel.textContent = isBusy ? t('claim.verifying') : t('claim.submit');

  if (emptyEl) emptyEl.hidden = uiState !== 'empty';
  if (loadingEl) loadingEl.hidden = uiState !== 'loading';
  if (blockedEl) blockedEl.hidden = uiState !== 'blocked';
  if (failedEl) failedEl.hidden = uiState !== 'failed';
  if (resultsEl) resultsEl.hidden = uiState !== 'completed';

  if (uiState === 'blocked' && blockedEl) {
    const err = state.claimError || {};
    setText('claim-blocked-message', err.message || 'Verification is blocked by source rights or deployment policy.');
    setText('claim-blocked-meta', err.code ? `Code: ${err.code}${err.requestId ? ` · Request: ${err.requestId}` : ''}` : '');
    setText('claim-blocked-alt', t('claim.blocked_alt'));
    return;
  }

  if (uiState === 'failed' && failedEl) {
    const err = state.claimError || {};
    setText('claim-failed-message', err.message || 'Claim verification could not complete.');
    const metaParts = [];
    if (err.code) metaParts.push(`Code: ${err.code}`);
    if (err.requestId) metaParts.push(`Request: ${err.requestId}`);
    setText('claim-failed-meta', metaParts.join(' · ') || '—');
    const retryBtn = el('claim-retry-btn');
    if (retryBtn) retryBtn.hidden = err.retryable !== true;
    return;
  }

  if (uiState !== 'completed' || !state.claimResult) return;

  const res = state.claimResult;
  const verdictInfo = formatClaimVerdict(res.verdict);
  setBadge('claim-verdict-badge', verdictInfo.label, verdictInfo.variant);
  setText(
    'claim-verdict-summary',
    verdictInfo.key === 'unverified' ? t('claim.unverified_note') : verdictInfo.summary,
  );
  setText('claim-verification-id', res.verification_id || '—');
  setText('claim-id-value', res.claim_id || '—');
  setText('claim-normalized-prop', res.normalized_proposition || '—');

  const modeInfo = formatExecutionModeBadge(res.requested_mode, res.actual_mode, res.status);
  setBadge('claim-requested-mode', `${t('mode.requested')}: ${modeInfo.requestedLabel}`, 'neutral');
  setBadge('claim-actual-mode', `${t('mode.actual')}: ${modeInfo.actualLabel}`, modeInfo.variant);

  const mixedEl = el('claim-mixed-provider-badge');
  const mixed = extractMixedProviderFlag(res.provenance, res.usage);
  if (mixedEl) {
    mixedEl.hidden = !mixed;
    if (mixed) setBadge('claim-mixed-provider-badge', 'Mixed-provider execution', 'warn');
  }

  const replayBtn = el('claim-use-replay-btn');
  if (replayBtn) {
    replayBtn.hidden = !res.verification_id;
    replayBtn.onclick = () => {
      if (typeof handlers.onSelectClaimReplay === 'function') {
        handlers.onSelectClaimReplay(res.verification_id);
      }
    };
  }

  const reasonsList = el('claim-reasons-list');
  const rawReasonsList = el('claim-raw-reasons');
  const reasons = Array.isArray(res.reasons) && res.reasons.length ? res.reasons : ['No detailed reason returned.'];
  if (reasonsList) {
    clearChildren(reasonsList);
    for (const r of reasons) {
      const li = document.createElement('li');
      li.textContent = humanizeClaimReason(formatReasonCode(r));
      reasonsList.appendChild(li);
    }
  }
  if (rawReasonsList) {
    clearChildren(rawReasonsList);
    for (const r of reasons) {
      const li = document.createElement('li');
      li.textContent = formatReasonCode(r);
      rawReasonsList.appendChild(li);
    }
  }

  const limList = el('claim-limitations-list');
  if (limList) {
    clearChildren(limList);
    const lims = Array.isArray(res.limitations) && res.limitations.length ? res.limitations : ['None reported.'];
    for (const l of lims) {
      const li = document.createElement('li');
      li.textContent = l;
      limList.appendChild(li);
    }
  }

  const subWrap = el('claim-subclaims-wrap');
  const subContainer = el('claim-subclaims-list');
  const subClaims = Array.isArray(res.sub_claims) ? res.sub_claims : [];
  if (subWrap && subContainer) {
    clearChildren(subContainer);
    subWrap.hidden = subClaims.length === 0;
    for (const sc of subClaims) {
      const scCard = document.createElement('div');
      scCard.className = 'sub-panel subclaim-card';

      const scHead = document.createElement('div');
      scHead.className = 'citation-head';
      const scVerdict = formatClaimVerdict(sc.verdict);
      const scBadge = document.createElement('span');
      scBadge.className = `badge badge--${scVerdict.variant}`;
      scBadge.textContent = scVerdict.label;
      const scId = document.createElement('span');
      scId.className = 'body-subtle tech-mono';
      scId.textContent = sc.claim_id || '—';
      scHead.append(scBadge, scId);
      scCard.appendChild(scHead);

      const prop = document.createElement('p');
      prop.className = 'body-copy';
      prop.textContent = sc.normalized_proposition || '—';
      scCard.appendChild(prop);

      if (Array.isArray(sc.reasons) && sc.reasons.length) {
        const reasonP = document.createElement('p');
        reasonP.className = 'body-subtle';
        reasonP.textContent = sc.reasons.map((r) => formatReasonCode(r)).join(' · ');
        scCard.appendChild(reasonP);
      }
      if (Array.isArray(sc.evidence_refs) && sc.evidence_refs.length) {
        for (const ref of sc.evidence_refs) {
          scCard.appendChild(renderCitationCard(ref));
        }
      }
      subContainer.appendChild(scCard);
    }
  }

  const refsContainer = el('claim-evidence-refs');
  if (refsContainer) {
    clearChildren(refsContainer);
    const refs = Array.isArray(res.evidence_refs) ? res.evidence_refs : [];
    if (!refs.length) {
      const p = document.createElement('p');
      p.className = 'body-subtle';
      p.textContent =
        verdictInfo.key === 'unverified'
          ? 'No admitted source citations matched this claim (unverified due to missing evidence, not contradicted).'
          : 'No evidence citations attached.';
      refsContainer.appendChild(p);
    } else {
      for (const ref of refs) {
        refsContainer.appendChild(renderCitationCard(ref));
      }
    }
  }

  const provList = el('claim-provenance-calls');
  if (provList) {
    clearChildren(provList);
    const calls = Array.isArray(res.provenance?.calls) ? res.provenance.calls : [];
    if (!calls.length) {
      const p = document.createElement('p');
      p.className = 'body-subtle';
      p.textContent = 'Zero external AI provider calls (deterministic verification or pinned replay).';
      provList.appendChild(p);
    } else {
      for (const c of calls) {
        const p = document.createElement('p');
        p.className = 'body-subtle tech-mono';
        p.textContent = `${c.provider_id || '—'} · ${c.model_returned || c.model_requested || '—'} · ${c.status || '—'}${c.fallback_used ? ' (fallback)' : ''} · ${c.input_tokens ?? 0} in / ${c.output_tokens ?? 0} out`;
        provList.appendChild(p);
      }
    }
  }
}

/* ── Journey 2: Real SEC EDGAR Bank Filings Explorer ──────────────────────── */

export function renderFilingsExplorer(state, handlers = {}) {
  const emptyEl = el('filings-empty');
  const loadingEl = el('filings-loading');
  const blockedEl = el('filings-blocked');
  const failedEl = el('filings-failed');
  const contentEl = el('filings-content');

  if (!emptyEl && !loadingEl && !contentEl) return;

  const uiState = state.filingsState || 'empty';
  if (emptyEl) emptyEl.hidden = uiState !== 'empty';
  if (loadingEl) loadingEl.hidden = uiState !== 'loading';
  if (blockedEl) blockedEl.hidden = uiState !== 'blocked';
  if (failedEl) failedEl.hidden = uiState !== 'failed';
  if (contentEl) contentEl.hidden = uiState !== 'completed';

  if (uiState === 'blocked' && blockedEl) {
    const err = state.filingsError || {};
    setText('filings-blocked-message', err.message || 'EDGAR filings display is blocked by current source rights policy.');
    setText('filings-blocked-meta', err.code ? `Code: ${err.code}` : '');
    return;
  }

  if (uiState === 'failed' && failedEl) {
    const err = state.filingsError || {};
    setText('filings-failed-message', err.message || 'Unable to load EDGAR filings.');
    setText('filings-failed-meta', err.code ? `Code: ${err.code}${err.requestId ? ` · Request: ${err.requestId}` : ''}` : '');
    const retryBtn = el('filings-retry-btn');
    if (retryBtn) retryBtn.hidden = err.retryable !== true;
    return;
  }

  if (uiState !== 'completed' || !state.filingsData) return;

  const data = state.filingsData;
  if (String(data.rights_display || '').toLowerCase() === 'denied') {
    if (contentEl) contentEl.hidden = true;
    if (blockedEl) {
      blockedEl.hidden = false;
      setText('filings-blocked-message', `Source '${data.source_id || 'sec_edgar'}' display is denied by current rights policy.`);
      setText('filings-blocked-meta', 'Code: SOURCE_RIGHTS_DENIED');
    }
    return;
  }

  const exportDenied = String(data.rights_export || '').toLowerCase() === 'denied';
  setBadge(
    'filings-rights-badge',
    `Display: ${data.rights_display || 'allowed'} · Export: ${data.rights_export || 'allowed'}`,
    exportDenied ? 'warn' : 'ok',
  );
  const redactNotice = el('filings-redacted-notice');
  if (redactNotice) redactNotice.hidden = !data.excerpts_redacted;

  const grid = el('filings-companies-grid');
  const unverifiedList = el('filings-unverified-list');
  const unverifiedSection = el('filings-unverified-section');
  if (!grid) return;
  clearChildren(grid);
  if (unverifiedList) clearChildren(unverifiedList);

  const companies = Array.isArray(data.companies) ? data.companies : [];
  let unverifiedCount = 0;

  for (const co of companies) {
    const card = document.createElement('article');
    card.className = 'panel';

    const header = document.createElement('header');
    header.className = 'panel-header';

    const titleWrap = document.createElement('div');
    const title = document.createElement('h3');
    title.className = 'panel-title';
    title.textContent = `${co.ticker || co.company_id} — ${co.name || co.company_id}`;
    const sub = document.createElement('p');
    sub.className = 'panel-subtitle';
    const filedHuman = co.filing_date ? formatHumanDate(co.filing_date) : '—';
    const periodHuman = co.period_end ? formatHumanDate(co.period_end) : '—';
    sub.textContent = `SEC Form 20-F · Filed ${filedHuman} · Period ended ${periodHuman} · Accession ${co.accession_number || '—'}`;
    titleWrap.append(title, sub);

    const basisBadge = document.createElement('span');
    basisBadge.className = 'badge badge--ok';
    basisBadge.textContent = `${co.accounting_basis || '—'} · ${co.consolidation_scope || 'Consolidated'}`;

    header.append(titleWrap, basisBadge);
    card.appendChild(header);

    const metaRow = document.createElement('div');
    metaRow.className = 'filings-meta-row';
    if (co.acceptance_datetime) {
      const acc = document.createElement('span');
      acc.className = 'body-subtle';
      acc.textContent = `Accepted ${formatHumanDate(co.acceptance_datetime)} · CIK ${co.cik || '—'}`;
      metaRow.appendChild(acc);
    }
    if (co.canonical_locator && isSafeHttpsUrl(co.canonical_locator)) {
      const link = document.createElement('a');
      link.href = co.canonical_locator;
      link.target = '_blank';
      link.rel = 'noopener noreferrer';
      link.className = 'source-link-pill';
      link.textContent = formatDescriptiveSourceLabel(co.canonical_locator, 'sec_edgar');
      metaRow.appendChild(link);
    }
    card.appendChild(metaRow);

    const tableWrap = document.createElement('div');
    tableWrap.className = 'table-wrap';
    const table = document.createElement('table');
    table.className = 'data-table';
    table.setAttribute('aria-label', `${co.company_id} verified metrics`);

    const thead = document.createElement('thead');
    const headRow = document.createElement('tr');
    for (const col of [t('filings.col_metric'), t('filings.col_value'), t('filings.col_locator'), t('filings.col_action')]) {
      const th = document.createElement('th');
      th.scope = 'col';
      th.textContent = col;
      headRow.appendChild(th);
    }
    thead.appendChild(headRow);
    table.appendChild(thead);

    const tbody = document.createElement('tbody');
    const verified = Array.isArray(co.verified_metrics) ? co.verified_metrics : [];
    for (const m of verified) {
      const tr = document.createElement('tr');

      const tdLabel = document.createElement('td');
      const strongLabel = document.createElement('div');
      strongLabel.textContent = m.label || m.metric_id;
      const periodSub = document.createElement('div');
      periodSub.className = 'body-subtle tech-mono';
      periodSub.textContent = `${m.period || 'FY2026'} · ${m.metric_id || ''}`;
      tdLabel.append(strongLabel, periodSub);

      const formattedVal = formatFilingMetricValue(m.value, m.unit);
      const tdVal = document.createElement('td');
      tdVal.className = 'num';
      const primaryVal = document.createElement('div');
      primaryVal.textContent = formattedVal.primary;
      tdVal.appendChild(primaryVal);
      if (formattedVal.exact) {
        const exactVal = document.createElement('div');
        exactVal.className = 'body-subtle tech-mono';
        exactVal.textContent = `Exact: ${formattedVal.exact}`;
        tdVal.appendChild(exactVal);
      }

      const tdLoc = document.createElement('td');
      const locDiv = document.createElement('div');
      locDiv.className = 'body-subtle';
      const rawLoc = String(m.passage_locator || '—');
      locDiv.textContent = rawLoc.replace(/^Form 20-F \([^)]+\)\s*[—-]\s*/i, '');
      tdLoc.appendChild(locDiv);
      if (m.permitted_excerpt && !data.excerpts_redacted) {
        const excDetails = document.createElement('details');
        excDetails.className = 'disclosure-box table-excerpt-details mt-1';
        const excSummary = document.createElement('summary');
        excSummary.className = 'disclosure-summary';
        excSummary.textContent = t('filings.raw_excerpt');
        const excBody = document.createElement('p');
        excBody.className = 'body-subtle tech-mono mt-1';
        excBody.textContent = m.permitted_excerpt;
        excDetails.append(excSummary, excBody);
        tdLoc.appendChild(excDetails);
      }

      const tdAct = document.createElement('td');
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'btn btn-outline btn-sm';
      btn.textContent = t('filings.check_figure');
      btn.addEventListener('click', () => {
        if (typeof handlers.onPrefillClaimFromMetric === 'function') {
          handlers.onPrefillClaimFromMetric(co, m);
        }
      });
      tdAct.appendChild(btn);

      tr.append(tdLabel, tdVal, tdLoc, tdAct);
      tbody.appendChild(tr);
    }
    table.appendChild(tbody);
    tableWrap.appendChild(table);
    card.appendChild(tableWrap);
    grid.appendChild(card);

    const unverified = Array.isArray(co.unverified_metrics) ? co.unverified_metrics : [];
    for (const u of unverified) {
      unverifiedCount += 1;
      if (unverifiedList) {
        const li = document.createElement('li');
        li.textContent = `${co.company_id} · ${u.label || u.metric_id || 'metric'}: ${formatReasonCode(u.reason || u.status || 'Unverified — excluded from verified facts.')}`;
        unverifiedList.appendChild(li);
      }
    }
  }

  if (unverifiedSection) {
    unverifiedSection.hidden = unverifiedCount === 0;
  }
}

/* ── Journey 3: Walk-Forward Calibration & Synthetic Paper Backtest ───────── */

export function renderCalibrationSection(state) {
  const loadingEl = el('cal-loading');
  const blockedEl = el('cal-blocked');
  const failedEl = el('cal-failed');
  const contentEl = el('cal-content');
  const emptyEl = el('cal-empty');

  if (!contentEl && !loadingEl && !emptyEl) return;

  const runCal = state.activeRun?.manifest?.calibration_summary || null;
  const runBt = state.activeRun?.manifest?.backtest_summary || null;
  const calData =
    state.calibrationData ||
    (runCal || runBt
      ? {
          is_synthetic: true,
          fixture_label: 'FICTIONAL_FIXTURE',
          calibration: runCal,
          backtest: runBt,
        }
      : null);

  const uiState = calData && state.calibrationState !== 'loading' ? 'completed' : state.calibrationState || 'empty';

  if (emptyEl) emptyEl.hidden = uiState !== 'empty';
  if (loadingEl) loadingEl.hidden = uiState !== 'loading';
  if (blockedEl) blockedEl.hidden = uiState !== 'blocked';
  if (failedEl) failedEl.hidden = uiState !== 'failed';
  if (contentEl) contentEl.hidden = uiState !== 'completed';

  if (uiState === 'blocked' && blockedEl) {
    setText('cal-blocked-message', state.calibrationError?.message || 'Calibration view is blocked by rights policy.');
    return;
  }
  if (uiState === 'failed' && failedEl) {
    setText('cal-failed-message', state.calibrationError?.message || 'Unable to load synthetic calibration data.');
    const retryBtn = el('cal-retry-btn');
    if (retryBtn) retryBtn.hidden = state.calibrationError?.retryable !== true;
    return;
  }
  if (uiState !== 'completed' || !calData) return;

  setBadge(
    'cal-synthetic-badge',
    calData.fixture_label ? `${calData.fixture_label} — ${t('calibration.badge')}` : t('calibration.badge'),
    'warn',
  );

  const cal = calData.calibration || calData.walk_forward || calData;
  const laplace = cal?.laplace_baseline || cal?.baseline || null;
  const challenger = cal?.shrunk_logit_challenger || cal?.challenger || null;

  const computeEce = (m) => {
    if (!m) return null;
    if (m.ece != null) return Number(m.ece);
    const list = m.calibration_bins || m.bins || [];
    const total = list.reduce((acc, item) => acc + Number(item.count || 0), 0);
    if (total <= 0) return null;
    let ece = 0;
    for (const item of list) {
      const cnt = Number(item.count || 0);
      const mp = item.predicted_mean ?? item.mean_pred;
      const er = item.empirical_rate ?? item.observed_freq;
      if (cnt > 0 && mp != null && er != null) {
        ece += (cnt / total) * Math.abs(Number(mp) - Number(er));
      }
    }
    return ece;
  };

  const lapN = laplace?.n ?? laplace?.sample_count ?? '—';
  const chN = challenger?.n ?? challenger?.sample_count ?? '—';
  const lapEce = computeEce(laplace);
  const chEce = computeEce(challenger);

  setText(
    'cal-laplace-brier',
    laplace?.brier_score != null ? `${Number(laplace.brier_score).toFixed(4)} (n=${lapN})` : '—',
  );
  setText(
    'cal-laplace-ece',
    lapEce != null ? lapEce.toFixed(4) : '—',
  );
  setText(
    'cal-challenger-brier',
    challenger?.brier_score != null ? `${Number(challenger.brier_score).toFixed(4)} (n=${chN})` : '—',
  );
  setText(
    'cal-challenger-ece',
    chEce != null ? chEce.toFixed(4) : '—',
  );

  const binsTbody = el('cal-bins-tbody');
  if (binsTbody) {
    clearChildren(binsTbody);
    const bins = Array.isArray(cal?.bins)
      ? cal.bins
      : Array.isArray(cal?.calibration_bins)
        ? cal.calibration_bins
        : Array.isArray(laplace?.calibration_bins)
          ? laplace.calibration_bins
          : Array.isArray(laplace?.bins)
            ? laplace.bins
            : [];
    if (!bins.length) {
      const tr = document.createElement('tr');
      const td = document.createElement('td');
      td.colSpan = 4;
      td.className = 'empty-cell';
      td.textContent =
        cal?.status === 'abstained' && cal?.abstain_reason
          ? `Calibration abstained: ${cal.abstain_reason}`
          : 'No reliability bins returned.';
      tr.appendChild(td);
      binsTbody.appendChild(tr);
    } else {
      for (const b of bins) {
        const tr = document.createElement('tr');
        const tdRange = document.createElement('td');
        tdRange.className = 'tech-mono';
        tdRange.textContent = b.bin_range || b.bin_label || `${b.lower ?? '0'}–${b.upper ?? '1'}`;
        const tdCount = document.createElement('td');
        tdCount.className = 'num';
        tdCount.textContent = b.count != null ? String(b.count) : '—';
        const tdPred = document.createElement('td');
        tdPred.className = 'num';
        const predMean = b.predicted_mean ?? b.mean_pred;
        tdPred.textContent = predMean != null ? formatPercent(Number(predMean)) : '—';
        const tdEmp = document.createElement('td');
        tdEmp.className = 'num';
        const empRate = b.empirical_rate ?? b.observed_freq;
        tdEmp.textContent = empRate != null ? formatPercent(Number(empRate)) : '—';
        tr.append(tdRange, tdCount, tdPred, tdEmp);
        binsTbody.appendChild(tr);
      }
    }
  }

  const bt = calData.backtest || calData.paper_backtest || null;
  const finalNav = bt?.final_nav_paise ?? bt?.ending_nav_paise;
  const totalFees = bt?.total_fees_paise ?? bt?.cumulative_fees_paise;
  setText('bt-start-nav', bt?.starting_nav_paise != null ? formatPaise(bt.starting_nav_paise) : '₹1 lakh (₹1,00,000.00)');
  setText('bt-final-nav', finalNav != null ? formatPaise(finalNav) : '—');
  setText('bt-fees', totalFees != null ? formatPaise(totalFees) : '—');
  setText(
    'bt-port-return',
    bt?.portfolio_total_return != null ? formatPercent(Number(bt.portfolio_total_return)) : '—',
  );
  setText(
    'bt-bench-return',
    bt?.benchmark_total_return != null ? formatPercent(Number(bt.benchmark_total_return)) : '—',
  );
  setText(
    'bt-max-dd',
    bt?.max_drawdown != null ? formatPercent(Number(bt.max_drawdown)) : '—',
  );
}

/* ── Market Shock Laboratory Renderer ─────────────────────────────────────── */

function renderReadableReasons(containerId, reasons, fallbackText) {
  const container = el(containerId);
  if (!container) return;
  clearChildren(container);

  const list = Array.isArray(reasons) ? reasons.filter(Boolean) : reasons ? [reasons] : [];
  if (!list.length) {
    const p = document.createElement('p');
    p.className = 'body-subtle';
    p.textContent = fallbackText;
    container.appendChild(p);
    return;
  }

  const ul = document.createElement('ul');
  ul.className = 'reason-list';
  for (const r of list) {
    const li = document.createElement('li');
    li.textContent = formatReasonCode(r);
    ul.appendChild(li);
  }
  container.appendChild(ul);
}

export function renderMarketLabPage(state) {
  renderBanner(state);
  renderProvenanceNotice(state);

  const noBaseline = el('lab-no-baseline');
  const labContent = el('lab-workspace-content');
  const parent = state.shockParentRun;
  const eligible = isParentShockEligible(parent);

  if (noBaseline) noBaseline.hidden = eligible;
  if (labContent) labContent.hidden = !eligible;

  if (!eligible) {
    const msg = el('lab-no-baseline-msg');
    const authBtn = el('lab-auth-btn');
    if (authBtn) authBtn.hidden = state.sessionAuthenticated;
    if (msg) {
      if (!state.sessionAuthenticated) {
        msg.textContent = 'Access research first, then select or run a completed baseline report to test market events.';
      } else if (state.shockParentRunId && !parent) {
        msg.textContent = 'The requested baseline report could not be loaded for this session.';
      } else if (parent && !eligible) {
        msg.textContent = 'This research run is not yet complete. Wait for completion before running a Market Shock test.';
      } else {
        msg.textContent = 'Market Shock tests compare an unseen event against a completed baseline research report.';
      }
    }
    return;
  }

  const companyId = Array.isArray(parent.company_ids) ? parent.company_ids[0] : parent.company_id || 'Baseline subject';
  const baseForecast = extractPrimaryForecast(parent);
  setText('lab-baseline-company', companyId);
  setText('lab-baseline-asof', parent.as_of || '—');
  setText(
    'lab-baseline-prob',
    baseForecast && baseForecast.p != null && String(baseForecast.status || '').toLowerCase() !== 'abstained'
      ? `${(Number(baseForecast.p) * 100).toFixed(1)}%`
      : 'Abstained',
  );
  const backLink = el('lab-back-to-report');
  if (backLink && parent.run_id) {
    backLink.href = `research.html?run_id=${encodeURIComponent(parent.run_id)}`;
  }

  const input = el('shock-event-input');
  const hint = el('shock-source-input');
  const submitBtn = el('submit-shock-btn');
  const child = state.shockChildRun;
  const isChildRunning = Boolean(child && isRunActive(child));

  if (input) input.disabled = isChildRunning;
  if (hint) hint.disabled = isChildRunning;
  if (submitBtn) {
    const hasText = Boolean(input && input.value.trim().length > 0);
    submitBtn.disabled = isChildRunning || !hasText;
    setText('submit-shock-label', isChildRunning ? 'Testing event…' : 'Test this event');
  }

  const childProgress = el('lab-child-progress');
  if (childProgress) {
    childProgress.hidden = !isChildRunning;
    if (isChildRunning) {
      setText('lab-child-stage', formatStageLabel(child.stage));
      setBadge('lab-child-badge', formatRunStatusLabel(child.status), 'active');
    }
  }

  const resultsEmpty = el('lab-results-empty');
  const resultsReady = el('lab-results-ready');
  const cmp = state.shockComparison;

  if (!cmp) {
    if (resultsEmpty) resultsEmpty.hidden = isChildRunning;
    if (resultsReady) resultsReady.hidden = true;
    if (state.shockComparisonReason) {
      setText('lab-results-empty-text', formatReasonCode(state.shockComparisonReason));
    }
    return;
  }

  if (resultsEmpty) resultsEmpty.hidden = true;
  if (resultsReady) resultsReady.hidden = false;

  const comparable = cmp.comparable === true;
  setBadge('cmp-comparable-badge', comparable ? 'Comparable' : 'Not comparable', comparable ? 'ok' : 'warn');

  const subEv = cmp.submitted_evidence || {};
  const rawEvStatus = String(subEv.status || subEv.classification || '').toLowerCase();
  const verdictCard = el('lab-verdict-card');
  let verdictVariant = 'warn';
  if (rawEvStatus === 'verified' || rawEvStatus === 'admitted') verdictVariant = 'ok';
  if (rawEvStatus === 'suspicious' || rawEvStatus === 'contradicted' || rawEvStatus === 'rejected') {
    verdictVariant = 'danger';
  }
  if (verdictCard) {
    verdictCard.className = `panel verdict-card verdict-card--${verdictVariant}`;
  }
  setBadge('cmp-verdict-badge', formatEvidenceStatusLabel(subEv.status || subEv.classification), verdictVariant);

  const subReasons = [];
  const formattedScenario = formatSubmittedScenario(subEv.scenario);
  const isVerifiedOfficialEvent =
    rawEvStatus === 'verified' || rawEvStatus === 'admitted' || Boolean(cmp.real_shock_assessment);
  if (formattedScenario) {
    subReasons.push(
      isVerifiedOfficialEvent
        ? `Verified official event: ${formattedScenario}`
        : `Hypothetical scenario: ${formattedScenario}`,
    );
  }
  if (Array.isArray(subEv.reasons)) subReasons.push(...subEv.reasons);
  renderReadableReasons(
    'cmp-evidence-detail',
    subReasons,
    'Submitted text was screened by the Compliance evidence firewall before reaching the research committee.',
  );

  const pDelta = cmp.forecast?.probability_delta ?? cmp.forecast_delta?.p_delta ?? cmp.p_delta;
  const pDeltaStatus = cmp.forecast?.probability_delta_status;
  setText(
    'cmp-prob',
    !comparable
      ? 'Not comparable'
      : pDelta != null
        ? `${Number(pDelta) >= 0 ? '+' : ''}${(Number(pDelta) * 100).toFixed(2)} pp`
        : pDeltaStatus === 'undefined_abstained_forecast'
          ? 'Undefined (forecast abstained)'
          : 'Unavailable',
  );

  const stressDelta =
    cmp.stress?.worst_loss_delta_paise ?? cmp.stress_delta?.worst_loss_delta_paise ?? cmp.worst_loss_delta_paise;
  setText('cmp-stress', !comparable ? 'Not comparable' : stressDelta != null ? formatPaise(stressDelta) : 'Unavailable');

  const realShock = cmp.real_shock_assessment;
  const thesisNote =
    (realShock?.analytical_summary
      ? `${realShock.analytical_summary} [AI committee reassessed: ${realShock.ai_committee_reassessed ? 'Yes' : 'No — RBI text excluded from unpaid Gemini'}]`
      : null) ||
    cmp.thesis?.child?.thesis_inference ||
    cmp.thesis_comparison?.summary ||
    (cmp.thesis?.judge_gate_disagreement ? 'Judge gate disagreement recorded' : null) ||
    'Recorded in research audit';
  setText('cmp-thesis', thesisNote);

  renderReadableReasons(
    'cmp-reason-note',
    Array.isArray(cmp.reasons) && cmp.reasons.length ? cmp.reasons : cmp.reason ? [cmp.reason] : [],
    'Controlled replay comparison completed.',
  );

  const inv = cmp.invariants || cmp.numerical_invariants || {};
  const invHeld = inv.numerical_invariance_held === true;
  const invKnown = typeof inv.numerical_invariance_held === 'boolean';

  setBadge(
    'invariant-status',
    !invKnown ? 'Unavailable' : invHeld ? 'Decision integrity verified' : 'Numerical change detected',
    !invKnown ? 'neutral' : invHeld ? 'ok' : 'warn',
  );
  setText(
    'invariant-summary',
    !invKnown
      ? 'Backend did not return a confirmed numerical invariance verdict for this comparison.'
      : invHeld
        ? 'Verified by backend: quantitative forecast and risk outputs remained unchanged under controlled replay.'
        : 'Backend detected a numerical change between baseline and event-replay outputs.',
  );

  const snapParent = cmp.hashes?.snapshot_hash?.parent || cmp.hashes?.parent_snapshot_hash || '—';
  const snapChild = cmp.hashes?.snapshot_hash?.child || cmp.hashes?.child_snapshot_hash || '—';
  const featHash = cmp.hashes?.feature_hash?.parent || cmp.hashes?.feature_hash || '—';
  const polHash = cmp.hashes?.policy_hash?.parent || cmp.hashes?.policy_hash || '—';
  setText('invariant-parent', `${cmp.parent_id || parent.run_id || '—'} · ${snapParent}`);
  setText('invariant-child', `${cmp.child_id || state.shockChildRunId || '—'} · ${snapChild}`);
  setText('invariant-policy', `Feature: ${featHash} · Policy: ${polHash}`);

  // Exact raw technical reason codes retained inside expandable technical audit section
  const rawCodes = [
    ...(Array.isArray(inv.reasons) ? inv.reasons : inv.reason ? [inv.reason] : []),
    ...(Array.isArray(cmp.reasons) ? cmp.reasons : cmp.reason ? [cmp.reason] : []),
    ...(Array.isArray(subEv.reasons) ? subEv.reasons : []),
  ];
  const uniqueCodes = [...new Set(rawCodes.filter(Boolean))];
  setText('invariant-reasons', uniqueCodes.length ? uniqueCodes.join(' · ') : '—');
}

export function renderProgressStepsMarkup() {
  const list = el('progress-stages');
  if (!list || list.children.length > 0) return;
  PROGRESS_STEPS.forEach((step, idx) => {
    const li = document.createElement('li');
    li.className = 'stage-step';
    li.dataset.stepIndex = String(idx);
    li.textContent = step.label;
    list.appendChild(li);
  });
}
