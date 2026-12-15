/**
 * VeriDesk Centralized API Client (TASK 024A — Preserved FastAPI Contracts)
 *
 * Uses same-origin relative URLs (/api/v1/*) and browser-managed HttpOnly session cookies
 * (`credentials: 'same-origin'`). Never stores credentials or secrets in browser storage.
 */

const API_BASE = '/api/v1';

export function isAbortError(err) {
  return Boolean(err && (err.name === 'AbortError' || err.code === 'ABORT_ERR'));
}

export class ApiError extends Error {
  /**
   * @param {number} status
   * @param {object} payload
   */
  constructor(status, payload = {}) {
    const detailObj =
      payload && typeof payload.detail === 'object' && !Array.isArray(payload.detail) && payload.detail !== null
        ? payload.detail
        : null;
    const src = detailObj || payload || {};
    const arrayMsg = Array.isArray(payload?.detail)
      ? payload.detail.map((d) => d.msg || d.type || 'Validation error').join('; ')
      : null;
    const message =
      src.message ||
      arrayMsg ||
      (typeof payload?.detail === 'string' ? payload.detail : null) ||
      `HTTP ${status} request failed`;
    super(message);
    this.name = 'ApiError';
    this.status = status;
    this.code = src.code || `HTTP_${status}`;
    this.stage = src.stage || null;
    this.retryable = Boolean(src.retryable ?? (status === 429 || status >= 500));
    this.requestId = src.request_id || null;
    this.payload = payload;
  }
}

/**
 * Generates an opaque Idempotency-Key compatible with <=128 char identifier syntax.
 */
export function createIdempotencyKey(prefix = 'vd') {
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
    return `${prefix}_${crypto.randomUUID().replace(/-/g, '')}`;
  }
  const rand = Math.random().toString(36).slice(2, 12);
  return `${prefix}_${Date.now()}_${rand}`;
}

async function requestJson(path, options = {}) {
  const headers = new Headers(options.headers || {});
  headers.set('Accept', 'application/json');
  if (options.body !== undefined && !headers.has('Content-Type')) {
    headers.set('Content-Type', 'application/json');
  }

  const response = await fetch(`${API_BASE}${path}`, {
    method: options.method || 'GET',
    credentials: 'same-origin',
    headers,
    body: options.body !== undefined ? JSON.stringify(options.body) : undefined,
    signal: options.signal,
  });

  const text = await response.text();
  let data = null;
  if (text) {
    try {
      data = JSON.parse(text);
    } catch {
      data = { message: text.slice(0, 240) };
    }
  }

  if (!response.ok) {
    if (response.status === 401 && path !== '/sessions') {
      window.dispatchEvent(new Event('veridesk:session-lost'));
    }
    throw new ApiError(response.status, data || {});
  }

  return data;
}

/* ── Core FastAPI Endpoints (specs/API.md) ────────────────────────────────── */

export function getHealth(signal) {
  return requestJson('/health', { signal });
}

export function getReadiness(signal) {
  return requestJson('/readiness', { signal });
}

/**
 * Establishes HttpOnly session cookie (pw_session).
 * Supports passcode-free guest access (`{ guest: true, mode }`) or legacy `{ passcode, mode }`.
 * Caller must clear passcode from form inputs immediately after invocation.
 */
export function createSession({ passcode = null, guest = false, mode = 'fixture' } = {}, signal) {
  const body = guest === true && !passcode ? { guest: true, mode } : { passcode, mode };
  return requestJson('/sessions', {
    method: 'POST',
    body,
    signal,
  });
}

export function getCurrentSession(signal) {
  return requestJson('/sessions/current', { signal });
}

export function getCompanies(signal) {
  return requestJson('/companies', { signal });
}

export function getFilings(signal) {
  return requestJson('/filings', { signal });
}

export function getCalibration(companyId = null, signal) {
  const qs = new URLSearchParams();
  if (companyId) qs.set('company_id', companyId);
  const suffix = qs.toString() ? `?${qs.toString()}` : '';
  return requestJson(`/calibration${suffix}`, { signal });
}

/**
 * Verifies a bounded financial claim via POST /api/v1/claims/verify.
 * Supports executionMode ('offline' | 'live' | 'replay' | 'legacy_mock').
 */
export function verifyClaim(
  {
    claimText,
    companyId = null,
    asOf = null,
    sourceUrl = null,
    executionMode = 'offline',
    allowProviderFallback = null,
    replayVerificationId = null,
  },
  idempotencyKey,
  signal,
) {
  const body = {
    claim_text: claimText,
    execution_mode: executionMode || 'offline',
  };
  if (companyId) body.company_id = companyId;
  if (asOf) body.as_of = asOf;
  if (sourceUrl && sourceUrl.trim()) body.source_url = sourceUrl.trim();
  if (body.execution_mode === 'live' && allowProviderFallback !== null && allowProviderFallback !== undefined) {
    body.allow_provider_fallback = Boolean(allowProviderFallback);
  }
  if (body.execution_mode === 'replay' && replayVerificationId) {
    body.replay_verification_id = replayVerificationId;
  }
  return requestJson('/claims/verify', {
    method: 'POST',
    headers: { 'Idempotency-Key': idempotencyKey || createIdempotencyKey('clmv') },
    body,
    signal,
  });
}

export function getClaimVerification(verificationId, signal) {
  return requestJson(`/claims/verify/${encodeURIComponent(verificationId)}`, { signal });
}

/**
 * Creates and enqueues a P0/V2 single-company research run.
 * Requires mandatory Idempotency-Key header.
 */
export function createRun(
  {
    companyId,
    asOf = null,
    dataMode,
    requestedExecutionMode = null,
    allowProviderFallback = null,
    replayRunId = null,
  },
  idempotencyKey,
  signal,
) {
  const body = {
    company_ids: [companyId],
    data_mode: dataMode,
  };
  if (asOf) {
    body.as_of = asOf;
  }
  if (requestedExecutionMode) {
    body.requested_execution_mode = requestedExecutionMode;
  }
  if (requestedExecutionMode === 'live' && allowProviderFallback !== null && allowProviderFallback !== undefined) {
    body.allow_provider_fallback = Boolean(allowProviderFallback);
  }
  if (requestedExecutionMode === 'replay' && replayRunId) {
    body.replay_run_id = replayRunId;
  }
  return requestJson('/runs', {
    method: 'POST',
    headers: { 'Idempotency-Key': idempotencyKey || createIdempotencyKey('run') },
    body,
    signal,
  });
}

export function getRun(runId, signal) {
  return requestJson(`/runs/${encodeURIComponent(runId)}`, { signal });
}

export function getRunEvidence(runId, params = {}, signal) {
  const qs = new URLSearchParams();
  if (params.limit != null) qs.set('limit', String(params.limit));
  if (params.offset != null) qs.set('offset', String(params.offset));
  const suffix = qs.toString() ? `?${qs.toString()}` : '';
  return requestJson(`/runs/${encodeURIComponent(runId)}/evidence${suffix}`, { signal });
}

export function getEvidenceDetail(runId, evidenceId, signal) {
  return requestJson(
    `/runs/${encodeURIComponent(runId)}/evidence/${encodeURIComponent(evidenceId)}`,
    { signal },
  );
}

export function getRunExport(runId, signal) {
  return requestJson(`/runs/${encodeURIComponent(runId)}/export`, { signal });
}

/* ── Market Shock Endpoints (TASK 014) ────────────────────────────────────── */

export const shockAdapter = {
  /**
   * Submits an untrusted shock item for controlled replay against a completed parent run.
   * Strict P0 payload: { text (1-12000 nonblank), source_hint (<=512 or null), mode: 'controlled' }.
   */
  submitShock(parentRunId, { text, sourceHint = null, mode = 'controlled' }, idempotencyKey, signal) {
    const trimmedHint = sourceHint && sourceHint.trim() ? sourceHint.trim() : null;
    return requestJson(`/runs/${encodeURIComponent(parentRunId)}/shocks`, {
      method: 'POST',
      headers: { 'Idempotency-Key': idempotencyKey || createIdempotencyKey('shock') },
      body: {
        text,
        source_hint: trimmedHint,
        mode,
      },
      signal,
    });
  },

  /**
   * Retrieves parent-vs-child comparison for a shock child_id.
   * Returns { available: boolean, data: object|null, reason: string|null }.
   */
  async getComparison(childRunId, signal) {
    try {
      const data = await requestJson(`/runs/${encodeURIComponent(childRunId)}/comparison`, { signal });
      return { available: true, data, reason: null };
    } catch (err) {
      if (err instanceof ApiError && (err.status === 404 || err.status === 409 || err.status === 501)) {
        return {
          available: false,
          data: null,
          reason: err.message || `Comparison unavailable (HTTP ${err.status}).`,
        };
      }
      throw err;
    }
  },
};
