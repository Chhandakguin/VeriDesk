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
  extractPrimaryForecast,
  formatEvidenceStatusLabel,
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
      dataEl.textContent = 'Research based on fictional demonstration data.';
    } else if (dataMode === 'real') {
      dataEl.textContent = 'Real Indian market research (ICICI Bank · NSE local-only, SEC EDGAR, RBI MS-01).';
    } else {
      dataEl.textContent = 'Educational research and paper simulation only.';
    }
  }

  if (modelEl) {
    const ctxMode = run?.manifest?.research_context_mode;
    if (ctxMode === 'deterministic_only') {
      modelEl.textContent = 'AI analysis: Deterministic only (AI skipped).';
    } else if (ctxMode === 'restricted_context_ai_research') {
      const modeTag = modelMode === 'live' ? 'Live' : 'Simulated';
      modelEl.textContent = `AI analysis: ${modeTag} · Restricted context (SEC filings only; NSE/RBI excluded).`;
    } else if (modelMode === 'mock') {
      modelEl.textContent = 'AI analysis: Simulated.';
    } else if (modelMode === 'live') {
      modelEl.textContent = 'AI analysis: Live.';
    } else {
      modelEl.textContent = '';
    }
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
    opt.textContent = 'Access research to load available companies…';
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
  placeholder.textContent = 'Select a company to research…';
  select.appendChild(placeholder);

  for (const c of state.companies) {
    const opt = document.createElement('option');
    const id = c.company_id || c.id || c.ticker || c.symbol || '';
    const symbol = c.ticker || c.symbol || id;
    const name = c.name || c.company_name || '';
    const sector = c.sector ? ` · ${c.sector}` : '';
    opt.value = id;
    opt.textContent = name ? `${symbol} — ${name}${sector}` : `${symbol}${sector}`;
    select.appendChild(opt);
  }

  select.disabled = state.uiState === 'queued' || state.uiState === 'running';
  if (prev && state.companies.some((c) => (c.company_id || c.id || c.ticker || c.symbol) === prev)) {
    select.value = prev;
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
    setText('snap-forecast-sub', forecast.n != null ? `Sample k = ${forecast.k ?? '—'} / n = ${forecast.n}` : 'Deterministic estimate');
  } else {
    const hist = run.manifest?.historical_estimate;
    setText('snap-forecast', 'Forward unavailable');
    setText(
      'snap-forecast-sub',
      hist && hist.n != null
        ? hist.p != null
          ? `Abstained · ${hist.status === 'provisional' ? 'Provisional hist. est.' : 'Historical est.'} ${hist.p_pct || hist.p} (k=${hist.k}/${hist.n})`
          : `Abstained · Historical probability unavailable (k=${hist.k}/${hist.n}; min ${hist.min_required_windows || 12} windows)`
        : 'No probability committed',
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
      'forecast-eligibility-note',
      hist && hist.n != null
        ? hist.p != null
          ? `${hist.status === 'provisional' ? 'Provisional historical outperformance estimate (exchange calendar unverified; non-prospective)' : 'Historical outperformance estimate (non-prospective)'}: ${hist.p_pct || hist.p} (k=${hist.k}/n=${hist.n}, ${hist.sample_range || '—'})`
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
    setBadge('forecast-state-badge', 'Committed', 'ok');
    setText('forecast-prob', Number.isFinite(pNum) ? `${pct.toFixed(1)}%` : '—');
    if (threshold !== null && Number.isFinite(threshold) && thresholdLabel) {
      const aboveHeuristic = pNum > threshold;
      setText(
        'forecast-eligibility-note',
        aboveHeuristic
          ? `Above ${thresholdLabel} policy heuristic (evaluated independently by risk engine)`
          : `Committed at or below ${thresholdLabel} policy heuristic (ineligible for paper allocation, not abstained)`,
      );
    } else {
      setText('forecast-eligibility-note', 'Committed (eligibility evaluated independently by risk engine)');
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

  const isBusy = state.uiState === 'queued' || state.uiState === 'running';
  const startBtn = el('primary-run-btn');
  const exportBtn = el('export-audit-btn');

  if (startBtn) {
    startBtn.disabled = isBusy || !state.sessionAuthenticated || !state.selectedCompanyId;
    // Always preserve dominant Lime Green primary CTA when a new run can be started
    startBtn.classList.add('btn-primary');
    startBtn.classList.remove('btn-outline');
    const isRetry = state.uiState === 'failed' || state.uiState === 'partial';
    setText('primary-run-label', isBusy ? 'Research in progress…' : isRetry ? 'Retry research' : 'Start research');
  }
  if (exportBtn) {
    exportBtn.disabled = !state.activeRunId || isBusy;
  }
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
    setText('submit-shock-label', isChildRunning ? 'Evaluating event…' : 'Submit event');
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
