"""Official GDELT 2.0 DOC metadata adapter with origin clustering and 429 handling."""

from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import urlparse, urlunparse
import httpx

from backend.app.sources.registry import SourceRightsRegister, get_default_register

GDELT_DOC_ENDPOINT = "https://api.gdeltproject.org/api/v2/doc/doc"
GDELT_SOURCE_ID = "gdelt_metadata"
GDELT_ATTRIBUTION = "News narrative metadata sourced from The GDELT Project (https://www.gdeltproject.org/)."


@dataclass(frozen=True)
class GdeltNarrativeSummary:
    """Metadata-only GDELT coverage summary (never scrapes third-party article bodies)."""

    status: str  # "available" | "unavailable"
    reason: str
    article_count: int
    distinct_origin_clusters: int
    clusters: list[dict[str, str]]
    attribution: str = GDELT_ATTRIBUTION


def canonicalize_url(raw_url: str) -> str:
    """Normalize URL by stripping tracking query/fragment noise."""
    parsed = urlparse(raw_url.strip())
    return urlunparse((parsed.scheme.lower(), parsed.netloc.lower(), parsed.path, "", "", ""))


def fetch_gdelt_narrative_metadata(
    *,
    company_name: str = "ICICI Bank",
    max_records: int = 10,
    register: SourceRightsRegister | None = None,
    client: httpx.Client | None = None,
) -> GdeltNarrativeSummary:
    """Query GDELT DOC 2.0 ArtList metadata; return unavailable cleanly on 429/errors."""
    reg = register or get_default_register()
    reg.require_operation_permitted(GDELT_SOURCE_ID, "retrieval")

    own_client = client is None
    http = client or httpx.Client(timeout=15.0)
    try:
        resp = http.get(
            GDELT_DOC_ENDPOINT,
            params={
                "query": f'"{company_name}" sourcecountry:IN',
                "mode": "artlist",
                "maxrecords": max_records,
                "format": "json",
            },
        )
        if resp.status_code == 429:
            return GdeltNarrativeSummary(
                status="unavailable",
                reason="gdelt_rate_limited_429",
                article_count=0,
                distinct_origin_clusters=0,
                clusters=[],
            )
        if resp.status_code != 200:
            return GdeltNarrativeSummary(
                status="unavailable",
                reason=f"gdelt_http_{resp.status_code}",
                article_count=0,
                distinct_origin_clusters=0,
                clusters=[],
            )
        articles = resp.json().get("articles") or []
        seen_urls: set[str] = set()
        seen_titles: set[str] = set()
        clusters: list[dict[str, str]] = []
        for art in articles:
            canon = canonicalize_url(str(art.get("url") or ""))
            title_norm = " ".join(str(art.get("title") or "").lower().split())
            if not canon or canon in seen_urls or title_norm in seen_titles:
                continue
            seen_urls.add(canon)
            seen_titles.add(title_norm)
            clusters.append(
                {
                    "domain": str(art.get("domain") or ""),
                    "seendate": str(art.get("seendate") or ""),
                    "title": str(art.get("title") or "")[:200],
                    "canonical_url": canon,
                }
            )
        return GdeltNarrativeSummary(
            status="available",
            reason="gdelt_metadata_admitted",
            article_count=len(articles),
            distinct_origin_clusters=len(clusters),
            clusters=clusters,
        )
    except (httpx.HTTPError, ValueError) as exc:
        return GdeltNarrativeSummary(
            status="unavailable",
            reason=f"gdelt_error_{type(exc).__name__}",
            article_count=0,
            distinct_origin_clusters=0,
            clusters=[],
        )
    finally:
        if own_client:
            http.close()
