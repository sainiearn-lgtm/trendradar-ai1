import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from fastapi.testclient import TestClient

import main


class NewsIntelligenceTests(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(main.app)

    def test_news_freshness_classification(self):
        now = datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc)
        self.assertEqual(main.classify_news_article((now - timedelta(hours=2)).isoformat(), now), "breaking")
        self.assertEqual(main.classify_news_article((now - timedelta(hours=36)).isoformat(), now), "developing")
        self.assertEqual(main.classify_news_article((now - timedelta(days=10)).isoformat(), now), "old")
        self.assertEqual(main.classify_news_article(None, now), "date_unknown")

    def test_future_news_date_is_not_classified_as_breaking(self):
        now = datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc)
        future = (now + timedelta(hours=2)).isoformat()
        self.assertEqual(main.classify_news_article(future, now), "date_unknown")

    def test_news_near_duplicate_matching_is_conservative(self):
        self.assertTrue(main.news_titles_are_near_duplicates(
            "India launches new satellite for climate monitoring",
            "India launches new satellite for climate monitoring today",
        ))
        self.assertFalse(main.news_titles_are_near_duplicates(
            "India wins major cricket match against Australia",
            "India announces new space mission for next year",
        ))

    def test_news_enrichment_does_not_claim_viral(self):
        row = main.enrich_news_article({"title": "Sample", "published_at": None})
        self.assertEqual(row["viral_status"], "not_measured")
        self.assertEqual(row["verification_status"], "single_source")
        self.assertEqual(row["source_count"], 1)

    def test_facts_reject_unknown_category(self):
        response = self.client.get("/api/facts?category=made_up")
        self.assertEqual(response.status_code, 422)

    def test_facts_endpoint_returns_unverified_source_candidates(self):
        rss = """<?xml version="1.0"?><rss><channel><item>
          <title>Example space discovery - Research Publisher</title>
          <link>https://example.org/research</link>
          <description>Research summary for testing.</description>
          <pubDate>Wed, 09 Dec 2026 10:00:00 GMT</pubDate>
        </item></channel></rss>"""

        class FakeResponse:
            text = rss
            def raise_for_status(self):
                return None

        class FakeClient:
            async def __aenter__(self):
                return self
            async def __aexit__(self, *args):
                return False
            async def get(self, *args, **kwargs):
                return FakeResponse()

        with patch.object(main.httpx, "AsyncClient", return_value=FakeClient()):
            response = self.client.get("/api/facts?category=space&limit=10")
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["count"], 1)
        self.assertEqual(body["articles"][0]["verification_status"], "unverified")
        self.assertEqual(body["articles"][0]["source_url"], "https://example.org/research")
        self.assertIn("not automatically verified", body["notice"].lower())


    def test_news_endpoint_keeps_source_metadata_on_cached_response(self):
        rss = """<?xml version="1.0"?><rss><channel><item>
          <title>Fresh sample news headline</title>
          <link>https://example.org/news</link>
          <description>Sample report summary.</description>
          <pubDate>Wed, 09 Dec 2026 10:00:00 GMT</pubDate>
        </item></channel></rss>"""

        class FakeResponse:
            text = rss
            def raise_for_status(self):
                return None

        class FakeClient:
            async def __aenter__(self):
                return self
            async def __aexit__(self, *args):
                return False
            async def get(self, *args, **kwargs):
                return FakeResponse()

        key = "hindi-news:5"
        main._cache.pop(key, None)
        main._news_source_status.pop(key, None)
        with patch.object(main.httpx, "AsyncClient", return_value=FakeClient()):
            first = self.client.get("/api/news?limit=5")
            second = self.client.get("/api/news?limit=5")
        self.assertEqual(first.status_code, 200)
        self.assertEqual(second.status_code, 200)
        self.assertEqual(first.json()["sources"], second.json()["sources"])
        self.assertTrue(second.json()["cached"])
        article = first.json()["articles"][0]
        self.assertIn("news_stage", article)
        self.assertEqual(article["viral_status"], "not_measured")


if __name__ == "__main__":
    unittest.main()
