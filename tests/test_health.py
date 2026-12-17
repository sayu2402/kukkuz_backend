from unittest.mock import patch

from django.db import OperationalError
from django.test import SimpleTestCase, TestCase
from redis.exceptions import ConnectionError


class HealthTests(TestCase):
    def test_live(self):
        response = self.client.get("/api/v1/health/live/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"status": "live"})
        self.assertEqual(response.headers["Cache-Control"], "no-store")

    def test_ready_uses_project_postgres_and_redis(self):
        response = self.client.get("/api/v1/health/ready/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"status": "ready"})

    @patch("kukkuz.health.Redis.from_url")
    def test_redis_failure_is_safe(self, factory):
        factory.return_value.__enter__.return_value.ping.side_effect = ConnectionError(
            "private endpoint"
        )
        response = self.client.get("/api/v1/health/ready/")
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json(), {"status": "unavailable"})
        self.assertEqual(response.headers["Cache-Control"], "no-store")


class DatabaseFailureTests(SimpleTestCase):
    @patch(
        "kukkuz.health.transaction.atomic",
        side_effect=OperationalError("private endpoint"),
    )
    def test_database_failure_is_safe(self, atomic):
        response = self.client.get("/api/v1/health/ready/")
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json(), {"status": "unavailable"})
