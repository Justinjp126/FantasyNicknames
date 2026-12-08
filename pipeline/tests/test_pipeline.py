"""Unit tests for the FantasyNicknames Python pipeline.

Run with:
    python3 -m unittest discover -s pipeline/tests -v
"""
from __future__ import annotations

import io
import os
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import requests
from PIL import Image

# Ensure repo root is on sys.path
REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from pipeline.config import (
    NFL_TEAMS,
    SLEEPER_TEAM_ABBR_MAP,
    get_team_info,
    legacy_team_to_abbr,
)
from pipeline.extractors import (
    clean_nickname_candidate,
    extract_for_url,
    extract_from_cheatsheetwarroom,
    extract_from_fanduel,
    extract_from_flurrysports,
    extract_from_reddit_json,
    extract_from_reddit_rss,
    extract_from_sportskeeda,
    extract_generic_html,
    identify_source,
)
from pipeline.headshots import (
    CANVAS_HEIGHT,
    CANVAS_WIDTH,
    process_player as process_headshot_player,
    resize_to_canvas,
    should_refresh_headshot,
)
from pipeline.llm_extractor import (
    extract_nicknames_with_llm,
    filter_grounded_nicknames,
    verify_grounded,
)
from pipeline.models import (
    PlayerDoc,
    make_headshot_key,
    make_nickname_id,
    make_slug,
    normalize_nickname,
    normalize_player_name,
    to_iso_timestamp,
)
from pipeline.scrape_nicknames import (
    BROWSER_HEADERS,
    HOST_FAILURE_THRESHOLD,
    REDDIT_HEADERS,
    REQUEST_TIMEOUT,
    discover_fantasy_site_urls,
    discover_reddit_threads,
    fetch_source,
)
from pipeline.sync_roster import (
    fetch_espn_athlete_status,
    sync_existing_remaining_players,
)


class TestModelsAndHelpers(unittest.TestCase):
    def test_make_slug(self) -> None:
        self.assertEqual(make_slug("Patrick Mahomes"), "patrick-mahomes")
        self.assertEqual(make_slug("Ja'Marr Chase"), "jamarr-chase")
        self.assertEqual(make_slug("Clyde Edwards-Helaire"), "clyde-edwards-helaire")
        self.assertEqual(make_slug("D.K. Metcalf"), "dk-metcalf")
        self.assertEqual(make_slug("A.J. Brown"), "aj-brown")
        self.assertEqual(make_slug("Amon-Ra St. Brown"), "amon-ra-st-brown")
        self.assertEqual(make_slug("  D'Andre   Swift  "), "dandre-swift")

    def test_normalize_nickname(self) -> None:
        self.assertEqual(normalize_nickname("  Mahomes Alone! "), "mahomes alone")
        self.assertEqual(normalize_nickname("Ja'Marr-velous..."), "jamarrvelous")
        self.assertEqual(normalize_nickname("Showtime   Mahomes"), "showtime mahomes")
        self.assertEqual(normalize_nickname("MAHOMES ALONE"), "mahomes alone")

    def test_make_nickname_id(self) -> None:
        id1 = make_nickname_id("Mahomes Alone!")
        id2 = make_nickname_id("  mahomes alone  ")
        id3 = make_nickname_id("Showtime Mahomes")
        self.assertEqual(len(id1), 12)
        self.assertRegex(id1, r"^[0-9a-f]{12}$")
        self.assertEqual(id1, id2)
        self.assertNotEqual(id1, id3)

    def test_make_headshot_key(self) -> None:
        self.assertEqual(make_headshot_key("patrick-mahomes"), "patrick-mahomes")

    def test_normalize_player_name(self) -> None:
        self.assertEqual(normalize_player_name("A.J. Brown"), normalize_player_name("AJ Brown"))
        self.assertEqual(normalize_player_name("T.J. Hockenson"), normalize_player_name("TJ Hockenson"))
        self.assertEqual(normalize_player_name("Aaron Jones Sr."), normalize_player_name("Aaron Jones"))
        self.assertEqual(normalize_player_name("Deebo Samuel Sr."), normalize_player_name("Deebo Samuel"))
        self.assertEqual(normalize_player_name("Kyle Pitts Sr."), normalize_player_name("Kyle Pitts"))
        self.assertEqual(normalize_player_name("Kenneth Walker III"), normalize_player_name("Kenneth Walker"))

    def test_catalog_entry_includes_created_at(self) -> None:
        dt = datetime(2026, 9, 1, 12, 0, 0, tzinfo=timezone.utc)
        player = PlayerDoc(
            slug="patrick-mahomes",
            name="Patrick Mahomes",
            position="QB",
            teamAbbr="KC",
            createdAt=dt,
        )
        entry = player.to_catalog_entry()
        self.assertEqual(entry["createdAt"], "2026-09-01T12:00:00+00:00")
        self.assertEqual(to_iso_timestamp(dt), "2026-09-01T12:00:00+00:00")


class TestNFLTeamMappings(unittest.TestCase):
    EXPECTED_CSS_CLASSES = {
        "ravens", "bengals", "browns", "steelers",
        "bills", "dolphins", "patriots", "jets",
        "texans", "colts", "jaguars", "titans",
        "broncos", "chiefs", "raiders", "chargers",
        "bears", "lions", "packers", "vikings",
        "cowboys", "giants", "eagles", "commanders",
        "falcons", "panthers", "saints", "buccaneers",
        "cardinals", "rams", "fourtyniners", "seahawks",
    }

    def test_all_32_teams_present(self) -> None:
        self.assertEqual(len(NFL_TEAMS), 32)
        css_classes = {info.css_class for info in NFL_TEAMS.values()}
        self.assertEqual(css_classes, self.EXPECTED_CSS_CLASSES)

        for abbr, info in NFL_TEAMS.items():
            self.assertTrue(info.city, f"{abbr} missing city")
            self.assertTrue(info.name, f"{abbr} missing name")
            self.assertTrue(info.logo_key, f"{abbr} missing logo_key")
            self.assertTrue(info.css_class, f"{abbr} missing css_class")
            # Every canonical team should round-trip through legacy_team_to_abbr
            self.assertEqual(legacy_team_to_abbr(f"{info.city}, {info.name}"), abbr)

    def test_sf_and_was_edge_cases(self) -> None:
        sf = get_team_info("SF")
        self.assertIsNotNone(sf)
        self.assertEqual(sf.city, "San Francisco")
        self.assertEqual(sf.name, "49ers")
        self.assertEqual(sf.logo_key, "49ers")
        self.assertEqual(sf.css_class, "fourtyniners")

        was = get_team_info("WAS")
        self.assertIsNotNone(was)
        self.assertEqual(was.city, "Washington")
        self.assertEqual(was.name, "Commanders")
        self.assertEqual(was.logo_key, "commanders")
        self.assertEqual(was.css_class, "commanders")

    def test_legacy_typos_and_sleeper_map(self) -> None:
        self.assertEqual(legacy_team_to_abbr("Detriot, Lions"), "DET")
        self.assertEqual(legacy_team_to_abbr("San Francisco, 49ers"), "SF")
        self.assertEqual(legacy_team_to_abbr("Oakland, Raiders"), "LV")
        for sleeper_abbr, canonical in SLEEPER_TEAM_ABBR_MAP.items():
            self.assertIn(canonical, NFL_TEAMS, f"Sleeper {sleeper_abbr} -> unknown {canonical}")


class TestExtractors(unittest.TestCase):
    def test_clean_nickname_candidate(self) -> None:
        self.assertEqual(clean_nickname_candidate("1. Mahomes Alone", "Patrick Mahomes"), "Mahomes Alone")
        self.assertEqual(clean_nickname_candidate('  • "Showtime Mahomes"  ', "Patrick Mahomes"), "Showtime Mahomes")
        self.assertIsNone(clean_nickname_candidate("Patrick Mahomes", "Patrick Mahomes"))
        self.assertIsNone(clean_nickname_candidate("Check out https://example.com for more", "Patrick Mahomes"))
        self.assertIsNone(clean_nickname_candidate("Best Fantasy Football Team Names 2026", "Patrick Mahomes"))

    def test_sportskeeda_extractor(self) -> None:
        html = """
        <html><body><article><div class="article-content">
          <h1>Best Patrick Mahomes Fantasy Football Team Names</h1>
          <ul>
            <li>1. Mahomes Alone</li>
            <li>2. Rolling with the Mahomes</li>
            <li>3. Country Roads, Take Mahomes</li>
            <li>4. Mahomes Depot - a hilarious pun referencing the hardware store chain</li>
          </ul>
        </div></article></body></html>
        """
        nicks, conf = extract_from_sportskeeda(html, "Patrick Mahomes")
        self.assertGreaterEqual(conf, 0.75)
        self.assertIn("Mahomes Alone", nicks)
        self.assertIn("Rolling with the Mahomes", nicks)
        self.assertIn("Country Roads, Take Mahomes", nicks)
        self.assertIn("Mahomes Depot", nicks)

    def test_cheatsheetwarroom_section_extractor(self) -> None:
        html = """
        <html><body><main class="entry-content">
          <h1>2026 NFL Fantasy Team Names</h1>
          <h2>Josh Allen</h2>
          <ul><li>Allen Wrench</li><li>The Josh Pit</li></ul>
          <h2>Ja'Marr Chase</h2>
          <ul>
            <li>Chase the Bag</li>
            <li>Cut to the Chase</li>
            <li>Ja'Marrvelous</li>
          </ul>
          <h2>Justin Jefferson</h2>
          <ul><li>Griddy Committee</li></ul>
        </main></body></html>
        """
        nicks, conf = extract_from_cheatsheetwarroom(html, "Ja'Marr Chase")
        self.assertGreaterEqual(conf, 0.75)
        self.assertEqual(nicks, ["Chase the Bag", "Cut to the Chase", "Ja'Marrvelous"])
        self.assertNotIn("Allen Wrench", nicks)
        self.assertNotIn("Griddy Committee", nicks)

    def test_flurrysports_and_fanduel_extractors(self) -> None:
        flurry_html = """
        <article class="entry-content">
          <h1>Bijan Robinson Fantasy Team Names</h1>
          <ol>
            <li>Bijan Mustard</li>
            <li>Grey Poupon Bijan</li>
            <li>Bijan Beliefs</li>
          </ol>
        </article>
        """
        nicks, conf = extract_from_flurrysports(flurry_html, "Bijan Robinson")
        self.assertGreaterEqual(conf, 0.75)
        self.assertEqual(len(nicks), 3)

        fd_html = """
        <article class="article-body">
          <h1>CeeDee Lamb Fantasy Team Names</h1>
          <ul><li>Silence of the Lambs</li><li>CeeDee's Nuts</li><li>Burn the CeeDees</li></ul>
        </article>
        """
        fd_nicks, fd_conf = extract_from_fanduel(fd_html, "CeeDee Lamb")
        self.assertGreaterEqual(fd_conf, 0.75)
        self.assertIn("Silence of the Lambs", fd_nicks)

    def test_flurrysports_stops_before_unrelated_h3_sections(self) -> None:
        html = """
        <html><body><article class="entry-content">
          <h1>Bijan Robinson Fantasy Football Team Names</h1>
          <h2>Bijan Robinson Fantasy Football Team Names 2025</h2>
          <ul>
            <li>Bijan Mustard</li>
            <li>To Infinity and Bijan</li>
            <li>Bed, Bath &amp; Bijan</li>
          </ul>
          <h3>Get the Award-Winning Fantasy Football Draft Kit!</h3>
          <h3>Atlanta Falcons Fantasy Football Team Names</h3>
          <ul>
            <li>Penix Envy</li>
            <li>London Calling</li>
          </ul>
          <h3>Best Fantasy Football Team Names</h3>
          <ul>
            <li>Nacua Matata</li>
            <li>CeeDee's Nuts</li>
          </ul>
        </article></body></html>
        """
        nicks, conf = extract_from_flurrysports(html, "Bijan Robinson")
        self.assertGreaterEqual(conf, 0.75)
        self.assertEqual(
            nicks,
            ["Bijan Mustard", "To Infinity and Bijan", "Bed, Bath & Bijan"],
        )
        self.assertNotIn("Penix Envy", nicks)
        self.assertNotIn("London Calling", nicks)
        self.assertNotIn("Nacua Matata", nicks)
        self.assertNotIn("CeeDee's Nuts", nicks)

    def test_dedicated_article_fallback_skips_unrelated_h3_sections(self) -> None:
        html = """
        <html><body><article class="entry-content">
          <h1>Bijan Robinson Fantasy Football Team Names</h1>
          <ul>
            <li>Bijan Mustard</li>
            <li>Bijan Impossible</li>
          </ul>
          <h3>Atlanta Falcons Fantasy Football Team Names</h3>
          <ul>
            <li>Penix Envy</li>
          </ul>
          <h3>Best Fantasy Football Team Names</h3>
          <ul>
            <li>Nacua Matata</li>
          </ul>
        </article></body></html>
        """
        nicks, conf = extract_from_flurrysports(html, "Bijan Robinson")
        self.assertEqual(nicks, ["Bijan Mustard", "Bijan Impossible"])
        self.assertNotIn("Penix Envy", nicks)
        self.assertNotIn("Nacua Matata", nicks)

    def test_reddit_json_extractor(self) -> None:
        payload = [
            {"data": {"children": [{"data": {"title": "Best Bijan Robinson team names?"}}]}},
            {
                "data": {
                    "children": [
                        {"kind": "t1", "data": {"author": "AutoModerator", "score": 1, "body": "Please use the index thread."}},
                        {"kind": "t1", "data": {"author": "user1", "score": 45, "body": "Bijan Mustard"}},
                        {
                            "kind": "t1",
                            "data": {
                                "author": "user2",
                                "score": 20,
                                "body": 'I went with "Pardon Me, Do You Have Any Bijan?" last year',
                            },
                        },
                        {
                            "kind": "t1",
                            "data": {
                                "author": "user3",
                                "score": 12,
                                "body": "- Bijan Solo\n- Hook Em Bijan",
                            },
                        },
                    ]
                }
            },
        ]
        nicks, conf, source = extract_for_url(
            "https://www.reddit.com/r/fantasyfootball/comments/abc123/bijan.json",
            payload,
            "Bijan Robinson",
        )
        self.assertEqual(source, "reddit")
        self.assertLessEqual(conf, 0.55)  # Reddit triggers LLM fallback when available
        self.assertIn("Bijan Mustard", nicks)
        self.assertIn("Bijan Solo", nicks)
        self.assertIn("Hook Em Bijan", nicks)

    def test_generic_html_fallback(self) -> None:
        html = """
        <main>
          <h1>Lamar Jackson Team Names</h1>
          <ul><li>Lamarvelous</li><li>Action Jackson</li></ul>
        </main>
        """
        nicks, conf = extract_generic_html(html, "Lamar Jackson")
        self.assertLessEqual(conf, 0.60)
        self.assertIn("Lamarvelous", nicks)

    def test_identify_source_domains(self) -> None:
        self.assertEqual(
            identify_source("https://flurrysports.org/bijan-robinson-fantasy-football-team-names/"),
            "flurrysports",
        )
        self.assertEqual(
            identify_source("https://www.flurrysports.com/some-article/"),
            "flurrysports",
        )
        self.assertEqual(
            identify_source("https://www.cheatsheetwarroom.com/blog/fantasy-football/names/running-back-names/bijan-robinson"),
            "cheatsheetwarroom",
        )
        self.assertEqual(
            identify_source("https://www.ranker.com/list/best-bijan-robinson-fantasy-name/pedro-cerrano"),
            "ranker",
        )
        self.assertEqual(
            identify_source("https://dknetwork.draftkings.com/fantasy-football-team-names/"),
            "draftkings",
        )
        self.assertEqual(
            identify_source("https://www.fantasypros.com/nfl/fantasy-football-team-names.php"),
            "fantasypros",
        )

    def test_reddit_rss_extractor_and_dispatch(self) -> None:
        rss_xml = """<?xml version="1.0" encoding="UTF-8"?>
        <feed xmlns="http://www.w3.org/2005/Atom">
          <entry>
            <title>Best Puka Nacua team names?</title>
            <content type="html">&lt;p&gt;Nacua Matata&lt;/p&gt;</content>
          </entry>
          <entry>
            <title>Comment by user</title>
            <content type="html">&lt;ul&gt;&lt;li&gt;Pukachu&lt;/li&gt;&lt;li&gt;Apukalypse Now&lt;/li&gt;&lt;/ul&gt;</content>
          </entry>
        </feed>
        """
        nicks, conf, source = extract_for_url(
            "https://www.reddit.com/r/fantasyfootball/comments/xyz/puka.rss",
            rss_xml,
            "Puka Nacua",
        )
        self.assertEqual(source, "reddit")
        self.assertLessEqual(conf, 0.55)
        self.assertIn("Nacua Matata", nicks)
        self.assertIn("Pukachu", nicks)
        self.assertIn("Apukalypse Now", nicks)


class TestSourceDiscoveryAndHeaders(unittest.TestCase):
    def test_discover_fantasy_site_urls_position_patterns(self) -> None:
        cases = [
            ("patrick-mahomes", "Patrick Mahomes", "QB", "quarterback-names"),
            ("bijan-robinson", "Bijan Robinson", "RB", "running-back-names"),
            ("puka-nacua", "Puka Nacua", "WR", "wide-receiver-names"),
            ("george-kittle", "George Kittle", "TE", "tight-end-names"),
        ]
        for slug, name, pos, expected_pos_slug in cases:
            urls = discover_fantasy_site_urls(slug, name, position=pos)
            self.assertIn(
                f"https://www.cheatsheetwarroom.com/blog/fantasy-football/names/{expected_pos_slug}/{slug}",
                urls,
            )
            self.assertIn(
                f"https://www.cheatsheetwarroom.com/blog/fantasy-football/names/{slug}-fantasy-team-names",
                urls,
            )
            self.assertIn(
                f"https://www.ranker.com/list/best-{slug}-fantasy-name/pedro-cerrano",
                urls,
            )
            self.assertIn(
                f"https://flurrysports.org/{slug}-fantasy-football-team-names/",
                urls,
            )

    def test_browser_and_reddit_headers_separated(self) -> None:
        self.assertNotEqual(BROWSER_HEADERS["User-Agent"], REDDIT_HEADERS["User-Agent"])
        self.assertIn("Mozilla/5.0", BROWSER_HEADERS["User-Agent"])
        self.assertIn("Referer", BROWSER_HEADERS)
        self.assertIn("Accept-Language", BROWSER_HEADERS)

    def test_reddit_403_falls_back_to_rss_in_discovery_and_fetch(self) -> None:
        search_rss = """<?xml version="1.0" encoding="UTF-8"?>
        <feed xmlns="http://www.w3.org/2005/Atom">
          <entry>
            <link href="https://www.reddit.com/r/fantasyfootball/comments/abc123/puka_nacua_names/" />
          </entry>
        </feed>
        """
        thread_rss = """<?xml version="1.0" encoding="UTF-8"?>
        <feed xmlns="http://www.w3.org/2005/Atom">
          <entry><content type="html">&lt;p&gt;Nacua Matata&lt;/p&gt;</content></entry>
        </feed>
        """ + (" " * 100)

        mock_session = MagicMock()
        mock_session.get.side_effect = [
            SimpleNamespace(status_code=403, text="Blocked", headers={}),
            SimpleNamespace(status_code=200, text=search_rss, headers={"Content-Type": "application/atom+xml"}),
            SimpleNamespace(status_code=403, text="Blocked", headers={}),
            SimpleNamespace(status_code=200, text=search_rss, headers={"Content-Type": "application/atom+xml"}),
        ]

        with patch("pipeline.scrape_nicknames.time.sleep"):
            urls = discover_reddit_threads(mock_session, "Puka Nacua", verbose=False)
        self.assertIn(
            "https://www.reddit.com/r/fantasyfootball/comments/abc123/puka_nacua_names.rss",
            urls,
        )

        # Also test fetch_source falling back from .json 403 -> .rss 200
        mock_fetch_session = MagicMock()
        mock_fetch_session.get.side_effect = [
            SimpleNamespace(status_code=403, text="Blocked", headers={}),
            SimpleNamespace(status_code=200, text=thread_rss, headers={"Content-Type": "application/atom+xml"}),
        ]
        fetched = fetch_source(
            mock_fetch_session,
            "https://www.reddit.com/r/fantasyfootball/comments/abc123/puka_nacua_names.json",
            verbose=False,
        )
        self.assertIsNotNone(fetched)
        content, raw_text = fetched
        self.assertIn("Nacua Matata", raw_text)
        self.assertIn("Nacua Matata", str(content))

    def test_host_circuit_breaker_skips_after_repeated_timeouts(self) -> None:
        self.assertEqual(REQUEST_TIMEOUT, (5, 10))
        self.assertEqual(HOST_FAILURE_THRESHOLD, 2)

        host_failures: dict = {}
        mock_session = MagicMock()
        mock_session.get.side_effect = [
            requests.ConnectTimeout("connect timed out"),
            requests.ReadTimeout("read timed out"),
            # A 3rd call to the same host must NOT happen
            SimpleNamespace(status_code=200, text="should not be called", headers={}),
        ]

        url1 = "https://www.cheatsheetwarroom.com/blog/fantasy-football/names/running-back-names/bijan-robinson"
        url2 = "https://www.cheatsheetwarroom.com/blog/fantasy-football/names/bijan-robinson-fantasy-team-names"
        url3 = "https://www.cheatsheetwarroom.com/blog/fantasy-football/names/wide-receiver-names/puka-nacua"

        self.assertIsNone(fetch_source(mock_session, url1, verbose=False, host_failures=host_failures))
        self.assertIsNone(fetch_source(mock_session, url2, verbose=False, host_failures=host_failures))
        self.assertEqual(host_failures["www.cheatsheetwarroom.com"], 2)

        # Third request to same host is skipped immediately without calling session.get
        self.assertIsNone(fetch_source(mock_session, url3, verbose=False, host_failures=host_failures))
        self.assertEqual(mock_session.get.call_count, 2)

        # Different host still executes normally
        other_session = MagicMock()
        other_session.get.return_value = SimpleNamespace(
            status_code=200,
            text="<html><body><h1>Ok</h1><p>" + ("x" * 220) + "</p></body></html>",
            headers={"Content-Type": "text/html"},
        )
        res = fetch_source(
            other_session,
            "https://flurrysports.org/puka-nacua-fantasy-football-team-names/",
            verbose=False,
            host_failures=host_failures,
        )
        self.assertIsNotNone(res)
        self.assertEqual(other_session.get.call_count, 1)


class TestLLMGroundingVerifier(unittest.TestCase):
    RAW_SOURCE = (
        "POST TITLE: Best Patrick Mahomes fantasy team names?\n\n"
        "[score=52] 1. Mahomes Alone\n"
        "2. Showtime Mahomes\n"
        "3. Country Roads, Take Mahomes\n\n"
        "[score=14] Someone in my league uses \"Mahomes Depot\" and it cracks me up.\n"
        + (" filler word" * 40)
        + "\n[score=3] Random comment about a wizard trophy in another league."
    )

    def test_verbatim_candidates_pass_grounding(self) -> None:
        self.assertTrue(verify_grounded("Mahomes Alone", self.RAW_SOURCE))
        self.assertTrue(verify_grounded("Showtime Mahomes", self.RAW_SOURCE))
        self.assertTrue(verify_grounded("Country Roads, Take Mahomes", self.RAW_SOURCE))
        self.assertTrue(verify_grounded("Mahomes Depot", self.RAW_SOURCE))

    def test_hallucinated_candidates_rejected(self) -> None:
        # Completely invented nickname not in source text
        self.assertFalse(verify_grounded("Patrick's Touchdown Factory", self.RAW_SOURCE))
        self.assertFalse(verify_grounded("Mahomes Magic Kingdom", self.RAW_SOURCE))
        # Stitched from distant tokens ("Mahomes" at start, "wizard" > 40 tokens later)
        self.assertFalse(verify_grounded("Mahomes Wizard", self.RAW_SOURCE))

    def test_filter_grounded_separates_valid_and_hallucinated(self) -> None:
        candidates = [
            "1. Mahomes Alone",
            "Mahomes Depot",
            "Invented Quantum Mahomes",
            "Patrick Mahomes",  # player's own bare name should be rejected
            "Mahomes Wizard",   # stitched across distant paragraphs
        ]
        accepted, rejected = filter_grounded_nicknames(
            candidates,
            self.RAW_SOURCE,
            player_name="Patrick Mahomes",
        )
        self.assertEqual(accepted, ["Mahomes Alone", "Mahomes Depot"])
        self.assertEqual(len(rejected), 3)

    def test_graceful_skip_without_api_key(self) -> None:
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("ANTHROPIC_API_KEY", None)
            result = extract_nicknames_with_llm(self.RAW_SOURCE, "Patrick Mahomes")
            self.assertEqual(result, [])

    def test_mocked_llm_response_rejects_hallucinations(self) -> None:
        mock_client = MagicMock()
        mock_block = SimpleNamespace(
            type="text",
            text='{"nicknames": ["Mahomes Alone", "Mahomes Depot", "Hallucinated Rocket Arm"]}',
        )
        mock_client.messages.create.return_value = SimpleNamespace(content=[mock_block])

        # Patch _call_anthropic's transient error lookup so test runs even if anthropic SDK isn't installed
        with patch("pipeline.llm_extractor._call_anthropic", return_value=mock_block.text):
            extracted = extract_nicknames_with_llm(
                self.RAW_SOURCE,
                "Patrick Mahomes",
                client=mock_client,
            )
        self.assertEqual(extracted, ["Mahomes Alone", "Mahomes Depot"])


class TestHeadshotResizing(unittest.TestCase):
    def _make_png_bytes(self, width: int, height: int, color=(200, 30, 30, 255)) -> bytes:
        img = Image.new("RGBA", (width, height), color)
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        return buf.getvalue()

    def test_tall_image_resized_to_450x327_transparent_sides(self) -> None:
        # 200x400 tall portrait -> scales to height 327, width 163, centered horizontally
        raw = self._make_png_bytes(200, 400)
        canvas = resize_to_canvas(raw)
        self.assertEqual(canvas.size, (CANVAS_WIDTH, CANVAS_HEIGHT))
        self.assertEqual(canvas.mode, "RGBA")

        # Left and right edges should be transparent
        self.assertEqual(canvas.getpixel((0, 150))[3], 0)
        self.assertEqual(canvas.getpixel((CANVAS_WIDTH - 1, 150))[3], 0)
        # Center bottom pixel should be opaque
        self.assertEqual(canvas.getpixel((CANVAS_WIDTH // 2, CANVAS_HEIGHT - 1))[3], 255)

    def test_wide_image_bottom_aligned_with_transparent_top(self) -> None:
        # 900x300 wide image -> scales to width 450, height 150, bottom-aligned (y=177..327)
        raw = self._make_png_bytes(900, 300)
        canvas = resize_to_canvas(raw)
        self.assertEqual(canvas.size, (CANVAS_WIDTH, CANVAS_HEIGHT))
        self.assertEqual(canvas.mode, "RGBA")

        # Top row must be transparent
        self.assertEqual(canvas.getpixel((CANVAS_WIDTH // 2, 0))[3], 0)
        self.assertEqual(canvas.getpixel((CANVAS_WIDTH // 2, 100))[3], 0)
        # Bottom row must be opaque (bottom-aligned)
        self.assertEqual(canvas.getpixel((CANVAS_WIDTH // 2, CANVAS_HEIGHT - 1))[3], 255)
        self.assertEqual(canvas.getpixel((0, CANVAS_HEIGHT - 1))[3], 255)
        self.assertEqual(canvas.getpixel((CANVAS_WIDTH - 1, CANVAS_HEIGHT - 1))[3], 255)

    def test_headshot_refresh_triggers_and_persistence(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            hdir = Path(tmpdir)
            png_path = hdir / "najee-harris.png"
            webp_path = hdir / "najee-harris.webp"

            # Missing files -> should refresh
            self.assertTrue(should_refresh_headshot(png_path, webp_path, force=False, team_abbr="NYG"))

            # Create existing files on disk
            png_path.write_bytes(b"old-png")
            webp_path.write_bytes(b"old-webp")

            # Matching team & no flag -> no refresh
            self.assertFalse(
                should_refresh_headshot(
                    png_path,
                    webp_path,
                    force=False,
                    team_abbr="NYG",
                    headshot_team_abbr="NYG",
                    needs_headshot_refresh=False,
                )
            )
            # needsHeadshotRefresh=True -> triggers refresh
            self.assertTrue(
                should_refresh_headshot(
                    png_path,
                    webp_path,
                    force=False,
                    team_abbr="NYG",
                    headshot_team_abbr="NYG",
                    needs_headshot_refresh=True,
                )
            )
            # headshotTeamAbbr != teamAbbr -> triggers refresh
            self.assertTrue(
                should_refresh_headshot(
                    png_path,
                    webp_path,
                    force=False,
                    team_abbr="NYG",
                    headshot_team_abbr="PIT",
                    needs_headshot_refresh=False,
                )
            )

            # Dry run must not write to disk or Firestore
            mock_db = MagicMock()
            ok = process_headshot_player(
                slug="najee-harris",
                espn_id=4241457,
                sleeper_id="7528",
                force=False,
                dry_run=True,
                db=mock_db,
                team_abbr="NYG",
                headshot_team_abbr="PIT",
                needs_headshot_refresh=True,
                headshots_dir=hdir,
            )
            self.assertTrue(ok)
            self.assertEqual(png_path.read_bytes(), b"old-png")
            mock_db.collection.assert_not_called()

            # Live run with mocked image download overwrites files and clears flag
            sample_png = self._make_png_bytes(100, 100)
            with patch("pipeline.headshots.download_image", return_value=sample_png):
                ok = process_headshot_player(
                    slug="najee-harris",
                    espn_id=4241457,
                    sleeper_id="7528",
                    force=False,
                    dry_run=False,
                    db=mock_db,
                    team_abbr="NYG",
                    headshot_team_abbr="PIT",
                    needs_headshot_refresh=True,
                    headshots_dir=hdir,
                )
            self.assertTrue(ok)
            self.assertNotEqual(png_path.read_bytes(), b"old-png")
            doc_ref = mock_db.collection.return_value.document.return_value
            doc_ref.set.assert_called_once_with(
                {"headshotTeamAbbr": "NYG", "needsHeadshotRefresh": False},
                merge=True,
            )


class TestRosterSyncRemainingAndESPN(unittest.TestCase):
    def test_existing_player_outside_top_n_team_change_sets_refresh_without_touching_nicknames(self) -> None:
        now = datetime(2026, 12, 6, 12, 0, 0, tzinfo=timezone.utc)
        existing_by_slug = {
            "najee-harris": {
                "slug": "najee-harris",
                "name": "Najee Harris",
                "sleeperId": "7528",
                "espnId": 4241457,
                "teamAbbr": "PIT",
                "number": 22,
                "nicknameCount": 40,
                "totalUpvotes": 12,
                "createdAt": datetime(2026, 1, 1, tzinfo=timezone.utc),
            }
        }
        sleeper_by_id = {
            "7528": {
                "_sleeper_id": "7528",
                "_full_name": "Najee Harris",
                "active": True,
                "team": "NYG",
                "number": 24,
                "search_rank": 220,
                "espn_id": 4241457,
            }
        }
        espn_rosters = {
            "by_espn_id": {
                4241457: {
                    "espnId": 4241457,
                    "name": "Najee Harris",
                    "position": "RB",
                    "teamAbbr": "NYG",
                    "number": 24,
                }
            },
            "by_name": {},
        }

        mock_db = MagicMock()
        count = sync_existing_remaining_players(
            existing_by_slug=existing_by_slug,
            processed_slugs=set(),
            sleeper_by_id=sleeper_by_id,
            sleeper_by_name={},
            espn_rosters=espn_rosters,
            db=mock_db,
            dry_run=False,
            now=now,
        )
        self.assertEqual(count, 1)
        doc_ref = mock_db.collection.return_value.document.return_value
        mock_db.collection.return_value.document.assert_called_with("najee-harris")
        written_payload = doc_ref.set.call_args.args[0]
        self.assertEqual(doc_ref.set.call_args.kwargs, {"merge": True})
        self.assertEqual(written_payload["teamAbbr"], "NYG")
        self.assertEqual(written_payload["teamCity"], "New York")
        self.assertEqual(written_payload["teamName"], "Giants")
        self.assertEqual(written_payload["isActive"], True)
        self.assertEqual(written_payload["rosterStatus"], "Active")
        self.assertEqual(written_payload["needsHeadshotRefresh"], True)
        # Must NOT touch nicknames, counts, or createdAt
        for forbidden in ("nicknames", "nicknameCount", "totalUpvotes", "createdAt"):
            self.assertNotIn(forbidden, written_payload)

    def test_inactive_free_agent_uses_espn_athlete_status_and_recent_team(self) -> None:
        now = datetime(2026, 12, 6, 12, 0, 0, tzinfo=timezone.utc)
        existing_by_slug = {
            "aaron-rodgers": {
                "slug": "aaron-rodgers",
                "name": "Aaron Rodgers",
                "sleeperId": "96",
                "espnId": 8439,
                "teamAbbr": "GB",
                "number": 12,
                "nicknameCount": 43,
                "totalUpvotes": 0,
            }
        }
        sleeper_by_id = {
            "96": {
                "_sleeper_id": "96",
                "_full_name": "Aaron Rodgers",
                "active": True,
                "team": None,
                "search_rank": 350,
                "espn_id": 8439,
            }
        }

        mock_session = MagicMock()
        mock_session.get.return_value = SimpleNamespace(
            status_code=200,
            raise_for_status=lambda: None,
            json=lambda: {
                "athlete": {
                    "id": "8439",
                    "jersey": "8",
                    "team": {"abbreviation": "PIT"},
                    "status": {"name": "Free Agent"},
                }
            },
        )

        mock_db = MagicMock()
        count = sync_existing_remaining_players(
            existing_by_slug=existing_by_slug,
            processed_slugs=set(),
            sleeper_by_id=sleeper_by_id,
            sleeper_by_name={},
            espn_rosters={"by_espn_id": {}, "by_name": {}},
            db=mock_db,
            dry_run=False,
            now=now,
            athlete_status_fetcher=lambda eid, name: fetch_espn_athlete_status(eid, name, session=mock_session),
        )
        self.assertEqual(count, 1)
        written_payload = mock_db.collection.return_value.document.return_value.set.call_args.args[0]
        self.assertEqual(written_payload["isActive"], False)
        self.assertEqual(written_payload["rosterStatus"], "Free Agent")
        self.assertEqual(written_payload["teamAbbr"], "PIT")
        self.assertEqual(written_payload["teamCity"], "Pittsburgh")
        self.assertEqual(written_payload["teamName"], "Steelers")
        self.assertEqual(written_payload["needsHeadshotRefresh"], True)
        for forbidden in ("nicknames", "nicknameCount", "totalUpvotes", "createdAt"):
            self.assertNotIn(forbidden, written_payload)

    def test_fetch_espn_athlete_status_search_fallback_and_wsh_mapping(self) -> None:
        mock_session = MagicMock()
        mock_session.get.side_effect = [
            SimpleNamespace(
                raise_for_status=lambda: None,
                json=lambda: {
                    "items": [
                        {"id": "12345", "displayName": "Example Player", "sport": "football", "league": "nfl"}
                    ]
                },
            ),
            SimpleNamespace(
                raise_for_status=lambda: None,
                json=lambda: {
                    "athlete": {
                        "id": "12345",
                        "jersey": "17",
                        "team": {"abbreviation": "WSH"},
                        "status": {"name": "Inactive"},
                    }
                },
            ),
        ]
        res = fetch_espn_athlete_status(None, "Example Player", session=mock_session)
        self.assertIsNotNone(res)
        self.assertEqual(res["espnId"], 12345)
        self.assertEqual(res["teamAbbr"], "WAS")
        self.assertEqual(res["number"], 17)
        self.assertEqual(res["rosterStatus"], "Inactive")

    def test_roundup_parenthetical_and_flat_list_extraction(self) -> None:
        html = """
        <article class="entry-content">
          <h1>100 Best Fantasy Football Team Names 2026</h1>
          <ul>
            <li>Gibbs and Pieces ( Jahmyr Gibbs )</li>
            <li>Bowers &amp; Wilkins ( Brock Bowers )</li>
            <li>Maye Day ( Drake Maye )</li>
            <li>I Love Touchdowns</li>
          </ul>
          <p>
            Django Achane
            LaPorta Potty
            American Njigba Warrior
          </p>
        </article>
        """
        gibbs, conf1 = extract_generic_html(html, "Jahmyr Gibbs")
        self.assertEqual(gibbs, ["Gibbs and Pieces"])
        self.assertGreaterEqual(conf1, 0.75)

        achane, _ = extract_generic_html(html, "De'Von Achane")
        self.assertEqual(achane, ["Django Achane"])

        njigba, _ = extract_generic_html(html, "Jaxon Smith-Njigba")
        self.assertEqual(njigba, ["American Njigba Warrior"])

        # Ambiguous surname "Love" must NOT match "I Love Touchdowns"
        love_hits, _ = extract_generic_html(html, "Jordan Love")
        self.assertEqual(love_hits, [])

    def test_scrape_uses_page_cache_for_global_roundup_urls(self) -> None:
        from pipeline.scrape_nicknames import scrape_player_nicknames

        mock_session = MagicMock()
        mock_session.get.return_value = SimpleNamespace(
            status_code=200,
            headers={"Content-Type": "text/html"},
            text="""
            <html><body><article><h1>2026 Team Names</h1>
            <ul>
              <li>Gibbs and Pieces (Jahmyr Gibbs)</li>
              <li>Bowers &amp; Wilkins (Brock Bowers)</li>
            </ul>
            </article></body></html>
            """,
        )
        seed_urls = {"_global": ["https://www.rotoballer.com/2026-names"]}
        page_cache = {}
        with patch("pipeline.scrape_nicknames.discover_reddit_threads", return_value=[]), \
             patch("pipeline.scrape_nicknames.discover_fantasy_site_urls", return_value=[]):
            res1 = scrape_player_nicknames(
                mock_session, "jahmyr-gibbs", "Jahmyr Gibbs", seed_urls,
                use_llm=False, page_cache=page_cache,
            )
            res2 = scrape_player_nicknames(
                mock_session, "brock-bowers", "Brock Bowers", seed_urls,
                use_llm=False, page_cache=page_cache,
            )
        self.assertEqual([r[0] for r in res1], ["Gibbs and Pieces"])
        self.assertEqual([r[0] for r in res2], ["Bowers & Wilkins"])
        # Global seed URL was fetched only ONCE over HTTP
        self.assertEqual(mock_session.get.call_count, 1)


if __name__ == "__main__":
    unittest.main()
