import React, { useState, useEffect } from "react";

export default function PlayerSmall({ player }) {
  const headshotKey = player ? player.headshotKey || player.slug : "";
  const [imgError, setImgError] = useState(false);

  useEffect(() => {
    setImgError(false);
  }, [headshotKey]);

  if (!player) {
    return <div>Loading...</div>;
  }

  const logoKey = player.logoKey || "";
  const teamDisplay = player.teamCity
    ? `${player.teamCity} ${player.teamName}`.trim()
    : player.teamName || "";
  const hasNumber =
    player.number !== null &&
    player.number !== undefined &&
    player.number !== "";

  return (
    <div className="playerSmall">
      <div className="playerSmall__picture">
        {logoKey && (
          <picture>
            <source
              srcSet={`/logos/${logoKey}-min.webp`}
              type="image/webp"
            />
            <source
              srcSet={`/logos/${logoKey}-min.png`}
              type="image/png"
            />
            <img
              src={`/logos/${logoKey}-min.png`}
              alt={`${player.teamName || logoKey} Logo`}
              className="playerSmall__picture_logo"
            />
          </picture>
        )}
        {imgError || !headshotKey ? (
          <div
            style={{
              display: "flex",
              alignItems: "center",
              justifyContent: "center",
              opacity: 0.3,
              width: "100%",
            }}
          >
            <svg
              viewBox="0 0 24 24"
              width="100"
              height="100"
              fill="currentColor"
              aria-label="Player silhouette"
            >
              <path d="M12 2C6.48 2 2 6.48 2 12s4.48 10 10 10 10-4.48 10-10S17.52 2 12 2zm0 3c1.66 0 3 1.34 3 3s-1.34 3-3 3-3-1.34-3-3 1.34-3 3-3zm0 14.2c-2.5 0-4.71-1.28-6-3.22.03-1.99 4-3.08 6-3.08 1.99 0 5.97 1.09 6 3.08-1.29 1.94-3.5 3.22-6 3.22z" />
            </svg>
          </div>
        ) : (
          <picture>
            <source
              srcSet={`/playerHeadshots/${headshotKey}.webp`}
              type="image/webp"
            />
            <source
              srcSet={`/playerHeadshots/${headshotKey}.png`}
              type="image/png"
            />
            <img
              className="playerSmall__picture_img"
              src={`/playerHeadshots/${headshotKey}.png`}
              alt={`${player.name} Image`}
              onError={() => setImgError(true)}
            />
          </picture>
        )}
      </div>
      <div className="playerSmall__info">
        <div className="playerSmall__info-name-type">
          <h2 className="playerSmall__info_name">{player.name}</h2>
          <h4 className="playerSmall__info_type">{player.position}</h4>
        </div>
        <h5 className="playerSmall__info_team">{teamDisplay}</h5>
        <h3 className="playerSmall__info_number">
          {hasNumber ? `#${player.number}` : ""}
        </h3>
        {!player.isActive && (
          <span className="legacy-badge">
            {player.rosterStatus && player.rosterStatus !== "Active"
              ? player.rosterStatus
              : "Legacy"}
          </span>
        )}
      </div>
    </div>
  );
}
