import React, { useState } from "react";
import Upvote from "../components/Upvote";
import { sortNicknames } from "../utils/catalog";

export default function Nickname({ nicknames, playerSlug }) {
  const [sortBy, setSortBy] = useState("upvotes");

  if (!nicknames || nicknames.length === 0) {
    return (
      <div className="nickname">
        <p style={{ opacity: 0.5, padding: "1rem" }}>
          No nicknames yet for this player.
        </p>
      </div>
    );
  }

  const sorted = sortNicknames(nicknames, sortBy);

  return (
    <div className="nickname">
      <div className="sort-toggle">
        <button
          type="button"
          className={`sort-toggle__btn ${sortBy === "upvotes" ? "sort-toggle__btn--active" : ""}`}
          onClick={() => setSortBy("upvotes")}
        >
          Top
        </button>
        <button
          type="button"
          className={`sort-toggle__btn ${sortBy === "createdAt" ? "sort-toggle__btn--active" : ""}`}
          onClick={() => setSortBy("createdAt")}
        >
          Newest
        </button>
      </div>
      <ol className="nickname__ol">
        <div>
          {sorted.map((nick, index) => (
            <Upvote
              key={nick.id}
              index={index}
              nickname={nick}
              playerSlug={playerSlug}
            />
          ))}
        </div>
      </ol>
    </div>
  );
}
