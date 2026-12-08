import React, { useState, useRef, useEffect, useCallback, useMemo } from "react";
import { useNavigate } from "react-router-dom";
import { usePlayerCatalog } from "../hooks/usePlayers";
import Fuse from "fuse.js";

export default function Search() {
  const { data: catalog, isLoading } = usePlayerCatalog();
  const navigate = useNavigate();
  const [query, setQuery] = useState("");
  const [isOpen, setIsOpen] = useState(false);
  const [activeIndex, setActiveIndex] = useState(-1);
  const inputRef = useRef(null);
  const dropdownRef = useRef(null);

  const players = useMemo(() => catalog?.players || [], [catalog]);

  const fuse = useMemo(() => {
    if (!players.length) return null;
    return new Fuse(players, {
      keys: ["name"],
      shouldSort: true,
      threshold: 0.4,
    });
  }, [players]);

  const results = useMemo(() => {
    if (!players.length) return [];
    const trimmed = query.trim();
    if (!trimmed) {
      return players.filter((p) => p.isActive).slice(0, 8);
    }
    if (!fuse) return [];
    return fuse
      .search(trimmed)
      .slice(0, 10)
      .map((r) => r.item);
  }, [query, players, fuse]);

  const handleSearch = useCallback((value) => {
    setQuery(value);
    setIsOpen(true);
    setActiveIndex(-1);
  }, []);

  const selectPlayer = useCallback(
    (player) => {
      setQuery("");
      setIsOpen(false);
      setActiveIndex(-1);
      navigate(`/player/${player.slug}`);
    },
    [navigate]
  );

  const submitQuery = useCallback(() => {
    const trimmed = query.trim();
    if (!trimmed) return;
    if (results.length > 0) {
      selectPlayer(results[0]);
      return;
    }
    if (fuse) {
      const searchResults = fuse.search(trimmed);
      if (searchResults.length > 0) {
        selectPlayer(searchResults[0].item);
        return;
      }
    }
    setIsOpen(false);
    setActiveIndex(-1);
    navigate(`/player?searchBar=${encodeURIComponent(trimmed)}`);
  }, [query, results, fuse, selectPlayer, navigate]);

  const handleKeyDown = useCallback(
    (e) => {
      if (!isOpen || results.length === 0) {
        if (e.key === "Enter" && query.trim()) {
          e.preventDefault();
          submitQuery();
        }
        return;
      }

      switch (e.key) {
        case "ArrowDown":
          e.preventDefault();
          setActiveIndex((prev) =>
            prev < results.length - 1 ? prev + 1 : 0
          );
          break;
        case "ArrowUp":
          e.preventDefault();
          setActiveIndex((prev) =>
            prev > 0 ? prev - 1 : results.length - 1
          );
          break;
        case "Enter":
          e.preventDefault();
          if (activeIndex >= 0 && activeIndex < results.length) {
            selectPlayer(results[activeIndex]);
          } else {
            submitQuery();
          }
          break;
        case "Escape":
          setIsOpen(false);
          setActiveIndex(-1);
          break;
        default:
          break;
      }
    },
    [isOpen, results, activeIndex, query, submitQuery, selectPlayer]
  );

  // Close dropdown on outside click
  useEffect(() => {
    function handleClickOutside(e) {
      if (
        dropdownRef.current &&
        !dropdownRef.current.contains(e.target) &&
        inputRef.current &&
        !inputRef.current.contains(e.target)
      ) {
        setIsOpen(false);
      }
    }
    document.addEventListener("mousedown", handleClickOutside);
    return () => document.removeEventListener("mousedown", handleClickOutside);
  }, []);

  return (
    <div className="searchBarContainer" style={{ position: "relative" }}>
      <input
        ref={inputRef}
        autoComplete="off"
        placeholder={isLoading ? "Loading players..." : "Enter Player Name"}
        name="searchBar"
        id="searchBar"
        className="search"
        value={query}
        onChange={(e) => handleSearch(e.target.value)}
        onFocus={() => {
          if (results.length > 0) setIsOpen(true);
        }}
        onBlur={(e) => {
          if (!dropdownRef.current?.contains(e.relatedTarget)) {
            setIsOpen(false);
          }
        }}
        onKeyDown={handleKeyDown}
        disabled={isLoading}
        role="combobox"
        aria-expanded={isOpen && results.length > 0}
        aria-autocomplete="list"
        aria-controls="search-results-list"
      />
      <img
        src="/svg/search.svg"
        alt="Search Icon"
        className="searchBarContainer__icon"
        onClick={submitQuery}
        style={{ cursor: "pointer" }}
      />
      {isOpen && results.length > 0 && (
        <div
          id="search-results-list"
          role="listbox"
          className="search-dropdown"
          ref={dropdownRef}
        >
          {results.map((p, idx) => (
            <div
              key={p.slug}
              role="option"
              aria-selected={idx === activeIndex}
              className={`search-dropdown__item ${
                idx === activeIndex ? "search-dropdown__item--active" : ""
              } ${!p.isActive ? "search-dropdown__item--legacy" : ""}`}
              onMouseEnter={() => setActiveIndex(idx)}
              onMouseDown={(e) => {
                e.preventDefault();
                selectPlayer(p);
              }}
            >
              <span className="search-dropdown__name">{p.name}</span>
              <span className="search-dropdown__meta">
                {[p.position, p.teamAbbr, !p.isActive ? "Legacy" : null]
                  .filter(Boolean)
                  .join(" · ")}
              </span>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
