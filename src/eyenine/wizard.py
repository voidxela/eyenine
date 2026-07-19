from __future__ import annotations

from urllib.parse import urlparse

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFormLayout,
    QFrame,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QRadioButton,
    QSpinBox,
    QVBoxLayout,
    QWizard,
    QWizardPage,
)

from .models import Endpoint, EndpointType, StrategyConfig, StrategyKind


class EndpointWizard(QWizard):
    def __init__(
        self, endpoint: Endpoint | None = None, parent=None, *, email_configured: bool = False
    ):
        super().__init__(parent)
        self.endpoint = endpoint
        self.setWindowTitle("Edit endpoint" if endpoint else "Add endpoint")
        self.setWizardStyle(QWizard.ModernStyle)
        self.setMinimumSize(720, 600)
        self.setOption(QWizard.NoBackButtonOnStartPage)
        self.basics = BasicsPage(endpoint)
        self.strategies = StrategiesPage(endpoint)
        self.schedule = SchedulePage(endpoint)
        self.alerts = AlertsPage(endpoint, email_configured)
        self.review = ReviewPage(self)
        for page in (self.basics, self.strategies, self.schedule, self.alerts, self.review):
            self.addPage(page)
        self.button(QWizard.NextButton).setProperty("primary", True)
        self.button(QWizard.FinishButton).setProperty("primary", True)
        self.currentIdChanged.connect(self._page_changed)

    def _page_changed(self, page_id: int) -> None:
        if self.page(page_id) is self.strategies and self.endpoint is None and not getattr(self, "_strategy_defaults_applied", False):
            is_url = self.basics.endpoint_type.currentData() == EndpointType.URL.value
            self.strategies.http.setChecked(is_url)
            self.strategies.icmp.setChecked(not is_url)
            self._strategy_defaults_applied = True
        if self.page(page_id) is self.review:
            self.review.refresh()

    def accept(self) -> None:
        try:
            self.result_endpoint = self.build_endpoint()
        except ValueError as exc:
            QMessageBox.warning(self, "Review configuration", str(exc))
            return
        super().accept()

    def build_endpoint(self) -> Endpoint:
        name = self.basics.name.text().strip()
        target = self.basics.target.text().strip()
        endpoint_type = EndpointType(self.basics.endpoint_type.currentData())
        if endpoint_type == EndpointType.URL:
            if "://" not in target:
                target = f"https://{target}"
            parsed = urlparse(target)
            if parsed.scheme not in ("http", "https") or not parsed.hostname:
                raise ValueError("Enter a valid HTTP or HTTPS URL.")
        strategies: list[StrategyConfig] = []
        if self.strategies.http.isChecked():
            expected_codes = _parse_ranges(self.strategies.http_codes.text())
            strategies.append(StrategyConfig(StrategyKind.HTTP, settings={
                "method": self.strategies.http_method.currentText(),
                "expected_codes": expected_codes,
                "expected_text": self.strategies.expected_text.text(),
                "verify_tls": self.strategies.verify_tls.isChecked(),
            }))
        if self.strategies.tcp.isChecked():
            strategies.append(StrategyConfig(StrategyKind.TCP, settings={"port": self.strategies.tcp_port.value()}))
        if self.strategies.icmp.isChecked():
            strategies.append(StrategyConfig(StrategyKind.ICMP))
        if self.strategies.dns.isChecked():
            strategies.append(StrategyConfig(StrategyKind.DNS, settings={
                "expected_address": self.strategies.expected_address.text().strip()
            }))
        if not strategies:
            raise ValueError("Choose at least one monitoring strategy.")
        policy = self.schedule.policy.currentData()
        latency = self.schedule.latency.value() if self.schedule.latency_enabled.isChecked() else None
        kwargs = dict(
            name=name,
            endpoint_type=endpoint_type,
            target=target,
            strategies=strategies,
            enabled=self.schedule.enabled.isChecked(),
            interval_seconds=self.schedule.interval.value(),
            timeout_seconds=self.schedule.timeout.value(),
            success_policy=policy,
            success_threshold=self.schedule.threshold.value(),
            latency_warning_ms=latency,
            degraded_counts_as_up=self.schedule.degraded_up.isChecked(),
            notifications_enabled=self.alerts.desktop.isChecked(),
            notify_after_failures=self.alerts.failures.value(),
            recovery_notifications=self.alerts.recovery.isChecked(),
            email_enabled=self.alerts.email.isChecked(),
        )
        if self.endpoint:
            for key, value in kwargs.items():
                setattr(self.endpoint, key, value)
            return self.endpoint
        return Endpoint(**kwargs)


class BasicsPage(QWizardPage):
    def __init__(self, endpoint: Endpoint | None):
        super().__init__()
        self.setTitle("What should EyeNine watch?")
        self.setSubTitle("Give the endpoint a friendly name and the address used for checks.")
        layout = QVBoxLayout(self)
        layout.setSpacing(16)
        form = QFormLayout()
        form.setSpacing(12)
        self.name = QLineEdit(endpoint.name if endpoint else "")
        self.name.setPlaceholderText("Production API")
        self.endpoint_type = QComboBox()
        self.endpoint_type.addItem("Web URL", EndpointType.URL.value)
        self.endpoint_type.addItem("Host or IP address", EndpointType.HOST.value)
        self.target = QLineEdit(endpoint.target if endpoint else "")
        self.target.setProperty("technical", True)
        self.target.setPlaceholderText("https://example.com/health")
        if endpoint:
            self.endpoint_type.setCurrentIndex(0 if endpoint.endpoint_type == EndpointType.URL else 1)
            self.name.setCursorPosition(0)
            self.target.setCursorPosition(0)
        self.endpoint_type.currentIndexChanged.connect(self._type_changed)
        form.addRow("Display name", self.name)
        form.addRow("Endpoint type", self.endpoint_type)
        form.addRow("Address", self.target)
        layout.addLayout(form)
        hint = QLabel("Tip: use a dedicated health endpoint when one is available. It usually reflects application health more accurately than a home page.")
        hint.setWordWrap(True)
        hint.setProperty("muted", True)
        layout.addWidget(hint)
        layout.addStretch()
        self.name.textChanged.connect(lambda: self.completeChanged.emit())
        self.target.textChanged.connect(lambda: self.completeChanged.emit())

    def isComplete(self) -> bool:
        return bool(self.name.text().strip() and self.target.text().strip())

    def _type_changed(self) -> None:
        self.target.setPlaceholderText(
            "https://example.com/health" if self.endpoint_type.currentData() == EndpointType.URL.value else "192.168.1.1 or server.local"
        )


class StrategiesPage(QWizardPage):
    def __init__(self, endpoint: Endpoint | None):
        super().__init__()
        self.setTitle("Choose monitoring strategies")
        self.setSubTitle("Layer checks for stronger confidence. Most endpoints only need one or two.")
        layout = QVBoxLayout(self)
        layout.setSpacing(12)
        existing = {item.kind: item for item in endpoint.strategies} if endpoint else {}

        http_group = QGroupBox("HTTP · confirm a web response")
        http_layout = QGridLayout(http_group)
        self.http = QCheckBox("Enable HTTP check")
        self.http.setChecked(StrategyKind.HTTP in existing if endpoint else True)
        self.http_method = QComboBox()
        self.http_method.addItems(["GET", "HEAD"])
        self.http_codes = QLineEdit("200-399")
        self.http_codes.setProperty("technical", True)
        self.http_codes.setToolTip("Comma-separated values or ranges, such as 200-299, 301")
        self.expected_text = QLineEdit()
        self.expected_text.setPlaceholderText("Optional text that must appear in the response")
        self.verify_tls = QCheckBox("Require a valid TLS certificate")
        self.verify_tls.setChecked(True)
        http_settings = existing.get(StrategyKind.HTTP)
        if http_settings:
            settings = http_settings.settings
            self.http_method.setCurrentText(str(settings.get("method", "GET")))
            self.http_codes.setText(_format_ranges(settings.get("expected_codes", [[200, 399]])))
            self.expected_text.setText(str(settings.get("expected_text", "")))
            self.verify_tls.setChecked(bool(settings.get("verify_tls", True)))
        http_layout.addWidget(self.http, 0, 0, 1, 2)
        http_layout.addWidget(QLabel("Method"), 1, 0)
        http_layout.addWidget(self.http_method, 1, 1)
        http_layout.addWidget(QLabel("Accepted status"), 2, 0)
        http_layout.addWidget(self.http_codes, 2, 1)
        http_layout.addWidget(QLabel("Expected content"), 3, 0)
        http_layout.addWidget(self.expected_text, 3, 1)
        http_layout.addWidget(self.verify_tls, 4, 1)
        layout.addWidget(http_group)

        network_group = QGroupBox("Network · confirm the host and service")
        network_layout = QGridLayout(network_group)
        self.tcp = QCheckBox("TCP connection")
        self.tcp.setChecked(StrategyKind.TCP in existing)
        self.tcp_port = QSpinBox()
        self.tcp_port.setProperty("technical", True)
        self.tcp_port.setRange(1, 65535)
        self.tcp_port.setValue(int(existing.get(StrategyKind.TCP, StrategyConfig(StrategyKind.TCP)).settings.get("port", 443)))
        self.icmp = QCheckBox("Ping (ICMP)")
        self.icmp.setChecked(StrategyKind.ICMP in existing if endpoint else False)
        self.dns = QCheckBox("DNS resolution")
        self.dns.setChecked(StrategyKind.DNS in existing)
        self.expected_address = QLineEdit()
        self.expected_address.setProperty("technical", True)
        self.expected_address.setPlaceholderText("Optional expected IP address")
        if StrategyKind.DNS in existing:
            self.expected_address.setText(str(existing[StrategyKind.DNS].settings.get("expected_address", "")))
        network_layout.addWidget(self.tcp, 0, 0)
        network_layout.addWidget(QLabel("Port"), 0, 1)
        network_layout.addWidget(self.tcp_port, 0, 2)
        network_layout.addWidget(self.icmp, 1, 0)
        network_layout.addWidget(self.dns, 2, 0)
        network_layout.addWidget(self.expected_address, 2, 1, 1, 2)
        layout.addWidget(network_group)
        layout.addStretch()

    def validatePage(self) -> bool:
        if not any(box.isChecked() for box in (self.http, self.tcp, self.icmp, self.dns)):
            QMessageBox.warning(self, "Choose a strategy", "Enable at least one monitoring strategy.")
            return False
        try:
            if self.http.isChecked():
                _parse_ranges(self.http_codes.text())
                if self.http_method.currentText() == "HEAD" and self.expected_text.text():
                    QMessageBox.warning(
                        self, "Content checks require GET",
                        "Choose GET or clear the expected-content field. HEAD responses do not contain a response body.",
                    )
                    return False
        except ValueError as exc:
            QMessageBox.warning(self, "Accepted status is invalid", str(exc))
            return False
        return True


class SchedulePage(QWizardPage):
    def __init__(self, endpoint: Endpoint | None):
        super().__init__()
        self.setTitle("Define uptime")
        self.setSubTitle("Set the cadence and decide how combined strategies determine health.")
        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.interval = QSpinBox()
        self.interval.setProperty("technical", True)
        self.interval.setRange(10, 86400)
        self.interval.setSuffix(" seconds")
        self.interval.setValue(endpoint.interval_seconds if endpoint else 60)
        self.timeout = QDoubleSpinBox()
        self.timeout.setProperty("technical", True)
        self.timeout.setRange(0.5, 120)
        self.timeout.setSuffix(" seconds")
        self.timeout.setValue(endpoint.timeout_seconds if endpoint else 8)
        self.policy = QComboBox()
        self.policy.addItem("Every strategy must pass", "all")
        self.policy.addItem("At least one strategy must pass", "any")
        self.policy.addItem("Require a specific number", "threshold")
        if endpoint:
            self.policy.setCurrentIndex(max(0, self.policy.findData(endpoint.success_policy)))
        self.threshold = QSpinBox()
        self.threshold.setRange(1, 4)
        self.threshold.setValue(endpoint.success_threshold if endpoint else 1)
        self.threshold.setEnabled(self.policy.currentData() == "threshold")
        self.policy.currentIndexChanged.connect(lambda: self.threshold.setEnabled(self.policy.currentData() == "threshold"))
        form.addRow("Check every", self.interval)
        form.addRow("Timeout after", self.timeout)
        form.addRow("Endpoint is up when", self.policy)
        form.addRow("Required passes", self.threshold)
        layout.addLayout(form)

        self.enabled = QCheckBox("Enable scheduled monitoring immediately")
        self.enabled.setChecked(endpoint.enabled if endpoint else True)
        layout.addWidget(self.enabled)

        performance = QGroupBox("Performance threshold")
        performance_layout = QFormLayout(performance)
        self.latency_enabled = QCheckBox("Mark a successful check as degraded when it is slow")
        self.latency = QDoubleSpinBox()
        self.latency.setProperty("technical", True)
        self.latency.setRange(1, 120000)
        self.latency.setSuffix(" ms")
        self.latency.setValue(endpoint.latency_warning_ms if endpoint and endpoint.latency_warning_ms else 1000)
        self.latency_enabled.setChecked(endpoint is None or endpoint.latency_warning_ms is not None)
        self.latency.setEnabled(self.latency_enabled.isChecked())
        self.latency_enabled.toggled.connect(self.latency.setEnabled)
        self.degraded_up = QCheckBox("Count degraded checks as uptime in SLA calculations")
        self.degraded_up.setChecked(endpoint.degraded_counts_as_up if endpoint else True)
        performance_layout.addRow(self.latency_enabled)
        performance_layout.addRow("Warning threshold", self.latency)
        performance_layout.addRow(self.degraded_up)
        layout.addWidget(performance)
        layout.addStretch()


class AlertsPage(QWizardPage):
    def __init__(self, endpoint: Endpoint | None, email_configured: bool):
        super().__init__()
        self.setTitle("Choose alerts")
        self.setSubTitle("Desktop alerts are on by default. Repeated failures are grouped into one incident.")
        layout = QVBoxLayout(self)
        group = QGroupBox("Incident notifications")
        form = QFormLayout(group)
        self.desktop = QCheckBox("Show desktop notifications")
        self.desktop.setChecked(endpoint.notifications_enabled if endpoint else True)
        self.failures = QSpinBox()
        self.failures.setRange(1, 20)
        self.failures.setValue(endpoint.notify_after_failures if endpoint else 1)
        self.failures.setSuffix(" consecutive failures")
        self.recovery = QCheckBox("Notify when the endpoint recovers")
        self.recovery.setChecked(endpoint.recovery_notifications if endpoint else True)
        self.email = QCheckBox("Send email")
        self.email.setChecked(endpoint.email_enabled if endpoint else False)
        self.email.toggled.connect(
            lambda checked: self._warn_unconfigured_email() if checked and not email_configured else None
        )
        form.addRow(self.desktop)
        form.addRow("Open an incident after", self.failures)
        form.addRow(self.recovery)
        form.addRow(self.email)
        layout.addWidget(group)
        hint = QLabel("Email delivery must also be configured in Settings. Alert preferences can be changed later.")
        hint.setProperty("muted", True)
        hint.setWordWrap(True)
        layout.addWidget(hint)
        layout.addStretch()

    def _warn_unconfigured_email(self) -> None:
        QMessageBox.warning(
            self,
            "Email account not configured",
            "Configure the Resend sender, recipients, and API key in Settings before email alerts can be delivered.",
        )


class ReviewPage(QWizardPage):
    def __init__(self, wizard: EndpointWizard):
        super().__init__()
        self.owner = wizard
        self.setTitle("Ready to monitor")
        self.setSubTitle("Review the essentials. You can edit every setting later.")
        layout = QVBoxLayout(self)
        self.summary = QLabel()
        self.summary.setWordWrap(True)
        self.summary.setTextFormat(Qt.RichText)
        self.summary.setStyleSheet("font-size: 15px; line-height: 1.5;")
        layout.addWidget(self.summary)
        layout.addStretch()

    def refresh(self) -> None:
        selected = [
            label for box, label in (
                (self.owner.strategies.http, "HTTP"), (self.owner.strategies.tcp, "TCP"),
                (self.owner.strategies.icmp, "Ping"), (self.owner.strategies.dns, "DNS"),
            ) if box.isChecked()
        ]
        email = "Desktop + email" if self.owner.alerts.email.isChecked() else "Desktop"
        if not self.owner.alerts.desktop.isChecked() and not self.owner.alerts.email.isChecked():
            email = "Alerts disabled"
        self.summary.setText(
            f"<p><b>{self.owner.basics.name.text()}</b><br>{self.owner.basics.target.text()}</p>"
            f"<p><b>Strategies</b><br>{', '.join(selected)}</p>"
            f"<p><b>Schedule</b><br>Every {self.owner.schedule.interval.value()} seconds · "
            f"{self.owner.schedule.policy.currentText()}</p>"
            f"<p><b>Alerts</b><br>{email} · after {self.owner.alerts.failures.value()} failure(s)</p>"
        )


def _parse_ranges(value: str) -> list[list[int]]:
    ranges: list[list[int]] = []
    for part in value.split(","):
        part = part.strip()
        if not part:
            continue
        try:
            if "-" in part:
                low, high = (int(item.strip()) for item in part.split("-", 1))
            else:
                low = high = int(part)
        except ValueError as exc:
            raise ValueError("Use comma-separated HTTP codes or ranges, such as 200-299, 304.") from exc
        if low < 100 or high > 599 or low > high:
            raise ValueError("HTTP status values must be between 100 and 599, with the lower value first.")
        ranges.append([low, high])
    if not ranges:
        raise ValueError("Enter at least one accepted HTTP status code or range.")
    return ranges


def _format_ranges(ranges: list[list[int]]) -> str:
    return ", ".join(str(low) if low == high else f"{low}-{high}" for low, high in ranges)
