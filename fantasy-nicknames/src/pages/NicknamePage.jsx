import React, { useEffect } from "react";
import Nickname from "../components/Nickname";
import Header from "../components/Header";
import Search from "../components/Search";
import PlayerSmall from "../components/PlayerSmall";
import Footer from "../components/Footer";
import PillMenu from "../components/PillMenu";
import {
  useSearchParams,
  useNavigate,
  useParams,
} from "react-router-dom";
import { usePlayer, useNicknames, usePlayerCatalog } from "../hooks/usePlayers";
import Fuse from "fuse.js";

export default function NicknamePage() {
  const { slug } = useParams();
  const [searchParams] = useSearchParams();
  const navigate = useNavigate();
  const searchInput = (searchParams.get("searchBar") || "").trim();

  const { data: catalog, isLoading: catalogLoading } = usePlayerCatalog();

  // If we have a searchBar query param but no slug, redirect to slug-based URL
  useEffect(() => {
    if (!slug && searchInput && catalog && catalog.players) {
      const fuse = new Fuse(catalog.players, {
        keys: ["name"],
        shouldSort: true,
        threshold: 0.4,
      });
      const results = fuse.search(searchInput);
      if (results.length > 0) {
        navigate(`/player/${results[0].item.slug}`, { replace: true });
      }
    }
  }, [slug, searchInput, catalog, navigate]);

  const activeSlug = slug || null;

  const { data: player, isLoading: playerLoading } = usePlayer(activeSlug);
  const { data: nicknames, isLoading: nicknamesLoading } = useNicknames(activeSlug);

  // If we're resolving a legacy ?searchBar=... query
  if (!activeSlug && searchInput) {
    if (catalogLoading) {
      return (
        <main>
          <Header />
          <section className="nickname-wrapper">
            <div className="nicknameSection">
              <div style={{ padding: "2rem", textAlign: "center" }}>Loading...</div>
            </div>
          </section>
          <Footer />
        </main>
      );
    }
    if (catalog && catalog.players) {
      const fuse = new Fuse(catalog.players, {
        keys: ["name"],
        shouldSort: true,
        threshold: 0.4,
      });
      const results = fuse.search(searchInput);
      if (results.length === 0) {
        const activeWithNicknames = catalog.players.filter(
          (p) => p.isActive && (p.nicknameCount || 0) > 0
        );
        const suggestions = (
          activeWithNicknames.length > 0 ? activeWithNicknames : catalog.players
        ).slice(0, 5);

        return (
          <main>
            <Header />
            <section className="nickname-wrapper">
              <div className="nicknameSection">
                <div className="playerLeft">
                  <Search />
                  <div className="no-player-found">
                    <h2>No player found</h2>
                    <p>No match for &ldquo;{searchInput}&rdquo;. Try one of these players:</p>
                    {suggestions.map((p) => (
                      <button
                        type="button"
                        key={p.slug}
                        className="search-suggestion"
                        onClick={() => navigate(`/player/${p.slug}`)}
                      >
                        {p.name} — {p.position}
                        {p.teamAbbr ? `, ${p.teamAbbr}` : ""}
                      </button>
                    ))}
                  </div>
                </div>
              </div>
            </section>
            <Footer />
          </main>
        );
      }
    }
    return null;
  }

  if (!activeSlug) {
    return (
      <main>
        <Header />
        <section className="nickname-wrapper">
          <div className="nicknameSection">
            <div className="playerLeft">
              <Search />
              <div className="no-player-found">
                <h2>No player selected</h2>
                <p>Use the search bar above to find a player.</p>
              </div>
            </div>
          </div>
        </section>
        <Footer />
      </main>
    );
  }

  if (playerLoading || nicknamesLoading) {
    return (
      <main>
        <Header />
        <section className="nickname-wrapper">
          <div className="nicknameSection">
            <div style={{ padding: "2rem", textAlign: "center" }}>Loading...</div>
          </div>
        </section>
        <Footer />
      </main>
    );
  }

  if (!player) {
    return (
      <main>
        <Header />
        <section className="nickname-wrapper">
          <div className="nicknameSection">
            <div className="playerLeft">
              <Search />
              <div className="no-player-found">
                <h2>Player not found</h2>
                <p>The player &ldquo;{activeSlug}&rdquo; could not be found.</p>
              </div>
            </div>
          </div>
        </section>
        <Footer />
      </main>
    );
  }

  return (
    <main>
      <Header />
      <section className="nickname-wrapper">
        <div className="nicknameSection">
          <div className="playerLeft">
            <Search />
            <div className="pillMenu">
              <PillMenu />
            </div>
            <div className="playerLeft__card">
              <PlayerSmall player={player} />
            </div>
          </div>
          <div className="playerRight">
            <Nickname
              nicknames={nicknames || []}
              playerSlug={activeSlug}
            />
          </div>
        </div>
      </section>
      <Footer />
    </main>
  );
}
