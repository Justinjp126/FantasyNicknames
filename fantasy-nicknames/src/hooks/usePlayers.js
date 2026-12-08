import { useQuery } from "@tanstack/react-query";
import { useState, useCallback } from "react";
import {
  fetchPlayerCatalog,
  fetchPlayerBySlug,
  fetchNicknames,
} from "../services/firestore";
import { readStoredVotes, toggleStoredVote } from "../utils/catalog";

/**
 * Fetches and caches the meta/catalog document.
 * staleTime: 5 minutes
 */
export function usePlayerCatalog() {
  return useQuery({
    queryKey: ["playerCatalog"],
    queryFn: fetchPlayerCatalog,
    staleTime: 5 * 60 * 1000,
  });
}

/**
 * Fetches a single player document by slug.
 */
export function usePlayer(slug) {
  return useQuery({
    queryKey: ["player", slug],
    queryFn: () => fetchPlayerBySlug(slug),
    enabled: !!slug,
  });
}

/**
 * Fetches the nicknames subcollection for a player.
 */
export function useNicknames(slug) {
  return useQuery({
    queryKey: ["nicknames", slug],
    queryFn: () => fetchNicknames(slug),
    enabled: !!slug,
  });
}

/**
 * localStorage-backed hook tracking which nicknameIds the user has voted on.
 * Returns { hasVoted(nicknameId), toggleVote(nicknameId) }
 */
export function useVotedNicknames() {
  const [votes, setVotes] = useState(() => readStoredVotes());

  const hasVoted = useCallback(
    (nicknameId) => {
      return !!votes[nicknameId];
    },
    [votes]
  );

  const toggleVote = useCallback((nicknameId) => {
    setVotes((prev) => toggleStoredVote(prev, nicknameId));
  }, []);

  return { hasVoted, toggleVote };
}
