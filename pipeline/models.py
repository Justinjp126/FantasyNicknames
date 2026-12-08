"""Pydantic models and helper functions for FantasyNicknames pipeline."""
from __future__ import annotations

import hashlib
import re
import unicodedata
from datetime import datetime, timezone
from typing import List, Optional

from pydantic import BaseModel, Field


# ---------------------------------------------------------------------------
# Helper functions
# ---------------------------------------------------------------------------

def make_slug(name: str) -> str:
    """Generate a URL-safe slug from a player name.

    Examples:
        "Patrick Mahomes"       -> "patrick-mahomes"
        "Ja'Marr Chase"        -> "jamarr-chase"
        "Clyde Edwards-Helaire"-> "clyde-edwards-helaire"
        "D.K. Metcalf"         -> "dk-metcalf"
        "A.J. Brown"           -> "aj-brown"
    """
    s = name.lower().strip()
    # Remove apostrophes and periods (don't replace with hyphen)
    s = s.replace("'", "").replace("'", "").replace(".", "")
    # Replace non-alphanumeric characters (except hyphen) with hyphen
    s = re.sub(r"[^a-z0-9\-]", "-", s)
    # Collapse multiple hyphens
    s = re.sub(r"-+", "-", s)
    # Strip leading/trailing hyphens
    s = s.strip("-")
    return s


def normalize_nickname(text: str) -> str:
    """Normalize a nickname for deduplication.

    Lowercases, strips whitespace and punctuation, normalizes unicode.
    """
    s = text.lower().strip()
    # Normalize unicode
    s = unicodedata.normalize("NFKD", s)
    # Remove punctuation (keep alphanumeric and spaces)
    s = re.sub(r"[^\w\s]", "", s)
    # Collapse whitespace
    s = re.sub(r"\s+", " ", s).strip()
    return s


def make_nickname_id(text: str) -> str:
    """Generate a deterministic ID for a nickname from its normalized text.

    Returns first 12 chars of sha256 hex digest.
    """
    normalized = normalize_nickname(text)
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:12]


def make_headshot_key(slug: str) -> str:
    """Return the headshot key for a player slug.

    New convention: just use the slug directly, replacing legacy
    <firstInitial>_<lastName> format.
    """
    return slug


_NAME_SUFFIX_RE = re.compile(r"\b(jr|sr|ii|iii|iv|v)\.?$", re.IGNORECASE)


def normalize_player_name(name: str) -> str:
    """Normalize a player's display name for fuzzy cross-source matching.

    Strips periods, apostrophes, hyphens, and generational suffixes (Jr., Sr., II, III, IV).

    Examples:
        "A.J. Brown"        -> "aj brown"
        "Aaron Jones Sr."   -> "aaron jones"
        "T.J. Hockenson"    -> "tj hockenson"
        "Ja'Marr Chase"     -> "jamarr chase"
    """
    s = unicodedata.normalize("NFKD", name).lower().strip()
    s = s.replace(".", "").replace("'", "").replace("\u2019", "")
    s = re.sub(r"[^a-z0-9\s]", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    s = _NAME_SUFFIX_RE.sub("", s).strip()
    return s


def to_iso_timestamp(value: object) -> Optional[str]:
    """Convert a datetime, Firestore Timestamp, epoch ms, or string to ISO-8601 UTC string."""
    if value is None:
        return None
    if isinstance(value, str):
        return value
    if isinstance(value, datetime):
        dt = value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc).isoformat()
    if hasattr(value, "isoformat"):
        try:
            return value.isoformat()
        except Exception:
            pass
    if isinstance(value, (int, float)):
        secs = value / 1000.0 if value > 1e12 else float(value)
        return datetime.fromtimestamp(secs, tz=timezone.utc).isoformat()
    return str(value)


# ---------------------------------------------------------------------------
# Pydantic models
# ---------------------------------------------------------------------------

class NicknameDoc(BaseModel):
    """Firestore document model for a nickname in players/{slug}/nicknames/{id}."""
    id: str
    text: str
    normalized_text: str = Field(alias="normalizedText", default="")
    upvotes: int = 0
    source: str = "legacy_rtdb"
    source_url: Optional[str] = Field(alias="sourceUrl", default=None)
    created_at: datetime = Field(alias="createdAt", default_factory=lambda: datetime.now(timezone.utc))

    class Config:
        populate_by_name = True
        # Allow both snake_case and camelCase field access
        # Serialize using alias (camelCase) for Firestore
        by_alias = True

    def to_firestore(self) -> dict:
        """Return dict suitable for Firestore document."""
        return {
            "id": self.id,
            "text": self.text,
            "normalizedText": self.normalized_text,
            "upvotes": self.upvotes,
            "source": self.source,
            "sourceUrl": self.source_url,
            "createdAt": self.created_at,
        }


class PlayerDoc(BaseModel):
    """Firestore document model for players/{slug}."""
    slug: str
    sleeper_id: Optional[str] = Field(alias="sleeperId", default=None)
    espn_id: Optional[int] = Field(alias="espnId", default=None)
    name: str
    position: str  # QB, RB, WR, TE
    team_abbr: str = Field(alias="teamAbbr", default="")
    team_city: str = Field(alias="teamCity", default="")
    team_name: str = Field(alias="teamName", default="")
    team_css_class: str = Field(alias="teamCssClass", default="")
    logo_key: str = Field(alias="logoKey", default="")
    number: Optional[int] = None
    headshot_key: str = Field(alias="headshotKey", default="")
    is_active: bool = Field(alias="isActive", default=True)
    roster_status: Optional[str] = Field(alias="rosterStatus", default=None)
    search_rank: Optional[int] = Field(alias="searchRank", default=None)
    total_upvotes: int = Field(alias="totalUpvotes", default=0)
    nickname_count: int = Field(alias="nicknameCount", default=0)
    created_at: datetime = Field(alias="createdAt", default_factory=lambda: datetime.now(timezone.utc))
    updated_at: datetime = Field(alias="updatedAt", default_factory=lambda: datetime.now(timezone.utc))
    last_scraped_at: Optional[datetime] = Field(alias="lastScrapedAt", default=None)

    class Config:
        populate_by_name = True
        by_alias = True

    def to_firestore(self) -> dict:
        """Return dict suitable for Firestore document."""
        return {
            "slug": self.slug,
            "sleeperId": self.sleeper_id,
            "espnId": self.espn_id,
            "name": self.name,
            "position": self.position,
            "teamAbbr": self.team_abbr,
            "teamCity": self.team_city,
            "teamName": self.team_name,
            "teamCssClass": self.team_css_class,
            "logoKey": self.logo_key,
            "number": self.number,
            "headshotKey": self.headshot_key,
            "isActive": self.is_active,
            "rosterStatus": self.roster_status,
            "searchRank": self.search_rank,
            "totalUpvotes": self.total_upvotes,
            "nicknameCount": self.nickname_count,
            "createdAt": self.created_at,
            "updatedAt": self.updated_at,
            "lastScrapedAt": self.last_scraped_at,
        }

    def to_catalog_entry(self) -> dict:
        """Return lightweight dict for the meta/catalog players array."""
        return {
            "slug": self.slug,
            "name": self.name,
            "position": self.position,
            "teamAbbr": self.team_abbr,
            "teamCity": self.team_city,
            "teamName": self.team_name,
            "teamCssClass": self.team_css_class,
            "logoKey": self.logo_key,
            "number": self.number,
            "headshotKey": self.headshot_key,
            "isActive": self.is_active,
            "rosterStatus": self.roster_status,
            "searchRank": self.search_rank,
            "totalUpvotes": self.total_upvotes,
            "nicknameCount": self.nickname_count,
            "createdAt": to_iso_timestamp(self.created_at),
        }
