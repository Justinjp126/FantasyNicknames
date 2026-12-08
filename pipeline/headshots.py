#!/usr/bin/env python3
"""Automated headshot download & resize for FantasyNicknames.

Usage:
    python3 -m pipeline.headshots [--force] [--player <slug>] [--dry-run]
    python3 pipeline/headshots.py [--force] [--player <slug>] [--dry-run]
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any, Optional

import requests
from PIL import Image

if __name__ == "__main__" and __package__ is None:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from pipeline.config import (
    PROJECT_ROOT,
    get_firestore_client,
)

# Output directory for headshots
HEADSHOTS_DIR = PROJECT_ROOT / "fantasy-nicknames" / "public" / "playerHeadshots"

# Target canvas size
CANVAS_WIDTH = 450
CANVAS_HEIGHT = 327

ESPN_HEADSHOT_URL = "https://a.espncdn.com/i/headshots/nfl/players/full/{espn_id}.png"
SLEEPER_HEADSHOT_URL = "https://sleepercdn.com/content/nfl/players/thumb/{sleeper_id}.jpg"


def download_image(url: str, timeout: int = 30) -> Optional[bytes]:
    """Download an image, returning bytes or None on failure."""
    try:
        resp = requests.get(url, timeout=timeout)
        if resp.status_code == 200 and len(resp.content) > 1000:
            return resp.content
    except requests.RequestException:
        pass
    return None


def resize_to_canvas(img_bytes: bytes) -> Image.Image:
    """Resize image to fit in CANVAS_WIDTH x CANVAS_HEIGHT, bottom-aligned on transparent canvas.

    Maintains aspect ratio, uses LANCZOS resampling.
    """
    from io import BytesIO

    img = Image.open(BytesIO(img_bytes))
    img = img.convert("RGBA")

    # Calculate scaling to fit within canvas
    orig_w, orig_h = img.size
    scale = min(CANVAS_WIDTH / orig_w, CANVAS_HEIGHT / orig_h)
    new_w = int(orig_w * scale)
    new_h = int(orig_h * scale)

    img = img.resize((new_w, new_h), Image.LANCZOS)

    # Create transparent canvas
    canvas = Image.new("RGBA", (CANVAS_WIDTH, CANVAS_HEIGHT), (0, 0, 0, 0))

    # Bottom-align, center horizontally
    x_offset = (CANVAS_WIDTH - new_w) // 2
    y_offset = CANVAS_HEIGHT - new_h  # bottom-aligned

    canvas.paste(img, (x_offset, y_offset), img)
    return canvas


def should_refresh_headshot(
    png_path: Path,
    webp_path: Path,
    force: bool,
    team_abbr: Optional[str] = None,
    headshot_team_abbr: Optional[str] = None,
    needs_headshot_refresh: bool = False,
) -> bool:
    """Return True if the headshot should be downloaded and resized."""
    if force:
        return True
    if needs_headshot_refresh:
        return True
    if headshot_team_abbr and team_abbr and headshot_team_abbr != team_abbr:
        return True
    if not png_path.exists() or not webp_path.exists():
        return True
    return False


def process_player(
    slug: str,
    espn_id: Optional[int],
    sleeper_id: Optional[str],
    force: bool,
    dry_run: bool,
    db: Any = None,
    team_abbr: Optional[str] = None,
    headshot_team_abbr: Optional[str] = None,
    needs_headshot_refresh: bool = False,
    headshots_dir: Path = HEADSHOTS_DIR,
) -> bool:
    """Download and resize headshot for a single player. Returns True on success."""
    png_path = headshots_dir / f"{slug}.png"
    webp_path = headshots_dir / f"{slug}.webp"

    needs_download = should_refresh_headshot(
        png_path=png_path,
        webp_path=webp_path,
        force=force,
        team_abbr=team_abbr,
        headshot_team_abbr=headshot_team_abbr,
        needs_headshot_refresh=needs_headshot_refresh,
    )

    if not needs_download:
        # Backfill headshotTeamAbbr when existing files match on disk
        if not dry_run and db is not None and not headshot_team_abbr and team_abbr:
            db.collection("players").document(slug).set(
                {
                    "headshotTeamAbbr": team_abbr,
                    "needsHeadshotRefresh": False,
                },
                merge=True,
            )
        print(f"  SKIP {slug}: already exists")
        return True

    if dry_run:
        sources = []
        if espn_id:
            sources.append(f"ESPN ({espn_id})")
        if sleeper_id:
            sources.append(f"Sleeper ({sleeper_id})")
        reason = "refresh" if (needs_headshot_refresh or (headshot_team_abbr and team_abbr and headshot_team_abbr != team_abbr)) else "new/force"
        print(f"  [DRY RUN] Would download {slug} ({reason}) from: {', '.join(sources) or 'no source'}")
        return True

    # Try ESPN first
    img_bytes: Optional[bytes] = None
    source = ""

    if espn_id:
        url = ESPN_HEADSHOT_URL.format(espn_id=espn_id)
        img_bytes = download_image(url)
        if img_bytes:
            source = "ESPN"

    # Fall back to Sleeper
    if img_bytes is None and sleeper_id:
        url = SLEEPER_HEADSHOT_URL.format(sleeper_id=sleeper_id)
        img_bytes = download_image(url)
        if img_bytes:
            source = "Sleeper"

    if img_bytes is None:
        print(f"  FAIL {slug}: no image available (espn={espn_id}, sleeper={sleeper_id})")
        return False

    # Resize and save
    canvas = resize_to_canvas(img_bytes)

    headshots_dir.mkdir(parents=True, exist_ok=True)
    canvas.save(str(png_path), "PNG")
    canvas.save(str(webp_path), "WEBP", quality=85)

    if db is not None:
        db.collection("players").document(slug).set(
            {
                "headshotTeamAbbr": team_abbr or "",
                "needsHeadshotRefresh": False,
            },
            merge=True,
        )

    print(f"  OK   {slug}: {source} -> {png_path.name} + {webp_path.name}")
    return True


def main() -> None:
    parser = argparse.ArgumentParser(description="Download and resize player headshots")
    parser.add_argument("--force", action="store_true",
                        help="Re-download even if file already exists")
    parser.add_argument("--player", type=str, default=None,
                        help="Process only this player slug")
    parser.add_argument("--dry-run", action="store_true",
                        help="Print what would be downloaded without doing it")
    args = parser.parse_args()

    dry_run = args.dry_run
    if dry_run:
        print("=" * 60)
        print("  DRY RUN — no files will be downloaded or created")
        print("=" * 60)

    db = get_firestore_client()

    if args.player:
        # Single player mode
        doc = db.collection("players").document(args.player).get()
        if not doc.exists:
            print(f"Player '{args.player}' not found in Firestore")
            sys.exit(1)
        data = doc.to_dict() or {}
        process_player(
            slug=args.player,
            espn_id=data.get("espnId"),
            sleeper_id=data.get("sleeperId"),
            force=args.force,
            dry_run=dry_run,
            db=db,
            team_abbr=data.get("teamAbbr"),
            headshot_team_abbr=data.get("headshotTeamAbbr"),
            needs_headshot_refresh=bool(data.get("needsHeadshotRefresh", False)),
        )
    else:
        # All players with an espnId or sleeperId
        print("Fetching players from Firestore...")
        players = db.collection("players").stream()
        success = 0
        fail = 0
        total = 0

        for doc in players:
            data = doc.to_dict() or {}
            espn_id = data.get("espnId")
            sleeper_id = data.get("sleeperId")

            if not espn_id and not sleeper_id:
                continue

            total += 1
            result = process_player(
                slug=doc.id,
                espn_id=espn_id,
                sleeper_id=sleeper_id,
                force=args.force,
                dry_run=dry_run,
                db=db,
                team_abbr=data.get("teamAbbr"),
                headshot_team_abbr=data.get("headshotTeamAbbr"),
                needs_headshot_refresh=bool(data.get("needsHeadshotRefresh", False)),
            )
            if result:
                success += 1
            else:
                fail += 1

        print(f"\n  Processed: {total}  Success: {success}  Failed: {fail}")


if __name__ == "__main__":
    main()
