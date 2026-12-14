from __future__ import annotations

import asyncio
import base64
import hashlib
import html
import json
import logging
import os
import re
import time
import subprocess
import sys
import tempfile
import wave
from array import array
from collections import OrderedDict
from pathlib import Path
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.parse import urlparse, quote, urljoin

import httpx
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field, field_validator
from viral_radar import router as viral_radar_router

load_dotenv()
logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"))
logger = logging.getLogger("trendradar")

APP_VERSION = "1.11.0"

# Read both keys. Empty keys are ignored; never log key values.
GEMINI_API_KEYS = [
    value.strip()
    for value in (
        os.getenv("GEMINI_API_KEY", ""),
        os.getenv("GEMINI_API_KEY_2", ""),
    )
    if value and value.strip()
]

# Optional Pixabay API key for stock photos. Never log this value.
PIXABAY_API_KEY = os.getenv("PIXABAY_API_KEY", "").strip()
CLOUDFLARE_ACCOUNT_ID = os.getenv("CLOUDFLARE_ACCOUNT_ID", "").strip()
CLOUDFLARE_API_TOKEN = os.getenv("CLOUDFLARE_API_TOKEN", "").strip()
YOUTUBE_API_KEY = os.getenv("YOUTUBE_API_KEY", "").strip()
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.8-flash").strip()
# Optional: set this in Render only if you have confirmed that the model is
# available to your Google AI Studio project. Otherwise leave it blank.
GEMINI_FALLBACK_MODEL = os.getenv("GEMINI_FALLBACK_MODEL", "").strip()
CACHE_TTL = int(os.getenv("CACHE_TTL_SECONDS", "900"))
REQUEST_TIMEOUT = float(os.getenv("REQUEST_TIMEOUT_SECONDS", "12"))
GEMINI_TIMEOUT = float(os.getenv("GEMINI_TIMEOUT_SECONDS", "90"))
# Total attempts per model/key combination (1 to 3).
GEMINI_MAX_RETRIES = max(1, min(3, int(os.getenv("GEMINI_MAX_RETRIES", "2"))))
MAX_TRENDS = 35

REGIONS = {
    "IN": {"name": "India", "gdelt": "India", "youtube": "IN"},
    "US": {"name": "United States", "gdelt": "United States", "youtube": "US"},
    "GB": {"name": "United Kingdom", "gdelt": "United Kingdom", "youtube": "GB"},
    "CA": {"name": "Canada", "gdelt": "Canada", "youtube": "CA"},
    "AU": {"name": "Australia", "gdelt": "Australia", "youtube": "AU"},
    "DE": {"name": "Germany", "gdelt": "Germany", "youtube": "DE"},
}

app = FastAPI(title="TrendRadar AI API", version=APP_VERSION)
app.include_router(viral_radar_router)
origins = [x.strip() for x in os.getenv("CORS_ORIGINS", "*").split(",") if x.strip()]
app.add_middleware(
    CORSMiddleware,
    allow_origins=origins if origins else ["*"],
    allow_credentials=False,
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["*"],
)

_cache: dict[str, tuple[float, Any]] = {}
_cache_updated_at: dict[str, str] = {}
_trend_source_status: dict[str, dict[str, str]] = {}
_news_source_status: dict[str, dict[str, str]] = {}
_rate: dict[str, list[float]] = {}
_rate_lock = asyncio.Lock()
_pixabay_search_cache: dict[str, tuple[float, list[dict]]] = {}
_pixabay_image_cache: dict[str, tuple[float, bytes, str]] = {}


def cached(key: str):
    item = _cache.get(key)
    if item and time.monotonic() - item[0] < CACHE_TTL:
        return item[1]
    return None


def put_cache(key: str, value: Any):
    _cache[key] = (time.monotonic(), value)
    _cache_updated_at[key] = datetime.now(timezone.utc).isoformat()


@app.middleware("http")
async def basic_rate_limit(request: Request, call_next):
    if request.url.path.startswith("/api/") and request.method in {"GET", "POST"}:
        ip = request.client.host if request.client else "unknown"
        now = time.monotonic()
        async with _rate_lock:
            hits = [t for t in _rate.get(ip, []) if now - t < 60]
            if len(hits) >= 45:
                return JSONResponse(status_code=429, content={"detail": "Rate limit reached. Please wait a minute."})
            hits.append(now)
            _rate[ip] = hits
    return await call_next(request)


def clean_text(value: Any, limit: int = 500) -> str:
    text_value = html.unescape(re.sub(r"<[^>]*>", " ", str(value or "")))
    return re.sub(r"\s+", " ", text_value).strip()[:limit]


def safe_http_url(value: str) -> bool:
    try:
        parsed = urlparse(value)
        return parsed.scheme in {"http", "https"} and bool(parsed.netloc)
    except Exception:
        return False


def parse_date(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        dt = parsedate_to_datetime(value)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc)
        except Exception:
            return None


def score_item(published: datetime | None, mentions: int, source_count: int, popularity: int = 0) -> int:
    """Evidence score (0-100); fresh single-source items are not automatically viral."""
    age_hours = max(0.0, (datetime.now(timezone.utc) - (published or datetime.now(timezone.utc))).total_seconds() / 3600)
    recency = max(0, 35 - int(age_hours * 1.15))
    repetition = min(30, max(0, (mentions - 1) * 8))
    source_signal = min(20, max(0, source_count) * 10)
    popularity_signal = min(15, max(0, popularity))
    return max(0, min(100, recency + repetition + source_signal + popularity_signal))


async def fetch_google_trends(client: httpx.AsyncClient, region: str) -> list[dict]:
    url = f"https://trends.google.com/trending/rss?geo={region}"
    response = await client.get(url, headers={"User-Agent": "TrendRadarAI/1.0"}, timeout=REQUEST_TIMEOUT)
    response.raise_for_status()
    import xml.etree.ElementTree as ET
    root = ET.fromstring(response.text)
    rows = []
    for item in root.findall(".//item"):
        title = clean_text(item.findtext("title"), 180)
        link = clean_text(item.findtext("link"), 1000)
        desc = clean_text(item.findtext("description"), 450)
        pub = parse_date(item.findtext("pubDate"))
        if title and safe_http_url(link):
            # Google Trends RSS embeds related news items for many trending searches.
            # These explain the event/context behind a keyword without another API call.
            related_news = []
            for news_item in item.iter():
                if not str(news_item.tag).endswith("news_item"):
                    continue
                fields = {}
                for child in news_item.iter():
                    name = str(child.tag).split("}")[-1]
                    if name in {"news_item_title", "news_item_snippet", "news_item_url", "news_item_source"}:
                        fields[name] = clean_text(child.text, 500)
                news_url = fields.get("news_item_url", "")
                news_title = fields.get("news_item_title", "")
                if news_title:
                    related_news.append({
                        "title": news_title,
                        "snippet": fields.get("news_item_snippet", ""),
                        "source": fields.get("news_item_source", ""),
                        "url": news_url if safe_http_url(news_url) else "",
                    })
                if len(related_news) >= 5:
                    break
            reason_parts = [
                f"{entry['title']}: {entry['snippet']}".strip(": ")
                for entry in related_news if entry.get("title")
            ]
            rows.append({
                "title": title, "summary": desc or f"Google Trends search interest is rising for {title}.",
                "source": "Google Trends", "source_url": link,
                "published_at": (pub or datetime.now(timezone.utc)).isoformat(),
                "category": "Search trend", "mentions": 1, "popularity": 8,
                "signal_type": "google_search_interest",
                "related_news": related_news,
                "why_trending": "Google Trends is showing increased search interest. Related coverage: " + " | ".join(reason_parts) if reason_parts else "",
            })
    return rows


async def fetch_gdelt(client: httpx.AsyncClient, region: str) -> list[dict]:
    country = REGIONS[region]["gdelt"]
    # Restrict articles to publishers originating in the selected country.
    # A plain search for the word "India" also returns international stories
    # that merely mention India, which polluted the India trend feed.
    country_names = {"IN": "india", "US": "unitedstates", "GB": "unitedkingdom",
                     "CA": "canada", "AU": "australia", "DE": "germany"}
    country_codes = {"IN": {"india"}, "US": {"united states"},
                     "GB": {"united kingdom"}, "CA": {"canada"},
                     "AU": {"australia"}, "DE": {"germany"}}
    params = {
        "query": f"sourcecountry:{country_names.get(region, 'india')}",
        "mode": "ArtList", "format": "json",
        "sort": "HybridRel", "maxrecords": "50", "timespan": "24h",
    }
    response = await client.get("https://api.gdeltproject.org/api/v2/doc/doc", params=params, timeout=REQUEST_TIMEOUT)
    response.raise_for_status()
    data = response.json()
    rows = []
    for article in data.get("articles", []) or []:
        source_country = clean_text(article.get("sourcecountry"), 80).casefold()
        if source_country not in country_codes.get(region, set()):
            continue
        title = clean_text(article.get("title"), 180)
        url = article.get("url", "")
        if not title or not safe_http_url(url):
            continue
        published = parse_date(article.get("seendate"))
        domain = clean_text(article.get("domain") or urlparse(url).netloc, 100)
        rows.append({
            "title": title,
            "summary": f"Recent news coverage from {domain} in {country}; this source does not provide a search-volume measurement.",
            "source": f"GDELT · {domain}", "source_url": url,
            "published_at": (published or datetime.now(timezone.utc)).isoformat(),
            "category": "News",
            "mentions": 1, "popularity": 0,
            "signal_type": "news_coverage",
            "why_trending": f"Recent coverage was found from {domain}. This confirms news coverage, not a measured rise in search interest.",
        })
    return rows


CREATOR_CATEGORY_SEARCH_TERMS = {
    "Entertainment": ["Bollywood", "Indian cinema", "South Indian movies", "actor actress film"],
    "Sports": ["India cricket", "IPL", "Indian football", "badminton India"],
    "Politics": ["India election", "Indian government", "Parliament India", "state politics India"],
    "Technology": ["artificial intelligence India", "AI technology", "smartphone launch India", "technology news"],
    "Business": ["India stock market", "Sensex Nifty", "Indian economy", "business startup India"],
    "Gaming": ["India gaming", "BGMI", "Free Fire", "esports India"],
    "Education": ["India exam result", "NEET JEE", "UPSC SSC", "education admission India"],
    "Lifestyle": ["India health fitness", "food trends India", "travel India", "fashion lifestyle India"],
    "Devotional": ["India temple news", "Hindu festival", "mandir", "bhajan devotional"],
    "General": ["India latest news", "India weather", "India public issues", "India national news"],
}


async def fetch_creator_category_news(client: httpx.AsyncClient, region: str, category: str) -> list[dict]:
    """Fetch a category-targeted recent-news feed; never fabricate fallback topics."""
    import xml.etree.ElementTree as ET

    if category not in CREATOR_CATEGORY_SEARCH_TERMS:
        return []
    region_settings = {
        "IN": ("en-IN", "IN", "IN:en"),
        "US": ("en-US", "US", "US:en"),
        "GB": ("en-GB", "GB", "GB:en"),
        "CA": ("en-CA", "CA", "CA:en"),
        "AU": ("en-AU", "AU", "AU:en"),
        "DE": ("de-DE", "DE", "DE:de"),
    }
    hl, gl, ceid = region_settings.get(region, region_settings["IN"])
    terms = CREATOR_CATEGORY_SEARCH_TERMS[category]
    query = "(" + " OR ".join(f'"{term}"' for term in terms) + ") when:7d"
    response = await client.get(
        "https://news.google.com/rss/search",
        params={"q": query, "hl": hl, "gl": gl, "ceid": ceid},
        headers={"User-Agent": "Mozilla/5.0 TrendRadarAI/1.0"},
        timeout=REQUEST_TIMEOUT,
    )
    response.raise_for_status()
    root = ET.fromstring(response.text)
    rows = []
    for item in root.findall(".//item")[:20]:
        title = clean_text(item.findtext("title"), 180)
        link = clean_text(item.findtext("link"), 1000)
        published = parse_date(item.findtext("pubDate"))
        description = clean_text(item.findtext("description"), 450)
        if not title or not safe_http_url(link):
            continue
        # Search feeds can return loosely related stories; require the title or
        # description itself to support the selected creator category.
        if infer_creator_category(title, description) != category:
            continue
        rows.append({
            "title": title,
            "summary": description or f"Recent {category} coverage found by a category-specific news search.",
            "source": "Google News category search",
            "source_url": link,
            "published_at": (published or datetime.now(timezone.utc)).isoformat(),
            "category": category,
            "creator_category": category,
            "mentions": 1,
            "popularity": 0,
            "trend_score": score_item(published, 1, 1, 0),
            "trend_stage": "collecting",
            "growth_delta": None,
            "signal_type": "news_coverage",
            "why_trending": f"Recent {category} coverage matched the category search. This is a news signal, not measured search-volume growth.",
        })
    return rows


async def fetch_youtube(client: httpx.AsyncClient, region: str) -> list[dict]:
    if not YOUTUBE_API_KEY:
        return []
    params = {"part": "snippet,statistics", "chart": "mostPopular", "regionCode": region,
              "maxResults": 25, "key": YOUTUBE_API_KEY}
    response = await client.get("https://www.googleapis.com/youtube/v3/videos", params=params, timeout=REQUEST_TIMEOUT)
    response.raise_for_status()
    rows = []
    for video in response.json().get("items", []):
        snippet = video.get("snippet", {})
        stats = video.get("statistics", {})
        title = clean_text(snippet.get("title"), 180)
        video_id = video.get("id")
        published = parse_date(snippet.get("publishedAt"))
        if not title or not video_id or not published:
            continue
        age_hours = max(0, (datetime.now(timezone.utc) - published).total_seconds() / 3600)
        if age_hours > 72:
            continue
        views = int(stats.get("viewCount", 0) or 0)
        rows.append({
            "title": title,
            "summary": clean_text(snippet.get("description"), 450) or "A recently published, popular YouTube video.",
            "source": "YouTube popular videos", "source_url": f"https://www.youtube.com/watch?v={video_id}",
            "published_at": published.isoformat(),
            "category": "Video",
            "mentions": 1, "popularity": min(15, int(views / 10_000_000)),
            "signal_type": "popular_video",
            "why_trending": "This is a recently popular YouTube video signal, not proof that the topic is a rising search trend.",
        })
    return rows



CREATOR_CATEGORIES = ["Entertainment", "Sports", "Politics", "Technology", "Business", "Gaming", "Education", "Lifestyle", "Devotional", "General"]


def infer_creator_category(title: str, summary: str = "") -> str:
    """Classify English and Hindi topics with conservative word-boundary matching."""
    text = f" {normalize_trend_key(title)} {normalize_trend_key(summary)} "
    rules = {
        "Sports": ["cricket", "ipl", "odi", "t20", "football", "soccer", "tennis", "hockey", "wrestling", "badminton", "fifa", "icc", "bcci", "world cup", "olympic", "क्रिकेट", "आईपीएल", "फुटबॉल", "हॉकी", "कबड्डी", "टेनिस", "बैडमिंटन", "मैच", "विश्व कप", "टीम इंडिया"],
        "Politics": ["election", "minister", "parliament", "lok sabha", "rajya sabha", "bjp", "congress", "modi", "government", "chief minister", "political", "vote", "चुनाव", "मंत्री", "संसद", "लोकसभा", "राज्यसभा", "सरकार", "प्रधानमंत्री", "मुख्यमंत्री", "भाजपा", "कांग्रेस", "मतदान"],
        "Technology": ["artificial intelligence", "chatgpt", "gemini", "openai", "smartphone", "iphone", "android", "technology", "software", "cyber", "robot", "google", "microsoft", "तकनीक", "कृत्रिम बुद्धिमत्ता", "एआई", "मोबाइल", "स्मार्टफोन", "चैटजीपीटी", "जेमिनी", "साइबर"],
        "Gaming": ["gaming", "gameplay", "gta", "minecraft", "pubg", "bgmi", "free fire", "fortnite", "playstation", "xbox", "esports", "गेमिंग", "गेमप्ले", "पब्जी", "बीजीएमआई", "फ्री फायर", "माइनक्राफ्ट"],
        "Business": ["stock market", "sensex", "nifty", "share market", "business", "startup", "ipo", "economy", "rupee", "finance", "investor", "शेयर बाजार", "शेयर मार्केट", "सेंसेक्स", "निफ्टी", "कारोबार", "व्यापार", "अर्थव्यवस्था", "रुपया", "आईपीओ"],
        "Devotional": ["temple", "mandir", "aarti", "bhajan", "hanuman", "krishna", "shiv", "mahadev", "durga", "puja", "diwali", "navratri", "मंदिर", "भजन", "आरती", "हनुमान", "कृष्ण", "शिव", "महादेव", "दुर्गा", "पूजा", "नवरात्रि"],
        "Education": ["exam", "result", "admit card", "neet", "jee", "upsc", "ssc", "school", "college", "university", "education", "student", "परीक्षा", "रिजल्ट", "परिणाम", "एडमिट कार्ड", "छात्र", "स्कूल", "कॉलेज"],
        "Lifestyle": ["health", "fitness", "food", "recipe", "fashion", "beauty", "travel", "relationship", "wellness", "स्वास्थ्य", "फिटनेस", "खाना", "रेसिपी", "फैशन", "यात्रा", "रिश्ते"],
        "Entertainment": ["movie", "film", "cinema", "actor", "actress", "celebrity", "bollywood", "hollywood", "tollywood", "pawan kalyan", "prabhas", "salman", "shah rukh", "box office", "trailer", "teaser", "song", "web series", "tv show", "फिल्म", "मूवी", "अभिनेता", "अभिनेत्री", "बॉलीवुड", "सिनेमा", "ट्रेलर", "टीज़र", "गाना", "वेब सीरीज"],
    }
    for category, keywords in rules.items():
        for keyword in keywords:
            normalized_keyword = normalize_trend_key(keyword)
            if normalized_keyword and f" {normalized_keyword} " in text:
                return category
    return "General"

def normalize_trend_key(value: str) -> str:
    """Normalize Latin and Indic titles without discarding non-Latin letters."""
    return re.sub(r"[^\w]+", " ", str(value or "").casefold(), flags=re.UNICODE).strip()


def merge_and_rank(rows: list[dict], region: str) -> list[dict]:
    groups: dict[str, list[dict]] = {}
    for row in rows:
        key = normalize_trend_key(row.get("title", ""))
        if not key:
            continue
        # Merge exact Unicode-normalized titles and only very close variants.
        # The conservative token threshold avoids combining unrelated stories.
        match_key = key if key in groups else None
        if match_key is None:
            words = set(key.split())
            if len(words) >= 3:
                for existing_key in groups:
                    existing_words = set(existing_key.split())
                    if len(existing_words) < 3:
                        continue
                    overlap = len(words & existing_words) / min(len(words), len(existing_words))
                    size_ratio = max(len(words), len(existing_words)) / min(len(words), len(existing_words))
                    if overlap >= 0.90 and size_ratio <= 1.25:
                        match_key = existing_key
                        break
        groups.setdefault(match_key or key, []).append(row)
    output = []
    for key, group in groups.items():
        best = max(group, key=lambda x: parse_date(x.get("published_at")) or datetime.min.replace(tzinfo=timezone.utc))
        sources = {x["source"].split(" · ")[0] for x in group}
        pub = parse_date(best.get("published_at"))
        output.append({
            "id": str(abs(hash(key))), "title": best["title"], "summary": best["summary"],
            "source": " + ".join(sorted(sources)), "source_url": best["source_url"],
            "region": region, "category": best.get("creator_category") or infer_creator_category(best["title"], best.get("summary", "")), "creator_category": best.get("creator_category") or infer_creator_category(best["title"], best.get("summary", "")), "source_category": best.get("category") or "General",
            "signal_types": sorted({x.get("signal_type", "unknown") for x in group}),
            "trend_score": score_item(pub, len(group), len(sources), max(x.get("popularity", 0) for x in group)),
            "published_at": best.get("published_at"), "mentions": len(group),
            "related_news": list({
                (news.get("title", ""), news.get("url", "")): news
                for row in group for news in (row.get("related_news") or [])
                if news.get("title")
            }.values())[:5],
            "why_trending": next((row.get("why_trending") for row in group if row.get("why_trending")), ""),
        })
    output.sort(key=lambda x: (x["trend_score"], x["published_at"] or ""), reverse=True)
    return output[:MAX_TRENDS]


# Lightweight, process-local trend history. No database, disk writes, background
# polling, or additional feed requests; history resets when the service restarts.
TREND_HISTORY_MAX_SNAPSHOTS = 96  # up to 24 hours when requests arrive every 15 min
_trend_history: dict[str, list[dict[str, Any]]] = {}


def record_and_classify_trends(rows: list[dict], region: str) -> list[dict]:
    """Compare a fresh feed result with the previous in-memory snapshot."""
    now = datetime.now(timezone.utc)
    history = _trend_history.setdefault(region, [])
    previous = history[-1] if history else {}
    previous_items = previous.get("items", {})
    first_seen = {}
    for snapshot in history:
        for key in snapshot.get("items", {}):
            first_seen.setdefault(key, snapshot.get("timestamp", now.isoformat()))

    classified = []
    snapshot_items = {}
    enough_history = len(history) >= 1
    for row in rows:
        key = normalize_trend_key(row.get("title", ""))
        old = previous_items.get(key)
        score = int(row.get("trend_score", 0) or 0)
        delta = score - int(old.get("score", score)) if old else 0
        points = len(history) + 1
        # Only Google Trends search-interest observations can establish
        # rising/emerging/viral search momentum. News and popular-video feeds
        # remain useful context, but are not interchangeable with search trends.
        has_search_signal = "google_search_interest" in row.get("signal_types", [])
        if not has_search_signal or not enough_history:
            stage = "collecting"
        elif not old:
            stage = "new"
        elif delta <= -5:
            stage = "declining"
        elif score >= 75 and delta >= 5 and len(history) >= 2:
            stage = "viral"
        elif delta >= 5 and score < 70:
            stage = "emerging"
        elif delta >= 3:
            stage = "rising"
        else:
            stage = "stable"

        item = dict(row)
        item.update({
            "trend_stage": stage,
            "growth_delta": delta if old else None,
            "history_points": points,
        })
        classified.append(item)
        snapshot_items[key] = {"score": score, "title": row.get("title", "")}

    # Surface early momentum before already-established high-score topics.
    stage_order = {"emerging": 0, "rising": 1, "viral": 2, "new": 3,
                   "collecting": 4, "stable": 5, "declining": 6}
    classified.sort(key=lambda item: (
        stage_order.get(item.get("trend_stage"), 5),
        -int(item.get("trend_score", 0)),
    ))

    # Keep only compact scores/titles; no article bodies or URLs are duplicated.
    history.append({"timestamp": now.isoformat(), "items": snapshot_items})
    if len(history) > TREND_HISTORY_MAX_SNAPSHOTS:
        del history[:-TREND_HISTORY_MAX_SNAPSHOTS]
    return classified


@app.get("/robots.txt")
async def robots_txt():
    body = (
        "User-agent: *\n"
        "Allow: /\n"
        "Disallow: /api/\n"
        "Disallow: /docs\n"
        "Disallow: /openapi.json\n"
        "Sitemap: https://trendradar-ai1.onrender.com/sitemap.xml\n"
    )
    return Response(content=body, media_type="text/plain; charset=utf-8")


@app.get("/sitemap.xml")
async def sitemap_xml():
    body = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
        '<url><loc>https://trendradar-ai1.onrender.com/</loc>'
        '<changefreq>daily</changefreq><priority>1.0</priority></url>'
        '</urlset>'
    )
    return Response(content=body, media_type="application/xml")


@app.get("/")
async def root():
    return {"name": "TrendRadar AI API", "status": "online", "version": APP_VERSION, "docs": "/docs"}


@app.get("/api/health")
async def health():
    return {
        "status": "healthy",
        "gemini_configured": bool(GEMINI_API_KEYS),
        "gemini_keys_configured": len(GEMINI_API_KEYS),
        "gemini_model": GEMINI_MODEL,
        "youtube_configured": bool(YOUTUBE_API_KEY),
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }


@app.get("/api/trends")
async def trends(region: str = "IN", q: str | None = None):
    region = region.upper()
    if region not in REGIONS:
        raise HTTPException(status_code=422, detail=f"Unsupported region. Choose: {', '.join(REGIONS)}")
    cache_key = f"trends:{region}"
    rows = cached(cache_key)
    source_status = {"Google Trends": "not_checked", "GDELT": "not_checked",
                     "YouTube": "not_configured" if not YOUTUBE_API_KEY else "not_checked"}
    if rows is None:
        async with httpx.AsyncClient(follow_redirects=True) as client:
            tasks = [
                ("Google Trends", fetch_google_trends(client, region)),
                ("GDELT", fetch_gdelt(client, region)),
                ("YouTube", fetch_youtube(client, region)),
            ]
            results = await asyncio.gather(*(task for _, task in tasks), return_exceptions=True)
        combined = []
        for (name, _), result in zip(tasks, results):
            if isinstance(result, Exception):
                source_status[name] = "unavailable"
                logger.warning("%s feed failed for %s: %s", name, region, result)
            else:
                source_status[name] = "ok" if result else ("no_data" if name != "YouTube" or YOUTUBE_API_KEY else "not_configured")
                combined.extend(result)
        rows = merge_and_rank(combined, region)
        if rows:
            rows = record_and_classify_trends(rows, region)
        if not rows:
            raise HTTPException(status_code=503, detail={"message": "Trend feeds are temporarily unavailable or returned no results. Please retry shortly.", "sources": source_status})
        _trend_source_status[region] = dict(source_status)
        put_cache(cache_key, rows)
    else:
        previous_status = _trend_source_status.get(region, {})
        source_status = {
            name: ("cached" if status == "ok" else status)
            for name, status in previous_status.items()
        } or {"Google Trends": "cached", "GDELT": "cached",
              "YouTube": "cached" if YOUTUBE_API_KEY else "not_configured"}
    filtered = rows
    if q:
        query = clean_text(q, 80).lower()
        filtered = [r for r in rows if query in r["title"].lower() or query in r["summary"].lower() or query in r["category"].lower()]
    return {
        "region": region, "region_name": REGIONS[region]["name"], "count": len(filtered),
        "trends": filtered, "sources": source_status,
        "updated_at": _cache_updated_at.get(cache_key, datetime.now(timezone.utc).isoformat()),
        "score_note": "Evidence score (0-100) combines recency, repeated feed mentions, source coverage and available popularity signals. A high score is not an official platform virality metric or a view prediction.",
    }


@app.get("/api/predictions")
async def trend_predictions(region: str = "IN", limit: int = 10):
    """Estimate near-term trend direction from observed in-memory snapshots.

    This reuses the existing trends cache/feed path. It does not call an AI model,
    add polling, or claim to predict virality or trend lifetime.
    """
    if limit < 1 or limit > 20:
        raise HTTPException(status_code=422, detail="Limit must be between 1 and 20.")

    region = region.upper()
    feed = await trends(region=region, q=None)
    history = _trend_history.get(region, [])
    latest_snapshot = history[-1] if history else {}
    latest_items = latest_snapshot.get("items", {})
    predictions = []

    for item in feed.get("trends", []):
        key = normalize_trend_key(item.get("title", ""))
        observed = []
        for snapshot in history:
            record = snapshot.get("items", {}).get(key)
            if record and isinstance(record.get("score"), (int, float)):
                observed.append({
                    "timestamp": snapshot.get("timestamp"),
                    "score": int(record["score"]),
                })
        observed = observed[-5:]
        current_score = max(0, min(100, int(item.get("trend_score", 0) or 0)))

        if len(observed) < 2:
            predictions.append({
                **item,
                "prediction_status": "collecting",
                "outlook": "insufficient_history",
                "outlook_label": "Collecting signals",
                "momentum_score": None,
                "projected_score": None,
                "confidence": "low",
                "observations": len(observed),
                "score_changes": [],
                "explanation": "At least two trend snapshots are needed before estimating direction.",
            })
            continue

        changes = [
            observed[index]["score"] - observed[index - 1]["score"]
            for index in range(1, len(observed))
        ]
        average_change = sum(changes) / len(changes)
        latest_change = changes[-1]
        acceleration = changes[-1] - changes[-2] if len(changes) > 1 else 0

        if latest_change <= -3:
            outlook, label = "declining", "Losing momentum"
        elif latest_change >= 3 and acceleration >= 2:
            outlook, label = "accelerating", "Momentum accelerating"
        elif latest_change >= 3:
            outlook, label = "rising", "Momentum rising"
        else:
            outlook, label = "steady", "Relatively steady"

        projected_score = max(0, min(100, round(current_score + average_change)))
        momentum_score = max(0, min(100, round(50 + average_change * 5)))
        confidence = "low" if len(observed) == 2 else "moderate"
        if len(observed) >= 5:
            confidence = "moderate"

        explanations = {
            "declining": "Recent snapshots show the trend score moving down.",
            "accelerating": "Recent score gains are getting stronger across snapshots.",
            "rising": "Recent snapshots show the trend score moving up.",
            "steady": "Recent snapshots show little directional change.",
        }
        predictions.append({
            **item,
            "prediction_status": "estimated",
            "outlook": outlook,
            "outlook_label": label,
            "momentum_score": momentum_score,
            "projected_score": projected_score,
            "confidence": confidence,
            "observations": len(observed),
            "score_changes": changes,
            "explanation": explanations[outlook],
        })

    order = {"accelerating": 0, "rising": 1, "steady": 2,
             "declining": 3, "insufficient_history": 4}
    predictions.sort(key=lambda row: (
        order.get(row["outlook"], 5),
        -(row.get("momentum_score") or 0),
        -int(row.get("trend_score", 0) or 0),
    ))
    return {
        "region": feed.get("region", region),
        "count": min(limit, len(predictions)),
        "predictions": predictions[:limit],
        "history_snapshots": len(history),
        "methodology": "Near-term direction estimate from observed TrendRadar score changes across recent in-memory snapshots.",
        "limitations": [
            "This is a directional estimate, not a prediction of virality, views, or trend lifetime.",
            "History is process-local and resets when the service restarts.",
            "A cold start needs at least two feed refresh snapshots before direction can be estimated.",
            "No additional polling, external feed requests, or AI-model calls are added by this endpoint."
        ],
    }


@app.get("/api/opportunities")
async def viral_opportunities(region: str = "IN", limit: int = 10, category: str | None = None):
    """Rank existing cached trends by transparent, data-backed content opportunity signals.

    This endpoint reuses /api/trends; it does not add feed requests or background work.
    Competition is intentionally not estimated because no reliable competitor dataset
    is currently connected.
    """
    if limit < 1 or limit > 20:
        raise HTTPException(status_code=422, detail="Limit must be between 1 and 20.")

    selected_category = clean_text(category, 40).casefold() if category else ""
    if selected_category and selected_category not in {value.casefold() for value in CREATOR_CATEGORIES}:
        raise HTTPException(status_code=422, detail="Unsupported category. Choose: " + ", ".join(CREATOR_CATEGORIES))

    region = region.upper()
    feed = await trends(region=region, q=None)
    category_rows = []
    category_research_status = "not_requested"
    if selected_category:
        category_name = next(value for value in CREATOR_CATEGORIES if value.casefold() == selected_category)
        try:
            async with httpx.AsyncClient(follow_redirects=True) as client:
                category_rows = await fetch_creator_category_news(client, region, category_name)
            category_research_status = "ok" if category_rows else "no_results"
        except Exception as exc:
            category_research_status = "unavailable"
            logger.warning("Category-specific %s search failed for %s: %s", category_name, region, exc)

        # Keep existing live trend signals, but supplement them with relevant
        # recent category-search results. Explicit category metadata wins when
        # a title also exists in the broad feed.
        combined = {normalize_trend_key(row.get("title", "")): dict(row)
                    for row in feed.get("trends", [])}
        for row in category_rows:
            key = normalize_trend_key(row.get("title", ""))
            if not key:
                continue
            if key in combined:
                combined[key].update({
                    "category": category_name,
                    "creator_category": category_name,
                    "category_search_match": True,
                })
            else:
                combined[key] = row
        feed = {**feed, "trends": list(combined.values())}
    now = datetime.now(timezone.utc)
    opportunities = []

    stage_momentum = {
        "emerging": 95, "rising": 85, "viral": 75, "new": 70,
        "collecting": 55, "stable": 45, "declining": 15,
    }

    for item in feed.get("trends", []):
        creator_category = item.get("creator_category") or infer_creator_category(item.get("title", ""), item.get("summary", ""))
        if selected_category and creator_category.casefold() != selected_category:
            continue
        trend_score = max(0, min(100, int(item.get("trend_score", 0) or 0)))
        stage = str(item.get("trend_stage") or "collecting").lower()
        delta = item.get("growth_delta")

        momentum = stage_momentum.get(stage, 50)
        if isinstance(delta, (int, float)):
            momentum = max(0, min(100, int(50 + delta * 5)))

        published = parse_date(item.get("published_at"))
        age_hours = max(0, (now - published).total_seconds() / 3600) if published else 48
        freshness = 100 if age_hours <= 3 else 85 if age_hours <= 12 else 70 if age_hours <= 24 else 45 if age_hours <= 48 else 20

        source_names = [part.strip() for part in str(item.get("source", "")).split("+") if part.strip()]
        source_coverage = min(100, len(source_names) * 50)

        # Weighted estimate from signals the product actually has today.
        opportunity_score = round(
            trend_score * 0.40 + momentum * 0.30 +
            freshness * 0.20 + source_coverage * 0.10
        )
        if opportunity_score >= 75:
            label = "High opportunity"
        elif opportunity_score >= 55:
            label = "Promising"
        else:
            label = "Monitor"

        reasons = []
        if trend_score >= 70:
            reasons.append("Strong current trend score")
        if stage in {"emerging", "rising", "new"}:
            reasons.append("Early or growing trend stage")
        if age_hours <= 24:
            reasons.append("Fresh coverage within the last 24 hours")
        if len(source_names) > 1:
            reasons.append("Covered by multiple source types")
        if not reasons:
            reasons.append("Worth monitoring as more trend signals arrive")

        row = dict(item)
        row.update({
            "opportunity_score": opportunity_score,
            "opportunity_label": label,
            "opportunity_reasons": reasons,
            "signals": {
                "audience_interest": trend_score,
                "momentum": momentum,
                "freshness": freshness,
                "source_coverage": source_coverage,
                "competition": None,
            },
            "competition_status": "not_measured",
            "suggested_angle": "Explain what is happening, why it matters to the audience, and what may happen next.",
        })
        opportunities.append(row)

    opportunities.sort(
        key=lambda row: (row["opportunity_score"], row.get("trend_score", 0)),
        reverse=True,
    )
    return {
        "region": feed.get("region", region.upper()),
        "selected_category": category or "All",
        "available_categories": CREATOR_CATEGORIES,
        "category_research": category_research_status,
        "category_research_count": len(category_rows),
        "count": min(limit, len(opportunities)),
        "opportunities": opportunities[:limit],
        "methodology": "Category-specific recent Google News search is combined with existing public trend signals. Opportunity estimate uses current TrendRadar score (40%), observed snapshot momentum (30%), freshness (20%) and source coverage (10%). Scores are not predictions of virality.",
        "limitations": [
            "Creator competition is not measured because reliable competitor data is not connected.",
            "Scores are estimates from available trend feeds, not guaranteed reach or views.",
        ],
        "sources": feed.get("sources", {}),
        "updated_at": feed.get("updated_at"),
    }


class ScriptRequest(BaseModel):
    topic: str = Field(min_length=2, max_length=5000)
    language: str = Field(default="English")
    format: str = Field(default="Shorts (60 seconds)")
    trend_context: str = Field(default="", max_length=6000)

    @field_validator("topic")
    @classmethod
    def validate_topic(cls, value: str) -> str:
        value = clean_text(value, 5000)
        if len(value) < 2:
            raise ValueError("Please enter a meaningful topic.")
        return value

    @field_validator("language")
    @classmethod
    def validate_language(cls, value: str) -> str:
        if value not in {"Hindi", "Hinglish", "English"}:
            raise ValueError("Language must be Hindi, Hinglish, or English.")
        return value

    @field_validator("format")
    @classmethod
    def validate_format(cls, value: str) -> str:
        if value not in {"Shorts (60 seconds)", "Long video (5-10 minutes)"}:
            raise ValueError("Unsupported video format.")
        return value



class AnimationPlanRequest(BaseModel):
    niche: str = Field(min_length=2, max_length=80)
    topic: str = Field(min_length=2, max_length=180)
    duration: int = Field(default=90, ge=60, le=120)
    language: str = Field(default="Hindi")

    @field_validator("niche", "topic")
    @classmethod
    def clean_animation_text(cls, value: str) -> str:
        cleaned = clean_text(value, 180)
        if len(cleaned) < 2:
            raise ValueError("Please enter a meaningful niche and topic.")
        return cleaned

    @field_validator("duration")
    @classmethod
    def validate_animation_duration(cls, value: int) -> int:
        if value not in {60, 90, 120}:
            raise ValueError("Animation duration must be 60, 90, or 120 seconds.")
        return value

    @field_validator("language")
    @classmethod
    def validate_animation_language(cls, value: str) -> str:
        if value not in {"Hindi", "Hinglish", "English"}:
            raise ValueError("Language must be Hindi, Hinglish, or English.")
        return value


def is_temporary_gemini_error(exc: Exception) -> bool:
    status = getattr(exc, "status_code", None)
    if status is None:
        status = getattr(exc, "code", None)
    message = str(exc).lower()
    return (
        status in {408, 429, 500, 502, 503, 504}
        or any(token in message for token in (
            "503", "service unavailable", "overloaded", "resource_exhausted",
            "429", "rate limit", "temporarily unavailable", "deadline exceeded",
            "internal server error", "bad gateway", "gateway timeout",
        ))
    )


async def _generate_with_one_key(genai, api_key: str, model: str, prompt: str, config=None):
    client = genai.Client(api_key=api_key)
    request = {"model": model, "contents": prompt}
    if config is not None:
        request["config"] = config
    return await asyncio.wait_for(
        asyncio.to_thread(client.models.generate_content, **request),
        timeout=GEMINI_TIMEOUT,
    )


async def generate_with_key_fallback(prompt: str, config=None):
    """Try configured Gemini keys/models and briefly retry temporary service errors."""
    from google import genai

    models = [GEMINI_MODEL]
    if GEMINI_FALLBACK_MODEL and GEMINI_FALLBACK_MODEL != GEMINI_MODEL:
        models.append(GEMINI_FALLBACK_MODEL)

    last_error: Exception | None = None

    for model in models:
        for key_index, api_key in enumerate(GEMINI_API_KEYS, start=1):
            for attempt in range(1, GEMINI_MAX_RETRIES + 1):
                try:
                    logger.info(
                        "Trying Gemini model %s, key slot %s, attempt %s/%s",
                        model, key_index, attempt, GEMINI_MAX_RETRIES,
                    )
                    response = await _generate_with_one_key(
                        genai, api_key, model, prompt, config=config
                    )
                    return response, model, key_index

                except asyncio.TimeoutError as exc:
                    last_error = exc
                    logger.warning(
                        "Gemini timed out for model %s, key slot %s, attempt %s",
                        model, key_index, attempt,
                    )
                    # A long timeout is not worth repeating on the same key.
                    break

                except Exception as exc:
                    last_error = exc
                    logger.warning(
                        "Gemini attempt failed for model %s, key slot %s, attempt %s: %s",
                        model, key_index, attempt, exc,
                    )

                    # Retry only temporary errors. Invalid keys/model names need
                    # configuration changes, not repeated requests.
                    if not is_temporary_gemini_error(exc):
                        break

                    if attempt < GEMINI_MAX_RETRIES:
                        delay = min(2 ** attempt, 5)
                        logger.info(
                            "Temporary Gemini error; retrying in %s seconds",
                            delay,
                        )
                        await asyncio.sleep(delay)

    if last_error:
        raise last_error
    raise RuntimeError("No Gemini API key is configured.")


# Urdu / Arabic / Persian letters. Gemini sometimes mixes them into Hindi scripts.
ARABIC_SCRIPT_RE = re.compile(r"[\u0600-\u06FF\u0750-\u077F\u08A0-\u08FF\uFB50-\uFDFF\uFE70-\uFEFF]")


def arabic_script_count(text: str) -> int:
    return len(ARABIC_SCRIPT_RE.findall(text or ""))


@app.post("/api/script")
async def generate_script(payload: ScriptRequest):
    if not GEMINI_API_KEYS:
        raise HTTPException(status_code=503, detail="AI script generation is not configured. Add GEMINI_API_KEY to Render.")
    if payload.format.startswith("Shorts"):
        structure = "Create a punchy 45–60 second vertical video script. Start with a powerful first-3-second hook, use fast-paced storytelling and interesting accurate context, then end with a memorable CTA."
    else:
        structure = "Create a detailed 5–10 minute YouTube script with a compelling intro, clear sections, detailed explanation, examples, transitions, conclusion and CTA."
    context_block = (
        "\nTREND CONTEXT (use this to explain why this topic is trending):\n"
        + payload.trend_context.strip()
        + "\nUse this context as the story angle. Distinguish confirmed details from speculation. "
          "Do not invent missing facts; if context is weak or incomplete, say so naturally and avoid presenting guesses as facts.\n"
        if payload.trend_context.strip() else
        "\nNo verified trend context was supplied. Do not pretend to know why this topic is trending; build a general explainer and flag facts needing verification.\n"
    )
    prompt = f"""You are an expert YouTube and Instagram video scriptwriter. Write naturally and engagingly in {payload.language}.
Topic: {payload.topic}
Format: {payload.format}
{context_block}
Requirements: {structure}
Language rule: write ALL spoken narration in natural, simple Hindi using ONLY Devanagari script. NEVER use Urdu, Arabic or Persian script anywhere in the output, not even for Urdu-origin words, names, or topics about Pakistan or Arabic-speaking countries; write every such word in Devanagari instead (for example write it as ज़िंदगी, never in Urdu letters). Write English brand or technical words in Devanagari too (for example इंस्टाग्राम). Do not write Roman Hindi or English letters inside spoken narration.
Return polished creator-ready content with these exact sections:
1. CATCHY TITLE
2. OPENING HOOK
3. COMPLETE VIDEO SCRIPT — this section must contain ONLY the words the narrator should speak, in Hindi Devanagari. Do not include visual directions, camera notes, editor instructions, sound cues, labels such as HOOK/SCENE/VOICEOVER, or explanations inside this section. Keep every spoken sentence on its own line.
4. SCENE-BY-SCENE VISUAL SUGGESTIONS — keep all production instructions here, outside narration.
5. THUMBNAIL TEXT (3 options)
6. VIDEO DESCRIPTION
7. HASHTAGS (8-12 relevant tags)
8. CALL TO ACTION
Do not invent statistics, quotes, breaking-news claims, or factual specifics. If a claim needs verification, mark it [VERIFY] outside spoken narration. Avoid robotic phrasing and filler. Output plain text with clear headings."""
    try:
        response, used_model, used_key_slot = await generate_with_key_fallback(prompt)
        script = (response.text or "").strip()
        if not script:
            raise RuntimeError("Gemini returned an empty response.")
        logger.info("Gemini generation succeeded using model %s and key slot %s", used_model, used_key_slot)
        if arabic_script_count(script) > 0:
            # Fix mixed Hindi/Urdu output once: rewrite only the script, keep the same sections.
            logger.warning("Script contained Urdu/Arabic letters; asking Gemini to rewrite in Devanagari")
            repair_prompt = (
                "Rewrite the following video script so that EVERY word is in Hindi written in Devanagari script. "
                "Convert any Urdu, Arabic or Persian script words into Devanagari Hindi (for example ज़िंदगी). "
                "Keep exactly the same numbered section headings, order, meaning and line breaks. "
                "Keep hashtags and [VERIFY] markers as they are. Output only the rewritten script, no explanation.\n\n"
                + script
            )
            try:
                fixed_response, _, _ = await generate_with_key_fallback(repair_prompt)
                fixed = (fixed_response.text or "").strip()
                if fixed and arabic_script_count(fixed) < arabic_script_count(script):
                    script = fixed
            except Exception:
                logger.warning("Urdu-to-Devanagari repair failed; returning the original script")
        return {
            "script": script, "topic": payload.topic, "language": payload.language,
            "format": payload.format, "model": used_model,
        }
    except asyncio.TimeoutError:
        logger.exception("Gemini generation timed out after trying configured fallbacks")
        raise HTTPException(status_code=504, detail="Gemini is taking too long. Please try again in a minute.")
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("Gemini generation failed after trying configured keys/models")
        if is_temporary_gemini_error(exc):
            raise HTTPException(
                status_code=503,
                detail="Gemini is temporarily busy on the configured model/key accounts. Please try again shortly.",
            ) from exc
        raise HTTPException(
            status_code=502,
            detail="AI generation failed. Check Gemini API key/model configuration in Render.",
        ) from exc


@app.post("/api/animation/plan")
async def create_animation_plan(payload: AnimationPlanRequest):
    """Generate narration and a topic-specific scene plan for Animation Studio."""
    if not GEMINI_API_KEYS:
        raise HTTPException(status_code=503, detail="AI animation planning is not configured. Add GEMINI_API_KEY to Render.")

    prompt = f"""You are a professional educational explainer-video writer and visual scene director.
Create a silent vertical 9:16 explainer video plan.
Niche: {payload.niche}
Topic: {payload.topic}
Target duration: about {payload.duration} seconds.
Language: {payload.language}

Return one valid JSON object matching this schema:
{{
  "video_title": "short title",
  "script": "complete spoken narration in plain text",
  "scenes": [
    {{
      "scene_number": 1,
      "duration_seconds": 12,
      "narration": "exact narration covered by this scene",
      "visual_description": "specific visible subject, action and composition",
      "visual_type": "image",
      "motion": "specific movement such as orbit, zoom, pan, particles, arrows or reveal",
      "on_screen_text": "very short label",
      "image_search_query": "concrete searchable visual query",
      "transition": "short transition into next scene"
    }}
  ]
}}

Rules:
- Create 5 to 9 scenes, with durations adding up to approximately {payload.duration} seconds.
- Each scene must visually explain a distinct part of the topic. Never create text-only slides or generic title cards.
- Describe concrete visible objects, environments, actions and diagrams so the scene is understandable without sound.
- Match every scene to the niche and topic. For black holes, use relevant visuals such as a black hole, accretion disk, gravitational lensing, star tidal stretching and event horizon where appropriate.
- Keep on-screen text to 2–6 words. No paragraphs.
- Narration must be coherent, accurate, engaging and in {payload.language}. Do not invent statistics.
- No presenter, avatar, voice generation or music.
- Return JSON only. Do not wrap it in markdown."""

    try:
        from google import genai
        from google.genai import types

        json_config = types.GenerateContentConfig(
            response_mime_type="application/json",
            temperature=0.5,
        )
        response, used_model, used_key_slot = await generate_with_key_fallback(
            prompt, config=json_config
        )
        raw = (response.text or "").strip()
        if not raw:
            raise ValueError("Gemini returned an empty response. Check model availability and output token limits.")

        def parse_plan_json(text_value: str):
            candidate = text_value.strip()
            fence = chr(96) * 3
            if candidate.startswith(fence):
                candidate = candidate.split("\n", 1)[-1]
                if candidate.endswith(fence):
                    candidate = candidate[:-len(fence)]
            first = candidate.find("{")
            last = candidate.rfind("}")
            if first < 0 or last <= first:
                raise ValueError("Gemini response did not contain a complete JSON object.")
            json_text = candidate[first:last + 1]
            try:
                return json.loads(json_text)
            except json.JSONDecodeError:
                # Common model formatting issue: trailing commas before } or ].
                repaired = re.sub(r",\s*([}\]])", r"\1", json_text)
                return json.loads(repaired)

        try:
            plan = parse_plan_json(raw)
        except (ValueError, json.JSONDecodeError) as parse_error:
            logger.warning(
                "Animation plan JSON parse failed for model %s (response chars=%s): %s",
                used_model, len(raw), parse_error,
            )
            repair_prompt = f"""Convert the following AI-generated animation plan into valid JSON only.
Do not invent or remove the meaning. Preserve the complete script and all scenes.
Required top-level keys: video_title, script, scenes.
Each scene must contain: scene_number, duration_seconds, narration, visual_description, visual_type, motion, on_screen_text, image_search_query, transition.
Return a complete JSON object, no markdown.

Malformed response:
{raw[:18000]}"""
            repair_response, repair_model, repair_key_slot = await generate_with_key_fallback(
                repair_prompt, config=json_config
            )
            repaired_raw = (repair_response.text or "").strip()
            if not repaired_raw:
                raise ValueError("Gemini's JSON repair response was empty.") from parse_error
            plan = parse_plan_json(repaired_raw)
            used_model = repair_model
            used_key_slot = repair_key_slot

        if not isinstance(plan, dict):
            raise ValueError("Gemini returned JSON, but its top level was not an object.")

        script_value = plan.get("script", "")
        if isinstance(script_value, list):
            script_value = "\n".join(str(part) for part in script_value)
        script = html.unescape(re.sub(r"<[^>]*>", " ", str(script_value or ""))).strip()[:12000]
        scenes = plan.get("scenes")
        if not script or not isinstance(scenes, list) or not 3 <= len(scenes) <= 10:
            raise ValueError("The AI response is missing its script or contains an invalid scenes list.")

        normalized = []
        for index, scene in enumerate(scenes):
            if not isinstance(scene, dict):
                continue
            visual = clean_text(scene.get("visual_description", ""), 900)
            narration = clean_text(scene.get("narration", ""), 1200)
            if not visual or not narration:
                continue
            try:
                seconds = int(float(scene.get("duration_seconds", 0)))
            except (TypeError, ValueError):
                seconds = 0
            seconds = max(3, min(40, seconds or 10))
            normalized.append({
                "scene_number": index + 1,
                "duration_seconds": seconds,
                "narration": narration,
                "visual_description": visual,
                "visual_type": clean_text(scene.get("visual_type", "illustration"), 40),
                "motion": clean_text(scene.get("motion", "slow camera zoom"), 240),
                "on_screen_text": clean_text(scene.get("on_screen_text", ""), 80),
                "image_search_query": clean_text(scene.get("image_search_query", ""), 240),
                "transition": clean_text(scene.get("transition", "smooth cut"), 100),
            })
        if not 3 <= len(normalized) <= 10:
            raise ValueError("Gemini returned scenes, but fewer than three had usable visual descriptions and narration.")

        total = sum(item["duration_seconds"] for item in normalized)
        scaled = []
        remaining = payload.duration
        for index, item in enumerate(normalized):
            if index == len(normalized) - 1:
                seconds = remaining
            else:
                minimum_for_later = 3 * (len(normalized) - index - 1)
                proposed = round(item["duration_seconds"] * payload.duration / total)
                seconds = min(max(3, proposed), max(3, remaining - minimum_for_later))
                remaining -= seconds
            scaled.append({**item, "duration_seconds": seconds})

        logger.info(
            "Animation plan generated: model=%s key_slot=%s scenes=%s duration=%s",
            used_model, used_key_slot, len(scaled), sum(x["duration_seconds"] for x in scaled),
        )
        return {
            "video_title": clean_text(plan.get("video_title", payload.topic), 180),
            "niche": payload.niche,
            "topic": payload.topic,
            "duration": payload.duration,
            "language": payload.language,
            "script": script,
            "scenes": scaled,
            "scene_count": len(scaled),
            "model": used_model,
        }
    except asyncio.TimeoutError as exc:
        logger.exception("Animation planning timed out")
        raise HTTPException(status_code=504, detail="Gemini timed out while creating the scene plan. Please retry after a moment.") from exc
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("Animation planning failed (%s): %s", type(exc).__name__, exc)
        message = str(exc).lower()
        if any(term in message for term in ("429", "quota", "resource_exhausted", "rate limit")):
            detail = "Gemini quota or rate limit reached. Wait and try again, or check the Google AI Studio quota."
            status_code = 429
        elif any(term in message for term in ("401", "403", "api key", "permission denied", "unauthorized")):
            detail = "Gemini API key or model permission problem. Check GEMINI_API_KEY in Render."
            status_code = 503
        elif "not found" in message or "404" in message or "unsupported" in message:
            detail = "Configured Gemini model is unavailable for this API key. Check GEMINI_MODEL in Render."
            status_code = 503
        elif isinstance(exc, (ValueError, json.JSONDecodeError)):
            detail = "Gemini returned an incomplete scene plan. Please regenerate once."
            status_code = 502
        else:
            detail = "Animation planning failed due to a Gemini/API error. Check Render logs for the detailed cause."
            status_code = 502
        raise HTTPException(status_code=status_code, detail=detail) from exc


@app.get("/api/video-research")
async def video_research(
    q: str = "India",
    platform: str = "youtube",
    region: str = "IN",
):
    q = clean_text(q, 100)
    platform = platform.lower().strip()

    if len(q) < 2:
        raise HTTPException(status_code=422, detail="Please enter a search topic.")

    if platform not in {"youtube", "instagram"}:
        raise HTTPException(status_code=422, detail="Choose YouTube or Instagram.")

    async with httpx.AsyncClient(follow_redirects=True) as client:

        # YouTube public video research
        if platform == "youtube":
            if not YOUTUBE_API_KEY:
                raise HTTPException(
                    status_code=503,
                    detail="YouTube API key is not configured. Add YOUTUBE_API_KEY in Render."
                )

            published_after = (
                datetime.now(timezone.utc).timestamp() - 30 * 86400
            )
            after_date = datetime.fromtimestamp(
                published_after, timezone.utc
            ).isoformat().replace("+00:00", "Z")

            search_response = await client.get(
                "https://www.googleapis.com/youtube/v3/search",
                params={
                    "part": "snippet",
                    "type": "video",
                    "q": q,
                    "order": "viewCount",
                    "publishedAfter": after_date,
                    "maxResults": 15,
                    "regionCode": region,
                    "key": YOUTUBE_API_KEY,
                },
                timeout=REQUEST_TIMEOUT,
            )
            search_response.raise_for_status()

            items = search_response.json().get("items", [])
            ids = [
                item.get("id", {}).get("videoId")
                for item in items
                if item.get("id", {}).get("videoId")
            ]

            if not ids:
                return {"platform": platform, "query": q, "results": []}

            stats_response = await client.get(
                "https://www.googleapis.com/youtube/v3/videos",
                params={
                    "part": "snippet,statistics",
                    "id": ",".join(ids),
                    "key": YOUTUBE_API_KEY,
                },
                timeout=REQUEST_TIMEOUT,
            )
            stats_response.raise_for_status()

            results = []

            for video in stats_response.json().get("items", []):
                snippet = video.get("snippet", {})
                stats = video.get("statistics", {})
                video_id = video.get("id")

                views = int(stats.get("viewCount", 0) or 0)
                likes = int(stats.get("likeCount", 0) or 0)
                comments = int(stats.get("commentCount", 0) or 0)

                published = parse_date(snippet.get("publishedAt"))
                age_hours = max(
                    1,
                    (datetime.now(timezone.utc) -
                     (published or datetime.now(timezone.utc))).total_seconds() / 3600
                )

                views_per_hour = int(views / age_hours)
                engagement = round(
                    ((likes + comments) / views * 100), 2
                ) if views else 0

                viral_score = min(
                    100,
                    int(
                        min(45, views_per_hour / 1000)
                        + min(30, engagement * 5)
                        + min(25, views / 1000000 * 10)
                    )
                )

                thumbnails = snippet.get("thumbnails", {})
                thumbnail = (
                    thumbnails.get("high")
                    or thumbnails.get("medium")
                    or thumbnails.get("default")
                    or {}
                )

                results.append({
                    "title": clean_text(snippet.get("title"), 200),
                    "channel": clean_text(snippet.get("channelTitle"), 100),
                    "url": f"https://www.youtube.com/watch?v={video_id}",
                    "thumbnail": thumbnail.get("url", ""),
                    "views": views,
                    "likes": likes,
                    "comments": comments,
                    "views_per_hour": views_per_hour,
                    "engagement": engagement,
                    "viral_score": viral_score,
                    "published_at": snippet.get("publishedAt"),
                    "platform": "YouTube",
                })

            results.sort(
                key=lambda item: item["viral_score"],
                reverse=True
            )

            return {
                "platform": "youtube",
                "query": q,
                "results": results,
                "score_note": "TrendRadar estimate, not an official YouTube metric."
            }

        # Instagram: public indexed Reel discovery.
        # This is not a complete live Instagram trending feed.
        import xml.etree.ElementTree as ET

        rss_response = await client.get(
            "https://news.google.com/rss/search",
            params={
                "q": f"site:instagram.com/reel {q}",
                "hl": "en-IN",
                "gl": "IN",
                "ceid": "IN:en",
            },
            headers={"User-Agent": "Mozilla/5.0 TrendRadarAI/1.0"},
            timeout=REQUEST_TIMEOUT,
        )
        rss_response.raise_for_status()

        root = ET.fromstring(rss_response.text)
        results = []

        for item in root.findall(".//item")[:15]:
            title = clean_text(item.findtext("title"), 200)
            link = clean_text(item.findtext("link"), 1000)
            published = item.findtext("pubDate")

            if not title or not link or not safe_http_url(link):
                continue

            results.append({
                "title": title,
                "url": link,
                "published_at": published,
                "platform": "Instagram",
                "note": "Public indexed discovery. Views and likes are not verified."
            })

        return {
            "platform": "instagram",
            "query": q,
            "results": results,
            "notice": "Instagram results are based on publicly indexed content, not a complete live trending feed."
        }


@app.exception_handler(Exception)
async def unexpected_error_handler(request: Request, exc: Exception):
    logger.exception("Unhandled API error at %s", request.url.path)
    return JSONResponse(status_code=500, content={"detail": "An unexpected server error occurred."})




def classify_news_article(published_at: str | None, now: datetime | None = None) -> str:
    """Classify freshness only; do not label an article viral without measured evidence."""
    published = parse_date(published_at)
    if not published:
        return "date_unknown"
    current = now or datetime.now(timezone.utc)
    # A future publication timestamp is invalid for freshness classification.
    # Do not clamp its age to zero, which would incorrectly label it breaking.
    if published > current:
        return "date_unknown"
    age_hours = (current - published).total_seconds() / 3600
    if age_hours <= 12:
        return "breaking"
    if age_hours <= 72:
        return "developing"
    if age_hours > 24 * 7:
        return "old"
    return "recent"




def news_titles_are_near_duplicates(left: str, right: str) -> bool:
    """Conservative title similarity check to collapse near-identical RSS headlines."""
    def tokens(value: str) -> set[str]:
        return {
            token for token in re.sub(r"[^a-z0-9]+", " ", (value or "").lower()).split()
            if len(token) > 2
        }
    a, b = tokens(left), tokens(right)
    if not a or not b:
        return False
    if a == b:
        return True
    if min(len(a), len(b)) < 5:
        return False
    overlap = len(a & b) / len(a | b)
    return overlap >= 0.85


def enrich_news_article(article: dict, now: datetime | None = None) -> dict:
    row = dict(article)
    row["news_stage"] = classify_news_article(row.get("published_at"), now)
    row["verification_status"] = "single_source"
    row["source_count"] = 1
    row["viral_status"] = "not_measured"
    return row


FACT_CATEGORY_QUERIES = {
    "space": 'site:nasa.gov OR site:isro.gov.in space astronomy universe discovery',
    "human_body": 'human body biology medical research study',
    "history": 'history archaeology ancient civilization discovery',
    "technology": 'site:science.org OR site:nature.com technology invention research',
    "nature": 'wildlife animal nature scientific discovery',
    "science": 'physics chemistry scientific research discovery',
}


@app.get("/api/facts")
async def evergreen_facts(category: str = "all", limit: int = 20):
    """Discover evergreen fact topics from public indexed sources; discovery is not fact verification."""
    import xml.etree.ElementTree as ET

    category = (category or "all").strip().lower()
    limit = max(5, min(int(limit), 40))
    if category != "all" and category not in FACT_CATEGORY_QUERIES:
        raise HTTPException(
            status_code=422,
            detail={"message": "Unsupported facts category.", "allowed": ["all", *FACT_CATEGORY_QUERIES.keys()]},
        )

    cache_key = f"evergreen-facts:{category}:{limit}"
    cached_payload = cached(cache_key)
    if cached_payload is not None:
        payload = dict(cached_payload)
        payload["cached"] = True
        return payload

    selected = FACT_CATEGORY_QUERIES if category == "all" else {category: FACT_CATEGORY_QUERIES[category]}

    async def fetch_category(client: httpx.AsyncClient, key: str, query: str):
        params = {"q": f"{query} when:365d", "hl": "en-IN", "gl": "IN", "ceid": "IN:en"}
        try:
            response = await client.get(
                "https://news.google.com/rss/search",
                params=params,
                headers={"User-Agent": "Mozilla/5.0 TrendRadarAI/1.0"},
                timeout=REQUEST_TIMEOUT,
            )
            response.raise_for_status()
            root = ET.fromstring(response.text)
            rows = []
            for item in root.findall(".//item")[:15]:
                title = clean_text(item.findtext("title"), 220)
                link = clean_text(item.findtext("link"), 1200)
                summary = clean_text(item.findtext("description"), 500)
                published = parse_date(item.findtext("pubDate"))
                if not title or not safe_http_url(link):
                    continue
                rows.append({
                    "id": hashlib.sha256((key + "|" + title.lower()).encode("utf-8")).hexdigest()[:16],
                    "title": title,
                    "summary": summary,
                    "category": key,
                    "source": "Google News indexed discovery",
                    "source_url": link,
                    "published_at": published.isoformat() if published else None,
                    "verification_status": "unverified",
                    "verification_note": "Discovery result only. Open and check the original publisher or research source before presenting this claim as fact.",
                    "content_type": "evergreen_topic_candidate",
                })
            return key, rows, None
        except Exception as exc:
            logger.warning("Evergreen facts source failed for %s: %s", key, exc)
            return key, [], "unavailable"

    async with httpx.AsyncClient(follow_redirects=True) as client:
        results = await asyncio.gather(
            *(fetch_category(client, key, query) for key, query in selected.items())
        )

    articles = []
    source_status = {}
    seen = set()
    for key, rows, status in results:
        source_status[key] = status or ("ok" if rows else "no_data")
        for row in rows:
            normalized = re.sub(r"[^a-z0-9]+", " ", row["title"].lower()).strip()
            if normalized and normalized not in seen:
                seen.add(normalized)
                articles.append(row)

    articles.sort(
        key=lambda row: parse_date(row.get("published_at")) or datetime.min.replace(tzinfo=timezone.utc),
        reverse=True,
    )
    articles = articles[:limit]
    if not articles and all(value == "unavailable" for value in source_status.values()):
        raise HTTPException(status_code=503, detail={"message": "Facts discovery sources are temporarily unavailable.", "sources": source_status})

    payload = {
        "count": len(articles),
        "category": category,
        "articles": articles,
        "sources": source_status,
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "cached": False,
        "notice": "These are topic-discovery results, not automatically verified facts. Check the original source before publishing.",
    }
    put_cache(cache_key, payload)
    return payload


@app.get("/api/news")
async def hindi_news(limit: int = 40):
    import xml.etree.ElementTree as ET

    limit = max(5, min(limit, 60))
    cache_key = f"hindi-news:{limit}"
    cached_rows = cached(cache_key)

    if cached_rows is not None:
        return {
            "count": len(cached_rows),
            "articles": cached_rows,
            "sources": _news_source_status.get(cache_key, {}),
            "updated_at": _cache_updated_at.get(cache_key),
            "cached": True,
            "notice": "Public RSS headlines. Verify important news with the original publisher."
        }

    feeds = [
        ("Aaj Tak", "https://www.aajtak.in/rssfeeds/?id=home"),
        ("BBC Hindi", "https://feeds.bbci.co.uk/hindi/rss.xml"),
        ("NDTV India", "https://feeds.feedburner.com/ndtvkhabar-india"),
        ("Amar Ujala", "https://www.amarujala.com/rss/breaking-news.xml"),
        ("Dainik Bhaskar", "https://www.bhaskar.com/rss-v1--category-1061.xml"),
    ]

    async def fetch_feed(client, name, url):
        try:
            response = await client.get(
                url,
                headers={"User-Agent": "Mozilla/5.0 TrendRadarAI/1.2"},
                timeout=REQUEST_TIMEOUT
            )
            response.raise_for_status()

            root = ET.fromstring(response.text)
            rows = []

            for item in root.findall(".//item")[:30]:
                title = clean_text(item.findtext("title"), 240)
                link = clean_text(item.findtext("link"), 1200)
                description = clean_text(
                    item.findtext("description"), 500
                )
                published = parse_date(item.findtext("pubDate"))

                if title and safe_http_url(link):
                    rows.append({
                        "title": title,
                        "summary": description,
                        "source": name,
                        "url": link,
                        "published_at": (
                            published.isoformat() if published else None
                        )
                    })

            return name, rows

        except Exception as exc:
            logger.warning("News feed %s failed: %s", name, exc)
            return name, []

    async with httpx.AsyncClient(follow_redirects=True) as client:
        results = await asyncio.gather(
            *[
                fetch_feed(client, name, url)
                for name, url in feeds
            ]
        )

    articles = []
    statuses = {}
    seen = set()

    for name, rows in results:
        statuses[name] = "ok" if rows else "unavailable"

        for row in rows:
            duplicate = next(
                (existing for existing in articles
                 if news_titles_are_near_duplicates(existing.get("title", ""), row.get("title", ""))),
                None,
            )
            if duplicate is not None:
                sources = duplicate.setdefault("related_sources", [duplicate.get("source", "Unknown")])
                if name not in sources:
                    sources.append(name)
                duplicate["source_count"] = len(sources)
                duplicate["verification_status"] = "multiple_sources"
                continue

            enriched = enrich_news_article(row)
            enriched["related_sources"] = [name]
            articles.append(enriched)

    def sort_date(article):
        date = parse_date(article["published_at"])
        return date.timestamp() if date else 0

    articles.sort(key=sort_date, reverse=True)
    articles = articles[:limit]

    if not articles:
        raise HTTPException(
            status_code=503,
            detail="Hindi news feeds temporarily unavailable."
        )

    _news_source_status[cache_key] = dict(statuses)
    put_cache(cache_key, articles)

    return {
        "count": len(articles),
        "articles": articles,
        "sources": statuses,
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "notice": "Public RSS headlines. Verify important news with the original publisher."
    }


# -------------------- Voice Studio v1.7 (Gemini TTS + Edge neural fallback) --------------------

class VisualRequest(BaseModel):
    script: str = Field(min_length=20, max_length=12000)
    topic: str = Field(default="Video", max_length=500)


class VoiceRequest(BaseModel):
    text: str = Field(min_length=2, max_length=12000)
    language: str = Field(default="Hindi")
    gender: str = Field(default="male")
    speed: int = Field(default=100, ge=50, le=150)
    pitch: int = Field(default=0, ge=-6, le=6)  # semitones
    volume: int = Field(default=100, ge=0, le=200)

    @field_validator("text")
    @classmethod
    def validate_voice_text(cls, value: str) -> str:
        value = value.strip()
        if len(value) < 2:
            raise ValueError("Please provide script text for voice generation.")
        return value

    @field_validator("language")
    @classmethod
    def validate_voice_language(cls, value: str) -> str:
        if value != "Hindi":
            raise ValueError("Voice currently supports Hindi only. Select Hindi script language.")
        return value

    @field_validator("gender")
    @classmethod
    def validate_voice_gender(cls, value: str) -> str:
        if value not in {"male", "female"}:
            raise ValueError("Choose male or female voice.")
        return value


# Voice engine: Gemini TTS (most natural, small free quota) with a free Microsoft
# Edge neural Hindi voice as automatic fallback. Nothing heavy runs on the server:
# both engines are online services, so a 0.1 CPU Render instance is enough.
VOICE_PROVIDER = os.getenv("VOICE_PROVIDER", "auto").strip().lower()  # auto | gemini | edge
GEMINI_TTS_MODEL = os.getenv("GEMINI_TTS_MODEL", "gemini-2.5-flash-preview-tts").strip()
GEMINI_TTS_MAX_CHARS = int(os.getenv("GEMINI_TTS_MAX_CHARS", "3000"))
GEMINI_TTS_VOICES = {
    "male": os.getenv("GEMINI_TTS_VOICE_MALE", "Charon").strip(),
    "female": os.getenv("GEMINI_TTS_VOICE_FEMALE", "Kore").strip(),
}
EDGE_TTS_VOICES = {"male": "hi-IN-MadhurNeural", "female": "hi-IN-SwaraNeural"}
VOICE_TIMEOUT = float(os.getenv("VOICE_TIMEOUT_SECONDS", "90"))
VOICE_DAILY_LIMIT = int(os.getenv("VOICE_DAILY_LIMIT_PER_IP", "5"))  # 0 = no limit
VOICE_CACHE_MAX_BYTES = int(os.getenv("VOICE_CACHE_MAX_MB", "30")) * 1024 * 1024

_voice_cache: "OrderedDict[str, tuple[bytes, str, str]]" = OrderedDict()
_voice_cache_bytes = 0
_voice_usage: dict[str, tuple[str, int]] = {}
_gemini_tts_blocked_until = 0.0


def _voice_cache_get(key: str):
    item = _voice_cache.get(key)
    if item is not None:
        _voice_cache.move_to_end(key)
    return item


def _voice_cache_put(key: str, audio: bytes, media_type: str, provider: str) -> None:
    global _voice_cache_bytes
    if len(audio) > VOICE_CACHE_MAX_BYTES:
        return
    old = _voice_cache.pop(key, None)
    if old is not None:
        _voice_cache_bytes -= len(old[0])
    _voice_cache[key] = (audio, media_type, provider)
    _voice_cache_bytes += len(audio)
    while _voice_cache_bytes > VOICE_CACHE_MAX_BYTES and _voice_cache:
        _, (dropped, _, _) = _voice_cache.popitem(last=False)
        _voice_cache_bytes -= len(dropped)


def _voice_client_ip(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for", "")
    if forwarded:
        return forwarded.split(",")[0].strip()[:64]
    return request.client.host if request.client else "unknown"


def _voice_quota_left(ip: str) -> bool:
    if VOICE_DAILY_LIMIT <= 0:
        return True
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    day, count = _voice_usage.get(ip, (today, 0))
    return day != today or count < VOICE_DAILY_LIMIT


def _voice_quota_use(ip: str) -> None:
    if VOICE_DAILY_LIMIT <= 0:
        return
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    day, count = _voice_usage.get(ip, (today, 0))
    _voice_usage[ip] = (today, 1 if day != today else count + 1)
    if len(_voice_usage) > 5000:  # keep memory small on the free instance
        for key in [k for k, (d, _) in _voice_usage.items() if d != today]:
            _voice_usage.pop(key, None)


def _pcm_to_wav(pcm: bytes, sample_rate: int = 24000) -> bytes:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as wav_file:
        wav_file.setnchannels(1)
        wav_file.setsampwidth(2)
        wav_file.setframerate(sample_rate)
        wav_file.writeframes(pcm)
    return buffer.getvalue()


def _apply_gain(pcm: bytes, volume: int) -> bytes:
    """Change loudness of 16-bit mono PCM (volume 100 = unchanged)."""
    if volume == 100 or not pcm:
        return pcm
    import numpy as np
    samples = np.frombuffer(pcm, dtype="<i2").astype(np.float32) * (volume / 100.0)
    return np.clip(samples, -32768, 32767).astype("<i2").tobytes()


async def _gemini_tts(text: str, gender: str, speed: int, volume: int) -> bytes:
    """Natural Hindi speech from Gemini TTS. Returns WAV bytes."""
    global _gemini_tts_blocked_until
    if not GEMINI_API_KEYS:
        raise RuntimeError("No Gemini API key configured for TTS.")
    if time.monotonic() < _gemini_tts_blocked_until:
        raise RuntimeError("Gemini TTS quota cooling down.")
    from google import genai
    from google.genai import types

    pace = "at a natural pace"
    if speed <= 90:
        pace = "at a slightly slower, clear pace"
    elif speed >= 110:
        pace = "at a slightly faster, energetic pace"
    prompt = (
        "Read the following Hindi narration like a warm, natural, expressive YouTube "
        f"storyteller, {pace}. Do not read this instruction aloud.\n\n{text}"
    )
    config = types.GenerateContentConfig(
        response_modalities=["AUDIO"],
        speech_config=types.SpeechConfig(
            voice_config=types.VoiceConfig(
                prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name=GEMINI_TTS_VOICES[gender])
            )
        ),
    )
    last_error: Exception | None = None
    for api_key in GEMINI_API_KEYS:
        try:
            client = genai.Client(api_key=api_key)
            response = await asyncio.wait_for(
                asyncio.to_thread(
                    client.models.generate_content,
                    model=GEMINI_TTS_MODEL,
                    contents=prompt,
                    config=config,
                ),
                timeout=VOICE_TIMEOUT,
            )
            pcm = response.candidates[0].content.parts[0].inline_data.data
            if isinstance(pcm, str):
                pcm = base64.b64decode(pcm)
            if not pcm:
                raise RuntimeError("Gemini TTS returned empty audio.")
            return _pcm_to_wav(await asyncio.to_thread(_apply_gain, bytes(pcm), volume))
        except Exception as exc:  # try the next key, then give up
            last_error = exc
            message = str(exc).lower()
            if "429" in message or "resource_exhausted" in message or "quota" in message:
                continue
            break
    message = str(last_error).lower()
    if "429" in message or "resource_exhausted" in message or "quota" in message:
        _gemini_tts_blocked_until = time.monotonic() + 900  # skip Gemini for 15 minutes
    raise RuntimeError(f"Gemini TTS failed: {type(last_error).__name__}")


async def _edge_tts(text: str, gender: str, speed: int, pitch: int, volume: int) -> bytes:
    """Free Microsoft Edge neural Hindi voice. Returns MP3 bytes."""
    import edge_tts

    communicate = edge_tts.Communicate(
        text,
        EDGE_TTS_VOICES[gender],
        rate=f"{speed - 100:+d}%",
        pitch=f"{pitch * 8:+d}Hz",
        volume=f"{max(-100, volume - 100):+d}%",
    )

    async def collect() -> bytes:
        audio = bytearray()
        async for chunk in communicate.stream():
            if chunk.get("type") == "audio":
                audio.extend(chunk["data"])
        return bytes(audio)

    data = await asyncio.wait_for(collect(), timeout=VOICE_TIMEOUT)
    if not data:
        raise RuntimeError("Edge TTS returned empty audio.")
    return data


@app.get("/api/pixabay-image")
@app.get("/api/image-proxy")
async def proxy_pixabay_image(url: str):
    """Fetch images only from approved HTTPS hosts, validating every redirect."""
    allowed_hosts = (
        "pixabay.com", "wikimedia.org", "flickr.com", "staticflickr.com",
        "wordpress.com", "wp.com", "creativecommons.org", "openverse.org",
        "unsplash.com",
    )

    def approved_image_url(candidate: str) -> bool:
        try:
            parsed = urlparse(candidate)
            host = (parsed.hostname or "").lower().rstrip(".")
            allowed = any(
                host == domain or host.endswith("." + domain)
                for domain in allowed_hosts
            )
            # Reject credentials, non-standard ports, IP literals and non-HTTPS URLs.
            return (
                parsed.scheme == "https"
                and allowed
                and parsed.username is None
                and parsed.password is None
                and parsed.port in (None, 443)
            )
        except (TypeError, ValueError):
            return False

    if not approved_image_url(url):
        raise HTTPException(status_code=400, detail="Unsupported image host.")

    cached_image = _pixabay_image_cache.get(url)
    if cached_image and time.monotonic() - cached_image[0] < 86400:
        return Response(
            content=cached_image[1],
            media_type=cached_image[2],
            headers={"Cache-Control": "public, max-age=86400",
                     "Access-Control-Allow-Origin": "*"},
        )

    max_bytes = 15 * 1024 * 1024
    try:
        current_url = url
        image_bytes = bytearray()
        content_type = ""

        async with httpx.AsyncClient(
            follow_redirects=False,
            timeout=httpx.Timeout(20.0, connect=8.0),
        ) as client:
            for redirect_count in range(6):
                if not approved_image_url(current_url):
                    raise HTTPException(status_code=400, detail="Image redirect host is not allowed.")

                source_host = (urlparse(current_url).hostname or "").lower()
                source_headers = {
                    # Identify the app instead of impersonating a generic browser.
                    "User-Agent": "TrendRadarAI/1.0 (+https://trendradar-ai1.onrender.com; image preview)",
                    "Accept": "image/avif,image/webp,image/apng,image/svg+xml,image/*,*/*;q=0.8",
                }
                if source_host.endswith("wikimedia.org"):
                    source_headers["Referer"] = "https://commons.wikimedia.org/"
                elif source_host.endswith("openverse.org"):
                    source_headers["Referer"] = "https://openverse.org/"

                # Openverse thumbnails occasionally return 424 while their
                # upstream original is unavailable. Retry only transient failures.
                for attempt in range(3):
                    try:
                        async with client.stream(
                            "GET", current_url, headers=source_headers,
                        ) as resp:
                            if resp.is_redirect:
                                location = resp.headers.get("location")
                                if not location or redirect_count >= 5:
                                    raise HTTPException(status_code=502, detail="Image source redirected too many times.")
                                current_url = urljoin(current_url, location)
                                break

                            if resp.status_code in {424, 429, 500, 502, 503, 504} and attempt < 2:
                                await asyncio.sleep(0.4 * (attempt + 1))
                                continue
                            resp.raise_for_status()
                            content_type = resp.headers.get("content-type", "image/jpeg").split(";")[0].lower()
                            if not content_type.startswith("image/"):
                                raise HTTPException(status_code=415, detail="Image source did not return an image.")

                            content_length = resp.headers.get("content-length")
                            if content_length:
                                try:
                                    if int(content_length) > max_bytes:
                                        raise HTTPException(status_code=415, detail="Image is too large.")
                                except ValueError:
                                    pass

                            async for chunk in resp.aiter_bytes():
                                image_bytes.extend(chunk)
                                if len(image_bytes) > max_bytes:
                                    raise HTTPException(status_code=415, detail="Image is too large.")
                            break
                    except (httpx.TimeoutException, httpx.NetworkError):
                        if attempt >= 2:
                            raise
                        await asyncio.sleep(0.4 * (attempt + 1))
                else:
                    raise HTTPException(status_code=502, detail="Image source could not be reached.")
                if image_bytes:
                    break
                # A redirect updates current_url; validate and fetch it on next pass.
                if current_url != url and redirect_count < 5:
                    continue
                if resp.status_code in {424, 429, 500, 502, 503, 504}:
                    raise HTTPException(status_code=502, detail="Image source is temporarily unavailable.")
                break
            else:
                raise HTTPException(status_code=502, detail="Image source redirected too many times.")

        if not image_bytes:
            raise HTTPException(status_code=502, detail="Image source returned an empty file.")

        # Keep the in-memory cache bounded on small instances.
        now = time.monotonic()
        expired = [key for key, item in _pixabay_image_cache.items()
                   if now - item[0] >= 86400]
        for key in expired:
            _pixabay_image_cache.pop(key, None)
        if len(_pixabay_image_cache) >= 100:
            oldest = min(_pixabay_image_cache, key=lambda key: _pixabay_image_cache[key][0])
            _pixabay_image_cache.pop(oldest, None)

        payload = bytes(image_bytes)
        _pixabay_image_cache[url] = (now, payload, content_type)
        return Response(
            content=payload,
            media_type=content_type,
            headers={"Cache-Control": "public, max-age=86400",
                     "Access-Control-Allow-Origin": "*"},
        )
    except HTTPException:
        raise
    except Exception as exc:
        logger.warning("Image proxy failed: %s", exc)
        raise HTTPException(status_code=502, detail="Could not download selected image.") from exc


# Pixabay search ladder: strict first, then looser so a scene is not left without photos.
PIXABAY_LEVELS = [
    {"orientation": "vertical", "min_width": 600},   # level 0: tall photos
    {"min_width": 640},                               # level 1: any shape (cropped to 9:16 in the video)
    {},                                               # level 2: no size/shape filter
]


async def pixabay_search_images(client: httpx.AsyncClient, query: str, level: int = 0, lang: str | None = None):
    """Search Pixabay; keep the API key server-side and keep attribution details."""
    if not PIXABAY_API_KEY or not query:
        return []
    level = max(0, min(level, len(PIXABAY_LEVELS) - 1))
    cache_key = f"{level}|{lang or ''}|{query.casefold()}"
    cached_result = _pixabay_search_cache.get(cache_key)
    if cached_result:
        age = time.monotonic() - cached_result[0]
        # Good results are reused for a day; empty results only for an hour.
        if age < (86400 if cached_result[1] else 3600):
            return cached_result[1]
    params = {"key": PIXABAY_API_KEY, "q": query, "image_type": "photo",
              "safesearch": "true", "per_page": 20, "order": "popular"}
    params.update(PIXABAY_LEVELS[level])
    if lang:
        params["lang"] = lang
    try:
        resp = await client.get("https://pixabay.com/api/", params=params, timeout=18)
        if resp.status_code == 429:
            logger.warning("Pixabay rate limit reached for a scene search")
            return []
        resp.raise_for_status()
        found = []
        for hit in resp.json().get("hits", []):
            image_url = hit.get("largeImageURL") or hit.get("webformatURL")
            source_url = hit.get("pageURL") or "https://pixabay.com/"
            if not safe_http_url(image_url) or not safe_http_url(source_url):
                continue
            creator = clean_text(hit.get("user") or "Pixabay contributor", 120)
            tags = clean_text(hit.get("tags") or "", 240)
            found.append({"title": tags or f"Photo by {creator}", "description": tags,
                "image_url": "/api/pixabay-image?url=" + quote(image_url, safe=""), "source_url": source_url,
                "license": "Pixabay Content License — verify source page",
                "artist": creator, "credit": f"Image by {creator} / Pixabay",
                "provider": "Pixabay", "width": hit.get("imageWidth") or hit.get("webformatWidth"),
                "height": hit.get("imageHeight") or hit.get("webformatHeight")})
        _pixabay_search_cache[cache_key] = (time.monotonic(), found)
        return found
    except Exception as exc:
        logger.info("Pixabay image search failed for query %r: %s", query, exc)
        return []


def pixabay_image_big_enough(item: dict) -> bool:
    width, height = item.get("width"), item.get("height")
    try:
        return not (width and height and min(int(width), int(height)) < 480)
    except (TypeError, ValueError):
        return True


@app.get("/api/scene-images")
async def search_scene_images(q: str = ""):
    """Manual photo search for one scene (the user types their own keywords)."""
    query = clean_text(q, 80)
    if len(query) < 2:
        raise HTTPException(status_code=422, detail="Kam se kam 2 akshar ka keyword likhein.")
    if not PIXABAY_API_KEY:
        raise HTTPException(status_code=503, detail="Photo search abhi available nahi hai (Pixabay key set nahi).")
    lang = "hi" if re.search(r"[\u0900-\u097f]", query) else None
    results: list[dict] = []
    seen: set[str] = set()
    async with httpx.AsyncClient(follow_redirects=True) as client:
        for level in range(len(PIXABAY_LEVELS)):
            for item in await pixabay_search_images(client, query, level, lang):
                url = item.get("image_url")
                if url and url not in seen and pixabay_image_big_enough(item):
                    seen.add(url)
                    results.append(item)
            if len(results) >= 10:
                break
    return {"query": query, "images": results[:12], "found": len(results)}


@app.post("/api/visuals")
async def generate_visuals(payload: VisualRequest):
    """Turn a script into visual scenes and find openly licensed Wikimedia Commons images."""
    if not GEMINI_API_KEYS:
        raise HTTPException(status_code=503, detail="AI visual planning is not configured. Add GEMINI_API_KEY to Render.")

    prompt = f"""Create a storyboard for a short social video using the supplied script.
Return ONLY valid JSON: an array of 5 to 10 objects with keys:
"narration": a short exact excerpt (max 24 Hindi words) from the script,
"visual": a concise description of what should appear on screen,
"search_query": 2-5 concrete English keywords suitable for finding the exact real subject shown in the scene.
IMPORTANT: If the narration or visual mentions a named TV show, brand, person, event, or place, include that exact proper name in search_query. Never replace a named show such as Bigg Boss with generic terms like television studio, microphone, or logo. For a scene mentioning "Bigg Boss logo", use "Bigg Boss logo" or "Bigg Boss 20 logo".
Do not invent events or imply a real person did something not stated. Prefer exact named entities and specific visible subjects over generic background objects.
Topic: {payload.topic}
Script:
{payload.script}
"""
    try:
        response, used_model, used_key_slot = await generate_with_key_fallback(prompt)
        raw = (response.text or "").strip()
        raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw, flags=re.I)
        match = re.search(r"\[[\s\S]*\]", raw)
        if not match:
            raise ValueError("AI did not return a valid storyboard.")
        scenes = json.loads(match.group(0))
        if not isinstance(scenes, list):
            raise ValueError("Storyboard format was invalid.")
    except Exception as exc:
        logger.warning("Visual storyboard generation failed: %s", exc)
        raise HTTPException(status_code=502, detail="Could not create scene suggestions. Please retry.") from exc

    scenes = [x for x in scenes if isinstance(x, dict)][:10]
    if not scenes:
        raise HTTPException(status_code=502, detail="No visual scenes were generated.")

    async def find_commons_image(client: httpx.AsyncClient, query: str, broad: bool = False):
        """Search Commons with retry; broad mode removes restrictive bitmap syntax."""
        params = {
            "action": "query",
            "generator": "search",
            "gsrsearch": query if broad else f"filetype:bitmap {query}",
            "gsrnamespace": 6,
            "gsrlimit": 10,
            "prop": "imageinfo",
            "iiprop": "url|extmetadata",
            "iiurlwidth": 2000,
            "format": "json",
        }
        for attempt in range(3):
            try:
                resp = await client.get(
                    "https://commons.wikimedia.org/w/api.php",
                    params=params,
                    headers={
                        "User-Agent": "TrendRadarAI/1.9 (https://github.com/sainiearn-lgtm/trendradar-ai1; contact: project-maintainer)"
                    },
                    timeout=20,
                )
                if resp.status_code in {429, 500, 502, 503, 504}:
                    if attempt < 2:
                        await asyncio.sleep(1.0 * (attempt + 1))
                        continue
                resp.raise_for_status()
                pages = resp.json().get("query", {}).get("pages", {})
                found = []
                for page in pages.values():
                    info = (page.get("imageinfo") or [{}])[0]
                    meta = info.get("extmetadata") or {}
                    image_url = info.get("thumburl") or info.get("url")
                    page_url = info.get("descriptionurl") or ""
                    if not safe_http_url(image_url) or not safe_http_url(page_url):
                        continue

                    def meta_value(key):
                        value = meta.get(key, {})
                        return clean_text(value.get("value") if isinstance(value, dict) else value, 300)

                    found.append({
                        "title": clean_text(page.get("title", "").replace("File:", ""), 180),
                        "description": meta_value("ImageDescription") or meta_value("ObjectName"),
                        "image_url": image_url,
                        "source_url": page_url,
                        "license": meta_value("LicenseShortName") or "See source page",
                        "artist": meta_value("Artist") or "See source page",
                        "credit": meta_value("Credit"),
                    })
                return found
            except Exception as exc:
                logger.info("Wikimedia image search failed for query %r (attempt %s): %s", query, attempt + 1, exc)
                if attempt < 2:
                    await asyncio.sleep(0.7 * (attempt + 1))
        return []

    async def find_pixabay_images(client: httpx.AsyncClient, query: str, level: int = 0):
        return await pixabay_search_images(client, query, level)

    async def find_openverse_images(client: httpx.AsyncClient, query: str):
        """Search openly licensed images; anonymous access is rate-limited."""
        if not query:
            return []
        try:
            resp = await client.get("https://api.openverse.org/v1/images/",
                params={"q": query, "page_size": 20, "license_type": "commercial",
                        "mature": "false", "filter_dead": "true"},
                headers={"User-Agent": "TrendRadarAI/2.0 (image search)"}, timeout=18)
            if resp.status_code == 429:
                logger.warning("Openverse rate limit reached for a scene search")
                return []
            resp.raise_for_status()
            found = []
            for hit in resp.json().get("results", []):
                image_url = hit.get("thumbnail") or hit.get("url")
                source_url = hit.get("foreign_landing_url") or hit.get("detail_url")
                if not safe_http_url(image_url) or not safe_http_url(source_url):
                    continue
                creator = clean_text(hit.get("creator") or "Unknown creator", 120)
                title = clean_text(hit.get("title") or "Openly licensed image", 180)
                license_name = clean_text(hit.get("license") or "See source page", 40)
                license_version = clean_text(hit.get("license_version") or "", 20)
                found.append({"title": title, "description": clean_text(hit.get("tags") or "", 240),
                    "image_url": image_url, "source_url": source_url,
                    "license": (license_name + (" " + license_version if license_version else "")).strip(),
                    "artist": creator,
                    "credit": clean_text(hit.get("attribution") or f"{title} by {creator} ({license_name})", 300),
                    "provider": "Openverse", "width": hit.get("width"), "height": hit.get("height")})
            return found
        except Exception as exc:
            logger.info("Openverse image search failed for query %r: %s", query, exc)
            return []

    def core_topic_name() -> str:
        """Remove informational suffixes (net worth, age, biography) from the subject."""
        value = clean_text(payload.topic, 120)
        suffixes = [
            r"\s+(?:movie\s+fact\s+check|film\s+fact\s+check|movie\s+review|movie\s+facts|film\s+facts|movie|film|poster|fact\s+check)$",
            r"\s+(?:net\s+worth|income|salary|earnings|wealth)$",
            r"\s+(?:biography|bio|age|height|family|career|lifestyle|news|latest|update)$",
            r"\s+(?:net\s+worth|income|salary|earnings|wealth)\s+(?:in\s+202[4-9])$",
        ]
        for pattern in suffixes:
            value = re.sub(pattern, "", value, flags=re.I).strip()
        return value or clean_text(payload.topic, 120)

    def concise_terms(value: str, limit: int = 4) -> str:
        stop = {
            "the", "and", "for", "with", "from", "about", "latest", "news", "update",
            "fast", "zoom", "close", "up", "shot", "shots", "montage", "bouncing",
            "screen", "text", "graphic", "overlay", "engaging", "prompt", "asking",
            "audience", "comment", "subscribe", "animation", "on", "a", "an", "of",
            "her", "his", "their", "showing", "estimated", "bold", "question", "mark",
        }
        words = re.findall(r"[a-z0-9]+", clean_text(value, 240).casefold())
        picked = []
        for word in words:
            if word not in stop and (len(word) >= 3 or any(c.isdigit() for c in word)) and word not in picked:
                picked.append(word)
            if len(picked) >= limit:
                break
        return " ".join(picked)

    def is_person_topic() -> bool:
        # Names are usually two or three words; the AI's scene terms identify portrait scenes.
        words = re.findall(r"[a-z]+", core_topic_name().casefold())
        return len(words) >= 2 and not any(x in core_topic_name().casefold() for x in ("iphone", "samsung", "pixel", "car", "phone"))

    def core_subject_terms() -> list[str]:
        """Return topic-name tokens, excluding descriptive and visual-only words."""
        stop = {
            "personal", "life", "news", "latest", "update", "controversy",
            "controversies", "issue", "issues", "story", "explained", "why",
            "what", "how", "again", "video", "topic", "trending", "google",
            "trends", "trend", "graph", "chart", "headline", "newspaper",
            "clipping", "blurred", "fast", "zoom", "close", "shot", "scene",
            "image", "photo", "picture", "ki", "ka", "ke", "par", "mein",
            "me", "hai", "phir", "kyun", "kyu", "macha", "bawal",
        }
        return [
            word for word in re.findall(r"[a-z0-9]+", core_topic_name().casefold())
            if len(word) >= 2 and word not in stop
        ]

    def scene_subject_terms(scene: dict) -> list[str]:
        """Fallback to the AI's named subject when the topic itself is in Hindi."""
        terms = core_subject_terms()
        if len(terms) >= 2:
            return terms
        stop = {
            "google", "trends", "trend", "graph", "chart", "headline", "news",
            "newspaper", "clipping", "blurred", "fast", "zoom", "close", "shot",
            "scene", "image", "photo", "picture", "visual", "video", "search",
            "india", "indian", "the", "and", "for", "with", "about", "from",
        }
        query = clean_text(scene.get("search_query", ""), 160).casefold()
        return [word for word in re.findall(r"[a-z0-9]+", query)
                if len(word) >= 2 and word not in stop]

    def make_search_queries(scene: dict) -> list[str]:
        """Search the actual scene subject, not the full informational topic on every request."""
        core = core_topic_name()
        ai_query = clean_text(scene.get("search_query", ""), 160)
        visual = clean_text(scene.get("visual", ""), 240)
        combined = (ai_query + " " + visual + " " + clean_text(scene.get("narration", ""), 240)).casefold()
        # Preserve named show identity: generic AI visual terms must not override it.
        script_context = (clean_text(payload.topic, 160) + " " + clean_text(payload.script, 5000)).casefold()
        has_bigg_boss = bool(re.search(r"bigg\s*boss|बिग\s*बॉस", script_context))
        bigg_boss_brand_scene = has_bigg_boss and any(term in combined for term in (
            "logo", "headline", "studio", "intro", "show", "house", "contestant", "television"
        ))
        person_scene = any(term in combined for term in (
            "portrait", "glamour", "glam", "actress", "actor", "celebrity", "headshot",
            "red carpet", "photoshoot", "fashion", "movie still", "film star"
        ))
        movie_poster_scene = any(term in combined for term in (
            "movie poster", "film poster", "cinema poster", "movie posters", "film posters"
        ))
        subject_terms = scene_subject_terms(scene)
        subject_query = " ".join(subject_terms)
        queries = []
        if movie_poster_scene and core:
            queries.extend([f"{core} film poster", f"{core} movie poster"])
        elif bigg_boss_brand_scene:
            queries.extend(["Bigg Boss 20 logo", "Bigg Boss reality show India"])
        elif len(subject_terms) >= 2:
            # Keep the named subject as the search anchor; don't let generic
            # scene words such as "Google Trends" dominate the provider query.
            queries.extend([subject_query, f"{subject_query} news", f"{subject_query} headline"])
        else:
            scene_terms = concise_terms(ai_query, 4) or concise_terms(visual, 4)
            if scene_terms:
                queries.append(scene_terms)
        if not queries:
            queries.append(core)
        unique = []
        seen = set()
        for query in queries:
            query = clean_text(query, 100)
            if not query:
                continue

            # India-focused discovery: search Indian context first, then retain
            # the original global query as a fallback. Do not alter named-person
            # portrait searches, where adding a country can return the wrong person.
            candidates = [query]
            if not (is_person_topic() and person_scene):
                candidates = [f"{query} India", query]

            for candidate in candidates:
                candidate = clean_text(candidate, 120)
                key = candidate.casefold()
                if candidate and key not in seen:
                    seen.add(key)
                    unique.append(candidate)
        return unique[:6]

    def scene_relevance_score(item: dict, scene: dict, query: str) -> int:
        """Score metadata matches; zero means the image is too weakly related."""
        generic = {
            "photo", "image", "picture", "portrait", "close", "shot", "wide", "view",
            "background", "scene", "visual", "video", "news", "latest", "update",
            "showing", "display", "people", "person", "woman", "man", "beautiful",
            "famous", "indian", "india", "bollywood", "celebrity", "actor", "actress",
            "the", "and", "for", "with", "from", "about", "into", "near", "over",
            "poster", "movie", "film", "official", "high", "quality", "vertical",
        }
        terms = [w for w in re.findall(r"[a-z0-9]+", query.casefold()) if len(w) >= 3 and w not in generic]
        if not terms:
            return 0
        title = re.sub(r"[^a-z0-9]+", " ", str(item.get("title", "")).casefold())
        desc = re.sub(r"[^a-z0-9]+", " ", str(item.get("description", "")).casefold())
        # Named-person scenes must contain the actual subject in the asset metadata.
        # This blocks unrelated files whose only matching words are "Google Trends".
        subject_terms = scene_subject_terms(scene)
        metadata = " " + title + " " + desc + " "
        if len(subject_terms) >= 2 and not all(
            re.search(r"(?<![a-z0-9])" + re.escape(word) + r"(?![a-z0-9])", metadata)
            for word in subject_terms
        ):
            return 0
        title_hits = sum(bool(re.search(r"(?<![a-z0-9])" + re.escape(w) + r"(?![a-z0-9])", title)) for w in terms)
        desc_hits = sum(bool(re.search(r"(?<![a-z0-9])" + re.escape(w) + r"(?![a-z0-9])", desc)) for w in terms)
        total_hits = len(set(
            w for w in terms
            if re.search(r"(?<![a-z0-9])" + re.escape(w) + r"(?![a-z0-9])", title + " " + desc)
        ))
        required = 1 if len(terms) == 1 else 2
        if len(terms) >= 2 and len(terms) <= 3 and title_hits == 0:
            return 0
        if total_hits < required or not (title_hits >= 1 or desc_hits >= 2):
            return 0
        # Title matches carry more weight than broad description/tag matches.
        return title_hits * 5 + desc_hits * 2 + total_hits

    def is_scene_relevant(item: dict, scene: dict, query: str) -> bool:
        return scene_relevance_score(item, scene, query) > 0

    async def search_scene(client: httpx.AsyncClient, scene: dict, semaphore: asyncio.Semaphore):
        """Search Pixabay/Openverse for generic B-roll and Commons for named subjects."""
        async with semaphore:
            all_images = []
            seen_urls = set()
            queries = make_search_queries(scene)
            visual_terms = concise_terms(scene.get("visual", ""), 3)
            if visual_terms and visual_terms.casefold() not in {q.casefold() for q in queries}:
                queries.append(visual_terms)

            combined = (clean_text(scene.get("search_query", ""), 160) + " " + clean_text(scene.get("visual", ""), 240)).casefold()
            person_scene = any(term in combined for term in (
                "portrait", "glamour", "glam", "actress", "actor", "celebrity", "headshot",
                "red carpet", "photoshoot", "fashion", "movie still", "film star"
            ))
            # This flag must be computed inside search_scene. It was previously
            # defined only inside make_search_queries(), so every scene search
            # could fail with NameError before contacting any image provider.
            movie_poster_scene = any(term in combined for term in (
                "movie poster", "film poster", "cinema poster", "movie posters", "film posters"
            ))
            named_subject = is_person_topic() and person_scene
            named_movie_poster = movie_poster_scene and bool(core_topic_name())

            # India-localized queries are tried before global fallbacks for
            # generic scenes, independent of the server's deployment region.
            # Never use stock search as proof of a named celebrity's identity.
            if PIXABAY_API_KEY and not named_subject and not named_movie_poster:
                # Ladder: India-flavoured query, plain query, then looser filters and
                # fewer keywords. Pixabay already ranks by its own tags, so results are
                # accepted unless they are tiny; ranking below puts the best matches first.
                plain_queries = [q for q in queries if not q.casefold().endswith(" india")]
                short_terms = concise_terms(clean_text(scene.get("search_query", ""), 160), 2) or concise_terms(visual_terms, 2)
                attempts = [(queries[0], 0)] if queries else []
                if len(queries) > 1:
                    attempts.append((queries[1], 0))
                if plain_queries:
                    attempts.append((plain_queries[0], 1))
                if short_terms:
                    attempts.extend([(short_terms, 1), (short_terms, 2)])
                tried = set()
                for query, level in attempts:
                    if (query.casefold(), level) in tried:
                        continue
                    tried.add((query.casefold(), level))
                    results = await find_pixabay_images(client, query, level)
                    for item in results:
                        url = item.get("image_url")
                        if not url or url in seen_urls or not pixabay_image_big_enough(item):
                            continue
                        seen_urls.add(url)
                        all_images.append(item)
                    logger.info("Pixabay scene query: scene=%s level=%s query=%r total=%s", scene.get("scene", "?"), level, query, len(all_images))
                    if len(all_images) >= 8:
                        break

            # Openverse supplies another pool of openly licensed generic visuals.
            if len(all_images) < 6 and not named_subject and not named_movie_poster:
                for query in queries[:3]:
                    results = await find_openverse_images(client, query)
                    accepted_before = len(all_images)
                    for item in results:
                        url = item.get("image_url")
                        if not url or url in seen_urls:
                            continue
                        if is_scene_relevant(item, scene, query):
                            seen_urls.add(url)
                            all_images.append(item)
                        if len(all_images) >= 15:
                            break
                    logger.info("Openverse scene query: scene=%s query=%r raw=%s accepted=%s", scene.get("scene", "?"), query, len(results), len(all_images) - accepted_before)
                    if len(all_images) >= 15:
                        break

            # Commons is used for named people and as a fallback for generic visuals.
            if len(all_images) < (15 if (named_subject or named_movie_poster) else 6):
                for broad in (True, False):
                    for query in queries[:5]:
                        logger.info("Wikimedia scene search: scene=%s broad=%s query=%r", scene.get("scene", "?"), broad, query)
                        results = await find_commons_image(client, query, broad=broad)
                        accepted_before = len(all_images)
                        for item in results:
                            url = item.get("image_url")
                            if not url or url in seen_urls:
                                continue
                            if named_movie_poster:
                                # For a named film poster, require the actual film title in metadata.
                                title_text = re.sub(r"[^a-z0-9]+", " ", str(item.get("title", "")).casefold())
                                desc_text = re.sub(r"[^a-z0-9]+", " ", str(item.get("description", "")).casefold())
                                film_name = re.sub(r"[^a-z0-9]+", " ", core_topic_name().casefold()).strip()
                                if not film_name or film_name not in (title_text + " " + desc_text):
                                    continue
                            elif not is_scene_relevant(item, scene, query):
                                continue
                            item["provider"] = "Wikimedia Commons"
                            seen_urls.add(url)
                            all_images.append(item)
                            if len(all_images) >= 15:
                                break
                        logger.info("Wikimedia scene query result: scene=%s query=%r raw=%s accepted=%s", scene.get("scene", "?"), query, len(results), len(all_images) - accepted_before)
                        if len(all_images) >= 15:
                            break
                    if len(all_images) >= 15:
                        break
            logger.info("Image search complete: scene=%s images=%s", scene.get("scene", "?"), len(all_images))
            # Rank accepted candidates instead of trusting provider order.
            # If metadata cannot establish relevance, the candidate is not promoted.
            def best_score(item):
                scores = [scene_relevance_score(item, scene, q) for q in queries]
                return max(scores or [0])
            all_images.sort(key=best_score, reverse=True)
            return all_images[:8]

    async with httpx.AsyncClient(follow_redirects=True) as client:
        semaphore = asyncio.Semaphore(2)
        image_results = await asyncio.gather(
            *(search_scene(client, scene, semaphore) for scene in scenes),
            return_exceptions=True,
        )

    output = []
    for index, (scene, results) in enumerate(zip(scenes, image_results), start=1):
        images = results if isinstance(results, list) else []
        if not images:
            logger.warning(
                "No images found for scene %s; tried focused queries: %s",
                index, make_search_queries(scene)
            )
        output.append({
            "scene": index,
            "narration": clean_text(scene.get("narration"), 500),
            "visual": clean_text(scene.get("visual"), 300),
            "search_query": clean_text(scene.get("search_query"), 160),
            "images": images[:8],
            "image_status": "found" if images else "not_found",
        })
    return {
        "topic": payload.topic,
        "scenes": output,
        "image_source": "Pixabay + Openverse + Wikimedia Commons",
        "notice": "Pixabay, Openverse and Wikimedia Commons images include source and creator details where available. Check each source page and license before publishing. Pixabay results require PIXABAY_API_KEY; Openverse is rate-limited and may return no results.",
        "found_scenes": sum(1 for scene in output if scene["images"]),
        "missing_scenes": [scene["scene"] for scene in output if not scene["images"]],
    }

@app.post("/api/ai-image")
async def generate_ai_image(payload: dict):
    """Generate a vertical-friendly AI image with Cloudflare Workers AI free allocation."""
    prompt = clean_text(payload.get("prompt"), 1800)

    if len(prompt) < 5:
        raise HTTPException(status_code=400, detail="Image prompt is too short.")

    timeout = httpx.Timeout(120.0, connect=15.0)

    # Cloudflare Workers AI is the primary provider. Its free allocation is
    # shared across models and resets daily; it is not an unlimited service.
    if CLOUDFLARE_ACCOUNT_ID and CLOUDFLARE_API_TOKEN:
        url = (
            "https://api.cloudflare.com/client/v4/accounts/"
            f"{CLOUDFLARE_ACCOUNT_ID}/ai/run/@cf/black-forest-labs/flux-1-schnell"
        )
        try:
            async with httpx.AsyncClient(timeout=timeout) as client:
                response = await client.post(
                    url,
                    headers={
                        "Authorization": f"Bearer {CLOUDFLARE_API_TOKEN}",
                        "Content-Type": "application/json",
                        "Accept": "application/json, image/*",
                    },
                    json={"prompt": prompt, "steps": 4},
                )

            if response.status_code in {401, 403}:
                logger.warning("Cloudflare Workers AI rejected the configured token (HTTP %s)", response.status_code)
                raise HTTPException(
                    status_code=502,
                    detail="Cloudflare AI token/account permission issue. Check Workers AI Read + Edit permissions and Account ID in Render."
                )
            if response.status_code == 429:
                logger.warning("Cloudflare Workers AI quota/rate limit reached")
                raise HTTPException(
                    status_code=429,
                    detail="Cloudflare AI daily free allowance or rate limit reached. It resets daily; try again later."
                )
            if response.status_code >= 500:
                logger.warning("Cloudflare Workers AI returned HTTP %s", response.status_code)
                raise HTTPException(status_code=502, detail="Cloudflare AI is temporarily busy. Please retry shortly.")

            response.raise_for_status()
            content_type = response.headers.get("content-type", "").split(";")[0].strip().lower()
            image_bytes = b""
            if content_type.startswith("image/"):
                image_bytes = response.content
            else:
                try:
                    data = response.json()
                except ValueError as exc:
                    raise HTTPException(status_code=502, detail="Cloudflare AI returned an unreadable image response.") from exc
                result = data.get("result") if isinstance(data, dict) else None
                encoded = (
                    result.get("image") if isinstance(result, dict)
                    else result if isinstance(result, str)
                    else None
                )
                if not encoded and isinstance(data, dict):
                    encoded = data.get("image")
                if isinstance(encoded, str):
                    if encoded.startswith("data:") and "," in encoded:
                        encoded = encoded.split(",", 1)[1]
                    try:
                        image_bytes = base64.b64decode(encoded, validate=True)
                    except Exception as exc:
                        raise HTTPException(status_code=502, detail="Cloudflare AI returned invalid image data.") from exc

            if not image_bytes or len(image_bytes) > 15 * 1024 * 1024:
                raise HTTPException(status_code=502, detail="Generated image was empty or too large. Please retry.")

            mime = content_type if content_type.startswith("image/") else "image/jpeg"
            encoded_image = base64.b64encode(image_bytes).decode("ascii")
            return {
                "status": "done",
                "image_url": f"data:{mime};base64,{encoded_image}",
                "provider": "Cloudflare Workers AI · FLUX.1 schnell",
            }

        except HTTPException:
            raise
        except httpx.TimeoutException as exc:
            logger.warning("Cloudflare AI image generation timed out: %s", exc)
            raise HTTPException(status_code=504, detail="Cloudflare AI image generation is taking too long. Please retry.") from exc
        except httpx.HTTPStatusError as exc:
            logger.warning("Cloudflare AI image request failed with HTTP %s", exc.response.status_code)
            raise HTTPException(status_code=502, detail="Cloudflare AI image request failed. Please retry.") from exc
        except Exception as exc:
            logger.exception("Cloudflare AI image generation failed")
            raise HTTPException(status_code=502, detail="Cloudflare AI image service is temporarily unavailable.") from exc




@app.get("/api/voice/voices")
async def list_voice_options():
    return {
        "provider": "Gemini TTS (natural) with free Edge neural Hindi fallback",
        "voices": [
            {"language": "Hindi", "gender": gender, "voice": f"Hindi {gender.title()}"}
            for gender in ("male", "female")
        ],
        "daily_limit_per_user": VOICE_DAILY_LIMIT,
        "notice": "Hindi Devanagari only. Voices are generated by online services; no model runs on this server.",
    }


@app.post("/api/voice")
async def generate_voice(payload: VoiceRequest, request: Request):
    if not any("\u0900" <= char <= "\u097f" for char in payload.text):
        raise HTTPException(
            status_code=422,
            detail="Voice ke liye Hindi text Devanagari mein chahiye. Jaise: नमस्ते दोस्तों।",
        )

    cache_key = hashlib.sha256(
        json.dumps(
            [payload.text, payload.gender, payload.speed, payload.pitch, payload.volume, VOICE_PROVIDER],
            ensure_ascii=False,
        ).encode("utf-8")
    ).hexdigest()
    headers = {
        "Content-Disposition": 'inline; filename="trendradar-voice"',
        "Cache-Control": "no-store",
    }

    hit = _voice_cache_get(cache_key)
    if hit is not None:
        audio, media_type, provider = hit
        return Response(content=audio, media_type=media_type, headers={**headers, "X-Voice-Name": provider})

    ip = _voice_client_ip(request)
    if not _voice_quota_left(ip):
        raise HTTPException(
            status_code=429,
            detail=f"Aaj ki free voice limit ({VOICE_DAILY_LIMIT}) poori ho gayi. Kal dobara try karein.",
        )

    attempts: list[str] = []
    # Gemini TTS has no pitch parameter; route adjusted-pitch requests through Edge TTS.
    if payload.pitch != 0:
        attempts.append("edge")
    else:
        if VOICE_PROVIDER in {"auto", "gemini"} and GEMINI_API_KEYS and len(payload.text) <= GEMINI_TTS_MAX_CHARS:
            attempts.append("gemini")
        if VOICE_PROVIDER in {"auto", "edge"}:
            attempts.append("edge")
    if not attempts:
        attempts.append("edge")

    for provider in attempts:
        try:
            if provider == "gemini":
                audio = await _gemini_tts(payload.text, payload.gender, payload.speed, payload.volume)
                media_type = "audio/wav"
            else:
                audio = await _edge_tts(payload.text, payload.gender, payload.speed, payload.pitch, payload.volume)
                media_type = "audio/mpeg"
        except Exception as exc:
            logger.warning("Voice provider %s failed: %s", provider, type(exc).__name__)
            continue
        _voice_cache_put(cache_key, audio, media_type, provider)
        _voice_quota_use(ip)
        return Response(content=audio, media_type=media_type, headers={**headers, "X-Voice-Name": provider})

    raise HTTPException(
        status_code=502,
        detail="Voice abhi generate nahi ho paayi. Thodi der baad dobara try karein.",
    )

