from __future__ import annotations

import html
import json
import os
import smtplib
import ssl
from concurrent.futures import ThreadPoolExecutor
from email.message import EmailMessage
from pathlib import Path
from typing import Any, Callable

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


def validate_smtp_connection(config: dict[str, Any], password: str) -> tuple[bool, str]:
    """Connect, negotiate transport security, and authenticate without sending mail."""
    try:
        with _smtp_client(config) as client:
            _smtp_login(client, config, password)
        security = _security_label(str(config.get("security", "starttls")))
        action = "Authenticated" if config.get("username") else "Connection verified"
        return True, f"{action} · {security}"
    except smtplib.SMTPAuthenticationError:
        return False, "SMTP authentication failed. Check the username and password."
    except (smtplib.SMTPException, OSError, ssl.SSLError) as exc:
        return False, f"Could not connect to the SMTP server: {exc}"
    except Exception as exc:
        return False, f"Could not test the SMTP configuration: {exc}"


def _smtp_client(config: dict[str, Any]) -> smtplib.SMTP:
    host = str(config["host"])
    port = int(config["port"])
    security = str(config.get("security", "starttls"))
    context = ssl.create_default_context()
    if security == "ssl":
        client = smtplib.SMTP_SSL(host, port, timeout=15, context=context)
        try:
            client.ehlo()
        except Exception:
            client.close()
            raise
        return client
    client = smtplib.SMTP(host, port, timeout=15)
    try:
        client.ehlo()
        if security == "starttls":
            client.starttls(context=context)
            client.ehlo()
    except Exception:
        client.close()
        raise
    return client


def _smtp_login(client: smtplib.SMTP, config: dict[str, Any], password: str) -> None:
    username = str(config.get("username", "")).strip()
    if username:
        client.login(username, password)


def _security_label(security: str) -> str:
    return {"starttls": "STARTTLS", "ssl": "SSL/TLS", "none": "No encryption"}.get(
        security, security
    )


class SMTPAlerter:
    def __init__(self, database: Database, secrets: SecretStore):
        self.database = database
        self.secrets = secrets
        self.executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="eyenine-email")

    def configured(self) -> bool:
        config = self.database.get_setting("smtp", {})
        return bool(
            config.get("host")
            and config.get("port")
            and config.get("from")
            and config.get("to")
            and config.get("connection_verified")
            and (not config.get("username") or self.secrets.get("smtp_password"))
        )

    def send_alert(self, endpoint: Endpoint, result: CheckResult) -> None:
        if self.configured():
            self.executor.submit(self._send, endpoint, result)

    def _send(self, endpoint: Endpoint, result: CheckResult) -> None:
        config = self.database.get_setting("smtp", {})
        status = result.status.value.upper()
        subject = f"[EyeNine] {endpoint.name} is {status}"
        html_body = (
            f"<h2>{html.escape(endpoint.name)} is {status}</h2>"
            f"<p><strong>Target:</strong> {html.escape(endpoint.target)}</p>"
            f"<p><strong>Checked:</strong> {html.escape(result.checked_at)}</p>"
            f"<p><strong>Result:</strong> {html.escape(result.message)}</p>"
            f"<p><strong>Average response:</strong> {result.response_ms:.1f} ms</p>"
        )
        recipients = [
            address.strip() for address in str(config["to"]).split(",") if address.strip()
        ]
        message = EmailMessage()
        message["From"] = str(config["from"])
        message["To"] = ", ".join(recipients)
        message["Subject"] = subject
        message.set_content(
            f"{endpoint.name} is {status}\n\n"
            f"Target: {endpoint.target}\nChecked: {result.checked_at}\n"
            f"Result: {result.message}\nAverage response: {result.response_ms:.1f} ms"
        )
        message.add_alternative(html_body, subtype="html")
        with _smtp_client(config) as client:
            _smtp_login(client, config, self.secrets.get("smtp_password"))
            client.send_message(message, to_addrs=recipients)

    def shutdown(self) -> None:
        self.executor.shutdown(wait=False, cancel_futures=True)


class AlertCoordinator:
    def __init__(
        self,
        database: Database,
        desktop_notify: Callable[[Endpoint, CheckResult, bool], None],
        email_alerter: SMTPAlerter,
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
