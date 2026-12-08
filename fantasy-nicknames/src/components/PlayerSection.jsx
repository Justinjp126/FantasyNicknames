import React from "react";
import { Link, useLocation } from "react-router-dom";
import Player from "../components/Player";
import { usePlayerCatalog } from "../hooks/usePlayers";
import { selectPlayersForRoute } from "../utils/catalog";

export default function PlayerSection() {
  const location = useLocation();
  const { data: catalog, isLoading, isError, error } = usePlayerCatalog();

  if (isError) {
    return (
      <div
        className="popularPlayers transitionPlayers"
        style={{ textAlign: "center", padding: "2rem" }}
      >
        <div className="no-player-found">
          <h2>Unable to load players</h2>
          <p>{error?.message || "Please refresh and try again."}</p>
        </div>
      </div>
    );
  }

  if (isLoading || !catalog) {
    return (
      <div className="popularPlayers transitionPlayers">
        {Array.from({ length: 8 }).map((_, i) => (
          <div key={i} className="player-wrapper">
            <div className="player" style={{ minHeight: "120px", opacity: 0.3 }}>
              <div className="player__info">
                <h2
                  className="player__info_name"
                  style={{
                    background: "#333",
                    borderRadius: "4px",
                    width: "60%",
                    height: "1.2rem",
                  }}
                >
                  &nbsp;
                </h2>
              </div>
            </div>
          </div>
        ))}
      </div>
    );
  }

  const displayed = selectPlayersForRoute(catalog.players || [], location.pathname);

  if (!displayed.length) {
    return (
      <div
        className="popularPlayers transitionPlayers"
        style={{ textAlign: "center", padding: "2rem" }}
      >
        <p style={{ opacity: 0.6 }}>No players found for this category.</p>
      </div>
    );
  }

  return (
    <div className="popularPlayers transitionPlayers" id="popularPlayerDiv">
      {displayed.map((player) => (
        <Link to={`/player/${player.slug}`} key={player.slug}>
          <Player player={player} />
        </Link>
      ))}
    </div>
  );
}
