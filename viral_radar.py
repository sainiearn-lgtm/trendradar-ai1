from __future__ import annotations

import os
import re
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import quote_plus

import httpx
from fastapi import APIRouter, Query

router = APIRouter()
CACHE_TTL = int(os.getenv("CACHE_TTL_SECONDS", "900"))
TIMEOUT = float(os.getenv("REQUEST_TIMEOUT_SECONDS", "12"))
YOUTUBE_API_KEY = os.getenv("YOUTUBE_API_KEY", "").strip()
_cache: dict[str, tuple[float, dict]] = {}
REGIONS = {
    "IN": ("India", "en-IN", "IN:en"),
    "US": ("United States", "en-US", "US:en"),
    "GB": ("United Kingdom", "en-GB", "GB:en"),
    "CA": ("Canada", "en-CA", "CA:en"),
    "AU": ("Australia", "en-AU", "AU:en"),
    "DE": ("Germany", "de-DE", "DE:de"),
}


def _clean(value: str, limit: int = 240) -> str:
    return re.sub(r"\\s+", " ", value or "").strip()[:limit]


def _date(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = parsedate_to_datetime(value)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)
    except (TypeError, ValueError, OverflowError):
        return None


def _score(
    trend_regions: int,
    news_sources: int,
    instagram_hits: int,
    age_hours: float | None,
    total_regions: int = 6,
) -> int:
    """Estimate opportunity from comparable signals; never treat missing IG indexing as a negative."""
    region_count = max(1, total_regions)
    coverage = min(1.0, max(0, trend_regions) / region_count)
    # A single-region trend is still useful; multi-region presence raises confidence.
    trend_strength = 25 + 75 * coverage
    # Distinct publishers add evidence, with diminishing returns.
    news_strength = 0 if news_sources <= 0 else min(100, 35 + 15 * news_sources)
    signals = [(45, trend_strength), (30, news_strength)]
    if age_hours is not None:
        # Freshness falls gradually instead of dropping sharply after a few hours.
        freshness = max(0, min(100, 100 - max(0, age_hours) * (100 / 72)))
        signals.append((25, freshness))
    total_weight = sum(weight for weight, _ in signals)
    return round(sum(weight * value for weight, value in signals) / total_weight) if total_weight else 0


async def _rss(client: httpx.AsyncClient, url: str, params: dict | None = None) -> list[dict]:
    response = await client.get(url, params=params, headers={"User-Agent": "TrendRadarAI/1.0"}, timeout=TIMEOUT)
    response.raise_for_status()
    root = ET.fromstring(response.text)
    rows = []
    for item in root.findall(".//item")[:50]:
        title = _clean(item.findtext("title"))
        link = _clean(item.findtext("link"), 1200)
        if not title or not link.startswith("http"):
            continue
        rows.append({
            "title": title,
            "url": link,
            "published_at": item.findtext("pubDate"),
            "source": _clean(item.findtext("source") or "", 100),
        })
    return rows


@router.get("/api/viral-radar/trending")
async def viral_radar_trending(
    limit: int = Query(40, ge=5, le=100),
    country: str | None = None,
    category: str | None = None,
):
    """Worldwide discovery feed built from available public signals."""
    key = f"viral-radar:{limit}:{country or 'WORLD'}:{category or 'all'}"
    cached = _cache.get(key)
    if cached and time.monotonic() - cached[0] < CACHE_TTL:
        payload = dict(cached[1])
        payload["cached"] = True
        return payload

    selected = [country.upper()] if country and country.upper() in REGIONS else list(REGIONS)
    topics: dict[str, dict] = {}
    status: dict[str, str] = {}
    now = datetime.now(timezone.utc)

    async with httpx.AsyncClient(follow_redirects=True) as client:
        async def collect_region(code: str):
            name, hl, ceid = REGIONS[code]
            try:
                rows = await _rss(client, "https://trends.google.com/trending/rss", {"geo": code})
                status[f"google_trends_{code}"] = "ok"
                for row in rows:
                    norm = re.sub(r"[^a-z0-9]+", " ", row["title"].lower()).strip()
                    if not norm:
                        continue
                    entry = topics.setdefault(norm, {
                        "topic": row["title"], "countries": [], "trend_regions": 0,
                        "news_sources": set(), "instagram_hits": 0, "sources": [],
                        "published_at": row["published_at"],
                    })
                    if code not in entry["countries"]:
                        entry["countries"].append(code)
                        entry["trend_regions"] += 1
                    entry["sources"].append({"name": f"Google Trends · {name}", "url": row["url"]})
            except Exception:
                status[f"google_trends_{code}"] = "unavailable"

        import asyncio
        await asyncio.gather(*(collect_region(code) for code in selected))

        try:
            news = await _rss(client, "https://news.google.com/rss", {
                "q": category or "world news trending",
                "hl": "en-US", "gl": "US", "ceid": "US:en",
            })
            status["google_news_worldwide"] = "ok"
            for row in news:
                norm = re.sub(r"[^a-z0-9]+", " ", row["title"].lower()).strip()
                if not norm:
                    continue
                entry = topics.setdefault(norm, {
                    "topic": row["title"], "countries": [], "trend_regions": 0,
                    "news_sources": set(), "instagram_hits": 0, "sources": [],
                    "published_at": row["published_at"],
                })
                entry["news_sources"].add(row["source"] or "Google News")
                entry["sources"].append({"name": row["source"] or "Google News", "url": row["url"]})
                entry["published_at"] = entry["published_at"] or row["published_at"]
        except Exception:
            status["google_news_worldwide"] = "unavailable"

        # Instagram results are discovery links from public search indexing, not a full feed.
        try:
            insta = await _rss(client, "https://news.google.com/rss", {
                "q": "site:instagram.com/reel trending viral",
                "hl": "en-US", "gl": "US", "ceid": "US:en",
            })
            status["instagram_public_index"] = "ok"
            for row in insta:
                norm = re.sub(r"[^a-z0-9]+", " ", row["title"].lower()).strip()
                if norm in topics:
                    topics[norm]["instagram_hits"] += 1
                    topics[norm]["sources"].append({"name": "Instagram public index", "url": row["url"]})
        except Exception:
            status["instagram_public_index"] = "unavailable"

        if YOUTUBE_API_KEY:
            status["youtube_data_api"] = "configured_for_video_research_only"
        else:
            status["youtube_data_api"] = "not_used_for_search_volume"

    results = []
    for row in topics.values():
        published = _date(row.get("published_at"))
        age = max(0, (now - published).total_seconds() / 3600) if published else None
        source_rows = row["sources"][:8]
        score = _score(row["trend_regions"], len(row["news_sources"]), row["instagram_hits"], age, len(selected))
        if score >= 90:
            level = "Extremely High"
        elif score >= 75:
            level = "High"
        elif score >= 60:
            level = "Good Potential"
        elif score >= 40:
            level = "Medium"
        else:
            level = "Low"
        results.append({
            "topic": row["topic"],
            "score": score,
            "level": level,
            "direction": "Rising" if row["trend_regions"] or row["news_sources"] else "Stable",
            "countries": row["countries"] or ["Worldwide / not classified"],
            "trend_regions": row["trend_regions"],
            "news_source_count": len(row["news_sources"]),
            "instagram_public_index_hits": row["instagram_hits"],
            "score_breakdown": {
                "google_trends_region_coverage": round(100 * row["trend_regions"] / max(1, len(selected))),
                "distinct_news_publishers": len(row["news_sources"]),
                "freshness_hours": round(age, 1) if age is not None else None,
            },
            "published_at": row.get("published_at"),
            "sources": source_rows,
            "score_note": "Estimated opportunity score from regional Google Trends coverage, distinct news publishers, and freshness. Instagram public-index hits are shown separately and are not treated as measured engagement.",
        })
    results.sort(key=lambda item: (item["score"], item["topic"]), reverse=True)
    payload = {
        "count": min(len(results), limit),
        "region_scope": selected,
        "results": results[:limit],
        "sources": status,
        "updated_at": now.isoformat(),
        "cached": False,
        "notice": "Worldwide discovery uses available feeds and is not exhaustive for every country. Instagram links come from public indexing; Reel views and likes are not verified.",
    }
    _cache[key] = (time.monotonic(), payload)
    return payload


def _keyword_key(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (value or "").lower()).strip()


async def _youtube_suggestions(
    client: httpx.AsyncClient,
    query: str,
    country: str | None = None,
) -> list[str]:
    """Fetch public YouTube autocomplete phrases; this is not search-volume data."""
    region = (country or "US").upper()
    hl = {"IN": "en-IN", "US": "en-US", "GB": "en-GB", "CA": "en-CA", "AU": "en-AU", "DE": "de-DE"}.get(region, "en-US")
    response = await client.get(
        "https://suggestqueries.google.com/complete/search",
        params={"client": "firefox", "ds": "yt", "q": query, "hl": hl, "gl": region},
        headers={"User-Agent": "Mozilla/5.0 TrendRadarAI/1.0"},
        timeout=TIMEOUT,
    )
    response.raise_for_status()
    payload = response.json()
    if not isinstance(payload, list) or len(payload) < 2 or not isinstance(payload[1], list):
        return []
    return [_clean(str(item), 180) for item in payload[1] if isinstance(item, str) and _clean(item)]


@router.get("/api/viral-radar/search-keywords")
async def viral_radar_search_keywords(
    limit: int = Query(30, ge=5, le=100),
    country: str | None = None,
):
    """Discover phrases suggested by YouTube autocomplete, enriched with public trend/news evidence."""
    selected = [country.upper()] if country and country.upper() in REGIONS else ["IN"]
    cache_key = f"viral-radar-search:{limit}:{selected[0]}"
    cached = _cache.get(cache_key)
    if cached and time.monotonic() - cached[0] < CACHE_TTL:
        payload = dict(cached[1])
        payload["cached"] = True
        return payload

    trend_titles: list[str] = []
    news_titles: list[str] = []
    source_status: dict[str, str] = {}
    now = datetime.now(timezone.utc)
    code = selected[0]
    _, hl, ceid = REGIONS[code]
    seeds = [
        "instagram down", "instagram not working", "whatsapp down",
        "youtube not working", "facebook down", "server down today",
        "breaking news today", "viral video today", "trending topic today",
        "latest update today",
    ]

    async with httpx.AsyncClient(follow_redirects=True) as client:
        try:
            rows = await _rss(client, "https://trends.google.com/trending/rss", {"geo": code})
            trend_titles = [row["title"] for row in rows[:20]]
            source_status["google_trends"] = "ok"
        except Exception:
            source_status["google_trends"] = "unavailable"
        try:
            news = await _rss(client, "https://news.google.com/rss", {
                "q": "India trending OR breaking news" if code == "IN" else "trending OR breaking news",
                "hl": hl, "gl": code, "ceid": ceid,
            })
            news_titles = [row["title"] for row in news[:20]]
            source_status["google_news"] = "ok"
        except Exception:
            source_status["google_news"] = "unavailable"

        # Seed from current public trend headlines, plus a small set of outage/breaking searches.
        query_seeds = list(dict.fromkeys(seeds + trend_titles[:12]))
        source_status["youtube_autocomplete"] = "checking"
        import asyncio
        async def fetch_one(seed: str):
            try:
                return seed, await _youtube_suggestions(client, seed, code), None
            except Exception as exc:
                return seed, [], type(exc).__name__
        fetched = await asyncio.gather(*(fetch_one(seed) for seed in query_seeds[:22]))
        suggestions: dict[str, dict] = {}
        failed = 0
        for seed, phrases, error in fetched:
            if error:
                failed += 1
                continue
            for phrase in phrases:
                key = _keyword_key(phrase)
                if not key:
                    continue
                entry = suggestions.setdefault(key, {
                    "keyword": phrase, "seed_queries": [], "trend_match": False,
                    "news_match": False,
                })
                if seed not in entry["seed_queries"]:
                    entry["seed_queries"].append(seed)
                phrase_key = _keyword_key(phrase)
                if any(phrase_key in _keyword_key(title) or _keyword_key(title) in phrase_key for title in trend_titles if _keyword_key(title)):
                    entry["trend_match"] = True
                if any(phrase_key in _keyword_key(title) or _keyword_key(title) in phrase_key for title in news_titles if _keyword_key(title)):
                    entry["news_match"] = True
        source_status["youtube_autocomplete"] = "ok" if len(fetched) > failed else "unavailable"

    results = []
    for entry in suggestions.values():
        score = 35
        if entry["trend_match"]:
            score += 35
        if entry["news_match"]:
            score += 20
        if len(entry["seed_queries"]) > 1:
            score += min(10, (len(entry["seed_queries"]) - 1) * 5)
        score = min(100, score)
        if score >= 80:
            level = "Strong evidence"
        elif score >= 60:
            level = "Trend/news supported"
        else:
            level = "Autocomplete discovery"
        results.append({
            "keyword": entry["keyword"],
            "score": score,
            "level": level,
            "signal": "YouTube autocomplete suggestion",
            "trend_match": entry["trend_match"],
            "news_match": entry["news_match"],
            "seed_queries": entry["seed_queries"][:5],
            "search_volume": None,
            "interest_note": "Suggested phrase only; exact YouTube search count is not publicly provided.",
        })
    results.sort(key=lambda item: (item["score"], len(item["seed_queries"]), item["keyword"]), reverse=True)
    payload = {
        "count": min(limit, len(results)),
        "country": code,
        "results": results[:limit],
        "sources": source_status,
        "updated_at": now.isoformat(),
        "cached": False,
        "notice": "YouTube autocomplete reveals suggested search phrases, not exact search volume or proof of a rising search spike. Scores summarize corroborating public trend/news evidence and repeated suggestion appearances.",
    }
    _cache[cache_key] = (time.monotonic(), payload)
    return payload
