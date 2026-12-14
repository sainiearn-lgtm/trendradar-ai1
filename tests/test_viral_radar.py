import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

import main
import viral_radar


class ViralRadarTests(unittest.TestCase):
    def test_score_stays_between_zero_and_one_hundred(self):
        self.assertGreaterEqual(viral_radar._score(0, 0, 0, None), 0)
        self.assertLessEqual(viral_radar._score(10, 10, 10, 0), 100)

    def test_score_normalizes_when_freshness_is_missing(self):
        score = viral_radar._score(2, 2, 1, None)
        self.assertGreater(score, 0)
        self.assertLessEqual(score, 100)

    def test_country_scope_uses_selected_region_count(self):
        india_score = viral_radar._score(1, 1, 0, 0, total_regions=1)
        worldwide_score = viral_radar._score(1, 1, 0, 0, total_regions=6)
        self.assertGreater(india_score, worldwide_score)
        self.assertGreaterEqual(india_score, 75)

    def test_missing_instagram_index_hits_do_not_reduce_score(self):
        without_instagram = viral_radar._score(1, 2, 0, 6, total_regions=1)
        with_unverified_index_hits = viral_radar._score(1, 2, 8, 6, total_regions=1)
        self.assertEqual(without_instagram, with_unverified_index_hits)

    def test_radar_endpoint_returns_source_transparency(self):
        async def fake_rss(client, url, params=None):
            if "trends.google.com" in url:
                return [{"title": "Sample AI Topic", "url": "https://trends.google.com/sample", "published_at": None, "source": ""}]
            if params and "instagram.com" in params.get("q", ""):
                return []
            return [{"title": "Sample AI Topic", "url": "https://news.google.com/sample", "published_at": None, "source": "Example News"}]

        with patch.object(viral_radar, "_rss", side_effect=fake_rss):
            response = TestClient(main.app).get("/api/viral-radar/trending?limit=10&country=IN")
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertIn("sources", body)
        self.assertEqual(body["count"], 1)
        self.assertGreaterEqual(body["results"][0]["score"], 0)
        self.assertLessEqual(body["results"][0]["score"], 100)


    def test_search_keywords_uses_youtube_suggestions_and_discloses_volume_limit(self):
        viral_radar._cache.clear()
        async def fake_rss(client, url, params=None):
            if "trends.google.com" in url:
                return [{"title": "Instagram outage", "url": "https://trends.google.com/sample", "published_at": None, "source": ""}]
            return [{"title": "Instagram outage reported in India", "url": "https://news.google.com/sample", "published_at": None, "source": "Example News"}]

        async def fake_suggestions(client, query, country=None):
            if query == "instagram down":
                return ["instagram down today", "instagram not working"]
            if query == "Instagram outage":
                return ["instagram outage today"]
            return []

        with patch.object(viral_radar, "_rss", side_effect=fake_rss), patch.object(
            viral_radar, "_youtube_suggestions", side_effect=fake_suggestions
        ):
            response = TestClient(main.app).get("/api/viral-radar/search-keywords?limit=10&country=IN")
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertGreater(body["count"], 0)
        self.assertEqual(body["results"][0]["signal"], "YouTube autocomplete suggestion")
        self.assertIsNone(body["results"][0]["search_volume"])
        self.assertIn("not publicly provided", body["results"][0]["interest_note"])
        self.assertIn("youtube_autocomplete", body["sources"])

    def test_search_keywords_returns_empty_results_when_sources_fail(self):
        viral_radar._cache.clear()
        async def fail_rss(client, url, params=None):
            raise RuntimeError("source unavailable")

        async def fail_suggestions(client, query, country=None):
            raise RuntimeError("autocomplete unavailable")

        with patch.object(viral_radar, "_rss", side_effect=fail_rss), patch.object(
            viral_radar, "_youtube_suggestions", side_effect=fail_suggestions
        ):
            response = TestClient(main.app).get("/api/viral-radar/search-keywords?limit=10&country=IN")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["count"], 0)
        self.assertEqual(response.json()["sources"]["youtube_autocomplete"], "unavailable")


if __name__ == "__main__":
    unittest.main()
