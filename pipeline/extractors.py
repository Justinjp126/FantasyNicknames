"""Deterministic, fault-tolerant HTML and JSON nickname extractors.

Supports:
- Reddit public JSON (r/fantasyfootball, r/DynastyFF threads & comments)
- Sportskeeda
- CheatSheetWarRoom
- FlurrySports
- FanDuel / TheDuel
- Generic HTML fallback

Every extractor returns a ``(nicknames, confidence)`` tuple where ``confidence``
is a float in ``[0.0, 1.0]``. Low confidence signals ``scrape_nicknames.py`` to
invoke the LLM extraction-only fallback.
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Sequence, Tuple
from urllib.parse import urlparse

from bs4 import BeautifulSoup, Tag

from pipeline.models import normalize_nickname, normalize_player_name

# ---------------------------------------------------------------------------
# Candidate cleaning & filtering
# ---------------------------------------------------------------------------

_LEADING_LIST_RE = re.compile(
    r"^\s*(?:(?:#?\d{1,3})\s*[\.\)\:\-–—]\s*|[•\-\*\u2022\u2023\u25e6\u2043>→]+\s*)"
)
_URL_RE = re.compile(r"https?://|www\.", re.IGNORECASE)
_HTML_TAG_RE = re.compile(r"<[^>]+>")
_EMOJI_ONLY_RE = re.compile(r"^[\W_]+$")

# Obvious non-nickname boilerplate phrases found in web articles & comments
_BOILERPLATE_SUBSTRINGS = (
    "fantasy football team names",
    "best team names",
    "funny team names",
    "table of contents",
    "read more",
    "click here",
    "subscribe",
    "newsletter",
    "privacy policy",
    "terms of service",
    "cookie policy",
    "advertisement",
    "sponsored",
    "share this",
    "follow us",
    "related:",
    "also read",
    "check out",
    "sign up",
    "login",
    "log in",
    "copyright",
    "all rights reserved",
    "updated:",
    "published:",
    "by ",
    "author:",
    "nfl draft",
    "dynasty rankings",
    "waiver wire",
    "start/sit",
    "trade value",
    "imgur.com",
    "reddit.com",
)

# Conversational Reddit starters that indicate commentary, not a nickname
_CHATTER_PREFIXES = (
    "i ",
    "i'm ",
    "i’ve ",
    "i've ",
    "my ",
    "we ",
    "you ",
    "he ",
    "she ",
    "they ",
    "this ",
    "that ",
    "anyone ",
    "does ",
    "can ",
    "what ",
    "why ",
    "how ",
    "where ",
    "when ",
    "who ",
    "lol",
    "lmao",
    "haha",
    "thank",
    "thanks",
    "edit:",
    "eta:",
    "source:",
    "honestly",
    "personally",
    "actually",
    "probably",
    "definitely",
    "maybe ",
    "sorry",
    "please ",
    "good luck",
    "nice ",
    "great ",
    "love ",
    "hate ",
    "agree",
    "disagree",
)

MAX_NICKNAME_CHARS = 65
MIN_NICKNAME_CHARS = 3
MAX_NICKNAME_WORDS = 8


def clean_nickname_candidate(
    raw: str,
    player_name: Optional[str] = None,
) -> Optional[str]:
    """Clean a raw candidate string and reject non-nicknames.

    Returns the cleaned nickname string, or None if rejected.
    """
    if not raw or not isinstance(raw, str):
        return None

    text = _HTML_TAG_RE.sub(" ", raw)
    text = text.replace("\u00a0", " ").strip()

    # Strip leading list markers (e.g., "1. ", "2) ", "- ", "• ")
    text = _LEADING_LIST_RE.sub("", text).strip()

    # Strip symmetric outer quotes
    if len(text) >= 2 and (
        (text[0] == '"' and text[-1] == '"')
        or (text[0] == "'" and text[-1] == "'")
        or (text[0] == "\u201c" and text[-1] == "\u201d")
        or (text[0] == "\u2018" and text[-1] == "\u2019")
    ):
        text = text[1:-1].strip()

    # Collapse internal whitespace
    text = re.sub(r"\s+", " ", text).strip()

    # Strip trailing dash commentary if very long? Only strip trailing bare punctuation
    text = text.rstrip(";:").strip()

    if len(text) < MIN_NICKNAME_CHARS or len(text) > MAX_NICKNAME_CHARS:
        return None

    if _EMOJI_ONLY_RE.match(text):
        return None

    if _URL_RE.search(text):
        return None

    words = text.split()
    if len(words) > MAX_NICKNAME_WORDS:
        return None

    lower = text.lower()
    for bad in _BOILERPLATE_SUBSTRINGS:
        if bad in lower:
            return None

    # Reject questions (usually Reddit asking for team names)
    if text.endswith("?") and len(words) >= 4:
        return None

    # Reject if it's literally just the player's own name
    if player_name:
        if normalize_player_name(text) == normalize_player_name(player_name):
            return None

    return text


def dedupe_nicknames(candidates: Sequence[str]) -> List[str]:
    """Deduplicate nicknames by normalized text, preserving first-seen order."""
    seen = set()
    out: List[str] = []
    for item in candidates:
        norm = normalize_nickname(item)
        if not norm or norm in seen:
            continue
        seen.add(norm)
        out.append(item)
    return out


# ---------------------------------------------------------------------------
# HTML utilities
# ---------------------------------------------------------------------------

def _make_soup(html: str) -> BeautifulSoup:
    try:
        return BeautifulSoup(html, "lxml")
    except Exception:
        return BeautifulSoup(html, "html.parser")


def html_to_clean_text(html: str, max_chars: int = 24000) -> str:
    """Convert raw HTML into clean plain text suitable for LLM extraction."""
    soup = _make_soup(html)
    for tag in soup(["script", "style", "noscript", "svg", "nav", "footer", "aside", "form", "iframe"]):
        tag.decompose()
    lines = [line.strip() for line in soup.get_text("\n").splitlines()]
    cleaned = "\n".join(line for line in lines if line)
    return cleaned[:max_chars]


def _player_match_tokens(player_name: str) -> List[str]:
    """Return lowercase tokens (last name, full normalized name) to locate player sections."""
    norm = normalize_player_name(player_name)
    parts = [p for p in norm.split() if len(p) >= 2]
    tokens = [norm] if norm else []
    if parts:
        # Last name is the strongest section anchor
        tokens.append(parts[-1])
        if len(parts) >= 2 and len(parts[0]) >= 3:
            tokens.append(parts[0])
    return tokens


def _heading_matches_player(heading_text: str, player_name: str) -> bool:
    """Check whether a section heading refers to the target player."""
    h_norm = normalize_player_name(heading_text)
    p_norm = normalize_player_name(player_name)
    if not h_norm or not p_norm:
        return False
    if p_norm in h_norm:
        return True
    parts = p_norm.split()
    if len(parts) >= 2 and parts[-1] in h_norm.split() and parts[0] in h_norm.split():
        return True
    return False


def _extract_list_items_after_heading(heading: Tag, player_name: str) -> List[str]:
    """Collect list items / short bullet paragraphs immediately following a player heading."""
    results: List[str] = []
    heading_level = int(heading.name[1]) if heading.name and len(heading.name) == 2 and heading.name[1].isdigit() else 3

    for sib in heading.find_next_siblings():
        if not isinstance(sib, Tag):
            continue
        # Stop at next heading of same or higher level, or at an unrelated subheading
        # once we have already collected list items for this player section.
        if sib.name in ("h1", "h2", "h3", "h4"):
            sib_level = int(sib.name[1])
            if sib_level <= heading_level:
                break
            sib_text = sib.get_text(" ", strip=True)
            if results and not _heading_matches_player(sib_text, player_name):
                break
        if sib.name in ("ul", "ol"):
            for li in sib.find_all("li"):
                # Prefer direct text, splitting on " - " explanations only if long
                raw = li.get_text(" ", strip=True)
                cand = _split_explanation_and_clean(raw, player_name)
                if cand:
                    results.append(cand)
        elif sib.name == "p":
            raw = sib.get_text(" ", strip=True)
            # Check for multi-line bulleted paragraphs
            if "\n" in sib.get_text():
                for line in sib.get_text("\n").splitlines():
                    cand = _split_explanation_and_clean(line, player_name)
                    if cand:
                        results.append(cand)
            elif _LEADING_LIST_RE.match(raw):
                cand = _split_explanation_and_clean(raw, player_name)
                if cand:
                    results.append(cand)
            # Check for bolded list items inside paragraphs
            elif sib.find(["strong", "b"]) and len(raw) < 120:
                strong_txt = sib.find(["strong", "b"]).get_text(" ", strip=True)
                cand = clean_nickname_candidate(strong_txt, player_name)
                if cand:
                    results.append(cand)
        elif sib.name == "div":
            # Some sites wrap the list in a div
            for li in sib.find_all("li"):
                cand = _split_explanation_and_clean(li.get_text(" ", strip=True), player_name)
                if cand:
                    results.append(cand)
    return results


def _split_explanation_and_clean(raw: str, player_name: Optional[str]) -> Optional[str]:
    """Handle 'Nickname - brief explanation' list items safely."""
    text = raw.strip()
    # If there's an em-dash or spaced hyphen followed by a long explanation, take the left part
    for sep in (" — ", " – ", " - ", ": "):
        if sep in text:
            left, right = text.split(sep, 1)
            left_clean = clean_nickname_candidate(left, player_name)
            if left_clean and len(right.split()) >= 5:
                return left_clean
    return clean_nickname_candidate(text, player_name)


def _extract_article_lists(
    soup: BeautifulSoup,
    player_name: str,
    container_selectors: Sequence[str],
    base_confidence: float,
) -> Tuple[List[str], float]:
    """Shared deterministic extractor for fantasy sports listicle articles.

    Strategy:
    1. Locate main article container (falls back to full soup).
    2. First check if the article has a heading specifically for ``player_name``
       (multi-player roundup article) and extract only that section's items.
    3. Otherwise, if the article title/H1 is dedicated to ``player_name``,
       extract all ``<ul>/<ol>`` items and numbered headings/paragraphs inside the
       article body.
    """
    container: Tag = soup
    for sel in container_selectors:
        found = soup.select_one(sel)
        if found is not None:
            container = found
            break

    # Remove obvious non-content elements inside the container
    for noise in container.select("nav, footer, aside, .related-posts, .advertisement, .ad, script, style"):
        noise.decompose()

    # Check if this is a multi-player roundup with a dedicated sub-heading for our player
    h1_text = ""
    h1 = soup.find("h1")
    if h1:
        h1_text = h1.get_text(" ", strip=True)
    is_dedicated_article = _heading_matches_player(h1_text, player_name)

    section_hits: List[str] = []
    for heading in container.find_all(["h2", "h3", "h4"]):
        if _heading_matches_player(heading.get_text(" ", strip=True), player_name):
            section_hits.extend(_extract_list_items_after_heading(heading, player_name))

    if section_hits:
        deduped = dedupe_nicknames(section_hits)
        conf = min(0.95, base_confidence + (0.05 if len(deduped) >= 3 else 0.0))
        return deduped, conf

    # If the entire article is dedicated to this player, pull clean list items
    # while skipping unrelated sub-sections (e.g., team-wide or generic roundups).
    if is_dedicated_article:
        p_parts = normalize_player_name(player_name).split()
        last_name = p_parts[-1] if p_parts and len(p_parts[-1]) >= 3 else ""

        def _heading_is_relevant_for_dedicated(heading_tag: Optional[Tag]) -> bool:
            if heading_tag is None or heading_tag.name == "h1":
                return True
            h_text = heading_tag.get_text(" ", strip=True)
            if _heading_matches_player(h_text, player_name):
                return True
            if last_name and last_name in normalize_player_name(h_text).split():
                return True
            return False

        items: List[str] = []
        for ul_or_ol in container.find_all(["ul", "ol"]):
            prev_heading = ul_or_ol.find_previous(["h1", "h2", "h3", "h4"])
            if not _heading_is_relevant_for_dedicated(prev_heading):
                continue
            # Skip tiny nav-like lists with links only
            lis = ul_or_ol.find_all("li", recursive=False)
            if not lis:
                continue
            link_only_count = sum(
                1 for li in lis if li.find("a") and li.find("a").get_text(strip=True) == li.get_text(strip=True)
            )
            if link_only_count == len(lis) and len(lis) > 2:
                continue
            for li in lis:
                cand = _split_explanation_and_clean(li.get_text(" ", strip=True), player_name)
                if cand:
                    items.append(cand)

        # Also catch numbered H2/H3/P listicles (e.g. "1. Mahomes Alone")
        if len(items) < 3:
            for tag in container.find_all(["h2", "h3", "h4", "p"]):
                if tag.name == "p":
                    prev_heading = tag.find_previous(["h1", "h2", "h3", "h4"])
                    if not _heading_is_relevant_for_dedicated(prev_heading):
                        continue
                raw = tag.get_text(" ", strip=True)
                if _LEADING_LIST_RE.match(raw):
                    cand = _split_explanation_and_clean(raw, player_name)
                    if cand:
                        items.append(cand)

        deduped = dedupe_nicknames(items)
        if deduped:
            conf = base_confidence if len(deduped) >= 3 else max(0.5, base_confidence - 0.15)
            return deduped, conf

    return [], 0.1


# ---------------------------------------------------------------------------
# Site-specific extractors
# ---------------------------------------------------------------------------

def extract_from_sportskeeda(html: str, player_name: str) -> Tuple[List[str], float]:
    """Extract nicknames from a Sportskeeda fantasy football article."""
    soup = _make_soup(html)
    return _extract_article_lists(
        soup,
        player_name,
        container_selectors=(
            "article .article-content",
            ".keeda_widget_article_content",
            "#article-content",
            "article",
            "main",
        ),
        base_confidence=0.82,
    )


def extract_from_cheatsheetwarroom(html: str, player_name: str) -> Tuple[List[str], float]:
    """Extract nicknames from CheatSheetWarRoom fantasy team name pages."""
    soup = _make_soup(html)
    # CheatSheetWarRoom also uses tables / specific list classes
    table_hits: List[str] = []
    for table in soup.select("table"):
        for row in table.select("tr"):
            cells = [c.get_text(" ", strip=True) for c in row.select("td")]
            if not cells:
                continue
            # Single-column team name table or 2-column (player, team name) table
            if len(cells) == 1:
                cand = clean_nickname_candidate(cells[0], player_name)
                if cand:
                    table_hits.append(cand)
            elif len(cells) >= 2 and _heading_matches_player(cells[0], player_name):
                cand = clean_nickname_candidate(cells[1], player_name)
                if cand:
                    table_hits.append(cand)

    list_hits, list_conf = _extract_article_lists(
        soup,
        player_name,
        container_selectors=(
            ".team-names-list",
            ".entry-content",
            ".post-content",
            "article",
            "main",
        ),
        base_confidence=0.85,
    )

    combined = dedupe_nicknames(list_hits + table_hits)
    if combined:
        conf = max(list_conf, 0.85 if len(table_hits) >= 2 else 0.75)
        return combined, min(0.95, conf)
    return [], 0.1


_PAREN_PLAYER_RE = re.compile(r"^(.+?)\s*\(\s*([^()]{3,45})\s*\)\s*$")

# Surnames that are common English words or shared by multiple prominent NFL players,
# so flat roundup matching requires full-name or explicit "(Player Name)" attribution.
_AMBIGUOUS_ROUNDUP_SURNAMES = frozenset({
    "adams", "allen", "baker", "barner", "brown", "burden", "chase", "clark",
    "coleman", "conner", "cook", "cooper", "cousins", "daniels", "davis",
    "diggs", "downs", "evans", "fields", "flowers", "ford", "gadsden",
    "gainwell", "green", "hall", "hampton", "harris", "henry", "higgins",
    "hill", "hunt", "hunter", "irving", "jackson", "james", "jefferson",
    "johnson", "jones", "king", "kupp", "lamb", "lazard", "lemon", "lewis",
    "lloyd", "london", "love", "marks", "mason", "meyers", "miller",
    "mitchell", "moore", "murray", "pickens", "pierce", "pitts", "pollard",
    "price", "reed", "rice", "robinson", "rodgers", "samuel", "scott",
    "smith", "spears", "strange", "swift", "taylor", "thomas", "tracy",
    "waddle", "walker", "waller", "ward", "warren", "washington", "watson",
    "white", "williams", "wilson", "woods", "worthy", "wright", "young",
})


def _extract_roundup_matches(soup: BeautifulSoup, player_name: str) -> List[str]:
    """Extract player-specific nicknames from multi-player 2026 roundup articles.

    Supports two common roundup formats:
    1. Explicit attribution: ``Nickname (Player Name)`` inside ``<li>`` or ``<p>`` lines.
    2. Flat listicles (``<ol>/<ul>/<li>`` or multi-line ``<p>``): lines mentioning the
       player's full normalized name or an unambiguous surname (>= 4 chars).
    """
    p_norm = normalize_player_name(player_name)
    if not p_norm:
        return []
    parts = p_norm.split()
    last_name = parts[-1] if parts else ""
    first_name = parts[0] if len(parts) >= 2 else ""

    # Distinctive token for flat roundup lines (avoid common English words / shared surnames)
    unique_surname = (
        last_name
        if len(last_name) >= 4 and last_name not in _AMBIGUOUS_ROUNDUP_SURNAMES
        else ""
    )
    unique_first = (
        first_name
        if len(first_name) >= 4 and first_name not in {
            "aaron", "alvin", "amari", "austin", "baker", "blake", "breece",
            "brian", "brock", "bryce", "caleb", "chris", "christian", "clyde",
            "cooper", "dak", "dalton", "dalvin", "daniel", "darren", "davante",
            "david", "deandre", "derrick", "devon", "devonta", "diontae",
            "dj", "dk", "drake", "dylan", "elijah", "emeka", "emmett",
            "ezekiel", "fernando", "garrett", "george", "harold", "hunter",
            "isaiah", "jacory", "jadarian", "jahmyr", "jake", "jakobi",
            "jalen", "james", "jameson", "jared", "javonte", "jaxon", "jaxson",
            "jayden", "jaylen", "joe", "jonah", "jonathan", "jonathon",
            "jordan", "jordyn", "josh", "justin", "juwan", "kareem", "keenan",
            "kenneth", "kenny", "kenyon", "khalil", "kirk", "kyle", "kyler",
            "kyren", "ladd", "lamar", "leonard", "luther", "makai", "malik",
            "mark", "marshawn", "marvin", "matthew", "michael", "mike",
            "najee", "nick", "nico", "omarion", "oronde", "parker", "patrick",
            "quentin", "quinshon", "rachaad", "rashee", "rhamondre", "rico",
            "rome", "romeo", "russell", "sam", "saquon", "stefon", "tee",
            "terry", "tom", "tony", "travis", "trey", "tucker", "tyjae",
            "tyler", "tyreek", "tyrone", "woody", "xavier", "zach", "zay",
        }
        else ""
    )

    container: Tag = soup
    for sel in (".entry-content", ".post-content", ".article-body", "article", "main", "body"):
        found = soup.select_one(sel)
        if found is not None:
            container = found
            break

    # Work on a shallow copy/avoid mutating caller's soup by skipping noise parents
    candidate_lines: List[str] = []
    for ul_or_ol in container.find_all(["ul", "ol"]):
        if ul_or_ol.find_parent(["nav", "footer", "aside", "header"]):
            continue
        lis = ul_or_ol.find_all("li", recursive=False)
        if not lis:
            continue
        link_only = sum(
            1 for li in lis if li.find("a") and li.find("a").get_text(strip=True) == li.get_text(strip=True)
        )
        if link_only == len(lis) and len(lis) > 2:
            continue
        for li in lis:
            candidate_lines.append(li.get_text(" ", strip=True))

    for p_tag in container.find_all("p"):
        if p_tag.find_parent(["nav", "footer", "aside", "header"]):
            continue
        raw_p = p_tag.get_text("\n")
        if "\n" in raw_p:
            lines = [ln.strip() for ln in raw_p.splitlines() if ln.strip()]
            if len(lines) >= 3:
                candidate_lines.extend(lines)

    matches: List[str] = []
    for raw_line in candidate_lines:
        # 1. Explicit "(Player Name)" attribution
        pm = _PAREN_PLAYER_RE.match(raw_line.strip())
        if pm:
            nick_part, attr_part = pm.group(1).strip(), pm.group(2).strip()
            if normalize_player_name(attr_part) == p_norm:
                cand = clean_nickname_candidate(nick_part, player_name)
                if cand:
                    matches.append(cand)
            continue

        # 2. Flat roundup line matching full name or unambiguous player token
        line_norm = normalize_player_name(raw_line)
        if not line_norm:
            continue
        matched_line = False
        if f" {p_norm} " in f" {line_norm} ":
            matched_line = True
        elif unique_surname and (
            unique_surname in line_norm.split()
            or re.search(rf"\b{re.escape(unique_surname)}(?:s|es|ed|ing)?\b", line_norm)
        ):
            matched_line = True
        elif unique_first and unique_first in line_norm.split():
            matched_line = True

        if matched_line:
            cand = _split_explanation_and_clean(raw_line, player_name)
            if cand:
                matches.append(cand)

    return dedupe_nicknames(matches)


def extract_from_flurrysports(html: str, player_name: str) -> Tuple[List[str], float]:
    """Extract nicknames from FlurrySports fantasy team name articles."""
    soup = _make_soup(html)
    nicks, conf = _extract_article_lists(
        soup,
        player_name,
        container_selectors=(
            ".entry-content",
            ".td-post-content",
            ".post-content",
            "article",
            "main",
        ),
        base_confidence=0.80,
    )
    if nicks:
        return nicks, conf
    roundup = _extract_roundup_matches(soup, player_name)
    if roundup:
        return roundup, 0.80
    return [], 0.1


def extract_from_fanduel(html: str, player_name: str) -> Tuple[List[str], float]:
    """Extract nicknames from FanDuel Research / TheDuel articles."""
    soup = _make_soup(html)
    return _extract_article_lists(
        soup,
        player_name,
        container_selectors=(
            "[data-testid='article-body']",
            ".article-body",
            ".article__body",
            ".post-content",
            "article",
            "main",
        ),
        base_confidence=0.82,
    )


def extract_generic_html(html: str, player_name: str) -> Tuple[List[str], float]:
    """Best-effort generic HTML extractor for unknown fantasy sites and roundups.

    Checks dedicated player sections first, then player-attributed roundup lists.
    """
    soup = _make_soup(html)
    nicknames, conf = _extract_article_lists(
        soup,
        player_name,
        container_selectors=("article", "main", ".entry-content", ".post-content", "body"),
        base_confidence=0.55,
    )
    if nicknames:
        return nicknames, min(conf, 0.60)
    roundup = _extract_roundup_matches(soup, player_name)
    if roundup:
        return roundup, 0.80
    return [], 0.1


# ---------------------------------------------------------------------------
# Reddit JSON extractor
# ---------------------------------------------------------------------------

def _iter_reddit_comments(node: Any) -> List[Dict[str, Any]]:
    """Recursively collect comment dicts from a Reddit JSON listing tree."""
    comments: List[Dict[str, Any]] = []
    if isinstance(node, list):
        for item in node:
            comments.extend(_iter_reddit_comments(item))
    elif isinstance(node, dict):
        kind = node.get("kind")
        data = node.get("data")
        if kind == "t1" and isinstance(data, dict):
            author = (data.get("author") or "").lower()
            body = data.get("body") or ""
            if author not in ("automoderator", "[deleted]") and body not in ("[deleted]", "[removed]", ""):
                comments.append(data)
            replies = data.get("replies")
            if isinstance(replies, dict):
                comments.extend(_iter_reddit_comments(replies))
        elif isinstance(data, dict) and isinstance(data.get("children"), list):
            comments.extend(_iter_reddit_comments(data["children"]))
    return comments


def flatten_reddit_text(payload: Any, max_chars: int = 24000) -> str:
    """Flatten a Reddit thread JSON payload into readable text for LLM extraction."""
    parts: List[str] = []
    if isinstance(payload, list) and payload:
        # Post title / selftext
        first = payload[0]
        if isinstance(first, dict):
            children = first.get("data", {}).get("children", [])
            if children and isinstance(children[0], dict):
                post = children[0].get("data", {})
                title = post.get("title", "")
                selftext = post.get("selftext", "")
                if title:
                    parts.append(f"POST TITLE: {title}")
                if selftext:
                    parts.append(f"POST BODY:\n{selftext}")

    comments = _iter_reddit_comments(payload)
    # Sort by score descending so highest-upvoted suggestions come first
    comments.sort(key=lambda c: c.get("score") or 0, reverse=True)
    for c in comments:
        score = c.get("score", 0)
        body = (c.get("body") or "").strip()
        if body:
            parts.append(f"[score={score}] {body}")

    return "\n\n".join(parts)[:max_chars]


_QUOTED_PHRASE_RE = re.compile(r'["\u201c]([^"\u201d]{3,60})["\u201d]')


def extract_from_reddit_json(payload: Any, player_name: str) -> Tuple[List[str], float]:
    """Deterministically extract candidate nicknames from a Reddit thread JSON payload.

    Reddit comments are inherently noisy, so confidence is capped at 0.55 to
    encourage LLM extraction fallback when an API key is configured.
    """
    comments = _iter_reddit_comments(payload)
    if not comments:
        return [], 0.0

    # Sort highest-voted comments first
    comments.sort(key=lambda c: c.get("score") or 0, reverse=True)

    candidates: List[str] = []
    for comment in comments:
        score = comment.get("score") or 0
        if score < 0:
            continue
        body = (comment.get("body") or "").strip()
        if not body:
            continue

        lines = [ln.strip() for ln in body.splitlines() if ln.strip()]

        # Case 1: Short single-line comment that looks like a direct team-name suggestion
        if len(lines) == 1 and len(lines[0]) <= MAX_NICKNAME_CHARS:
            line = lines[0]
            low = line.lower()
            if not any(low.startswith(pref) for pref in _CHATTER_PREFIXES):
                cand = clean_nickname_candidate(line, player_name)
                if cand:
                    candidates.append(cand)
            else:
                # Check for quoted nicknames inside conversational comment
                for m in _QUOTED_PHRASE_RE.findall(line):
                    cand = clean_nickname_candidate(m, player_name)
                    if cand:
                        candidates.append(cand)
            continue

        # Case 2: Multi-line comment — look for bulleted/numbered lines or quoted phrases
        for line in lines:
            if _LEADING_LIST_RE.match(line):
                cand = _split_explanation_and_clean(line, player_name)
                if cand:
                    candidates.append(cand)
            else:
                for m in _QUOTED_PHRASE_RE.findall(line):
                    cand = clean_nickname_candidate(m, player_name)
                    if cand:
                        candidates.append(cand)

    deduped = dedupe_nicknames(candidates)
    if not deduped:
        return [], 0.1
    # Cap confidence at 0.55 because Reddit threads benefit from LLM cleanup
    confidence = min(0.55, 0.30 + 0.05 * min(len(deduped), 5))
    return deduped, confidence


def _make_xml_soup(xml_text: str) -> BeautifulSoup:
    try:
        return BeautifulSoup(xml_text, "xml")
    except Exception:
        return BeautifulSoup(xml_text, "html.parser")


def extract_from_reddit_rss(rss_xml: str, player_name: str) -> Tuple[List[str], float]:
    """Extract candidate nicknames from a Reddit thread or search RSS/Atom XML feed."""
    if not rss_xml or not isinstance(rss_xml, str):
        return [], 0.0

    soup = _make_xml_soup(rss_xml)
    entries = soup.find_all("entry")
    if not entries:
        return [], 0.0

    candidates: List[str] = []
    for entry in entries:
        content_tag = entry.find("content")
        if content_tag is None:
            continue
        inner_html = content_tag.get_text()
        inner_soup = _make_soup(inner_html)

        # Extract explicit HTML list items (Reddit renders markdown bullets as <ul>/<li> in RSS)
        for li in inner_soup.find_all("li"):
            cand = _split_explanation_and_clean(li.get_text(" ", strip=True), player_name)
            if cand:
                candidates.append(cand)

        body = inner_soup.get_text("\n").strip()
        if not body or body in ("[deleted]", "[removed]"):
            continue

        lines = [ln.strip() for ln in body.splitlines() if ln.strip()]
        if len(lines) == 1 and len(lines[0]) <= MAX_NICKNAME_CHARS:
            line = lines[0]
            low = line.lower()
            if not any(low.startswith(pref) for pref in _CHATTER_PREFIXES):
                cand = clean_nickname_candidate(line, player_name)
                if cand:
                    candidates.append(cand)
            else:
                for m in _QUOTED_PHRASE_RE.findall(line):
                    cand = clean_nickname_candidate(m, player_name)
                    if cand:
                        candidates.append(cand)
            continue

        for line in lines:
            if _LEADING_LIST_RE.match(line):
                cand = _split_explanation_and_clean(line, player_name)
                if cand:
                    candidates.append(cand)
            else:
                for m in _QUOTED_PHRASE_RE.findall(line):
                    cand = clean_nickname_candidate(m, player_name)
                    if cand:
                        candidates.append(cand)

    deduped = dedupe_nicknames(candidates)
    if not deduped:
        return [], 0.1
    confidence = min(0.55, 0.30 + 0.05 * min(len(deduped), 5))
    return deduped, confidence


def flatten_reddit_rss_text(rss_xml: str, max_chars: int = 24000) -> str:
    """Flatten a Reddit RSS/Atom XML feed into readable plain text for LLM extraction."""
    soup = _make_xml_soup(rss_xml)
    parts: List[str] = []
    for entry in soup.find_all("entry"):
        title_tag = entry.find("title")
        content_tag = entry.find("content")
        entry_parts: List[str] = []
        if title_tag and title_tag.get_text(strip=True):
            entry_parts.append(title_tag.get_text(" ", strip=True))
        if content_tag and content_tag.get_text(strip=True):
            inner_soup = _make_soup(content_tag.get_text())
            body = inner_soup.get_text(" ", strip=True)
            if body:
                entry_parts.append(body)
        if entry_parts:
            parts.append("\n".join(entry_parts))
    return "\n\n".join(parts)[:max_chars]


# ---------------------------------------------------------------------------
# Dispatcher
# ---------------------------------------------------------------------------

def identify_source(url: str) -> str:
    """Identify canonical source label from URL domain."""
    host = (urlparse(url).netloc or "").lower()
    if "reddit.com" in host:
        return "reddit"
    if "sportskeeda.com" in host:
        return "sportskeeda"
    if "cheatsheetwarroom.com" in host:
        return "cheatsheetwarroom"
    if "flurrysports.org" in host or "flurrysports.com" in host:
        return "flurrysports"
    if "fanduel.com" in host or "theduel.com" in host:
        return "fanduel"
    if "ranker.com" in host:
        return "ranker"
    if "draftkings.com" in host:
        return "draftkings"
    if "fantasypros.com" in host:
        return "fantasypros"
    if "rotoballer.com" in host:
        return "rotoballer"
    if "prizepicks.com" in host:
        return "prizepicks"
    return host.replace("www.", "") or "web"


def extract_for_url(
    url: str,
    content: Any,
    player_name: str,
) -> Tuple[List[str], float, str]:
    """Dispatch extraction based on URL domain.

    Args:
        url: Source URL.
        content: Parsed JSON (for Reddit JSON), XML string (for Reddit RSS), or raw HTML string.
        player_name: Target player's display name.

    Returns:
        ``(nicknames, confidence, source_name)``
    """
    source = identify_source(url)
    try:
        if source == "reddit":
            if isinstance(content, str) and (url.endswith(".rss") or content.lstrip().startswith("<")):
                nicks, conf = extract_from_reddit_rss(content, player_name)
            else:
                nicks, conf = extract_from_reddit_json(content, player_name)
        elif source == "sportskeeda":
            nicks, conf = extract_from_sportskeeda(str(content), player_name)
        elif source == "cheatsheetwarroom":
            nicks, conf = extract_from_cheatsheetwarroom(str(content), player_name)
        elif source == "flurrysports":
            nicks, conf = extract_from_flurrysports(str(content), player_name)
        elif source == "fanduel":
            nicks, conf = extract_from_fanduel(str(content), player_name)
        else:
            nicks, conf = extract_generic_html(str(content), player_name)
        return nicks, conf, source
    except Exception:
        return [], 0.0, source
