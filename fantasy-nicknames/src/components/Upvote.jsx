import React, { useState, useEffect, useCallback } from "react";
import { toggleUpvote } from "../services/firestore";
import { useVotedNicknames } from "../hooks/usePlayers";
import { useQueryClient } from "@tanstack/react-query";

export default function Upvote({ index, nickname, playerSlug }) {
  const { hasVoted, toggleVote } = useVotedNicknames();
  const queryClient = useQueryClient();
  const voted = hasVoted(nickname.id);
  const [count, setCount] = useState(nickname.upvotes || 0);
  const [isUpdating, setIsUpdating] = useState(false);
  const [copied, setCopied] = useState(false);

  useEffect(() => {
    setCount(nickname.upvotes || 0);
  }, [nickname.upvotes]);

  const handleClick = useCallback(
    async (e) => {
      e.preventDefault();
      e.stopPropagation();
      if (isUpdating) return;

      const delta = voted ? -1 : 1;

      // Guard against decrementing below 0 (Firestore rules require upvotes >= 0)
      if (delta === -1 && count <= 0) {
        toggleVote(nickname.id);
        return;
      }

      // Optimistic update
      setCount((prev) => Math.max(0, prev + delta));
      toggleVote(nickname.id);
      setIsUpdating(true);

      try {
        await toggleUpvote(playerSlug, nickname.id, delta);
        await queryClient.invalidateQueries({
          queryKey: ["nicknames", playerSlug],
        });
      } catch (err) {
        // Roll back optimistic update
        setCount((prev) => Math.max(0, prev - delta));
        toggleVote(nickname.id);
        console.error("Failed to toggle upvote:", err);
      } finally {
        setIsUpdating(false);
      }
    },
    [voted, count, isUpdating, nickname.id, playerSlug, toggleVote, queryClient]
  );

  const handleCopy = useCallback(async () => {
    try {
      await navigator.clipboard.writeText(nickname.text);
      setCopied(true);
      setTimeout(() => setCopied(false), 1500);
    } catch {
      // Clipboard API may not be available
    }
  }, [nickname.text]);

  return (
    <div>
      <div className="nickname-container">
        <li className="nickname__ol_li">
          <span className="nickname__ol_li-counter">{index + 1}</span>
          <span
            className="nickname__ol_li-name copy-target"
            onClick={handleCopy}
            title="Click to copy"
            style={{ cursor: "pointer", position: "relative" }}
          >
            {nickname.text}
            {copied && <span className="copy-tooltip">Copied!</span>}
          </span>
          <div className="nickname__ol_li-upvoteContainer">
            <img
              src="/svg/arrow.svg"
              alt="Upvote"
              className={`nickname__ol_li-upvote ${voted ? "upvote-active" : ""}`}
              onClick={handleClick}
              style={{ opacity: isUpdating ? 0.5 : 1 }}
            />
            <span className="nickname__ol_li-upvoteCount">{count}</span>
          </div>
        </li>
      </div>
    </div>
  );
}
