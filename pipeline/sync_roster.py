#!/usr/bin/env python3
"""Ongoing roster sync from Sleeper API + ESPN rosters to Firestore.

Usage:
    python3 -m pipeline.sync_roster [--limit N] [--refresh] [--dry-run]
    python3 pipeline/sync_roster.py [--limit N] [--refresh] [--dry-run]
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

import requests

if __name__ == "__main__" and __package__ is None:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from pipeline.config import (
    CACHE_DIR,
    NFL_TEAMS,
    SLEEPER_TEAM_ABBR_MAP,
    VALID_POSITIONS,
    get_firestore_client,
    get_team_info,
    normalize_espn_team_abbr,
)
from pipeline.models import (
    make_headshot_key,
    make_slug,
    normalize_player_name,
    to_iso_timestamp,
)


SLEEPER_PLAYERS_URL = "https://api.sleeper.app/v1/players/nfl"
SLEEPER_CACHE_PATH = CACHE_DIR / "sleeper_players.json"
ESPN_TEAMS_URL = "https://site.api.espn.com/apis/site/v2/sports/football/nfl/teams"
ESPN_ROSTER_URL = "https://site.api.espn.com/apis/site/v2/sports/football/nfl/teams/{team_id}/roster"
ESPN_ATHLETE_URL = "https://site.web.api.espn.com/apis/common/v3/sports/football/nfl/athletes/{espn_id}"
ESPN_SEARCH_URL = "https://site.web.api.espn.com/apis/common/v3/search"
DEFAULT_LIMIT = 180
ESPN_TIMEOUT = 15


def _safe_int(value: Any) -> Optional[int]:
    if value is None or value == "":
        return None
    try:
        return int(value)
    except (ValueError, TypeError):
        return None


def _build_team_fields(team_abbr: str) -> Dict[str, str]:
    team_info = get_team_info(team_abbr) if team_abbr else None
    return {
        "teamAbbr": team_abbr,
        "teamCity": team_info.city if team_info else "",
        "teamName": team_info.name if team_info else "",
        "teamCssClass": team_info.css_class if team_info else "",
        "logoKey": team_info.logo_key if team_info else "",
    }


def fetch_sleeper_players(use_cache: bool = True) -> Dict[str, Any]:
    """Fetch the full Sleeper players dict. Caches to disk (reuse if < 24h)."""
    if use_cache and SLEEPER_CACHE_PATH.exists():
        age_hours = (time.time() - SLEEPER_CACHE_PATH.stat().st_mtime) / 3600
        if age_hours < 24:
            print(f"  Using cached Sleeper data ({age_hours:.1f}h old)")
            with open(SLEEPER_CACHE_PATH, "r") as f:
                return json.load(f)

    print("  Downloading Sleeper NFL players...")
    resp = requests.get(SLEEPER_PLAYERS_URL, timeout=120)
    resp.raise_for_status()
    data = resp.json()
    SLEEPER_CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
    with open(SLEEPER_CACHE_PATH, "w") as f:
        json.dump(data, f)
    print(f"  Cached {len(data)} Sleeper entries")
    return data


def build_sleeper_index(
    sleeper_data: Dict[str, Any],
) -> Tuple[Dict[str, Dict[str, Any]], Dict[str, Dict[str, Any]]]:
    """Index all skill-position Sleeper players by sleeperId and normalized name."""
    by_id: Dict[str, Dict[str, Any]] = {}
    by_name: Dict[str, Dict[str, Any]] = {}

    def _priority(p: Dict[str, Any]) -> Tuple[int, int]:
        is_rostered = 0 if (p.get("active") and p.get("team")) else 1
        rank = p.get("search_rank") or 9999999
        return (is_rostered, rank)

    for pid, pdata in sleeper_data.items():
        if not isinstance(pdata, dict):
            continue
        pos = pdata.get("position", "")
        if pos not in VALID_POSITIONS:
            continue
        first = pdata.get("first_name", "")
        last = pdata.get("last_name", "")
        if not first or not last:
            continue
        full_name = f"{first} {last}".strip()
        entry = {**pdata, "_sleeper_id": str(pid), "_full_name": full_name}
        by_id[str(pid)] = entry

        norm_name = normalize_player_name(full_name)
        if norm_name:
            existing = by_name.get(norm_name)
            if existing is None or _priority(entry) < _priority(existing):
                by_name[norm_name] = entry

    return by_id, by_name


def fetch_espn_rosters(session: Optional[requests.Session] = None) -> Dict[str, Dict[Any, Dict[str, Any]]]:
    """Fetch active 32-team NFL rosters from ESPN's public site API.

    Returns ``{"by_espn_id": {...}, "by_name": {...}}``. On network failure,
    logs a warning and returns empty lookups so the caller falls back to Sleeper.
    """
    by_espn_id: Dict[int, Dict[str, Any]] = {}
    by_name: Dict[str, Dict[str, Any]] = {}
    http = session or requests.Session()

    try:
        teams_resp = http.get(ESPN_TEAMS_URL, params={"limit": 50}, timeout=ESPN_TIMEOUT)
        teams_resp.raise_for_status()
        teams_payload = teams_resp.json()

        team_entries: List[Dict[str, Any]] = []
        for sport in teams_payload.get("sports", []):
            for league in sport.get("leagues", []):
                for entry in league.get("teams", []):
                    team_obj = entry.get("team", entry)
                    if isinstance(team_obj, dict) and team_obj.get("id"):
                        team_entries.append(team_obj)

        for team_obj in team_entries:
            team_id = team_obj.get("id")
            team_abbr = normalize_espn_team_abbr(team_obj.get("abbreviation"))
            if not team_id or not team_abbr:
                continue

            try:
                roster_resp = http.get(
                    ESPN_ROSTER_URL.format(team_id=team_id),
                    timeout=ESPN_TIMEOUT,
                )
                roster_resp.raise_for_status()
                roster_payload = roster_resp.json()
            except Exception as exc:
                print(f"  WARN: ESPN roster fetch failed for {team_abbr}: {exc}")
                continue

            athletes_raw = roster_payload.get("athletes", [])
            flat_athletes: List[Dict[str, Any]] = []
            for item in athletes_raw:
                if isinstance(item, dict) and isinstance(item.get("items"), list):
                    flat_athletes.extend(a for a in item["items"] if isinstance(a, dict))
                elif isinstance(item, dict):
                    flat_athletes.append(item)

            for ath in flat_athletes:
                espn_id = _safe_int(ath.get("id"))
                full_name = (ath.get("fullName") or ath.get("displayName") or "").strip()
                if not espn_id or not full_name:
                    continue

                pos_obj = ath.get("position")
                pos = (pos_obj.get("abbreviation") if isinstance(pos_obj, dict) else str(pos_obj or "")).upper()
                number = _safe_int(ath.get("jersey"))
                entry = {
                    "espnId": espn_id,
                    "name": full_name,
                    "position": pos,
                    "teamAbbr": team_abbr,
                    "number": number,
                }
                by_espn_id[espn_id] = entry

                norm = normalize_player_name(full_name)
                if norm:
                    existing = by_name.get(norm)
                    if existing is None or (pos in VALID_POSITIONS and existing.get("position") not in VALID_POSITIONS):
                        by_name[norm] = entry

        print(f"  Loaded ESPN active rosters: {len(by_espn_id)} players across {len(team_entries)} teams")
    except Exception as exc:
        print(f"  WARN: ESPN roster fetch failed ({exc}); falling back to Sleeper-only")
        return {"by_espn_id": {}, "by_name": {}}

    return {"by_espn_id": by_espn_id, "by_name": by_name}


def fetch_espn_athlete_status(
    espn_id: Optional[int],
    name: str,
    session: Optional[requests.Session] = None,
) -> Optional[Dict[str, Any]]:
    """Fetch most recent NFL team and status for an inactive/free-agent player from ESPN."""
    http = session or requests.Session()
    resolved_id = _safe_int(espn_id)

    try:
        if resolved_id is None and name:
            search_resp = http.get(
                ESPN_SEARCH_URL,
                params={"query": name, "limit": 5, "type": "player"},
                timeout=ESPN_TIMEOUT,
            )
            search_resp.raise_for_status()
            search_payload = search_resp.json()
            items = search_payload.get("items") or search_payload.get("results") or []
            target_norm = normalize_player_name(name)
            for item in items:
                if not isinstance(item, dict):
                    continue
                sport = str(item.get("sport") or "").lower()
                league = str(item.get("league") or "").lower()
                if sport and sport != "football":
                    continue
                if league and league != "nfl":
                    continue
                cand_name = item.get("displayName") or item.get("name") or ""
                cand_id = _safe_int(item.get("id"))
                if cand_id and (normalize_player_name(cand_name) == target_norm or resolved_id is None):
                    resolved_id = cand_id
                    if normalize_player_name(cand_name) == target_norm:
                        break

        if resolved_id is None:
            return None

        ath_resp = http.get(
            ESPN_ATHLETE_URL.format(espn_id=resolved_id),
            timeout=ESPN_TIMEOUT,
        )
        ath_resp.raise_for_status()
        payload = ath_resp.json()
        athlete = payload.get("athlete", payload)
        if not isinstance(athlete, dict):
            return None

        team_obj = athlete.get("team") or {}
        raw_team_abbr = team_obj.get("abbreviation") if isinstance(team_obj, dict) else None
        team_abbr = normalize_espn_team_abbr(raw_team_abbr)
        number = _safe_int(athlete.get("jersey"))

        status_obj = athlete.get("status") or {}
        status_raw = ""
        if isinstance(status_obj, dict):
            status_raw = str(status_obj.get("name") or status_obj.get("type") or "").strip()
        elif isinstance(status_obj, str):
            status_raw = status_obj.strip()

        status_lower = status_raw.lower()
        if "free" in status_lower or (isinstance(raw_team_abbr, str) and raw_team_abbr.upper() == "FA"):
            roster_status = "Free Agent"
        else:
            roster_status = "Inactive"

        return {
            "espnId": resolved_id,
            "teamAbbr": team_abbr,
            "number": number,
            "rosterStatus": roster_status,
        }
    except Exception as exc:
        print(f"  WARN: ESPN athlete lookup failed for '{name}' (espn={resolved_id}): {exc}")
        return None


def filter_and_rank_players(sleeper_data: Dict[str, Any], limit: int) -> List[Dict[str, Any]]:
    """Filter to active QB/RB/WR/TE on 32-team rosters, ranked by search_rank."""
    valid_teams = set(SLEEPER_TEAM_ABBR_MAP.keys())
    candidates: List[Dict[str, Any]] = []

    for pid, pdata in sleeper_data.items():
        if not isinstance(pdata, dict):
            continue
        if not pdata.get("active", False):
            continue
        pos = pdata.get("position", "")
        if pos not in VALID_POSITIONS:
            continue
        team = pdata.get("team")
        if not team or team not in valid_teams:
            continue
        first = pdata.get("first_name", "")
        last = pdata.get("last_name", "")
        if not first or not last:
            continue

        search_rank = pdata.get("search_rank")
        if search_rank is None:
            search_rank = 9999999

        candidates.append({
            **pdata,
            "_sleeper_id": pid,
            "_full_name": f"{first} {last}",
            "_search_rank": search_rank,
        })

    candidates.sort(key=lambda p: p["_search_rank"])
    print(f"  Found {len(candidates)} eligible players, taking top {limit}")
    return candidates[:limit]


def _match_espn_roster(
    espn_rosters: Optional[Dict[str, Dict[Any, Dict[str, Any]]]],
    espn_id: Optional[int],
    name: str,
) -> Optional[Dict[str, Any]]:
    if not espn_rosters:
        return None
    by_id = espn_rosters.get("by_espn_id") or {}
    by_name = espn_rosters.get("by_name") or {}
    if espn_id is not None and espn_id in by_id:
        return by_id[espn_id]
    norm = normalize_player_name(name)
    if norm and norm in by_name:
        return by_name[norm]
    return None


def upsert_player(
    pdata: Dict[str, Any],
    db: Any,
    dry_run: bool,
    now: datetime,
    existing_by_sleeper_id: Optional[Dict[str, Tuple[str, Dict[str, Any]]]] = None,
    existing_by_slug: Optional[Dict[str, Dict[str, Any]]] = None,
    espn_rosters: Optional[Dict[str, Dict[Any, Dict[str, Any]]]] = None,
) -> Dict[str, Any]:
    """Upsert a single active player into Firestore. Returns catalog entry dict."""
    name = pdata["_full_name"]
    sleeper_id = str(pdata["_sleeper_id"])

    existing_doc: Optional[Dict[str, Any]] = None
    if existing_by_sleeper_id and sleeper_id in existing_by_sleeper_id:
        slug, existing_doc = existing_by_sleeper_id[sleeper_id]
    else:
        slug = make_slug(name)
        if existing_by_slug and slug in existing_by_slug:
            existing_doc = existing_by_slug[slug]

    position = pdata.get("position", "")
    search_rank = pdata.get("search_rank")

    espn_id = _safe_int(pdata.get("espn_id"))
    if espn_id is None and existing_doc:
        espn_id = _safe_int(existing_doc.get("espnId"))

    sleeper_team = pdata.get("team", "")
    team_abbr = SLEEPER_TEAM_ABBR_MAP.get(sleeper_team, sleeper_team)
    number = _safe_int(pdata.get("number"))

    # Cross-reference ESPN active 32-team roster
    espn_match = _match_espn_roster(espn_rosters, espn_id, name)
    if espn_match:
        espn_id = espn_match.get("espnId") or espn_id
        if espn_match.get("teamAbbr"):
            team_abbr = espn_match["teamAbbr"]
        if espn_match.get("number") is not None:
            number = espn_match["number"]

    team_fields = _build_team_fields(team_abbr)

    update_data: Dict[str, Any] = {
        "slug": slug,
        "sleeperId": sleeper_id,
        "espnId": espn_id,
        "name": name,
        "position": position,
        **team_fields,
        "number": number,
        "headshotKey": make_headshot_key(slug),
        "isActive": True,
        "rosterStatus": "Active",
        "searchRank": search_rank,
        "updatedAt": now,
    }

    if existing_doc is None:
        update_data["totalUpvotes"] = 0
        update_data["nicknameCount"] = 0
        update_data["createdAt"] = now
        update_data["lastScrapedAt"] = None
    elif team_abbr and existing_doc.get("teamAbbr") != team_abbr:
        update_data["needsHeadshotRefresh"] = True

    print(f"  {name} ({position}) -> {slug}  team={team_abbr}  rank={search_rank}")

    if not dry_run:
        player_ref = db.collection("players").document(slug)
        player_ref.set(update_data, merge=True)

    total_upvotes = existing_doc.get("totalUpvotes", 0) if existing_doc else 0
    nickname_count = existing_doc.get("nicknameCount", 0) if existing_doc else 0
    created_at = existing_doc.get("createdAt", now) if existing_doc else now

    return {
        "slug": slug,
        "name": name,
        "position": position,
        **team_fields,
        "number": number,
        "headshotKey": make_headshot_key(slug),
        "isActive": True,
        "rosterStatus": "Active",
        "searchRank": search_rank,
        "totalUpvotes": total_upvotes,
        "nicknameCount": nickname_count,
        "createdAt": to_iso_timestamp(created_at),
    }


def sync_existing_remaining_players(
    existing_by_slug: Dict[str, Dict[str, Any]],
    processed_slugs: Set[str],
    sleeper_by_id: Dict[str, Dict[str, Any]],
    sleeper_by_name: Dict[str, Dict[str, Any]],
    espn_rosters: Optional[Dict[str, Dict[Any, Dict[str, Any]]]],
    db: Any,
    dry_run: bool,
    now: datetime,
    athlete_status_fetcher: Callable[[Optional[int], str], Optional[Dict[str, Any]]] = fetch_espn_athlete_status,
) -> int:
    """Sync all existing Firestore players outside top N against Sleeper + ESPN."""
    remaining_slugs = [s for s in sorted(existing_by_slug.keys()) if s not in processed_slugs]
    if not remaining_slugs:
        return 0

    print(f"\n[4/4] Syncing {len(remaining_slugs)} existing players outside top N...")
    updated = 0

    for slug in remaining_slugs:
        existing_doc = existing_by_slug[slug]
        name = existing_doc.get("name", slug)
        old_team = existing_doc.get("teamAbbr") or ""
        existing_sid = str(existing_doc["sleeperId"]) if existing_doc.get("sleeperId") else None
        existing_espn_id = _safe_int(existing_doc.get("espnId"))

        sleeper_match = (
            (sleeper_by_id.get(existing_sid) if existing_sid else None)
            or sleeper_by_name.get(normalize_player_name(name))
        )
        espn_id = existing_espn_id or (_safe_int(sleeper_match.get("espn_id")) if sleeper_match else None)
        sleeper_id = existing_sid or (sleeper_match["_sleeper_id"] if sleeper_match else None)
        search_rank = sleeper_match.get("search_rank") if sleeper_match else existing_doc.get("searchRank")

        espn_roster_match = _match_espn_roster(espn_rosters, espn_id, name)

        sleeper_raw_team = sleeper_match.get("team") if sleeper_match else None
        sleeper_team_abbr = (
            SLEEPER_TEAM_ABBR_MAP.get(sleeper_raw_team, sleeper_raw_team)
            if sleeper_raw_team
            else None
        )
        if sleeper_team_abbr not in NFL_TEAMS:
            sleeper_team_abbr = None
        sleeper_is_active = bool(sleeper_match and sleeper_match.get("active") and sleeper_team_abbr)

        number = _safe_int(existing_doc.get("number"))
        if sleeper_match and sleeper_match.get("number") is not None:
            number = _safe_int(sleeper_match.get("number")) or number

        if espn_roster_match or sleeper_is_active:
            is_active = True
            roster_status = "Active"
            team_abbr = (
                espn_roster_match["teamAbbr"]
                if espn_roster_match and espn_roster_match.get("teamAbbr")
                else (sleeper_team_abbr or old_team)
            )
            if espn_roster_match:
                espn_id = espn_roster_match.get("espnId") or espn_id
                if espn_roster_match.get("number") is not None:
                    number = espn_roster_match["number"]
        else:
            is_active = False
            ath_status = athlete_status_fetcher(espn_id, name)
            if ath_status:
                espn_id = ath_status.get("espnId") or espn_id
                team_abbr = ath_status.get("teamAbbr") or sleeper_team_abbr or old_team
                if ath_status.get("number") is not None:
                    number = ath_status["number"]
                roster_status = ath_status.get("rosterStatus") or "Inactive"
            else:
                team_abbr = sleeper_team_abbr or old_team
                roster_status = "Inactive"

        team_fields = _build_team_fields(team_abbr)
        update_data: Dict[str, Any] = {
            "sleeperId": sleeper_id,
            "espnId": espn_id,
            **team_fields,
            "number": number,
            "isActive": is_active,
            "rosterStatus": roster_status,
            "searchRank": search_rank,
            "updatedAt": now,
        }

        if team_abbr and team_abbr != old_team:
            update_data["needsHeadshotRefresh"] = True

        status_label = "ACTIVE" if is_active else roster_status.upper()
        print(f"  [{status_label}] {name} -> {slug}  team={old_team or '???'}->{team_abbr or '???'}")

        if not dry_run and db is not None:
            db.collection("players").document(slug).set(update_data, merge=True)
        updated += 1

    return updated


def rebuild_catalog(db: Any, dry_run: bool) -> None:
    """Rebuild meta/catalog from all players in Firestore."""
    if dry_run:
        print("\n  [DRY RUN] Would rebuild meta/catalog from all Firestore players")
        return

    print("\n  Rebuilding meta/catalog from Firestore...")
    players_ref = db.collection("players").stream()
    catalog_entries: List[Dict[str, Any]] = []

    for doc in players_ref:
        data = doc.to_dict()
        catalog_entries.append({
            "slug": data.get("slug", doc.id),
            "name": data.get("name", ""),
            "position": data.get("position", ""),
            "teamAbbr": data.get("teamAbbr", ""),
            "teamCity": data.get("teamCity", ""),
            "teamName": data.get("teamName", ""),
            "teamCssClass": data.get("teamCssClass", ""),
            "logoKey": data.get("logoKey", ""),
            "number": data.get("number"),
            "headshotKey": data.get("headshotKey", ""),
            "isActive": data.get("isActive", False),
            "rosterStatus": data.get("rosterStatus"),
            "searchRank": data.get("searchRank"),
            "totalUpvotes": data.get("totalUpvotes", 0),
            "nicknameCount": data.get("nicknameCount", 0),
            "createdAt": to_iso_timestamp(data.get("createdAt")),
        })

    def sort_key(e: Dict[str, Any]) -> Tuple:
        rank = e.get("searchRank")
        return (0 if rank is not None else 1, rank or 999999, e.get("name", ""))

    catalog_entries.sort(key=sort_key)

    db.collection("meta").document("catalog").set({
        "players": catalog_entries,
        "updatedAt": datetime.now(timezone.utc),
        "count": len(catalog_entries),
    })
    print(f"  meta/catalog rebuilt with {len(catalog_entries)} players")


def main() -> None:
    parser = argparse.ArgumentParser(description="Sync NFL roster from Sleeper + ESPN to Firestore")
    parser.add_argument("--limit", type=int, default=DEFAULT_LIMIT,
                        help=f"Number of top players to sync (default: {DEFAULT_LIMIT})")
    parser.add_argument("--refresh", action="store_true",
                        help="Bypass the 24h Sleeper cache and re-download")
    parser.add_argument("--dry-run", action="store_true",
                        help="Print what would be synced without writing")
    args = parser.parse_args()

    dry_run = args.dry_run
    if dry_run:
        print("=" * 60)
        print("  DRY RUN — no data will be written to Firestore")
        print("=" * 60)

    now = datetime.now(timezone.utc)

    # 1. Fetch Sleeper data
    print("\n[1/4] Fetching Sleeper NFL data...")
    sleeper_data = fetch_sleeper_players(use_cache=not args.refresh)
    sleeper_by_id, sleeper_by_name = build_sleeper_index(sleeper_data)

    # 2. Fetch ESPN active rosters
    print("\n[2/4] Fetching ESPN active 32-team rosters...")
    espn_rosters = fetch_espn_rosters()

    # 3. Filter & rank top N
    print("\n[3/4] Filtering and ranking top players...")
    top_players = filter_and_rank_players(sleeper_data, args.limit)

    db = None
    existing_by_sleeper_id: Dict[str, Tuple[str, Dict[str, Any]]] = {}
    existing_by_slug: Dict[str, Dict[str, Any]] = {}
    try:
        db = get_firestore_client()
        for doc in db.collection("players").stream():
            edata = doc.to_dict() or {}
            existing_by_slug[doc.id] = edata
            sid = edata.get("sleeperId")
            if sid:
                existing_by_sleeper_id[str(sid)] = (doc.id, edata)
    except Exception as exc:
        if not dry_run:
            raise
        print(f"  [DRY RUN] Firestore unavailable ({exc}); skipping existing-player sync.")

    print(f"\n  Upserting {len(top_players)} top players...")
    processed_slugs: Set[str] = set()
    for pdata in top_players:
        entry = upsert_player(
            pdata,
            db,
            dry_run,
            now,
            existing_by_sleeper_id=existing_by_sleeper_id,
            existing_by_slug=existing_by_slug,
            espn_rosters=espn_rosters,
        )
        processed_slugs.add(entry["slug"])

    # 4. Sync all remaining existing Firestore players
    remaining_synced = sync_existing_remaining_players(
        existing_by_slug=existing_by_slug,
        processed_slugs=processed_slugs,
        sleeper_by_id=sleeper_by_id,
        sleeper_by_name=sleeper_by_name,
        espn_rosters=espn_rosters,
        db=db,
        dry_run=dry_run,
        now=now,
    )

    # Rebuild catalog
    rebuild_catalog(db, dry_run)

    # Summary
    print("\n" + "=" * 60)
    print("  SYNC SUMMARY")
    print("=" * 60)
    print(f"  Top players synced:       {len(top_players)}")
    print(f"  Existing players synced:  {remaining_synced}")
    if dry_run:
        print("  [DRY RUN] No data was written.")
    else:
        print("  Sync complete!")
    print("=" * 60)


if __name__ == "__main__":
    main()
