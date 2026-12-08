"""Extraction-ONLY LLM parser using the Anthropic Python SDK.

CRITICAL DESIGN RULE:
This module NEVER invents, generates, or rewrites nicknames. It strictly
extracts verbatim nicknames / fantasy football team names that already appear
in fetched raw HTML text or Reddit comments, and then enforces a deterministic
Python grounding check rejecting any candidate whose core tokens do not appear
together in the raw source text.

Gracefully degrades (returns empty list) when ANTHROPIC_API_KEY is unset.
"""
from __future__ import annotations

import json
import os
import re
import unicodedata
from typing import List, Optional, Sequence, Tuple

from dotenv import load_dotenv
from tenacity import retry, retry_if_exception_type, stop_after_attempt, wait_exponential

from pipeline.extractors import clean_nickname_candidate, dedupe_nicknames

# Load .env if present (never overrides already-set env vars)
load_dotenv()

DEFAULT_ANTHROPIC_MODEL = "claude-sonnet-4-20250514"
MAX_SOURCE_CHARS = 24000

ANTI_INVENTION_SYSTEM_PROMPT = """\
You are a strict verbatim text extractor for a fantasy football nicknames database.

ABSOLUTE RULES — VIOLATION IS FAILURE:
1. NEVER invent, generate, brainstorm, pun, modify, or rewrite nicknames.
2. ONLY extract fantasy football team names or player nicknames that appear \
VERBATIM in the provided SOURCE TEXT for the requested player.
3. You may ONLY strip surrounding list numbering (e.g., "1. ", "- ", "• "), \
surrounding quotation marks, ads, URLs, and conversational chatter around a \
nickname. Do NOT alter words inside the nickname itself.
4. Ignore general commentary, player stats, injury updates, questions asking for \
team names, and nicknames clearly meant for a DIFFERENT player.
5. If the source text contains NO genuine nicknames or team names for the \
requested player, return {"nicknames": []}. Do NOT make any up to fill the list.
6. Output ONLY valid JSON in the exact format: {"nicknames": ["...", "..."]} \
with no markdown code fences or extra explanation.
"""

# Small glue/stop words ignored during secondary token-level grounding checks
_STOPWORDS = frozenset({
    "a", "an", "the", "of", "in", "on", "at", "to", "for", "and", "or", "is",
    "it", "my", "by", "de", "la", "el", "s", "t",
})


# ---------------------------------------------------------------------------
# Deterministic anti-invention grounding verifier
# ---------------------------------------------------------------------------

def _normalize_for_grounding(text: str, strip_apostrophes: bool = False) -> str:
    """Normalize text to lowercase alphanumeric tokens separated by single spaces."""
    s = unicodedata.normalize("NFKD", text).lower()
    if strip_apostrophes:
        s = s.replace("'", "").replace("\u2019", "")
    s = re.sub(r"[^a-z0-9]+", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def _tokenize_for_grounding(text: str, strip_apostrophes: bool = False) -> List[str]:
    norm = _normalize_for_grounding(text, strip_apostrophes=strip_apostrophes)
    return norm.split() if norm else []


def verify_grounded(
    candidate: str,
    raw_source_text: str,
    max_token_window: int = 25,
) -> bool:
    """Deterministically verify that ``candidate`` actually appears in ``raw_source_text``.

    Passes if EITHER:
    1. Normalized ``candidate`` appears as a contiguous substring in normalized
       ``raw_source_text`` (checked both with and without stripping apostrophes,
       handling minor punctuation/case/list-marker cleanup), OR
    2. Every core token of ``candidate`` (non-stopword tokens of length >= 2, or
       all tokens if none qualify) appears inside a localized contiguous window
       of ``max_token_window`` tokens in ``raw_source_text``.

    This prevents hallucinations (invented words) AND prevents stitching
    unrelated words from distant paragraphs into a fabricated nickname.
    """
    if not candidate or not raw_source_text:
        return False

    for strip_apos in (False, True):
        cand_norm = _normalize_for_grounding(candidate, strip_apostrophes=strip_apos)
        src_norm = _normalize_for_grounding(raw_source_text, strip_apostrophes=strip_apos)
        if not cand_norm or not src_norm:
            continue

        # Fast path: exact contiguous normalized phrase match (word-boundary aware)
        if f" {cand_norm} " in f" {src_norm} ":
            return True

        cand_tokens = cand_norm.split()
        core_tokens = [t for t in cand_tokens if len(t) >= 2 and t not in _STOPWORDS]
        if not core_tokens:
            core_tokens = cand_tokens

        src_tokens = src_norm.split()
        if not src_tokens:
            continue

        # Quick set check: every core token MUST exist in source text
        src_token_set = set(src_tokens)
        required = set(core_tokens)
        if not required.issubset(src_token_set):
            continue

        # Single core token that exists in source text is grounded
        if len(required) == 1:
            return True

        # Proximity window check: all required core tokens must appear within
        # a sliding window of `max_token_window` tokens in the source text
        needed_count = len(required)
        window_counts: dict = {}
        matched = 0
        left = 0
        for right, tok in enumerate(src_tokens):
            if tok in required:
                window_counts[tok] = window_counts.get(tok, 0) + 1
                if window_counts[tok] == 1:
                    matched += 1
            while right - left + 1 > max_token_window:
                left_tok = src_tokens[left]
                if left_tok in required:
                    window_counts[left_tok] -= 1
                    if window_counts[left_tok] == 0:
                        matched -= 1
                left += 1
            if matched == needed_count:
                return True

    return False


def filter_grounded_nicknames(
    candidates: Sequence[str],
    raw_source_text: str,
    player_name: Optional[str] = None,
) -> Tuple[List[str], List[str]]:
    """Clean, deduplicate, and ground-verify LLM-extracted nickname candidates.

    Returns:
        ``(accepted, rejected)``
    """
    accepted: List[str] = []
    rejected: List[str] = []

    for raw in candidates:
        cleaned = clean_nickname_candidate(raw, player_name=player_name)
        if not cleaned:
            rejected.append(str(raw))
            continue
        if verify_grounded(cleaned, raw_source_text):
            accepted.append(cleaned)
        else:
            rejected.append(cleaned)

    return dedupe_nicknames(accepted), rejected


# ---------------------------------------------------------------------------
# Anthropic API integration
# ---------------------------------------------------------------------------

def is_llm_available() -> bool:
    """Return True if ANTHROPIC_API_KEY is configured and the SDK is importable."""
    if not os.environ.get("ANTHROPIC_API_KEY"):
        return False
    try:
        import anthropic  # noqa: F401
        return True
    except ImportError:
        return False


def _parse_llm_json_response(raw_text: str) -> List[str]:
    """Parse JSON list of nicknames from the model's response text."""
    text = raw_text.strip()
    # Strip markdown fences if the model included them despite instructions
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
        text = text.strip()

    # Try direct JSON parse, or extract the first JSON object/array
    data = None
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        match = re.search(r"\{.*\}", text, re.DOTALL)
        if match:
            try:
                data = json.loads(match.group(0))
            except json.JSONDecodeError:
                return []
        else:
            return []

    if isinstance(data, dict) and isinstance(data.get("nicknames"), list):
        return [str(x) for x in data["nicknames"] if isinstance(x, str)]
    if isinstance(data, list):
        return [str(x) for x in data if isinstance(x, str)]
    return []


def _call_anthropic(
    client: object,
    model: str,
    player_name: str,
    source_text: str,
) -> str:
    """Invoke Anthropic Messages API with exponential retry on transient errors."""
    import anthropic

    transient_errors = (
        anthropic.RateLimitError,
        anthropic.APIConnectionError,
        anthropic.InternalServerError,
    )

    @retry(
        retry=retry_if_exception_type(transient_errors),
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=1, min=2, max=16),
        reraise=True,
    )
    def _do_request() -> str:
        message = client.messages.create(
            model=model,
            max_tokens=1024,
            temperature=0.0,
            system=ANTI_INVENTION_SYSTEM_PROMPT,
            messages=[
                {
                    "role": "user",
                    "content": (
                        f"TARGET PLAYER: {player_name}\n\n"
                        "Extract ONLY verbatim fantasy football team names and nicknames "
                        "for the target player that explicitly appear in the SOURCE TEXT below.\n\n"
                        f"SOURCE TEXT:\n{source_text}"
                    ),
                }
            ],
        )
        blocks = getattr(message, "content", []) or []
        parts = [getattr(b, "text", "") for b in blocks if getattr(b, "type", "") == "text"]
        return "\n".join(parts)

    return _do_request()


def extract_nicknames_with_llm(
    raw_source_text: str,
    player_name: str,
    model: Optional[str] = None,
    client: Optional[object] = None,
) -> List[str]:
    """Extract verbatim nicknames from raw source text via Anthropic + grounding check.

    Gracefully returns ``[]`` if ``ANTHROPIC_API_KEY`` is unset or the SDK is
    unavailable (unless an explicit mock/test ``client`` is supplied).
    """
    if not raw_source_text or not raw_source_text.strip():
        return []

    if client is None:
        api_key = os.environ.get("ANTHROPIC_API_KEY")
        if not api_key:
            return []
        try:
            import anthropic
        except ImportError:
            return []
        client = anthropic.Anthropic(api_key=api_key)

    resolved_model = model or os.environ.get("ANTHROPIC_MODEL") or DEFAULT_ANTHROPIC_MODEL
    truncated_text = raw_source_text[:MAX_SOURCE_CHARS]

    try:
        response_text = _call_anthropic(client, resolved_model, player_name, truncated_text)
    except Exception as exc:
        print(f"    [LLM] Skipping extraction due to API error: {exc}")
        return []

    raw_candidates = _parse_llm_json_response(response_text)
    accepted, rejected = filter_grounded_nicknames(
        raw_candidates,
        truncated_text,
        player_name=player_name,
    )
    if rejected:
        print(f"    [LLM] Grounding verifier rejected {len(rejected)} ungrounded candidate(s)")
    return accepted
