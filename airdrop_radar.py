#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Airdrop Radar
-------------
Daily discovery, categorization and credibility-ranking of fresh crypto
airdrops, delivered as a Persian Telegram digest.

Free data sources only:
  * IcoDrops          -> active/upcoming airdrop candidates, funding, investors
  * DefiLlama API     -> twitter handle, chain, category, listedAt, audits, TVL
  * FxTwitter API     -> exact follower count (no paid X API key needed)
  * Telegram Bot API  -> free daily messages

Usage:
  python airdrop_radar.py --dry-run     # print digest without sending
  python airdrop_radar.py --test        # send a test message
  python airdrop_radar.py               # full daily run
  python airdrop_radar.py --loop        # keep running, once every 24h
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from difflib import SequenceMatcher
from pathlib import Path

try:
    import requests
    from bs4 import BeautifulSoup
except ImportError:
    sys.exit("Missing dependencies. Run: pip install requests beautifulsoup4")

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

BASE = Path(__file__).resolve().parent
CACHE_DIR = BASE / "cache"
STATE_FILE = BASE / "state.json"
CONFIG_FILE = BASE / "config.json"

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/125.0 Safari/537.36"
)

SESSION = requests.Session()
SESSION.headers.update({"User-Agent": UA, "Accept-Language": "en-US,en;q=0.9"})

TIER1_INVESTORS = {
    "a16z", "andreessen horowitz", "coinbase ventures", "paradigm", "dragonfly",
    "dragonfly capital", "polychain capital", "blockchain capital", "yz labs",
    "binance labs", "binance", "sequoia capital", "lightspeed venture partners",
    "hsg", "hongshan", "hong shan", "bain capital", "bain capital crypto",
    "general catalyst", "founders fund", "multicoin capital", "framework ventures",
    "electric capital", "placeholder ventures", "usv", "opal ventures",
    "1confirmation", "1kx", "variant", "anthos capital", "galaxy", "galaxy digital",
    "circle ventures", "tether", "okx ventures", "hashkey capital", "animoca brands",
    "spartan labs", "guildfi", "microsoft's venture", "nvidia", "jump trading",
    "Jane Street", "consensys", "consenSys", "wolfcapital", "web3.com ventures",
}

AIRDROP_WORDS = (
    "airdrop", "points farming", "point system", "incentiv", "retrodrop",
    "reward", "claim", "testnet",
)

SOCIAL_TAGS = (
    "testnet", "quest", "points", "waitlist", "social", "x task", "referral",
    "ambassador", "creator", "discord", "giveaway", "raffle", "free mint",
)


# --------------------------------------------------------------------------- #
# Utilities
# --------------------------------------------------------------------------- #
def log(msg: str) -> None:
    print(f"[{datetime.now().strftime('%H:%M:%S')}] {msg}", flush=True)


def fa_digits(n) -> str:
    """Convert latin digits to Persian digits for display."""
    table = str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹")
    return str(n).translate(table)


def load_config(allow_missing: bool = False) -> dict:
    """Config from config.json, with GitHub Actions env vars taking priority."""
    if CONFIG_FILE.exists():
        cfg = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
    elif allow_missing or os.environ.get("TELEGRAM_BOT_TOKEN"):
        cfg = {"telegram": {"bot_token": "", "chat_id": ""}, "settings": {}}
    else:
        sys.exit(
            "config.json not found. Copy config.example.json -> config.json and fill in your Telegram token/chat_id."
        )

    cfg.setdefault("telegram", {})
    cfg.setdefault("settings", {})
    env_map = {
        "TELEGRAM_BOT_TOKEN": ("telegram", "bot_token"),
        "TELEGRAM_CHAT_ID": ("telegram", "chat_id"),
        "MAX_AGE_DAYS": ("settings", "max_age_days"),
        "TOP_N": ("settings", "top_n"),
    }
    for env_key, (section, key) in env_map.items():
        value = os.environ.get(env_key)
        if value:
            cfg[section][key] = int(value) if key in ("max_age_days", "top_n") else value
    return cfg


def get_json(url: str, cache_name: str, ttl_seconds: int) -> object:
    """Fetch JSON with a local disk cache (free + polite)."""
    CACHE_DIR.mkdir(exist_ok=True)
    path = CACHE_DIR / cache_name
    if path.exists() and time.time() - path.stat().st_mtime < ttl_seconds:
        return json.loads(path.read_text(encoding="utf-8"))
    r = SESSION.get(url, timeout=60)
    r.raise_for_status()
    data = r.json()
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return data


def get_text(url: str, cache_name: str | None = None, ttl_seconds: int = 3600) -> str:
    if cache_name:
        CACHE_DIR.mkdir(exist_ok=True)
        path = CACHE_DIR / cache_name
        if path.exists() and time.time() - path.stat().st_mtime < ttl_seconds:
            return path.read_text(encoding="utf-8")
    r = SESSION.get(url, timeout=45)
    r.raise_for_status()
    text = r.text
    if cache_name:
        path.write_text(text, encoding="utf-8")
    return text


def parse_money(raw: str) -> float:
    """'$171.8 M' -> 171800000.0 ; 'No Data'/'--' -> 0."""
    if not raw:
        return 0.0
    s = raw.replace("\xa0", " ").strip()
    m = re.search(r"\$\s*([\d.,]+)\s*([KMBT]?)", s, re.I)
    if not m:
        return 0.0
    value = float(m.group(1).replace(",", ""))
    mult = {"": 1, "K": 1e3, "M": 1e6, "B": 1e9, "T": 1e12}[m.group(2).upper()]
    return value * mult


def fmt_money(value: float) -> str:
    if value <= 0:
        return "نامشخص"
    for limit, suffix in ((1e9, "B"), (1e6, "M"), (1e3, "K")):
        if value >= limit:
            return f"${value / limit:.1f}{suffix}"
    return f"${value:.0f}"


def parse_date(raw: str) -> datetime | None:
    """Parse IcoDrops date cells ('from Oct 12, 2026', 'Q1, 2026', '35h left')."""
    if not raw:
        return None
    s = raw.replace("\xa0", " ").strip()
    now = datetime.now(timezone.utc)
    m = re.search(r"(\d+)\s*h\s*left", s, re.I)
    if m:
        return now + timedelta(hours=int(m.group(1)))
    m = re.search(r"(\d+)\s*d\s*left", s, re.I)
    if m:
        return now + timedelta(days=int(m.group(1)))
    m = re.search(r"(?:from\s+)?([A-Z][a-z]{2}\s+\d{1,2},\s+\d{4})", s)
    if m:
        try:
            return datetime.strptime(m.group(1), "%b %d, %Y").replace(tzinfo=timezone.utc)
        except ValueError:
            pass
    m = re.search(r"(Q[1-4]),\s*(\d{4})", s, re.I)
    if m:
        quarter = int(m.group(1)[1])
        return datetime(int(m.group(2)), (quarter - 1) * 3 + 1, 1, tzinfo=timezone.utc)
    return None


def norm_name(name: str) -> str:
    name = name.lower().strip()
    name = re.sub(r"\b(protocol|token|network|finance|labs|official|io)\b", " ", name)
    return re.sub(r"[^a-z0-9]", "", name)


def match_score(a: str, b: str) -> float:
    na, nb = norm_name(a), norm_name(b)
    if not na or not nb:
        return 0.0
    if na == nb:
        return 1.0
    # Substring matches are only trustworthy when the extra part is a known
    # company suffix, otherwise "Fei" matches "Caffeine" and "B" matches "Debank".
    shorter, longer = sorted((na, nb), key=len)
    if len(shorter) >= 5 and longer.startswith(shorter):
        if longer[len(shorter):] in {
            "protocol", "finance", "network", "labs", "foundation", "official"
        }:
            return 0.95
    return SequenceMatcher(None, na, nb).ratio()


def twitter_handle(value) -> str | None:
    if not value:
        return None
    s = str(value).strip()
    m = re.search(r"(?:x\.com|twitter\.com)/([A-Za-z0-9_]{2,15})", s)
    return m.group(1) if m else (s.lstrip("@") if re.fullmatch(r"[A-Za-z0-9_]{2,15}", s) else None)


# --------------------------------------------------------------------------- #
# Data sources
# --------------------------------------------------------------------------- #
def scrape_icodrops(settings: dict) -> list[dict]:
    """Scrape IcoDrops active/upcoming/points-farming tables (HTML, no API key)."""
    pages = [
        ("https://icodrops.com/category/active-ico/", "Active"),
        ("https://icodrops.com/category/upcoming-ico/", "Upcoming"),
        ("https://icodrops.com/points-farming/", "Points Farming"),
    ]
    items: dict[str, dict] = {}
    for url, page_status in pages:
        try:
            html = get_text(url, f"icodrops-{page_status.split()[0].lower()}.html", 6 * 3600)
        except Exception as exc:
            log(f"IcoDrops {page_status}: {exc} -- skipped")
            continue
        soup = BeautifulSoup(html, "html.parser")
        count = 0
        for row in soup.select("li.Tbl-Row"):
            link = row.select_one("a.Cll-Project__link")
            if not link or not link.get("href"):
                continue
            name_el = row.select_one(".Cll-Project__name")
            if not name_el:
                continue
            name = name_el.get_text(" ", strip=True)
            slug = link["href"].strip("/").split("/")[-1]
            round_el = row.select_one(".Tbl-Row__item--round")
            raised_el = row.select_one(".Tbl-Row__item--raised")
            val_el = row.select_one(".Tbl-Row__item--pre-valuation")
            date_el = row.select_one(".Tbl-Row__item--date time")
            cat_el = row.select_one(".Tbl-Row__item--categories")
            round_text = round_el.get_text(" ", strip=True) if round_el else ""
            investors = [
                img.get("alt", "").strip()
                for img in row.select(".Tbl-Row__item--investors img[alt]")
                if img.get("alt", "").strip()
            ]
            item = {
                "key": slug,
                "name": name,
                "slug": slug,
                "url": "https://icodrops.com" + link["href"],
                "round": round_text,
                "funding": parse_money(raised_el.get_text(" ", strip=True) if raised_el else ""),
                "funding_raw": raised_el.get_text(" ", strip=True) if raised_el else "",
                "valuation": parse_money(val_el.get_text(" ", strip=True) if val_el else ""),
                "raw_date": date_el.get_text(" ", strip=True) if date_el else "",
                "date": parse_date(date_el.get_text(" ", strip=True) if date_el else ""),
                "category": cat_el.get_text(" ", strip=True) if cat_el else "",
                "investors": investors,
                "page_status": page_status,
                "sources": ["IcoDrops"],
            }
            if slug not in items:
                items[slug] = item
                count += 1
        log(f"IcoDrops {page_status}: {count} rows")
    return list(items.values())


def parse_iso_date(raw: str) -> datetime | None:
    if not raw:
        return None
    try:
        return datetime.strptime(raw[:10], "%Y-%m-%d").replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def scrape_99airdrops() -> list[dict]:
    """Testnets + social/points campaigns from 99airdrops.com (free HTML)."""
    items: dict[str, dict] = {}
    try:
        html = get_text("https://99airdrops.com/airdrops", "99airdrops-list.html", 6 * 3600)
    except Exception as exc:
        log(f"99airdrops: {exc} -- skipped")
        return []
    soup = BeautifulSoup(html, "html.parser")
    for card in soup.select("li.card[data-updated]"):
        link = card.select_one("h3 a")
        if not link:
            continue
        name = link.get_text(" ", strip=True)
        tags = [li.get_text(" ", strip=True) for li in card.select("ul.tags li")]
        desc = card.select_one("p.desc")
        pot_el = card.select_one("span.pot")
        pot = next(
            (c for c in (pot_el.get("class") or []) if c.startswith("pot-")), "pot-low"
        )
        blob = " ".join(tags + [card.get("data-cat", ""), desc.get_text(" ", strip=True) if desc else ""]).lower()
        if not any(t in blob for t in SOCIAL_TAGS):
            continue
        key = norm_name(name)
        if not key:
            continue
        items[key] = {
            "key": "99:" + key,
            "name": name,
            "url": "https://99airdrops.com" + link.get("href", ""),
            "label": card.select_one("p.label").get_text(" ", strip=True)
            if card.select_one("p.label") else "",
            "desc": desc.get_text(" ", strip=True) if desc else "",
            "tags": tags,
            "potential": pot.replace("pot-", ""),
            "updated": parse_iso_date(card.get("data-updated", "")),
            "added": parse_iso_date(card.get("data-added", "")),
            "chain": card.get("data-chain", ""),
            "cost": card.get("data-cost", ""),
            "token_status": card.get("data-token", ""),
            "sources": ["99airdrops"],
        }
    log(f"99airdrops: {len(items)} testnet/social campaigns")
    return list(items.values())


def scrape_airdroplet() -> list[dict]:
    """Risk/KYC/confidence flags for testnet campaigns (free HTML data attrs)."""
    try:
        html = get_text(
            "https://airdroplet.com/testnet-airdrops/", "airdroplet-testnet.html", 6 * 3600
        )
    except Exception as exc:
        log(f"Airdroplet: {exc} -- skipped")
        return []
    soup = BeautifulSoup(html, "html.parser")
    out = []
    for card in soup.select("article[data-airdrop-card]"):
        link = card.select_one("a.card-project")
        if not link:
            continue
        try:
            updated = datetime.fromtimestamp(int(card.get("data-updated", 0)) / 1000, tz=timezone.utc)
        except (ValueError, TypeError, OverflowError):
            updated = None
        out.append({
            "key": norm_name(card.get("data-name") or ""),
            "name": card.get("data-name") or "",
            "url": "https://airdroplet.com" + link.get("href", ""),
            "status": card.get("data-status", ""),
            "action": card.get("data-action", ""),
            "risk": card.get("data-risk", ""),
            "confidence": card.get("data-confidence", ""),
            "kyc": card.get("data-kyc", ""),
            "spend": card.get("data-spend", ""),
            "minutes": card.get("data-minutes", ""),
            "updated": updated,
        })
    log(f"Airdroplet: {len(out)} testnet dossiers")
    return out


def load_defillama() -> list[dict]:
    data = get_json("https://api.llama.fi/protocols", "defillama-protocols.json", 24 * 3600)
    log(f"DefiLlama: {len(data)} protocols loaded")
    return data


def enrich_with_defillama(item: dict, protocols: list[dict]) -> None:
    best, best_score = None, 0.0
    for p in protocols:
        s = match_score(item["name"], p.get("name", ""))
        if s > best_score:
            best, best_score = p, s
    if best and best_score >= 0.94:
        item["defillama"] = best
        item["sources"].append("DefiLlama")
        item["matched_name"] = best.get("name", "")
        item["match_score"] = round(best_score, 2)
        item["twitter"] = twitter_handle(best.get("twitter"))
        item["defillama_twitter"] = item["twitter"]
        item["chain"] = best.get("chain") or ", ".join(best.get("chains") or [])
        item["category"] = item["category"] or best.get("category") or ""
        listed = best.get("listedAt")
        if listed:
            item["listed_at"] = datetime.fromtimestamp(int(listed), tz=timezone.utc)
        item["audits"] = best.get("audits")
        item["tvl"] = best.get("tvl") or 0
        item["gecko_id"] = best.get("gecko_id")
        item["description"] = (best.get("description") or "")[:180]
        item["defillama_url"] = f"https://defillama.com/protocol/{best.get('slug')}"
    else:
        item["twitter"] = None
        item["chain"] = ""
        item["audits"] = None
        item["tvl"] = 0
        item["gecko_id"] = None


def fetch_followers(handle: str) -> int:
    """Free FxTwitter API. Returns 0 on failure (never blocks the digest)."""
    if not handle:
        return 0
    CACHE_DIR.mkdir(exist_ok=True)
    path = CACHE_DIR / f"followers-{handle.lower()}.json"
    if path.exists():
        cached = json.loads(path.read_text(encoding="utf-8"))
        if time.time() - cached.get("ts", 0) < 12 * 3600:
            return int(cached.get("followers", 0))
    url = f"https://api.fxtwitter.com/{handle}"
    for attempt in range(3):
        try:
            r = SESSION.get(url, timeout=15)
            if r.status_code == 429:
                time.sleep(2 ** attempt)
                continue
            if r.status_code == 404:
                return 0
            r.raise_for_status()
            followers = int(r.json().get("user", {}).get("followers", 0))
            path.write_text(
                json.dumps({"ts": time.time(), "followers": followers}), encoding="utf-8"
            )
            return followers
        except Exception:
            time.sleep(1 + attempt)
    return 0


def fetch_99_twitter(item: dict) -> str | None:
    """Project's X handle from 99airdrops detail page (JSON-LD about.sameAs)."""
    try:
        safe_key = re.sub(r"[^A-Za-z0-9_-]", "_", item["key"])
        html = get_text(item["url"], f"99-detail-{safe_key}.html", 24 * 3600)
    except Exception:
        return None
    for block in re.findall(r'<script type="application/ld\+json">(.*?)</script>', html, re.S):
        try:
            data = json.loads(block)
        except json.JSONDecodeError:
            continue
        graph = data.get("@graph", [data])
        for node in graph:
            about = node.get("about") or {}
            for link in about.get("sameAs", []) or []:
                handle = twitter_handle(link)
                if handle and handle.lower() != "99airdrops":
                    return handle
    for handle in re.findall(
        r"https?://(?:www\.)?(?:x\.com|twitter\.com)/([A-Za-z0-9_]{2,15})", html
    ):
        if handle.lower() != "99airdrops":
            return handle
    return None


def fetch_icodrops_twitter(item: dict) -> str | None:
    """Project's own X handle from its IcoDrops detail page (authoritative)."""
    try:
        html = get_text(item["url"], f"icodrops-detail-{item['key']}.html", 24 * 3600)
    except Exception:
        return None
    excluded = {"icodrops", "intent", "share", "compose", "home", "web", "i"}
    for handle in re.findall(
        r"https?://(?:www\.)?(?:x\.com|twitter\.com)/([A-Za-z0-9_]{2,15})", html
    ):
        if handle.lower() not in excluded:
            return handle
    return None


# --------------------------------------------------------------------------- #
# Filtering & ranking (credibility / safety first)
# --------------------------------------------------------------------------- #
def is_fresh_and_airdrop(item: dict, max_age_days: int) -> bool:
    text = (item.get("round", "") + " " + item.get("page_status", "")).lower()
    if not any(word in text for word in AIRDROP_WORDS):
        return False
    if item.get("page_status") == "Ended":
        return False
    now = datetime.now(timezone.utc)
    date = item.get("date") or item.get("listed_at")
    if date is None:
        # Unknown date: keep only if currently Active/Upcoming (not stale).
        return item.get("page_status") in ("Active", "Upcoming")
    age = (now - date).days
    return -1 <= age <= max_age_days  # -1 allows future dates (upcoming)


def score_item(item: dict) -> tuple[int, dict]:
    funding = item.get("funding", 0)
    followers = item.get("followers", 0)
    investors = item.get("investors", [])
    tier1 = sum(1 for i in investors if any(t.lower() in i.lower() for t in TIER1_INVESTORS))
    other = max(0, len(investors) - tier1)
    tvl = item.get("tvl", 0) or 0

    funding_pts = 25 * math.log10(1 + funding) / math.log10(1 + 100e6)
    investor_pts = min(20, tier1 * 5 + other * 2)
    follower_pts = 15 * math.log10(1 + followers) / math.log10(1 + 1e6)
    presence_pts = 10 if item.get("defillama") else 0
    source_pts = min(5, 2.5 * len(item.get("sources", [])))
    audit_pts = 5 if item.get("audits") and item["audits"] != "0" else 0
    traction_pts = 5 * math.log10(1 + tvl) / math.log10(1 + 100e6)

    now = datetime.now(timezone.utc)
    date = item.get("date") or item.get("listed_at")
    age = (now - date).days if date else 999
    if 0 <= age <= 14:
        fresh_pts = 15
    elif age <= 30:
        fresh_pts = 12
    elif age <= 60:
        fresh_pts = 8
    elif age <= 90:
        fresh_pts = 4
    else:
        fresh_pts = 0
    if age < 0:  # upcoming
        fresh_pts = 12
    if date is None:
        # IcoDrops "Active" / "Upcoming" rows are current by definition.
        fresh_pts = 12 if item.get("page_status") in ("Active", "Upcoming") else 0

    risk = 0
    if funding <= 0 and not investors:
        risk += 8
    if followers == 0 and not item.get("defillama"):
        risk += 5
    if "meme" in item.get("category", "").lower():
        risk += 3

    total = int(max(0, min(100, round(
        funding_pts + investor_pts + follower_pts + presence_pts + source_pts
        + audit_pts + traction_pts + fresh_pts - risk
    ))))
    return total, {
        "funding": round(funding_pts, 1),
        "investors": round(investor_pts, 1),
        "followers": round(follower_pts, 1),
        "presence": round(presence_pts + source_pts, 1),
        "audit": round(audit_pts, 1),
        "traction": round(traction_pts, 1),
        "fresh": round(fresh_pts, 1),
        "risk": round(risk, 1),
    }


def score_testnet_item(item: dict) -> tuple[int, dict]:
    """Credibility-first scoring for testnets / social campaigns."""
    status = item.get("ap_status", "")
    if status == "confirmed_reward":
        status_pts = 20
    elif status == "points_only":
        status_pts = 14
    elif status == "possible_airdrop":
        status_pts = 8
    elif item.get("token_status") == "confirmed":
        status_pts = 16
    elif item.get("token_status") == "planned":
        status_pts = 10
    else:
        status_pts = 5

    confidence = item.get("ap_confidence", "")
    confidence_pts = {"high": 15, "medium": 8, "low": 3}.get(confidence, 7)

    risk = item.get("ap_risk", "")
    risk_pts = {"low": 20, "medium": 11, "high": 2}.get(risk, 11)
    if any("high risk" in t.lower() for t in item.get("tags", [])):
        risk_pts = min(risk_pts, 5)

    kyc = item.get("ap_kyc", "")
    kyc_pts = {"not_required": 10, "required": 2, "unknown": 5}.get(kyc, 6)
    if any("kyc" in t.lower() for t in item.get("tags", [])):
        kyc_pts = min(kyc_pts, 2)

    date = item.get("updated") or item.get("added")
    age = (datetime.now(timezone.utc) - date).days if date else 999
    if age <= 7:
        fresh_pts = 15
    elif age <= 14:
        fresh_pts = 12
    elif age <= 30:
        fresh_pts = 8
    elif age <= 60:
        fresh_pts = 4
    else:
        fresh_pts = 0

    potential_pts = {"high": 10, "medium": 7}.get(item.get("potential", ""), 3)
    tags = " ".join(item.get("tags", [])).lower()
    social_pts = 10 if any(t in tags for t in ("quest", "points", "social", "waitlist", "x task", "referral")) else 6
    source_pts = min(5, 2.5 * len(item.get("sources", [])))

    penalty = 8 if item.get("ap_action") == "watch" else 0  # "needs a fresh check"

    total = int(max(0, min(100, round(
        status_pts + confidence_pts + risk_pts + kyc_pts + fresh_pts
        + potential_pts + social_pts + source_pts - penalty
    ))))
    return total, {
        "status": status_pts, "confidence": confidence_pts, "risk": risk_pts,
        "kyc": kyc_pts, "fresh": fresh_pts, "potential": potential_pts,
        "social": social_pts, "sources": source_pts, "penalty": penalty,
    }


def build_testnet_items(max_age_days: int, main_fresh: list[dict]) -> list[dict]:
    """Merge 99airdrops + Airdroplet, dedupe, cross-check and rank."""
    max_age_days = min(max_age_days, 30)  # testnet boards rot fast
    now = datetime.now(timezone.utc)
    nine = scrape_99airdrops()
    ap = {a["key"]: a for a in scrape_airdroplet()}
    out: list[dict] = []

    for item in nine:
        a = ap.get(norm_name(item["name"]))
        if a:
            item["ap_status"] = a["status"]
            item["ap_action"] = a["action"]
            item["ap_risk"] = a["risk"]
            item["ap_confidence"] = a["confidence"]
            item["ap_kyc"] = a["kyc"]
            item["ap_spend"] = a["spend"]
            item["ap_minutes"] = a["minutes"]
            item["sources"].append("Airdroplet")
        date = item.get("updated") or item.get("added")
        if not date or (now - date).days > max_age_days:
            continue
        # Share funding / followers with the main list when the same project appears there.
        best, best_score = None, 0.0
        for m in main_fresh:
            s = match_score(item["name"], m["name"])
            if s > best_score:
                best, best_score = m, s
        if best and best_score >= 0.94:
            item["funding"] = best.get("funding", 0)
            item["followers"] = best.get("followers", 0)
            item["sources"].append("IcoDrops")
        item["score"], item["breakdown"] = score_testnet_item(item)
        out.append(item)

    covered = {norm_name(x["name"]) for x in out}
    for a in ap.values():
        if a["key"] in covered or not a["updated"]:
            continue
        if (now - a["updated"]).days > max_age_days:
            continue
        out.append({
            "key": "ap:" + a["key"],
            "name": a["name"].title(),
            "url": a["url"],
            "label": "",
            "desc": "",
            "tags": [],
            "potential": "low",
            "updated": a["updated"],
            "sources": ["Airdroplet"],
            "ap_status": a["status"], "ap_action": a["action"], "ap_risk": a["risk"],
            "ap_confidence": a["confidence"], "ap_kyc": a["kyc"],
            "ap_spend": a["spend"], "ap_minutes": a["minutes"],
        })
        out[-1]["score"], out[-1]["breakdown"] = score_testnet_item(out[-1])

    out.sort(key=lambda x: x["score"], reverse=True)
    # Only the few items that will be shown get extra follower enrichment.
    for item in out[:8]:
        handle = fetch_99_twitter(item)
        if handle:
            item["twitter"] = handle
            item["followers"] = fetch_followers(handle)
    log(f"Testnet/social fresh items: {len(out)}")
    return out


def trust_label(score: int) -> str:
    if score >= 80:
        return "🟢 اعتبار بسیار بالا"
    if score >= 65:
        return "🟡 اعتبار بالا"
    if score >= 50:
        return "🟠 اعتبار متوسط"
    return "🔴 اعتبار پایین / نیاز به بررسی"


# --------------------------------------------------------------------------- #
# Telegram
# --------------------------------------------------------------------------- #
def chunk_text(text: str, limit: int = 3900) -> list[str]:
    chunks, current = [], ""
    for line in text.split("\n"):
        if len(current) + len(line) + 1 > limit:
            chunks.append(current.rstrip())
            current = ""
        current += line + "\n"
    if current.strip():
        chunks.append(current.rstrip())
    return chunks


def send_telegram(token: str, chat_id: str, text: str) -> None:
    """Plain text only: no HTML tags that could leak into RTL-rendered messages."""
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    chunks = chunk_text(text)
    for i, chunk in enumerate(chunks):
        payload = {
            "chat_id": chat_id,
            "text": chunk,
            "disable_web_page_preview": True,
        }
        r = SESSION.post(url, json=payload, timeout=30)
        if r.status_code != 200 or not r.json().get("ok"):
            raise RuntimeError(f"Telegram error: {r.status_code} {r.text[:200]}")
        if i + 1 < len(chunks):
            time.sleep(0.5)


def esc(text: str) -> str:
    return (
        str(text).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    )


PERSIAN_MONTHS = {
    1: "ژانویه", 2: "فوریه", 3: "مارس", 4: "آوریل", 5: "مه", 6: "ژوئن",
    7: "ژوئیه", 8: "اوت", 9: "سپتامبر", 10: "اکتبر", 11: "نوامبر", 12: "دسامبر",
}
SEPARATOR = "━━━━━━━━━━━━━━━━━━"


def fa_date(dt: datetime) -> str:
    return f"{fa_digits(dt.day)} {PERSIAN_MONTHS[dt.month]} {fa_digits(dt.year)}"


def fa_number(value: int) -> str:
    return fa_digits(f"{value:,}").replace(",", "٬")


def fa_money(value: float) -> str:
    """Pure Persian phrase, avoids bidi scrambling from 'M$' next to Persian digits."""
    if value <= 0:
        return "نامشخص"
    if value >= 1e9:
        return f"{fa_digits(round(value / 1e9, 1))} میلیارد دلار"
    if value >= 1e6:
        return f"{fa_digits(round(value / 1e6, 1))} میلیون دلار"
    if value >= 1e3:
        return f"{fa_digits(round(value / 1e3, 1))} هزار دلار"
    return f"{fa_digits(round(value))} دلار"


def short_url(url: str) -> str:
    return re.sub(r"^https?://(?:www\.)?", "", url or "").rstrip("/")


def score_emoji(score: int) -> str:
    if score >= 80:
        return "🟢"
    if score >= 65:
        return "🟡"
    if score >= 50:
        return "🟠"
    return "🔴"


def build_messages(
    items: list[dict],
    new_keys: set[str],
    top_n: int,
    testnet_items: list[dict] | None,
    testnet_new: set[str] | None,
) -> list[str]:
    """Plain text, labelled lines: stable layout in RTL Telegram clients."""
    now = datetime.now(timezone.utc)
    testnet_items = testnet_items or []
    testnet_new = testnet_new or set()
    shown = items[:top_n]

    lines = [
        "📡 رادار ایردراپ",
        fa_date(now),
        "",
        f"ایردراپها — {fa_digits(len(shown))} از {fa_digits(len(items))}",
        "",
    ]
    for idx, item in enumerate(shown, 1):
        badge = " 🆕" if item["key"] in new_keys else ""
        followers = fa_number(item["followers"]) if item.get("followers", 0) else "نامشخص"
        lines.extend([
            f"{fa_digits(idx)}) {item['name']} — {score_emoji(item['score'])} {fa_digits(item['score'])}/۱۰۰{badge}",
            f"   سرمایه: {fa_money(item.get('funding', 0))}     فالوور: {esc(followers)}",
            f"   لینک: {short_url(item['url'])}",
            "",
        ])

    if testnet_items:
        lines.extend([
            "━━━━━━━━━━━━━━",
            f"🧪 تستنت و سوشال — {fa_digits(min(5, len(testnet_items)))} از {fa_digits(len(testnet_items))}",
            "",
        ])
        status_fa = {
            "confirmed_reward": "پاداش تاییدشده", "points_only": "فقط امتیاز",
            "possible_airdrop": "احتمالی", "confirmed": "توکن تاییدشده",
            "planned": "توکن برنامهریزی شده", "none": "بدون توکن",
        }
        risk_fa = {"low": "پایین", "medium": "متوسط", "high": "بالا"}
        kyc_fa = {"not_required": "لازم نیست", "required": "لازم است", "unknown": "نامشخص"}
        potential_fa = {"high": "بالا", "medium": "متوسط", "low": "پایین"}
        for idx, item in enumerate(testnet_items[:5], 1):
            badge = " 🆕" if item["key"] in testnet_new else ""
            tags = " ".join(item.get("tags", [])).lower()
            if item.get("ap_status"):
                status = status_fa.get(item["ap_status"], item["ap_status"])
            elif "airdrop confirmed" in tags or "token confirmed" in tags:
                status = "ایردراپ تاییدشده"
            elif "token planned" in tags:
                status = "توکن برنامهریزی شده"
            else:
                status = status_fa.get(item.get("token_status") or "", "نامشخص")

            # Only show risk/KYC when a source actually knows them.
            if item.get("ap_risk") in risk_fa:
                risk = risk_fa[item["ap_risk"]]
            elif "high risk" in tags:
                risk = "بالا"
            elif "no vcs" in tags:
                risk = "متوسط"
            else:
                risk = None
            if item.get("ap_kyc") in kyc_fa:
                kyc = kyc_fa[item["ap_kyc"]]
            elif "kyc" in tags:
                kyc = "لازم است"
            else:
                kyc = None

            cost = item.get("cost", "")
            cost_fa = {"free": "رایگان", "paid": "نیاز به سپرده"}.get(cost)
            chain = (item.get("chain") or "").replace("-", " ").strip()
            date = item.get("updated") or item.get("added")
            age = (now - date).days if date else None
            age_fa = f"تازگی: {fa_digits(age)} روز پیش" if age is not None else None
            followers = (
                f"فالوور: {fa_number(item['followers'])}"
                if item.get("followers", 0) else None
            )

            row1 = [f"وضعیت: {esc(status)}"]
            if risk:
                row1.append(f"ریسک: {esc(risk)}")
            if kyc:
                row1.append(f"KYC: {esc(kyc)}")
            row2 = []
            if cost_fa:
                row2.append(f"هزینه: {cost_fa}")
            if item.get("potential") in potential_fa:
                row2.append(f"پتانسیل: {potential_fa[item['potential']]}")
            if chain:
                row2.append(f"زنجیره: {esc(chain)}")
            row3 = [x for x in (age_fa, followers) if x]

            lines.extend([
                f"{fa_digits(idx)}) {item['name']} — {score_emoji(item['score'])} {fa_digits(item['score'])}/۱۰۰{badge}",
                "   " + "     ".join(row1),
            ])
            if row2:
                lines.append("   " + "     ".join(row2))
            if row3:
                lines.append("   " + "     ".join(row3))
            lines.extend([f"   لینک: {short_url(item['url'])}", ""])

    lines.append("⚠️ پاداش تضمینی نیست؛ لینک رسمی پروژه را بررسی کنید.")
    return ["\n".join(lines)]


# --------------------------------------------------------------------------- #
# Main
# --------------------------------------------------------------------------- #
def run(dry_run: bool, test: bool, loop: bool, top_n_override: int | None) -> None:
    cfg = load_config(allow_missing=dry_run)
    settings = cfg.get("settings", {})
    max_age = int(settings.get("max_age_days", 60))
    top_n = top_n_override or int(settings.get("top_n", 10))

    if test:
        token = cfg["telegram"]["bot_token"]
        chat = str(cfg["telegram"]["chat_id"])
        send_telegram(token, chat, "✅ تست رادار ایردراپ: اتصال تلگرام برقرار است.")
        log("Test message sent.")
        return

    log("Collecting candidates from IcoDrops ...")
    candidates = scrape_icodrops(settings)
    log(f"Total candidates: {len(candidates)}")

    fresh = [c for c in candidates if is_fresh_and_airdrop(c, max_age)]
    log(f"Fresh airdrop candidates: {len(fresh)}")

    protocols = load_defillama()
    for c in fresh:
        enrich_with_defillama(c, protocols)

    # Project detail pages give the exact X handle; prefer it over fuzzy matches.
    for i, c in enumerate(fresh, 1):
        own_handle = fetch_icodrops_twitter(c)
        if own_handle:
            c["twitter"] = own_handle
        if i % 10 == 0:
            log(f"Detail pages: {i}/{len(fresh)}")
        time.sleep(0.2)

    # Follower lookups: only for candidates that passed the freshness filter.
    for i, c in enumerate(fresh, 1):
        if c.get("twitter"):
            c["followers"] = fetch_followers(c["twitter"])
            fallback = c.get("defillama_twitter")
            if c["followers"] == 0 and fallback and fallback != c["twitter"]:
                c["followers"] = fetch_followers(fallback)
        else:
            c["followers"] = 0
        if i % 10 == 0:
            log(f"Followers: {i}/{len(fresh)}")

    for c in fresh:
        c["score"], c["breakdown"] = score_item(c)
    fresh.sort(key=lambda x: x["score"], reverse=True)

    testnet = build_testnet_items(max_age, fresh)

    state = json.loads(STATE_FILE.read_text(encoding="utf-8")) if STATE_FILE.exists() else {}
    seen = set(state.get("seen", []))
    all_keys = {c["key"] for c in fresh} | {t["key"] for t in testnet}
    new_keys = {k for k in all_keys if k not in seen}
    main_new = {c["key"] for c in fresh if c["key"] in new_keys}
    testnet_new = {t["key"] for t in testnet if t["key"] in new_keys}
    if not dry_run:
        state["seen"] = list(seen | new_keys)[-3000:]
        state["last_run"] = datetime.now(timezone.utc).isoformat()
        STATE_FILE.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")

    messages = build_messages(fresh, main_new, top_n, testnet, testnet_new)
    for message in messages:
        print("\n" + message + "\n")

    if dry_run:
        log("Dry run: nothing sent.")
        return

    token = cfg["telegram"]["bot_token"]
    chat = str(cfg["telegram"]["chat_id"])
    for message in messages:
        send_telegram(token, chat, message)
        time.sleep(1)
    log(
        f"Sent {len(messages)} messages: {min(top_n, len(fresh))} airdrops + "
        f"{min(5, len(testnet))} testnet/social ({len(new_keys)} new)."
    )


def main() -> None:
    ap = argparse.ArgumentParser(description="Persian crypto airdrop radar for Telegram")
    ap.add_argument("--dry-run", action="store_true", help="print only, do not send")
    ap.add_argument("--test", action="store_true", help="send a test Telegram message")
    ap.add_argument("--loop", action="store_true", help="run every 24 hours")
    ap.add_argument("--top", type=int, default=None, help="override number of items")
    args = ap.parse_args()

    while True:
        run(args.dry_run, args.test, args.loop, args.top)
        if not args.loop:
            break
        log("Sleeping 24 hours ...")
        time.sleep(24 * 3600)


if __name__ == "__main__":
    main()
