#!/usr/bin/env python3
"""Hybrid nickname scraper for FantasyNicknames.

Combines:
1. Source discovery (optional pipeline/seed_urls.json, Reddit public JSON search
   on r/fantasyfootball & r/DynastyFF, and known fantasy sports sites)
2. Deterministic BeautifulSoup / JSON extractors (extractors.py) first
3. Extraction-ONLY Anthropic LLM fallback (llm_extractor.py) for Reddit threads
   and low-confidence / unknown HTML layouts — strictly grounded against raw text
4. Deduplication against existing Firestore nicknames via make_nickname_id()
   (preserves all existing nicknames and upvotes)

Usage:
    python3 -m pipeline.scrape_nicknames [--player <slug>] [--missing-only] [--limit N] [--dry-run]
    python3 pipeline/scrape_nicknames.py [--player <slug>] [--missing-only] [--limit N] [--dry-run]
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse

import requests

if __name__ == "__main__" and __package__ is None:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from bs4 import BeautifulSoup

from pipeline.config import (
    BACKUPS_DIR,
    CACHE_DIR,
    PIPELINE_DIR,
    get_firestore_client,
)
from pipeline.extractors import (
    extract_for_url,
    flatten_reddit_rss_text,
    flatten_reddit_text,
    html_to_clean_text,
)
from pipeline.llm_extractor import extract_nicknames_with_llm, is_llm_available
from pipeline.models import (
    NicknameDoc,
    make_nickname_id,
    make_slug,
    normalize_nickname,
)
from pipeline.sync_roster import rebuild_catalog

SEED_URLS_PATH = PIPELINE_DIR / "seed_urls.json"

# Confidence threshold below which LLM extraction fallback is triggered
CONFIDENCE_THRESHOLD = 0.65

REDDIT_USER_AGENT = "python:fantasy-nicknames:v2.0 (by /u/fantasynicknames)"
BROWSER_USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

BROWSER_HEADERS: Dict[str, str] = {
    "User-Agent": BROWSER_USER_AGENT,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
    "Referer": "https://www.google.com/",
    "Upgrade-Insecure-Requests": "1",
}

REDDIT_HEADERS: Dict[str, str] = {
    "User-Agent": REDDIT_USER_AGENT,
    "Accept": "application/json,application/rss+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}

POSITION_URL_SLUGS: Dict[str, str] = {
    "QB": "quarterback-names",
    "RB": "running-back-names",
    "WR": "wide-receiver-names",
    "TE": "tight-end-names",
}

REQUEST_TIMEOUT = (5, 10)  # (connect timeout, read timeout) in seconds
HOST_FAILURE_THRESHOLD = 2
POLITE_DELAY_SECONDS = 1.0

REDDIT_SUBREDDITS = ("fantasyfootball", "DynastyFF")
MAX_REDDIT_THREADS_PER_SUB = 3


# ---------------------------------------------------------------------------
# Seed URLs & Source Discovery
# ---------------------------------------------------------------------------

def load_seed_urls(seed_path: Path = SEED_URLS_PATH) -> Dict[str, List[str]]:
    """Load optional pipeline/seed_urls.json mapping slug -> list of URLs."""
    if not seed_path.exists():
        return {}
    try:
        with open(seed_path, "r") as f:
            data = json.load(f)
        if isinstance(data, dict):
            return {
                str(k): [str(u) for u in v if isinstance(u, str)]
                for k, v in data.items()
                if isinstance(v, list)
            }
    except Exception as exc:
        print(f"  WARN: Could not read {seed_path}: {exc}")
    return {}


def _browser_session() -> requests.Session:
    """HTTP session with realistic browser headers for fantasy sports sites."""
    session = requests.Session()
    session.headers.update(BROWSER_HEADERS)
    return session


def _reddit_session() -> requests.Session:
    """HTTP session with Reddit-specific app User-Agent and JSON/RSS Accept headers."""
    session = requests.Session()
    session.headers.update(REDDIT_HEADERS)
    return session


def _http_session() -> requests.Session:
    """Default HTTP session (browser headers)."""
    return _browser_session()


def _parse_reddit_rss_links(xml_text: str, limit: int) -> List[str]:
    """Extract Reddit thread .rss URLs from a subreddit search.rss Atom feed."""
    try:
        soup = BeautifulSoup(xml_text, "xml")
    except Exception:
        soup = BeautifulSoup(xml_text, "html.parser")
    urls: List[str] = []
    for entry in soup.find_all("entry"):
        link_tag = entry.find("link")
        href = link_tag.get("href") if link_tag else None
        if not href:
            continue
        if "/comments/" in href:
            clean = href.split("?")[0].rstrip("/")
            rss_url = f"{clean}.rss"
            if rss_url not in urls:
                urls.append(rss_url)
            if len(urls) >= limit:
                break
    return urls


def _host_is_open(url: str, host_failures: Optional[Dict[str, int]]) -> bool:
    """Return True if the host's circuit breaker is tripped (>= threshold failures)."""
    if not host_failures:
        return False
    host = (urlparse(url).netloc or "").lower()
    return host_failures.get(host, 0) >= HOST_FAILURE_THRESHOLD


def _record_host_failure(url: str, host_failures: Optional[Dict[str, int]]) -> None:
    """Increment consecutive timeout/connection failure count for the URL's host."""
    if host_failures is None:
        return
    host = (urlparse(url).netloc or "").lower()
    if host:
        host_failures[host] = host_failures.get(host, 0) + 1


def _reset_host_failure(url: str, host_failures: Optional[Dict[str, int]]) -> None:
    """Reset consecutive failure count when a host responds over HTTP."""
    if host_failures is None:
        return
    host = (urlparse(url).netloc or "").lower()
    if host in host_failures:
        host_failures[host] = 0


def discover_reddit_threads(
    session: requests.Session,
    player_name: str,
    max_per_sub: int = MAX_REDDIT_THREADS_PER_SUB,
    verbose: bool = False,
    host_failures: Optional[Dict[str, int]] = None,
) -> List[str]:
    """Search r/fantasyfootball and r/DynastyFF via public JSON, falling back to RSS on 403."""
    urls: List[str] = []
    query = f'"{player_name}" ("team name" OR "team names" OR "nickname" OR "nicknames")'

    for sub in REDDIT_SUBREDDITS:
        search_json_url = f"https://www.reddit.com/r/{sub}/search.json"
        if _host_is_open(search_json_url, host_failures):
            if verbose:
                host = (urlparse(search_json_url).netloc or "").lower()
                print(f"    [SKIP {host}] {search_json_url}")
            continue
        params = {
            "q": query,
            "restrict_sr": "1",
            "sort": "relevance",
            "limit": str(max_per_sub),
            "t": "all",
        }
        try:
            resp = session.get(search_json_url, params=params, timeout=REQUEST_TIMEOUT)
            _reset_host_failure(search_json_url, host_failures)
            if resp.status_code == 200:
                payload = resp.json()
                children = payload.get("data", {}).get("children", [])
                for child in children:
                    post = child.get("data", {})
                    permalink = post.get("permalink")
                    num_comments = post.get("num_comments") or 0
                    if permalink and num_comments >= 2:
                        urls.append(f"https://www.reddit.com{permalink.rstrip('/')}.json")
            elif resp.status_code == 403:
                if verbose:
                    print(f"    [403] {search_json_url} — falling back to RSS")
                search_rss_url = f"https://www.reddit.com/r/{sub}/search.rss"
                rss_resp = session.get(search_rss_url, params=params, timeout=REQUEST_TIMEOUT)
                _reset_host_failure(search_rss_url, host_failures)
                if rss_resp.status_code == 200:
                    rss_links = _parse_reddit_rss_links(rss_resp.text, max_per_sub)
                    urls.extend(rss_links)
                    if verbose:
                        print(f"    [200] {search_rss_url} ({len(rss_links)} thread(s))")
                elif verbose:
                    print(f"    [{rss_resp.status_code}] {search_rss_url}")
            elif verbose:
                print(f"    [{resp.status_code}] {search_json_url}")
        except (requests.ConnectTimeout, requests.ReadTimeout, requests.Timeout, requests.ConnectionError) as exc:
            _record_host_failure(search_json_url, host_failures)
            if verbose:
                print(f"    [ERR] {search_json_url}: {exc}")
        except Exception as exc:
            if verbose:
                print(f"    [ERR] {search_json_url}: {exc}")
        time.sleep(POLITE_DELAY_SECONDS)

    return urls


_SLUG_SUFFIX_RE = re.compile(r"-(?:jr|sr|ii|iii|iv)$")


def discover_fantasy_site_urls(
    slug: str,
    player_name: str,
    position: Optional[str] = None,
) -> List[str]:
    """Build candidate URLs on known fantasy football nickname sites."""
    urls: List[str] = []

    slug_variants = [slug]
    base_slug = _SLUG_SUFFIX_RE.sub("", slug)
    if base_slug and base_slug != slug:
        slug_variants.append(base_slug)

    pos_key = (position or "").strip().upper()
    pos_slug = POSITION_URL_SLUGS.get(pos_key)
    for s_var in slug_variants:
        if pos_slug:
            urls.append(
                f"https://www.cheatsheetwarroom.com/blog/fantasy-football/names/{pos_slug}/{s_var}"
            )
        urls.extend([
            f"https://www.cheatsheetwarroom.com/blog/fantasy-football/names/{s_var}-fantasy-team-names",
            f"https://www.ranker.com/list/best-{s_var}-fantasy-name/pedro-cerrano",
            f"https://flurrysports.org/{s_var}-fantasy-football-team-names/",
            f"https://www.sportskeeda.com/nfl/best-{s_var}-fantasy-football-team-names",
            f"https://www.fanduel.com/research/{s_var}-fantasy-football-team-names",
        ])

    urls.extend([
        "https://dknetwork.draftkings.com/fantasy-football-team-names/",
        "https://www.fantasypros.com/nfl/fantasy-football-team-names.php",
    ])
    return urls


def discover_sources_for_player(
    session: requests.Session,
    slug: str,
    player_name: str,
    seed_urls: Dict[str, List[str]],
    position: Optional[str] = None,
    reddit_session: Optional[requests.Session] = None,
    verbose: bool = False,
    host_failures: Optional[Dict[str, int]] = None,
) -> List[str]:
    """Combine seed URLs, Reddit thread discovery, and known fantasy site URLs."""
    urls: List[str] = []
    # 1. Explicit seed URLs for this player + global seeds
    urls.extend(seed_urls.get(slug, []))
    urls.extend(seed_urls.get("_global", []))

    # 2. Reddit public JSON search (with RSS fallback on 403)
    urls.extend(
        discover_reddit_threads(
            reddit_session or session,
            player_name,
            verbose=verbose,
            host_failures=host_failures,
        )
    )

    # 3. Known fantasy sports sites
    urls.extend(discover_fantasy_site_urls(slug, player_name, position=position))

    # Deduplicate preserving order
    seen = set()
    unique: List[str] = []
    for u in urls:
        if u not in seen:
            seen.add(u)
            unique.append(u)
    return unique


# ---------------------------------------------------------------------------
# Fetching & Hybrid Extraction
# ---------------------------------------------------------------------------

def fetch_source(
    session: requests.Session,
    url: str,
    verbose: bool = False,
    host_failures: Optional[Dict[str, int]] = None,
) -> Optional[Tuple[Any, str]]:
    """Fetch a URL and return (parsed_content, raw_text_for_llm) or None.

    Automatically falls back from Reddit .json to .rss on HTTP 403, and skips
    hosts whose per-session circuit breaker has tripped.
    """
    host = (urlparse(url).netloc or "").lower()
    if _host_is_open(url, host_failures):
        if verbose:
            print(f"    [SKIP {host}] {url}")
        return None

    try:
        resp = session.get(url, timeout=REQUEST_TIMEOUT, allow_redirects=True)
        _reset_host_failure(url, host_failures)
        if resp.status_code == 403 and "reddit.com" in url and url.endswith(".json"):
            if verbose:
                print(f"    [403] {url} — retrying .rss")
            rss_url = f"{url[:-5]}.rss"
            resp = session.get(rss_url, timeout=REQUEST_TIMEOUT, allow_redirects=True)
            _reset_host_failure(rss_url, host_failures)
            url = rss_url

        if resp.status_code != 200:
            if verbose:
                print(f"    [{resp.status_code}] {url}")
            return None

        if verbose:
            print(f"    [200] {url}")

        content_type = (resp.headers.get("Content-Type") or "").lower()
        if url.endswith(".rss") or "application/rss+xml" in content_type or "application/atom+xml" in content_type:
            xml_text = resp.text
            if not xml_text or len(xml_text) < 100:
                return None
            return xml_text, flatten_reddit_rss_text(xml_text)

        if url.endswith(".json") or "application/json" in content_type:
            payload = resp.json()
            raw_text = flatten_reddit_text(payload) if "reddit.com" in url else json.dumps(payload)[:24000]
            return payload, raw_text

        html = resp.text
        if not html or len(html) < 200:
            return None
        return html, html_to_clean_text(html)
    except (requests.ConnectTimeout, requests.ReadTimeout, requests.Timeout, requests.ConnectionError) as exc:
        _record_host_failure(url, host_failures)
        if verbose:
            print(f"    [ERR] {url}: {exc}")
        return None
    except Exception as exc:
        if verbose:
            print(f"    [ERR] {url}: {exc}")
        return None


def scrape_player_nicknames(
    session: requests.Session,
    slug: str,
    player_name: str,
    seed_urls: Dict[str, List[str]],
    use_llm: bool = True,
    position: Optional[str] = None,
    reddit_session: Optional[requests.Session] = None,
    verbose: bool = False,
    host_failures: Optional[Dict[str, int]] = None,
    page_cache: Optional[Dict[str, Optional[Tuple[Any, str]]]] = None,
) -> List[Tuple[str, str, str]]:
    """Scrape candidate nicknames for one player across discovered sources.

    Returns:
        List of ``(nickname_text, source_label, source_url)`` deduplicated by
        ``make_nickname_id``.
    """
    r_session = reddit_session or _reddit_session()
    if host_failures is None:
        host_failures = {}

    urls = discover_sources_for_player(
        session,
        slug,
        player_name,
        seed_urls,
        position=position,
        reddit_session=r_session,
        verbose=verbose,
        host_failures=host_failures,
    )
    seen_ids = set()
    found: List[Tuple[str, str, str]] = []

    llm_ready = use_llm and is_llm_available()

    for url in urls:
        active_session = r_session if "reddit.com" in url else session
        if page_cache is not None and url in page_cache:
            fetched = page_cache[url]
        else:
            fetched = fetch_source(active_session, url, verbose=verbose, host_failures=host_failures)
            if page_cache is not None:
                page_cache[url] = fetched
        if fetched is None:
            continue
        content, raw_text = fetched

        det_nicks, confidence, source = extract_for_url(url, content, player_name)
        extracted = list(det_nicks)

        # Fallback to extraction-only LLM for Reddit threads / low-confidence layouts
        if llm_ready and (confidence < CONFIDENCE_THRESHOLD or not extracted):
            llm_nicks = extract_nicknames_with_llm(raw_text, player_name)
            if llm_nicks:
                extracted.extend(llm_nicks)

        # Clean display URL (strip .json / .rss suffix for Reddit links stored in sourceUrl)
        display_url = url
        if "reddit.com" in url:
            if url.endswith(".json"):
                display_url = url[:-5]
            elif url.endswith(".rss"):
                display_url = url[:-4]

        for text in extracted:
            nick_id = make_nickname_id(text)
            if nick_id in seen_ids:
                continue
            seen_ids.add(nick_id)
            found.append((text, source, display_url))

        time.sleep(0.3)

    return found


# ---------------------------------------------------------------------------
# Firestore Target Selection & Writing
# ---------------------------------------------------------------------------

def _load_dry_run_fallback_player(slug: str) -> Optional[Dict[str, Any]]:
    """Resolve a player's name from local backup/cache when --dry-run runs before migration."""
    rtdb_backup = BACKUPS_DIR / "rtdb_backup.json"
    if rtdb_backup.exists():
        try:
            with open(rtdb_backup, "r") as f:
                rtdb = json.load(f)
            for display_name, pdata in rtdb.items():
                if not isinstance(pdata, dict):
                    continue
                name = pdata.get("name", display_name)
                if make_slug(name) == slug:
                    return {
                        "slug": slug,
                        "name": name,
                        "position": pdata.get("type", ""),
                        "nicknameCount": len(pdata.get("nicknames") or []),
                        "_from_fallback": True,
                    }
        except Exception:
            pass

    sleeper_cache = CACHE_DIR / "sleeper_players.json"
    if sleeper_cache.exists():
        try:
            with open(sleeper_cache, "r") as f:
                sleeper = json.load(f)
            for pdata in sleeper.values():
                if not isinstance(pdata, dict):
                    continue
                first = pdata.get("first_name", "")
                last = pdata.get("last_name", "")
                if first and last:
                    full = f"{first} {last}"
                    if make_slug(full) == slug:
                        return {
                            "slug": slug,
                            "name": full,
                            "position": pdata.get("position", ""),
                            "nicknameCount": 0,
                            "_from_fallback": True,
                        }
        except Exception:
            pass

    return None


def load_target_players(
    db: Any,
    player_slug: Optional[str],
    missing_only: bool,
    limit: Optional[int],
    dry_run: bool,
) -> List[Dict[str, Any]]:
    """Fetch target players from Firestore (with dry-run fallback if DB is empty)."""
    players: List[Dict[str, Any]] = []

    if player_slug:
        if db is not None:
            doc = db.collection("players").document(player_slug).get()
            if doc.exists:
                data = doc.to_dict() or {}
                data["slug"] = doc.id
                return [data]
        if dry_run:
            fallback = _load_dry_run_fallback_player(player_slug)
            if fallback:
                print(f"  [DRY RUN] Player '{player_slug}' not in Firestore yet; resolved from local cache.")
                return [fallback]
        print(f"Player '{player_slug}' not found in Firestore.")
        return []

    if db is not None:
        for doc in db.collection("players").stream():
            data = doc.to_dict() or {}
            data["slug"] = doc.id
            if missing_only and (data.get("nicknameCount") or 0) > 0:
                continue
            players.append(data)

    # Sort by searchRank ascending (most popular players first)
    players.sort(key=lambda p: (0 if p.get("searchRank") is not None else 1, p.get("searchRank") or 999999, p.get("name", "")))

    if limit is not None and limit > 0:
        players = players[:limit]

    return players


def write_new_nicknames(
    db: Any,
    slug: str,
    scraped: List[Tuple[str, str, str]],
    dry_run: bool,
    now: datetime,
) -> Tuple[int, int]:
    """Batch-write only non-duplicate nicknames to Firestore.

    Returns:
        ``(new_count, existing_count)``
    """
    existing_ids = set()
    if db is not None and not dry_run:
        player_ref = db.collection("players").document(slug)
        for doc in player_ref.collection("nicknames").stream():
            existing_ids.add(doc.id)
    elif db is not None and dry_run:
        player_ref = db.collection("players").document(slug)
        if player_ref.get().exists:
            for doc in player_ref.collection("nicknames").stream():
                existing_ids.add(doc.id)

    to_add: List[NicknameDoc] = []
    for text, source, source_url in scraped:
        nick_id = make_nickname_id(text)
        if nick_id in existing_ids:
            continue
        existing_ids.add(nick_id)
        to_add.append(
            NicknameDoc(
                id=nick_id,
                text=text,
                normalizedText=normalize_nickname(text),
                upvotes=0,
                source=source,
                sourceUrl=source_url,
                createdAt=now,
            )
        )

    existing_count = len(existing_ids) - len(to_add)

    if dry_run:
        for nick in to_add:
            print(f"    + [{nick.source}] {nick.text} (id={nick.id})")
        return len(to_add), existing_count

    player_ref = db.collection("players").document(slug)
    if to_add:
        # Firestore batch write limit is 500 ops; chunk at 400 to stay safe
        for i in range(0, len(to_add), 400):
            batch = db.batch()
            for nick in to_add[i : i + 400]:
                nick_ref = player_ref.collection("nicknames").document(nick.id)
                batch.set(nick_ref, nick.to_firestore())
            batch.commit()

    # Update player's nicknameCount and lastScrapedAt
    player_ref.set(
        {
            "nicknameCount": len(existing_ids),
            "lastScrapedAt": now,
            "updatedAt": now,
        },
        merge=True,
    )
    return len(to_add), existing_count


# ---------------------------------------------------------------------------
# Main CLI
# ---------------------------------------------------------------------------

def main() -> None:
    parser = argparse.ArgumentParser(description="Scrape fantasy football nicknames for players")
    parser.add_argument("--player", type=str, default=None, help="Scrape only this player slug")
    parser.add_argument("--missing-only", action="store_true", help="Only scrape players with 0 nicknames")
    parser.add_argument("--limit", type=int, default=None, help="Maximum number of players to scrape")
    parser.add_argument("--dry-run", action="store_true", help="Discover and extract without writing to Firestore")
    parser.add_argument("--no-llm", action="store_true", help="Disable Anthropic LLM extraction fallback")
    parser.add_argument("-v", "--verbose", action="store_true", help="Log HTTP status codes for each source URL")
    args = parser.parse_args()

    dry_run = args.dry_run
    use_llm = not args.no_llm
    verbose = args.verbose or dry_run

    if dry_run:
        print("=" * 60)
        print("  DRY RUN — no data will be written to Firestore")
        print("=" * 60)

    if use_llm and not is_llm_available():
        print("  [LLM] ANTHROPIC_API_KEY not set (or SDK missing); running deterministic extractors only.")

    db = None
    try:
        db = get_firestore_client()
    except Exception as exc:
        if not dry_run:
            raise
        print(f"  [DRY RUN] Firestore unavailable ({exc}); continuing with local cache fallback.")

    seed_urls = load_seed_urls()
    targets = load_target_players(
        db=db,
        player_slug=args.player,
        missing_only=args.missing_only,
        limit=args.limit,
        dry_run=dry_run,
    )

    if not targets:
        print("No matching players to scrape.")
        return

    print(f"\nScraping nicknames for {len(targets)} player(s)...")
    browser_session = _browser_session()
    reddit_session = _reddit_session()
    host_failures: Dict[str, int] = {}
    page_cache: Dict[str, Optional[Tuple[Any, str]]] = {}
    now = datetime.now(timezone.utc)

    total_new = 0
    players_updated = 0

    for p in targets:
        slug = p["slug"]
        name = p.get("name", slug)
        position = p.get("position")
        print(f"\n  -> {name} ({slug})")

        scraped = scrape_player_nicknames(
            session=browser_session,
            slug=slug,
            player_name=name,
            seed_urls=seed_urls,
            use_llm=use_llm,
            position=position,
            reddit_session=reddit_session,
            verbose=verbose,
            host_failures=host_failures,
            page_cache=page_cache,
        )

        new_count, existing_count = write_new_nicknames(
            db=db,
            slug=slug,
            scraped=scraped,
            dry_run=dry_run,
            now=now,
        )
        print(f"     extracted={len(scraped)}  new={new_count}  existing={existing_count}")
        total_new += new_count
        if new_count > 0:
            players_updated += 1

    if not dry_run and db is not None and players_updated > 0:
        rebuild_catalog(db, dry_run=False)

    print("\n" + "=" * 60)
    print("  SCRAPE SUMMARY")
    print("=" * 60)
    print(f"  Players processed: {len(targets)}")
    print(f"  Players updated:   {players_updated}")
    print(f"  New nicknames:     {total_new}")
    if dry_run:
        print("  [DRY RUN] No data was written to Firestore.")
    print("=" * 60)


if __name__ == "__main__":
    main()
