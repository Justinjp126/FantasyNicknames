#!/usr/bin/env python3
"""One-time migration from Firebase Realtime Database to Cloud Firestore.

Usage:
    python3 -m pipeline.migrate_rtdb [--dry-run]
    python3 pipeline/migrate_rtdb.py [--dry-run]
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import requests

# Allow running as both `python3 pipeline/migrate_rtdb.py` and `python3 -m pipeline.migrate_rtdb`
if __name__ == "__main__" and __package__ is None:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from pipeline.config import (
    BACKUPS_DIR,
    CACHE_DIR,
    NFL_TEAMS,
    RTDB_URL,
    SLEEPER_TEAM_ABBR_MAP,
    VALID_POSITIONS,
    get_firestore_client,
    get_team_info,
    legacy_team_to_abbr,
)
from pipeline.models import (
    NicknameDoc,
    PlayerDoc,
    make_headshot_key,
    make_nickname_id,
    make_slug,
    normalize_nickname,
    normalize_player_name,
)


# ---------------------------------------------------------------------------
# Sleeper API helpers
# ---------------------------------------------------------------------------

SLEEPER_PLAYERS_URL = "https://api.sleeper.app/v1/players/nfl"
SLEEPER_CACHE_PATH = CACHE_DIR / "sleeper_players.json"


def fetch_sleeper_players(use_cache: bool = True) -> Dict[str, Any]:
    """Fetch the full Sleeper players dict (~100 MB). Caches to disk."""
    if use_cache and SLEEPER_CACHE_PATH.exists():
        age_hours = (time.time() - SLEEPER_CACHE_PATH.stat().st_mtime) / 3600
        if age_hours < 24:
            print(f"  Using cached Sleeper data ({age_hours:.1f}h old)")
            with open(SLEEPER_CACHE_PATH, "r") as f:
                return json.load(f)

    print("  Downloading Sleeper NFL players (this may take a minute)...")
    resp = requests.get(SLEEPER_PLAYERS_URL, timeout=120)
    resp.raise_for_status()
    data = resp.json()
    SLEEPER_CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
    with open(SLEEPER_CACHE_PATH, "w") as f:
        json.dump(data, f)
    print(f"  Cached {len(data)} Sleeper entries")
    return data


def build_sleeper_lookup(sleeper_data: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    """Build lookup by normalized player name -> Sleeper player info.

    Indexes both exact lowercase full name and suffix/punctuation-stripped
    normalized name so names like "A.J. Brown" and "Aaron Jones Sr." match
    legacy RTDB names like "AJ Brown" and "Aaron Jones".
    For duplicate names, prefer the active player on a team, then better search_rank.
    """
    lookup: Dict[str, Dict[str, Any]] = {}

    def _player_priority(p: Dict[str, Any]) -> Tuple[int, int]:
        is_rostered = 0 if (p.get("active") and p.get("team")) else 1
        rank = p.get("search_rank") or 9999999
        return (is_rostered, rank)

    for pid, pdata in sleeper_data.items():
        if not isinstance(pdata, dict):
            continue
        first = pdata.get("first_name", "")
        last = pdata.get("last_name", "")
        if not first or not last:
            continue
        # Only keep NFL skill-position players (not DEF or picks)
        pos = pdata.get("position", "")
        if pos not in VALID_POSITIONS:
            continue
        raw_full = f"{first} {last}".lower().strip()
        norm_full = normalize_player_name(raw_full)
        entry = {**pdata, "_sleeper_id": pid}
        for key in {raw_full, norm_full}:
            if not key:
                continue
            existing = lookup.get(key)
            if existing is not None and _player_priority(entry) >= _player_priority(existing):
                continue
            lookup[key] = entry
    return lookup


# ---------------------------------------------------------------------------
# RTDB download
# ---------------------------------------------------------------------------

def download_rtdb() -> Dict[str, Any]:
    """Download the full RTDB /names snapshot and save a backup."""
    url = f"{RTDB_URL}/names.json"
    print(f"  Downloading RTDB snapshot from {url} ...")
    resp = requests.get(url, timeout=60)
    resp.raise_for_status()
    data = resp.json()

    # Save backup
    backup_path = BACKUPS_DIR / "rtdb_backup.json"
    backup_path.parent.mkdir(parents=True, exist_ok=True)
    with open(backup_path, "w") as f:
        json.dump(data, f, indent=2)
    print(f"  Backup saved to {backup_path} ({len(data)} players)")
    return data


# ---------------------------------------------------------------------------
# Migration logic
# ---------------------------------------------------------------------------

def parse_legacy_nicknames(nicknames_data: Any) -> List[Tuple[str, int]]:
    """Parse legacy nickname data into list of (text, upvotes).

    Legacy format is an array of ["nickname text", upvote_count].
    Sometimes it may be a dict with numeric keys.
    """
    results: List[Tuple[str, int]] = []
    if nicknames_data is None:
        return results

    items: list
    if isinstance(nicknames_data, dict):
        # Dict with numeric string keys
        items = [nicknames_data[k] for k in sorted(nicknames_data.keys(), key=lambda x: int(x) if x.isdigit() else 0)]
    elif isinstance(nicknames_data, list):
        items = nicknames_data
    else:
        return results

    for item in items:
        if item is None:
            continue
        if isinstance(item, list) and len(item) >= 2:
            text = str(item[0]).strip()
            upvotes = int(item[1]) if item[1] is not None else 0
            if text:
                results.append((text, upvotes))
        elif isinstance(item, str) and item.strip():
            results.append((item.strip(), 0))
    return results


def migrate_player(
    display_name: str,
    legacy_data: Dict[str, Any],
    sleeper_lookup: Dict[str, Dict[str, Any]],
    db: Any,
    dry_run: bool,
    now: datetime,
) -> Optional[Dict[str, Any]]:
    """Migrate a single legacy player to Firestore. Returns catalog entry or None."""
    name = legacy_data.get("name", display_name)
    legacy_team = legacy_data.get("team", "")
    legacy_number = legacy_data.get("number")
    position = legacy_data.get("type", "")
    nicknames_raw = legacy_data.get("nicknames")

    slug = make_slug(name)

    # Parse & deduplicate nicknames by deterministic ID (summing upvotes on collision)
    raw_nicknames = parse_legacy_nicknames(nicknames_raw)
    deduped_nicks: Dict[str, Tuple[str, int]] = {}
    for text, uv in raw_nicknames:
        nid = make_nickname_id(text)
        if nid in deduped_nicks:
            existing_text, existing_uv = deduped_nicks[nid]
            deduped_nicks[nid] = (existing_text, existing_uv + uv)
        else:
            deduped_nicks[nid] = (text, uv)

    nicknames = list(deduped_nicks.items())  # List[(nick_id, (text, upvotes))]
    total_upvotes = sum(uv for _, (_, uv) in nicknames)
    nickname_count = len(nicknames)

    # Look up in Sleeper for enrichment (exact lowercase first, then normalized)
    sleeper_match = (
        sleeper_lookup.get(name.lower().strip())
        or sleeper_lookup.get(normalize_player_name(name))
    )
    sleeper_id: Optional[str] = None
    espn_id: Optional[int] = None
    is_active = True
    search_rank: Optional[int] = None
    current_team_abbr = ""
    current_number = legacy_number

    if sleeper_match:
        sleeper_id = str(sleeper_match["_sleeper_id"])
        espn_id = sleeper_match.get("espn_id")
        if isinstance(espn_id, str):
            try:
                espn_id = int(espn_id)
            except (ValueError, TypeError):
                espn_id = None
        # A player is active only if Sleeper says active AND they're on a team
        sleeper_team = sleeper_match.get("team")
        is_active = bool(sleeper_match.get("active", False)) and sleeper_team is not None
        search_rank = sleeper_match.get("search_rank")
        if sleeper_team:
            current_team_abbr = SLEEPER_TEAM_ABBR_MAP.get(sleeper_team, sleeper_team)
        sleeper_number = sleeper_match.get("number")
        if sleeper_number is not None:
            try:
                current_number = int(sleeper_number)
            except (ValueError, TypeError):
                pass
    else:
        # No Sleeper match — likely retired
        is_active = False
        # Try to get team from legacy data
        if legacy_team:
            abbr = legacy_team_to_abbr(legacy_team)
            if abbr:
                current_team_abbr = abbr

    # If no team from Sleeper, fall back to legacy
    if not current_team_abbr and legacy_team:
        abbr = legacy_team_to_abbr(legacy_team)
        if abbr:
            current_team_abbr = abbr

    # Resolve team info
    team_info = get_team_info(current_team_abbr) if current_team_abbr else None
    team_city = team_info.city if team_info else ""
    team_name = team_info.name if team_info else ""
    team_css_class = team_info.css_class if team_info else ""
    logo_key = team_info.logo_key if team_info else ""

    # Parse number
    if current_number is not None:
        try:
            current_number = int(current_number)
        except (ValueError, TypeError):
            current_number = None

    player = PlayerDoc(
        slug=slug,
        sleeperId=sleeper_id,
        espnId=espn_id,
        name=name,
        position=position.upper(),
        teamAbbr=current_team_abbr,
        teamCity=team_city,
        teamName=team_name,
        teamCssClass=team_css_class,
        logoKey=logo_key,
        number=current_number,
        headshotKey=make_headshot_key(slug),
        isActive=is_active,
        searchRank=search_rank,
        totalUpvotes=total_upvotes,
        nicknameCount=nickname_count,
        createdAt=now,
        updatedAt=now,
        lastScrapedAt=None,
    )

    status = "ACTIVE" if is_active else "INACTIVE"
    sleeper_str = f"sleeper={sleeper_id}" if sleeper_id else "no-sleeper"
    print(f"  [{status}] {name} ({position}) -> {slug}  "
          f"team={current_team_abbr or '???'}  {sleeper_str}  "
          f"nicknames={nickname_count}  upvotes={total_upvotes}")

    if not dry_run:
        # Write player document + nickname subcollection in batches (idempotent via merge=True)
        player_ref = db.collection("players").document(slug)
        batch = db.batch()
        batch.set(player_ref, player.to_firestore(), merge=True)
        ops = 1

        for nick_id, (text, upvotes) in nicknames:
            nick_doc = NicknameDoc(
                id=nick_id,
                text=text,
                normalizedText=normalize_nickname(text),
                upvotes=upvotes,
                source="legacy_rtdb",
                sourceUrl=None,
                createdAt=now,
            )
            nick_ref = player_ref.collection("nicknames").document(nick_id)
            batch.set(nick_ref, nick_doc.to_firestore(), merge=True)
            ops += 1
            if ops >= 400:
                batch.commit()
                batch = db.batch()
                ops = 0

        if ops > 0:
            batch.commit()

    return player.to_catalog_entry()


def build_catalog(catalog_entries: List[Dict[str, Any]], db: Any, dry_run: bool) -> None:
    """Build and write the meta/catalog document."""
    # Sort by searchRank (None last), then by name
    def sort_key(entry: Dict[str, Any]) -> Tuple:
        rank = entry.get("searchRank")
        return (0 if rank is not None else 1, rank or 999999, entry.get("name", ""))

    catalog_entries.sort(key=sort_key)

    print(f"\n  Building meta/catalog with {len(catalog_entries)} players")
    if not dry_run:
        db.collection("meta").document("catalog").set({
            "players": catalog_entries,
            "updatedAt": datetime.now(timezone.utc),
            "count": len(catalog_entries),
        })
        print("  meta/catalog written.")
    else:
        print("  [DRY RUN] Would write meta/catalog")


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main() -> None:
    parser = argparse.ArgumentParser(description="Migrate RTDB players to Firestore")
    parser.add_argument("--dry-run", action="store_true", help="Print migration plan without writing")
    args = parser.parse_args()

    dry_run = args.dry_run
    if dry_run:
        print("=" * 60)
        print("  DRY RUN — no data will be written to Firestore")
        print("=" * 60)

    now = datetime.now(timezone.utc)

    # 1. Download RTDB snapshot
    print("\n[1/4] Downloading RTDB snapshot...")
    rtdb_data = download_rtdb()
    print(f"  Found {len(rtdb_data)} players in RTDB")

    # 2. Fetch Sleeper data for enrichment
    print("\n[2/4] Fetching Sleeper NFL data...")
    sleeper_raw = fetch_sleeper_players(use_cache=True)
    sleeper_lookup = build_sleeper_lookup(sleeper_raw)
    print(f"  Built lookup with {len(sleeper_lookup)} NFL player names")

    # 3. Migrate each player
    print(f"\n[3/4] Migrating {len(rtdb_data)} players...")
    db = None
    if not dry_run:
        db = get_firestore_client()

    catalog_entries: List[Dict[str, Any]] = []
    active_count = 0
    inactive_count = 0
    total_nicknames = 0
    total_upvotes = 0

    for display_name in sorted(rtdb_data.keys()):
        player_data = rtdb_data[display_name]
        if not isinstance(player_data, dict):
            print(f"  SKIP {display_name}: unexpected data type {type(player_data)}")
            continue

        entry = migrate_player(display_name, player_data, sleeper_lookup, db, dry_run, now)
        if entry:
            catalog_entries.append(entry)
            if entry.get("isActive"):
                active_count += 1
            else:
                inactive_count += 1
            total_nicknames += entry.get("nicknameCount", 0)
            total_upvotes += entry.get("totalUpvotes", 0)

    # 4. Build catalog
    print("\n[4/4] Building catalog...")
    build_catalog(catalog_entries, db, dry_run)

    # Summary
    print("\n" + "=" * 60)
    print("  MIGRATION SUMMARY")
    print("=" * 60)
    print(f"  Total players:    {len(catalog_entries)}")
    print(f"  Active:           {active_count}")
    print(f"  Inactive/Retired: {inactive_count}")
    print(f"  Total nicknames:  {total_nicknames}")
    print(f"  Total upvotes:    {total_upvotes}")
    if dry_run:
        print("\n  [DRY RUN] No data was written to Firestore.")
    else:
        print("\n  Migration complete! Data written to Firestore.")
    print("=" * 60)


if __name__ == "__main__":
    main()
