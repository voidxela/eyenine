from __future__ import annotations

import json
import socket
import smtplib
import sys
import threading
import unittest
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import MagicMock, patch

from eyenine.alerts import AlertCoordinator, SecretStore, SMTPAlerter, validate_smtp_connection
from eyenine.database import Database
from eyenine.exporter import export_history
from eyenine.models import (
    CheckResult,
    Endpoint,
    EndpointType,
    Status,
    StrategyConfig,
    StrategyKind,
    StrategyResult,
)
from eyenine.monitor import RUNNERS, check_endpoint


class HealthHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/plain")
        self.end_headers()
        self.wfile.write(b"healthy")

    def log_message(self, format, *args):
        return


class CoreTestCase(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.db = Database(Path(self.temp.name) / "eyenine.sqlite3")

    def tearDown(self):
        self.temp.cleanup()

    def make_endpoint(self, **overrides) -> Endpoint:
        values = dict(
            name="Test API",
            endpoint_type=EndpointType.URL,
            target="https://example.test/health",
            strategies=[StrategyConfig(StrategyKind.HTTP)],
        )
        values.update(overrides)
        return Endpoint(**values)

    def test_endpoint_round_trip_and_cascade_delete(self):
        endpoint = self.make_endpoint(interval_seconds=45, latency_warning_ms=800)
        self.db.save_endpoint(endpoint)
        loaded = self.db.get_endpoint(endpoint.id)
        self.assertEqual(loaded.name, "Test API")
        self.assertEqual(loaded.interval_seconds, 45)
        self.assertEqual(loaded.strategies[0].kind, StrategyKind.HTTP)
        result = CheckResult(endpoint.id, datetime.now(UTC).isoformat(), Status.UP, 12.3, "ok", [])
        self.db.add_result(result, result.checked_at)
        self.assertEqual(len(self.db.history(endpoint.id)), 1)
        self.db.delete_endpoint(endpoint.id)
        self.assertEqual(self.db.history(endpoint.id), [])

    def test_bulk_history_is_bounded_per_endpoint_and_newest_first(self):
        endpoints = [
            self.make_endpoint(name="API one"),
            self.make_endpoint(name="API two"),
            self.make_endpoint(name="No history"),
        ]
        for endpoint in endpoints:
            self.db.save_endpoint(endpoint)
        start = datetime.now(UTC) - timedelta(minutes=10)
        for endpoint in endpoints[:2]:
            for index in range(5):
                checked = (start + timedelta(minutes=index)).isoformat()
                self.db.add_result(
                    CheckResult(endpoint.id, checked, Status.UP, index, str(index), []),
                    checked,
                )
        histories = self.db.history_by_endpoint(
            [endpoint.id for endpoint in endpoints], limit_per_endpoint=3
        )
        self.assertEqual([record.message for record in histories[endpoints[0].id]], ["4", "3", "2"])
        self.assertEqual([record.message for record in histories[endpoints[1].id]], ["4", "3", "2"])
        self.assertEqual(histories[endpoints[2].id], [])

    def test_http_content_check_and_sla(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), HealthHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            endpoint = self.make_endpoint(
                target=f"http://127.0.0.1:{server.server_port}/health",
                strategies=[StrategyConfig(StrategyKind.HTTP, settings={
                    "expected_codes": [[200, 299]], "expected_text": "healthy", "verify_tls": False,
                })],
            )
            self.db.save_endpoint(endpoint)
            result = check_endpoint(endpoint)
            self.assertEqual(result.status, Status.UP)
            self.assertEqual(result.strategies[0].detail["status_code"], 200)
            self.assertIn("HTTP: HTTP 200", result.message)
            self.db.add_result(result, result.checked_at)
            self.assertEqual(self.db.sla(endpoint.id, days=1), (100.0, 1))
        finally:
            server.shutdown()
            server.server_close()

    def test_any_policy_allows_partial_success(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), HealthHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            endpoint = self.make_endpoint(
                target=f"http://127.0.0.1:{server.server_port}/",
                success_policy="any",
                timeout_seconds=0.2,
                strategies=[
                    StrategyConfig(StrategyKind.HTTP, settings={
                        "expected_codes": [[200, 299]], "verify_tls": False,
                    }),
                    StrategyConfig(StrategyKind.TCP, settings={"port": 1}),
                ],
            )
            result = check_endpoint(endpoint)
            self.assertEqual(result.status, Status.UP)
            self.assertEqual(sum(item.success for item in result.strategies), 1)
        finally:
            server.shutdown()
            server.server_close()

    def test_http_tls_requirement_rejects_unencrypted_endpoint(self):
        endpoint = self.make_endpoint(
            target="http://http.rip",
            strategies=[StrategyConfig(StrategyKind.HTTP, settings={"verify_tls": True})],
        )
        result = check_endpoint(endpoint)
        self.assertEqual(result.status, Status.DOWN)
        self.assertIn("TLS certificate required", result.message)
        self.assertEqual(result.strategies[0].detail["tls_error"], "missing_tls")

    def test_failed_check_message_includes_specific_strategy_reason(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), HealthHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            endpoint = self.make_endpoint(
                target=f"http://127.0.0.1:{server.server_port}/health",
                strategies=[StrategyConfig(StrategyKind.HTTP, settings={
                    "expected_codes": [[200, 299]],
                    "expected_text": "required marker",
                    "verify_tls": False,
                })],
            )
            result = check_endpoint(endpoint)
            self.assertEqual(result.status, Status.DOWN)
            self.assertIn("Required response text was not found", result.message)
            self.assertIn("required marker", result.message)
        finally:
            server.shutdown()
            server.server_close()

    def test_export_json_and_csv(self):
        endpoint = self.make_endpoint()
        self.db.save_endpoint(endpoint)
        result = CheckResult(
            endpoint.id, datetime.now(UTC).isoformat(), Status.DOWN, 5.0, "connection refused",
            [StrategyResult(StrategyKind.TCP, False, 5.0, "connection refused")],
        )
        self.db.add_result(result, result.checked_at)
        json_path = Path(self.temp.name) / "history.json"
        csv_path = Path(self.temp.name) / "history.csv"
        self.assertEqual(export_history(self.db, json_path), 1)
        self.assertEqual(export_history(self.db, csv_path), 1)
        self.assertEqual(json.loads(json_path.read_text())["checks"][0]["status"], "down")
        self.assertIn("connection refused", csv_path.read_text())

    def test_export_respects_requested_date_range(self):
        endpoint = self.make_endpoint()
        self.db.save_endpoint(endpoint)
        old = (datetime.now(UTC) - timedelta(days=60)).isoformat()
        recent = (datetime.now(UTC) - timedelta(days=2)).isoformat()
        self.db.add_result(CheckResult(endpoint.id, old, Status.UP, 1, "old", []), old)
        self.db.add_result(CheckResult(endpoint.id, recent, Status.UP, 1, "recent", []), recent)
        output = Path(self.temp.name) / "range.json"
        since = (datetime.now(UTC) - timedelta(days=7)).isoformat()
        self.assertEqual(export_history(self.db, output, since=since), 1)
        self.assertEqual(json.loads(output.read_text())["checks"][0]["message"], "recent")

    def test_slow_success_is_degraded_by_default(self):
        endpoint = self.make_endpoint()
        slow = StrategyResult(StrategyKind.HTTP, True, 1001, "HTTP 200")
        with patch.dict(RUNNERS, {StrategyKind.HTTP: lambda _endpoint, _config: slow}):
            result = check_endpoint(endpoint)
        self.assertEqual(endpoint.latency_warning_ms, 1000)
        self.assertEqual(result.status, Status.DEGRADED)

    def test_cleanup_and_transition_alerts(self):
        endpoint = self.make_endpoint(notify_after_failures=2, recovery_notifications=True)
        self.db.save_endpoint(endpoint)
        old = (datetime.now(UTC) - timedelta(days=100)).isoformat()
        self.db.add_result(CheckResult(endpoint.id, old, Status.UP, 1, "old", []), old)
        self.assertEqual(self.db.cleanup_history(90), 1)
        notifications = []

        class FakeEmail:
            def __init__(self):
                self.sent = []

            def send_alert(self, endpoint, result):
                self.sent.append(result.status)

        email = FakeEmail()
        coordinator = AlertCoordinator(self.db, lambda ep, result, recovery: notifications.append((result.status, recovery)), email)
        down = CheckResult(endpoint.id, datetime.now(UTC).isoformat(), Status.DOWN, 0, "down", [])
        coordinator.handle(endpoint, down)
        self.assertEqual(notifications, [])
        coordinator.handle(endpoint, down)
        self.assertEqual(notifications, [(Status.DOWN, False)])
        coordinator.handle(endpoint, down)
        self.assertEqual(len(notifications), 1)
        up = CheckResult(endpoint.id, datetime.now(UTC).isoformat(), Status.UP, 1, "up", [])
        coordinator.handle(endpoint, up)
        self.assertEqual(notifications[-1], (Status.UP, True))

    def test_smtp_configuration_requires_verified_connection(self):
        secrets = SecretStore(Path(self.temp.name) / "secrets.json")
        with patch.dict(sys.modules, {"keyring": None}):
            secrets.set("smtp_password", "secret")
            alerter = SMTPAlerter(self.db, secrets)
            config = {
                "host": "smtp.example.com",
                "port": 587,
                "security": "starttls",
                "username": "alerts@example.com",
                "from": "alerts@example.com",
                "to": "oncall@example.com",
            }
            self.db.set_setting("smtp", config)
            self.assertFalse(alerter.configured())
            config["connection_verified"] = True
            self.db.set_setting("smtp", config)
            self.assertTrue(alerter.configured())
            secrets.delete("smtp_password")
            self.assertEqual(secrets.get("smtp_password"), "")
            alerter.shutdown()

    def test_smtp_connection_test_negotiates_starttls_and_authenticates(self):
        config = {
            "host": "smtp.example.com",
            "port": 587,
            "security": "starttls",
            "username": "alerts@example.com",
        }
        client = MagicMock()
        client.__enter__.return_value = client
        with patch("eyenine.alerts.smtplib.SMTP", return_value=client) as smtp:
            success, detail = validate_smtp_connection(config, "secret")
        self.assertTrue(success)
        self.assertEqual(detail, "Authenticated · STARTTLS")
        smtp.assert_called_once_with("smtp.example.com", 587, timeout=15)
        self.assertEqual(client.ehlo.call_count, 2)
        client.starttls.assert_called_once()
        client.login.assert_called_once_with("alerts@example.com", "secret")

        client.login.side_effect = smtplib.SMTPAuthenticationError(535, b"invalid")
        with patch("eyenine.alerts.smtplib.SMTP", return_value=client):
            success, detail = validate_smtp_connection(config, "bad")
        self.assertFalse(success)
        self.assertIn("authentication failed", detail)

    def test_smtp_alerter_delivers_message(self):
        secrets = SecretStore(Path(self.temp.name) / "secrets.json")
        config = {
            "host": "smtp.example.com",
            "port": 465,
            "security": "ssl",
            "username": "alerts@example.com",
            "from": "EyeNine <alerts@example.com>",
            "to": "one@example.com, two@example.com",
            "connection_verified": True,
        }
        self.db.set_setting("smtp", config)
        result = CheckResult(
            "endpoint", datetime.now(UTC).isoformat(), Status.DOWN, 12, "Connection refused", []
        )
        endpoint = self.make_endpoint()
        client = MagicMock()
        client.__enter__.return_value = client
        with (
            patch.object(secrets, "get", return_value="secret"),
            patch("eyenine.alerts.smtplib.SMTP_SSL", return_value=client),
        ):
            alerter = SMTPAlerter(self.db, secrets)
            alerter._send(endpoint, result)
            alerter.shutdown()
        client.login.assert_called_once_with("alerts@example.com", "secret")
        sent = client.send_message.call_args.args[0]
        self.assertEqual(sent["Subject"], "[EyeNine] Test API is DOWN")
        self.assertEqual(
            client.send_message.call_args.kwargs["to_addrs"],
            ["one@example.com", "two@example.com"],
        )


if __name__ == "__main__":
    unittest.main()
