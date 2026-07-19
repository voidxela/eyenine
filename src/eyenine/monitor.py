from __future__ import annotations

import math
import os
import platform
import socket
import ssl
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from typing import Callable

from .database import Database
from .models import (
    CheckResult,
    Endpoint,
    Status,
    StrategyConfig,
    StrategyKind,
    StrategyResult,
    utc_now,
)


def target_host(endpoint: Endpoint) -> str:
    if endpoint.endpoint_type.value == "url":
        return urllib.parse.urlparse(endpoint.target).hostname or endpoint.target
    return endpoint.target.strip("[]")


def run_http(endpoint: Endpoint, config: StrategyConfig) -> StrategyResult:
    settings = config.settings
    url = str(settings.get("url") or endpoint.target)
    if "://" not in url:
        url = f"https://{url}"
    method = str(settings.get("method", "GET")).upper()
    expected_codes = settings.get("expected_codes", [[200, 399]])
    expected_text = str(settings.get("expected_text", ""))
    verify_tls = bool(settings.get("verify_tls", True))
    parsed_url = urllib.parse.urlparse(url)
    if verify_tls and parsed_url.scheme.casefold() != "https":
        return StrategyResult(
            StrategyKind.HTTP,
            False,
            0,
            "TLS certificate required, but the endpoint uses unencrypted HTTP",
            {"url": url, "method": method, "tls_error": "missing_tls"},
        )
    headers = {"User-Agent": "EyeNine/0.1", **dict(settings.get("headers", {}))}
    request = urllib.request.Request(url, headers=headers, method=method)
    context = None if verify_tls else ssl._create_unverified_context()
    started = time.perf_counter()
    try:
        with urllib.request.urlopen(request, timeout=endpoint.timeout_seconds, context=context) as response:
            response_ms = (time.perf_counter() - started) * 1000
            status_code = response.status
            if verify_tls and urllib.parse.urlparse(response.url).scheme.casefold() != "https":
                return StrategyResult(
                    StrategyKind.HTTP,
                    False,
                    response_ms,
                    "TLS certificate required, but the endpoint redirected to unencrypted HTTP",
                    {"url": response.url, "status_code": status_code, "method": method, "tls_error": "missing_tls"},
                )
            body = response.read(1_048_576).decode("utf-8", errors="replace") if expected_text else ""
            code_ok = any(int(low) <= status_code <= int(high) for low, high in expected_codes)
            text_ok = not expected_text or expected_text in body
            success = code_ok and text_ok
            message = f"HTTP {status_code}"
            if not code_ok:
                message += " outside accepted range"
            elif not text_ok:
                message = f"Required response text was not found: {_quoted_excerpt(expected_text)}"
            return StrategyResult(
                StrategyKind.HTTP, success, response_ms, message,
                {"url": response.url, "status_code": status_code, "method": method},
            )
    except urllib.error.HTTPError as exc:
        response_ms = (time.perf_counter() - started) * 1000
        status_code = exc.code
        final_url = exc.geturl()
        if verify_tls and urllib.parse.urlparse(final_url).scheme.casefold() != "https":
            return StrategyResult(
                StrategyKind.HTTP,
                False,
                response_ms,
                "TLS certificate required, but the endpoint redirected to unencrypted HTTP",
                {"url": final_url, "status_code": status_code, "method": method, "tls_error": "missing_tls"},
            )
        code_ok = any(int(low) <= status_code <= int(high) for low, high in expected_codes)
        body = exc.read(1_048_576).decode("utf-8", errors="replace") if expected_text else ""
        text_ok = not expected_text or expected_text in body
        success = code_ok and text_ok
        message = f"HTTP {status_code}"
        if not code_ok:
            message += " outside accepted range"
        elif not text_ok:
            message = f"Required response text was not found: {_quoted_excerpt(expected_text)}"
        return StrategyResult(
            StrategyKind.HTTP, success, response_ms, message,
            {"url": final_url, "status_code": status_code, "method": method},
        )
    except Exception as exc:
        return StrategyResult(
            StrategyKind.HTTP, False, (time.perf_counter() - started) * 1000,
            _friendly_error(exc), {"url": url, "method": method},
        )


def run_tcp(endpoint: Endpoint, config: StrategyConfig) -> StrategyResult:
    host = str(config.settings.get("host") or target_host(endpoint))
    parsed = urllib.parse.urlparse(endpoint.target if "://" in endpoint.target else "")
    default_port = 443 if parsed.scheme == "https" else 80
    port = int(config.settings.get("port") or parsed.port or default_port)
    started = time.perf_counter()
    try:
        with socket.create_connection((host, port), timeout=endpoint.timeout_seconds):
            response_ms = (time.perf_counter() - started) * 1000
            return StrategyResult(
                StrategyKind.TCP, True, response_ms, f"TCP {host}:{port} accepted",
                {"host": host, "port": port},
            )
    except Exception as exc:
        return StrategyResult(
            StrategyKind.TCP, False, (time.perf_counter() - started) * 1000,
            _friendly_error(exc), {"host": host, "port": port},
        )


def run_dns(endpoint: Endpoint, config: StrategyConfig) -> StrategyResult:
    host = str(config.settings.get("host") or target_host(endpoint))
    started = time.perf_counter()
    try:
        addresses = sorted({item[4][0] for item in socket.getaddrinfo(host, None)})
        response_ms = (time.perf_counter() - started) * 1000
        expected = str(config.settings.get("expected_address", "")).strip()
        success = not expected or expected in addresses
        message = f"Resolved {len(addresses)} address{'es' if len(addresses) != 1 else ''}"
        if not success:
            message = f"Expected address {expected} not returned"
        return StrategyResult(
            StrategyKind.DNS, success, response_ms, message,
            {"host": host, "addresses": addresses},
        )
    except Exception as exc:
        return StrategyResult(
            StrategyKind.DNS, False, (time.perf_counter() - started) * 1000,
            _friendly_error(exc), {"host": host},
        )


def run_icmp(endpoint: Endpoint, config: StrategyConfig) -> StrategyResult:
    host = str(config.settings.get("host") or target_host(endpoint))
    timeout = max(1, math.ceil(endpoint.timeout_seconds))
    system = platform.system()
    if system == "Windows":
        command = ["ping", "-n", "1", "-w", str(int(endpoint.timeout_seconds * 1000)), host]
    elif system == "Darwin":
        command = ["ping", "-c", "1", "-W", str(int(endpoint.timeout_seconds * 1000)), host]
    else:
        command = ["ping", "-c", "1", "-W", str(timeout), host]
    started = time.perf_counter()
    try:
        completed = subprocess.run(
            command, capture_output=True, text=True, timeout=endpoint.timeout_seconds + 1,
            creationflags=subprocess.CREATE_NO_WINDOW if system == "Windows" else 0,
        )
        response_ms = (time.perf_counter() - started) * 1000
        success = completed.returncode == 0
        message = "Ping replied" if success else "No ping reply"
        return StrategyResult(
            StrategyKind.ICMP, success, response_ms, message,
            {"host": host, "return_code": completed.returncode},
        )
    except FileNotFoundError:
        return StrategyResult(
            StrategyKind.ICMP, False, 0, "System ping utility is unavailable", {"host": host}
        )
    except Exception as exc:
        return StrategyResult(
            StrategyKind.ICMP, False, (time.perf_counter() - started) * 1000,
            _friendly_error(exc), {"host": host},
        )


RUNNERS: dict[StrategyKind, Callable[[Endpoint, StrategyConfig], StrategyResult]] = {
    StrategyKind.HTTP: run_http,
    StrategyKind.TCP: run_tcp,
    StrategyKind.ICMP: run_icmp,
    StrategyKind.DNS: run_dns,
}


def check_endpoint(endpoint: Endpoint) -> CheckResult:
    enabled = [strategy for strategy in endpoint.strategies if strategy.enabled]
    results = [RUNNERS[strategy.kind](endpoint, strategy) for strategy in enabled]
    successes = sum(result.success for result in results)
    if not results:
        status = Status.UNKNOWN
        message = "No monitoring strategies enabled"
        response_ms = 0.0
    else:
        if endpoint.success_policy == "any":
            success = successes >= 1
        elif endpoint.success_policy == "threshold":
            success = successes >= min(endpoint.success_threshold, len(results))
        else:
            success = successes == len(results)
        response_ms = sum(result.response_ms for result in results) / len(results)
        status = Status.UP if success else Status.DOWN
        if success and endpoint.latency_warning_ms and response_ms >= endpoint.latency_warning_ms:
            status = Status.DEGRADED
        failures = [result.message for result in results if not result.success]
        message = f"{successes}/{len(results)} checks passed"
        if not success and failures:
            message += "; " + "; ".join(failures)
        if status == Status.DEGRADED:
            message += f"; latency exceeds {endpoint.latency_warning_ms:.0f} ms"
    return CheckResult(endpoint.id, utc_now(), status, response_ms, message, results)


def _friendly_error(exc: Exception) -> str:
    if isinstance(exc, urllib.error.URLError) and isinstance(exc.reason, Exception):
        return _friendly_error(exc.reason)
    if isinstance(exc, TimeoutError):
        return "Timed out"
    if isinstance(exc, socket.gaierror):
        return "Name could not be resolved"
    if isinstance(exc, ConnectionRefusedError):
        return "Connection refused"
    if isinstance(exc, ssl.SSLCertVerificationError):
        detail = exc.verify_message or exc.reason or "certificate is invalid or missing"
        return f"TLS certificate verification failed: {detail}"
    if isinstance(exc, ssl.SSLError):
        return f"TLS error: {exc.reason or 'handshake failed'}"
    return str(exc) or exc.__class__.__name__


def _quoted_excerpt(value: str, limit: int = 80) -> str:
    excerpt = value if len(value) <= limit else value[: limit - 1] + "…"
    return repr(excerpt)


class Scheduler:
    """Qt-agnostic concurrent scheduler; call poll regularly from the UI loop."""

    def __init__(self, database: Database, on_result: Callable[[CheckResult], None], max_workers: int = 8):
        self.database = database
        self.on_result = on_result
        self.executor = ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="eyenine-check")
        self.in_flight: dict[str, Future[CheckResult]] = {}

    def poll(self) -> None:
        now = datetime.now(UTC)
        for endpoint in self.database.list_endpoints(enabled_only=True):
            due = endpoint.next_check_at is None or datetime.fromisoformat(endpoint.next_check_at) <= now
            if due:
                self.check_now(endpoint)

    def check_now(self, endpoint: Endpoint) -> bool:
        if endpoint.id in self.in_flight:
            return False
        future = self.executor.submit(check_endpoint, endpoint)
        self.in_flight[endpoint.id] = future
        future.add_done_callback(lambda done, endpoint_id=endpoint.id: self._completed(endpoint_id, done))
        return True

    def check_all(self) -> None:
        for endpoint in self.database.list_endpoints(enabled_only=True):
            self.check_now(endpoint)

    def _completed(self, endpoint_id: str, future: Future[CheckResult]) -> None:
        self.in_flight.pop(endpoint_id, None)
        try:
            self.on_result(future.result())
        except Exception:
            # The UI receives ordinary check failures as results; this only protects
            # the scheduler from an unexpected implementation error.
            return

    def persist_result(self, result: CheckResult) -> None:
        endpoint = self.database.get_endpoint(result.endpoint_id)
        if not endpoint:
            return
        checked = datetime.fromisoformat(result.checked_at)
        next_check = (checked + timedelta(seconds=endpoint.interval_seconds)).isoformat(timespec="milliseconds")
        self.database.add_result(result, next_check)

    def shutdown(self) -> None:
        self.executor.shutdown(wait=False, cancel_futures=True)
