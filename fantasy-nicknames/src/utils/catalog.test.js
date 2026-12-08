// @vitest-environment jsdom
import { describe, it, expect, beforeEach } from "vitest";
import {
  toTimestampMs,
  getRouteSegment,
  selectPlayersForRoute,
  sortNicknames,
  VOTED_STORAGE_KEY,
  readStoredVotes,
  writeStoredVotes,
  toggleStoredVote,
} from "./catalog";

const SAMPLE_PLAYERS = [
  {
    slug: "patrick-mahomes",
    name: "Patrick Mahomes",
    position: "QB",
    isActive: true,
    rosterStatus: "Active",
    searchRank: 12,
    totalUpvotes: 25,
    nicknameCount: 15,
    createdAt: "2024-01-01T00:00:00Z",
  },
  {
    slug: "josh-allen",
    name: "Josh Allen",
    position: "QB",
    isActive: true,
    rosterStatus: "Active",
    searchRank: 5,
    totalUpvotes: 25,
    nicknameCount: 12,
    createdAt: "2025-05-01T00:00:00Z",
  },
  {
    slug: "tom-brady",
    name: "Tom Brady",
    position: "QB",
    isActive: false,
    rosterStatus: "Inactive",
    searchRank: 1,
    totalUpvotes: 999,
    nicknameCount: 30,
    createdAt: "2026-10-01T00:00:00Z",
  },
  {
    slug: "rookie-qb-no-nicks",
    name: "Rookie QB",
    position: "QB",
    isActive: true,
    rosterStatus: "Active",
    searchRank: 20,
    totalUpvotes: 0,
    nicknameCount: 0,
    createdAt: "2026-09-01T00:00:00Z",
  },
  {
    slug: "deep-backup-qb",
    name: "Backup QB",
    position: "QB",
    isActive: true,
    rosterStatus: "Active",
    searchRank: 450,
    totalUpvotes: 10,
    nicknameCount: 15,
    createdAt: "2026-09-05T00:00:00Z",
  },
  {
    slug: "bijan-robinson",
    name: "Bijan Robinson",
    position: "RB",
    isActive: true,
    rosterStatus: "Active",
    searchRank: 2,
    totalUpvotes: 18,
    nicknameCount: 8,
    createdAt: "2026-08-01T00:00:00Z",
  },
  {
    slug: "jahmyr-gibbs",
    name: "Jahmyr Gibbs",
    position: "RB",
    isActive: true,
    rosterStatus: "Active",
    searchRank: 4,
    totalUpvotes: 10,
    nicknameCount: 6,
    createdAt: "2026-07-01T00:00:00Z",
  },
  {
    slug: "dalvin-cook",
    name: "Dalvin Cook",
    position: "RB",
    isActive: false,
    rosterStatus: "Free Agent",
    searchRank: 80,
    totalUpvotes: 40,
    nicknameCount: 9,
    createdAt: "2023-01-01T00:00:00Z",
  },
  {
    slug: "jamarr-chase",
    name: "Ja'Marr Chase",
    position: "WR",
    isActive: true,
    rosterStatus: "Active",
    searchRank: 1,
    totalUpvotes: 50,
    nicknameCount: 20,
    createdAt: "2026-06-01T00:00:00Z",
  },
  {
    slug: "justin-jefferson",
    name: "Justin Jefferson",
    position: "WR",
    isActive: true,
    rosterStatus: "Active",
    searchRank: 3,
    totalUpvotes: 35,
    nicknameCount: 14,
    createdAt: "2026-05-01T00:00:00Z",
  },
  {
    slug: "ceedee-lamb",
    name: "CeeDee Lamb",
    position: "WR",
    isActive: true,
    rosterStatus: "Active",
    searchRank: 6,
    totalUpvotes: 15,
    nicknameCount: 11,
    createdAt: "2026-04-01T00:00:00Z",
  },
  {
    slug: "brock-bowers",
    name: "Brock Bowers",
    position: "TE",
    isActive: true,
    rosterStatus: "Active",
    searchRank: 15,
    totalUpvotes: 12,
    nicknameCount: 5,
    createdAt: "2026-09-15T00:00:00Z",
  },
  {
    slug: "travis-kelce",
    name: "Travis Kelce",
    position: "TE",
    isActive: true,
    rosterStatus: "Active",
    searchRank: 30,
    totalUpvotes: 20,
    nicknameCount: 18,
    createdAt: "2023-06-01T00:00:00Z",
  },
  {
    slug: "george-kittle",
    name: "George Kittle",
    position: "TE",
    isActive: true,
    rosterStatus: "Active",
    searchRank: 25,
    totalUpvotes: 8,
    nicknameCount: 7,
    createdAt: "2024-06-01T00:00:00Z",
  },
];

describe("toTimestampMs", () => {
  it("parses ISO strings, numbers, and Firestore Timestamp-like objects", () => {
    expect(toTimestampMs("2026-01-01T00:00:00Z")).toBe(
      Date.parse("2026-01-01T00:00:00Z")
    );
    expect(toTimestampMs(1700000000000)).toBe(1700000000000);
    expect(toTimestampMs({ toMillis: () => 1710000000000 })).toBe(
      1710000000000
    );
    expect(toTimestampMs({ seconds: 1720000000 })).toBe(1720000000000);
    expect(toTimestampMs(null)).toBe(0);
    expect(toTimestampMs("invalid-date")).toBe(0);
  });
});

describe("getRouteSegment", () => {
  it("extracts normalized first route segment", () => {
    expect(getRouteSegment("/")).toBe("");
    expect(getRouteSegment("/home")).toBe("home");
    expect(getRouteSegment("/Popular")).toBe("popular");
    expect(getRouteSegment("/player/justin-herbert")).toBe("player");
  });
});

describe("selectPlayersForRoute", () => {
  it("returns top 8 eligible 2026 players by blended popularityScore for /, /home, /popular", () => {
    const expectedSlugs = [
      "jamarr-chase", // rank 1 - 30 = -29
      "bijan-robinson", // rank 2 - 30 = -28
      "justin-jefferson", // rank 3 - 30 = -27
      "josh-allen", // rank 5 - 30 = -25
      "ceedee-lamb", // rank 6 - 30 = -24
      "patrick-mahomes", // rank 12 - 30 = -18
      "jahmyr-gibbs", // rank 4 - 20 = -16
      "brock-bowers", // rank 15 - 24 = -9
    ];

    for (const route of ["/", "/home", "/popular"]) {
      const result = selectPlayersForRoute(SAMPLE_PLAYERS, route);
      expect(result).toHaveLength(8);
      expect(result.map((p) => p.slug)).toEqual(expectedSlugs);
      // Inactive, 0-nickname, and deep-backup (>160) players are excluded
      expect(result.every((p) => p.isActive && p.nicknameCount > 0 && p.searchRank <= 160)).toBe(true);
    }
  });

  it("excludes players with 0 nicknames or deep searchRank > 160 from /new and sorts by createdAt desc", () => {
    const result = selectPlayersForRoute(SAMPLE_PLAYERS, "/new");
    expect(result).toHaveLength(6);
    expect(result.map((p) => p.slug)).toEqual([
      "brock-bowers", // 2026-09-15
      "bijan-robinson", // 2026-08-01
      "jahmyr-gibbs", // 2026-07-01
      "jamarr-chase", // 2026-06-01
      "justin-jefferson", // 2026-05-01
      "ceedee-lamb", // 2026-04-01
    ]);
    // Tom Brady (inactive), Rookie QB (0 nicknames), and Backup QB (rank 450) must be excluded
    expect(result.some((p) => p.slug === "tom-brady")).toBe(false);
    expect(result.some((p) => p.slug === "rookie-qb-no-nicks")).toBe(false);
    expect(result.some((p) => p.slug === "deep-backup-qb")).toBe(false);
  });

  it("handles Firestore Timestamp-like createdAt values on /new", () => {
    const tsPlayers = [
      {
        slug: "older",
        isActive: true,
        nicknameCount: 5,
        searchRank: 1,
        createdAt: { toMillis: () => 1700000000000 },
      },
      {
        slug: "newer",
        isActive: true,
        nicknameCount: 5,
        searchRank: 50,
        createdAt: { toMillis: () => 1800000000000 },
      },
    ];
    const result = selectPlayersForRoute(tsPlayers, "/new");
    expect(result.map((p) => p.slug)).toEqual(["newer", "older"]);
  });

  it("filters position tabs (/qb, /rb, /wr, /te) to active top-160 players with nicknames sorted by searchRank asc", () => {
    expect(
      selectPlayersForRoute(SAMPLE_PLAYERS, "/qb").map((p) => p.slug)
    ).toEqual(["josh-allen", "patrick-mahomes"]);

    expect(
      selectPlayersForRoute(SAMPLE_PLAYERS, "/rb").map((p) => p.slug)
    ).toEqual(["bijan-robinson", "jahmyr-gibbs"]);

    expect(
      selectPlayersForRoute(SAMPLE_PLAYERS, "/wr").map((p) => p.slug)
    ).toEqual(["jamarr-chase", "justin-jefferson", "ceedee-lamb"]);

    expect(
      selectPlayersForRoute(SAMPLE_PLAYERS, "/te").map((p) => p.slug)
    ).toEqual(["brock-bowers", "george-kittle", "travis-kelce"]);
  });

  it("returns empty array for unknown routes", () => {
    expect(selectPlayersForRoute(SAMPLE_PLAYERS, "/contact")).toEqual([]);
  });
});

describe("sortNicknames", () => {
  const nicks = [
    { id: "a", text: "Old Top", upvotes: 10, createdAt: "2023-01-01T00:00:00Z" },
    { id: "b", text: "New Low", upvotes: 1, createdAt: { toMillis: () => Date.parse("2026-06-01T00:00:00Z") } },
    { id: "c", text: "Mid", upvotes: 5, createdAt: "2025-01-01T00:00:00Z" },
  ];

  it("sorts by upvotes desc by default", () => {
    expect(sortNicknames(nicks, "upvotes").map((n) => n.id)).toEqual([
      "a",
      "c",
      "b",
    ]);
  });

  it("sorts by createdAt desc when sortBy is createdAt", () => {
    expect(sortNicknames(nicks, "createdAt").map((n) => n.id)).toEqual([
      "b",
      "c",
      "a",
    ]);
  });
});

describe("upvote localStorage helpers", () => {
  beforeEach(() => {
    localStorage.clear();
  });

  it("returns empty object when localStorage is empty or corrupted", () => {
    expect(readStoredVotes()).toEqual({});
    localStorage.setItem(VOTED_STORAGE_KEY, "{not-valid-json");
    expect(readStoredVotes()).toEqual({});
    localStorage.setItem(VOTED_STORAGE_KEY, JSON.stringify(["array"]));
    expect(readStoredVotes()).toEqual({});
  });

  it("toggles votes on and off and persists to localStorage", () => {
    let votes = readStoredVotes();
    votes = toggleStoredVote(votes, "nick-1");
    expect(votes["nick-1"]).toBe(true);
    expect(readStoredVotes()).toEqual({ "nick-1": true });

    votes = toggleStoredVote(votes, "nick-2");
    expect(readStoredVotes()).toEqual({ "nick-1": true, "nick-2": true });

    votes = toggleStoredVote(votes, "nick-1");
    expect(votes["nick-1"]).toBeUndefined();
    expect(readStoredVotes()).toEqual({ "nick-2": true });
  });

  it("writes votes directly via writeStoredVotes", () => {
    writeStoredVotes({ abc123: true });
    expect(JSON.parse(localStorage.getItem(VOTED_STORAGE_KEY))).toEqual({
      abc123: true,
    });
  });
});
