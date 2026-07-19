from __future__ import annotations

import html
import json
import os
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable
from uuid import uuid4

from .database import Database
from .models import CheckResult, Endpoint, Status


class SecretStore:
    def __init__(self, fallback_path: str | Path):
        self.fallback_path = Path(fallback_path)

    def get(self, key: str) -> str:
        try:
            import keyring
            return keyring.get_password("EyeNine", key) or ""
        except Exception:
            if not self.fallback_path.exists():
                return ""
            return json.loads(self.fallback_path.read_text(encoding="utf-8")).get(key, "")

    def set(self, key: str, value: str) -> None:
        try:
            import keyring
            keyring.set_password("EyeNine", key, value)
            return
        except Exception:
            values: dict[str, str] = {}
            if self.fallback_path.exists():
                values = json.loads(self.fallback_path.read_text(encoding="utf-8"))
            values[key] = value
            self.fallback_path.parent.mkdir(parents=True, exist_ok=True)
            self.fallback_path.write_text(json.dumps(values), encoding="utf-8")
            try:
                os.chmod(self.fallback_path, 0o600)
            except OSError:
                pass

    def delete(self, key: str) -> None:
        try:
            import keyring
            try:
                keyring.delete_password("EyeNine", key)
            except keyring.errors.PasswordDeleteError:
                pass
            return
        except Exception:
            if not self.fallback_path.exists():
                return
            values = json.loads(self.fallback_path.read_text(encoding="utf-8"))
            if key not in values:
                return
            del values[key]
            if values:
                self.fallback_path.write_text(json.dumps(values), encoding="utf-8")
            else:
                self.fallback_path.unlink(missing_ok=True)


def validate_resend_credentials(api_key: str) -> tuple[bool, str]:
    """Authenticate without sending mail.

    Sending-only keys cannot list domains, but Resend identifies those keys with
    the ``restricted_api_key`` response. That response still proves the key is
    authentic and has exactly the permission EyeNine needs.
    """
    request = urllib.request.Request(
        "https://api.resend.com/domains",
        headers={
            "Authorization": f"Bearer {api_key.strip()}",
            "User-Agent": "EyeNine/0.2",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            payload = json.loads(response.read().decode("utf-8") or "{}")
            domains = payload.get("data", [])
            verified = sum(item.get("status") == "verified" for item in domains)
            detail = f"Authenticated · {verified} verified domain{'s' if verified != 1 else ''}"
            return True, detail
    except urllib.error.HTTPError as exc:
        try:
            payload = json.loads(exc.read().decode("utf-8") or "{}")
        except (UnicodeDecodeError, json.JSONDecodeError):
            payload = {}
        error_name = payload.get("name") or payload.get("type")
        if exc.code == 401 and error_name == "restricted_api_key":
            return True, "Authenticated · sending-only API key"
        message = payload.get("message") or f"Resend returned HTTP {exc.code}"
        return False, str(message)
    except Exception as exc:
        return False, f"Could not reach Resend: {exc}"


class ResendAlerter:
    API_URL = "https://api.resend.com/emails"

    def __init__(self, database: Database, secrets: SecretStore):
        self.database = database
        self.secrets = secrets
        self.executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="eyenine-email")

    def configured(self) -> bool:
        config = self.database.get_setting("email", {})
        return bool(
            self.secrets.get("resend_api_key")
            and config.get("from")
            and config.get("to")
            and config.get("auth_verified")
        )

    def send_alert(self, endpoint: Endpoint, result: CheckResult) -> None:
        if self.configured():
            self.executor.submit(self._send, endpoint, result)

    def _send(self, endpoint: Endpoint, result: CheckResult) -> None:
        config = self.database.get_setting("email", {})
        status = result.status.value.upper()
        subject = f"[EyeNine] {endpoint.name} is {status}"
        body = (
            f"<h2>{html.escape(endpoint.name)} is {status}</h2>"
            f"<p><strong>Target:</strong> {html.escape(endpoint.target)}</p>"
            f"<p><strong>Checked:</strong> {html.escape(result.checked_at)}</p>"
            f"<p><strong>Result:</strong> {html.escape(result.message)}</p>"
            f"<p><strong>Average response:</strong> {result.response_ms:.1f} ms</p>"
        )
        payload = json.dumps({
            "from": config["from"], "to": [address.strip() for address in config["to"].split(",") if address.strip()],
            "subject": subject, "html": body,
        }).encode()
        request = urllib.request.Request(
            self.API_URL,
            data=payload,
            method="POST",
            headers={
                "Authorization": f"Bearer {self.secrets.get('resend_api_key')}",
                "Content-Type": "application/json",
                "Idempotency-Key": f"eyenine-{endpoint.id}-{uuid4()}",
            },
        )
        with urllib.request.urlopen(request, timeout=15) as response:
            response.read()

    def shutdown(self) -> None:
        self.executor.shutdown(wait=False, cancel_futures=True)


class AlertCoordinator:
    def __init__(
        self,
        database: Database,
        desktop_notify: Callable[[Endpoint, CheckResult, bool], None],
        email_alerter: ResendAlerter,
    ):
        self.database = database
        self.desktop_notify = desktop_notify
        self.email_alerter = email_alerter

    def handle(self, endpoint: Endpoint, result: CheckResult) -> None:
        state = self.database.alert_state(endpoint.id)
        failure = result.status == Status.DOWN
        count = int(state.get("failure_count", 0)) + 1 if failure else 0
        previous = state.get("last_notified_status")
        should_notify_down = failure and count >= endpoint.notify_after_failures and previous != Status.DOWN.value
        recovered = result.status in (Status.UP, Status.DEGRADED) and previous == Status.DOWN.value
        if should_notify_down:
            if endpoint.notifications_enabled:
                self.desktop_notify(endpoint, result, False)
            if endpoint.email_enabled:
                self.email_alerter.send_alert(endpoint, result)
            self.database.update_alert_state(endpoint.id, failure_count=count, notified_status=Status.DOWN.value)
        elif recovered:
            if endpoint.recovery_notifications and endpoint.notifications_enabled:
                self.desktop_notify(endpoint, result, True)
            if endpoint.recovery_notifications and endpoint.email_enabled:
                self.email_alerter.send_alert(endpoint, result)
            self.database.update_alert_state(endpoint.id, failure_count=0, notified_status=result.status.value)
        else:
            self.database.update_alert_state(endpoint.id, failure_count=count)
