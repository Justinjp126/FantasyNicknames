/**
 * Pure catalog filtering, sorting, and timestamp helpers.
 */

export function toTimestampMs(val) {
  if (!val) return 0;
  if (typeof val === "number") return Number.isFinite(val) ? val : 0;
  if (typeof val.toMillis === "function") return val.toMillis();
  if (typeof val.seconds === "number") return val.seconds * 1000;
  const ms = new Date(val).getTime();
  return Number.isNaN(ms) ? 0 : ms;
}

export function getRouteSegment(pathname = "/") {
  return pathname.replace(/^\/+/, "").split("/")[0].toLowerCase();
}

export const CATEGORY_MAX_SEARCH_RANK = 160;
export const MAX_POSITION_PLAYERS = 16;

/**
 * Determine whether a player belongs in browse category grids (/popular, /new, /qb-/te).
 * Requires an active roster status, at least one nickname, and fantasy relevance (searchRank <= 160).
 * Older/inactive/deep-depth players remain accessible via search.
 */
export function isCategoryEligible(player) {
  return Boolean(
    player &&
      player.isActive &&
      (!player.rosterStatus || player.rosterStatus === "Active") &&
      (player.nicknameCount || 0) > 0 &&
      (player.searchRank ?? 999999) <= CATEGORY_MAX_SEARCH_RANK
  );
}

/**
 * Compute blended 2026 popularity score (lower = more popular):
 * combines current fantasy searchRank with a capped community upvote boost
 * so a few legacy upvotes don't outrank current top stars.
 */
export function popularityScore(player) {
  const rank = player?.searchRank ?? 999999;
  const upvoteBoost = Math.min((player?.totalUpvotes || 0) * 2, 30);
  return rank - upvoteBoost;
}

/**
 * Filter and sort catalog players for a given route pathname:
 * - "/", "/home", "/popular": top 8 eligible 2026 players by blended popularityScore asc
 * - "/new": 6 most recently added eligible players by createdAt desc, then searchRank asc
 * - "/qb", "/rb", "/wr", "/te": up to 16 eligible players matching position, sorted by searchRank asc
 */
export function selectPlayersForRoute(players = [], pathname = "/") {
  const segment = getRouteSegment(pathname);
  const eligible = players.filter(isCategoryEligible);

  if (segment === "" || segment === "home" || segment === "popular") {
    return [...eligible]
      .sort((a, b) => {
        const scoreDiff = popularityScore(a) - popularityScore(b);
        if (scoreDiff !== 0) return scoreDiff;
        const upDiff = (b.totalUpvotes || 0) - (a.totalUpvotes || 0);
        if (upDiff !== 0) return upDiff;
        return (a.searchRank ?? 999999) - (b.searchRank ?? 999999);
      })
      .slice(0, 8);
  }

  if (segment === "new") {
    return [...eligible]
      .sort((a, b) => {
        const timeDiff = toTimestampMs(b.createdAt) - toTimestampMs(a.createdAt);
        if (timeDiff !== 0) return timeDiff;
        return (a.searchRank ?? 999999) - (b.searchRank ?? 999999);
      })
      .slice(0, 6);
  }

  if (
    segment === "qb" ||
    segment === "rb" ||
    segment === "wr" ||
    segment === "te"
  ) {
    const position = segment.toUpperCase();
    return eligible
      .filter((p) => p.position === position)
      .sort((a, b) => (a.searchRank ?? 999999) - (b.searchRank ?? 999999))
      .slice(0, MAX_POSITION_PLAYERS);
  }

  return [];
}

/**
 * Sort nicknames by 'upvotes' (desc) or 'createdAt' (desc).
 */
export function sortNicknames(nicknames = [], sortBy = "upvotes") {
  return [...nicknames].sort((a, b) => {
    if (sortBy === "createdAt") {
      const timeDiff = toTimestampMs(b.createdAt) - toTimestampMs(a.createdAt);
      if (timeDiff !== 0) return timeDiff;
    }
    return (b.upvotes || 0) - (a.upvotes || 0);
  });
}

export const VOTED_STORAGE_KEY = "fn_voted_nicknames";

export function readStoredVotes(storage = typeof localStorage !== "undefined" ? localStorage : null) {
  if (!storage) return {};
  try {
    const raw = storage.getItem(VOTED_STORAGE_KEY);
    const parsed = raw ? JSON.parse(raw) : {};
    return parsed && typeof parsed === "object" && !Array.isArray(parsed)
      ? parsed
      : {};
  } catch {
    return {};
  }
}

export function writeStoredVotes(votes, storage = typeof localStorage !== "undefined" ? localStorage : null) {
  if (!storage) return;
  try {
    storage.setItem(VOTED_STORAGE_KEY, JSON.stringify(votes));
  } catch {
    // storage unavailable or quota exceeded
  }
}

export function toggleStoredVote(prevVotes, nicknameId, storage = typeof localStorage !== "undefined" ? localStorage : null) {
  const next = { ...prevVotes };
  if (next[nicknameId]) {
    delete next[nicknameId];
  } else {
    next[nicknameId] = true;
  }
  writeStoredVotes(next, storage);
  return next;
}
