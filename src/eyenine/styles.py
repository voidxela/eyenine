from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import QApplication

from .brand import resource_path


# EyeNine Brand System v1.0 tokens. Compatibility aliases keep drawing widgets
# concise while every value remains traceable to the supplied design system.
LIGHT: dict[str, Any] = {
    "is_dark": False,
    "bg": "#F7FAFC",
    "surface": "#FFFFFF",
    "surface_raised": "#FFFFFF",
    "surface_alt": "#EDF3F7",
    "surface_sunken": "#E4EDF3",
    "text": "#0A2133",
    "muted": "#405B6D",
    "disabled": "#738795",
    "border": "#C8D6E0",
    "border_strong": "#91A8B8",
    "primary": "#0B5F98",
    "primary_hover": "#074D7D",
    "primary_pressed": "#053A5F",
    "primary_foreground": "#FFFFFF",
    "primary_soft": "#DDEFFF",
    "focus": "#238BCB",
    "accent": "#3A7C0A",
    "accent_bright": "#63C91A",
    "accent_surface": "#E7F8D8",
    "accent_foreground": "#1B4600",
    "up": "#3A7C0A",
    "up_surface": "#E7F8D8",
    "down": "#B4233B",
    "down_surface": "#FDE7EB",
    "degraded": "#7C5200",
    "degraded_surface": "#FFF1CA",
    "unknown": "#607887",
    "unknown_surface": "#E7EEF2",
}

DARK: dict[str, Any] = {
    "is_dark": True,
    "bg": "#07141D",
    "surface": "#0D2230",
    "surface_raised": "#133044",
    "surface_alt": "#102937",
    "surface_sunken": "#051018",
    "text": "#F2F8FB",
    "muted": "#AFC2CD",
    "disabled": "#708894",
    "border": "#29495C",
    "border_strong": "#42667B",
    "primary": "#55B9F3",
    "primary_hover": "#79C8F5",
    "primary_pressed": "#2D9DDE",
    "primary_foreground": "#07141D",
    "primary_soft": "#163F57",
    "focus": "#8BE52B",
    "accent": "#8BE52B",
    "accent_bright": "#8BE52B",
    "accent_surface": "#1B3514",
    "accent_foreground": "#07141D",
    "up": "#8BE52B",
    "up_surface": "#1B3514",
    "down": "#FF7585",
    "down_surface": "#44222C",
    "degraded": "#FFD166",
    "degraded_surface": "#3F341C",
    "unknown": "#92A7B2",
    "unknown_surface": "#263B48",
}


def effective_dark(app: QApplication, preference: str) -> bool:
    if preference == "dark":
        return True
    if preference == "light":
        return False
    remembered = app.property("eyenineSystemDark")
    if isinstance(remembered, bool):
        return remembered
    return capture_system_theme(app)


def capture_system_theme(app: QApplication) -> bool:
    """Remember the OS preference before EyeNine replaces the application palette."""
    palette_dark = app.palette().color(QPalette.Window).lightness() < 128
    detected = _cosmic_system_dark()
    if detected is None:
        detected = _portal_system_dark()
    if detected is None:
        try:
            scheme = app.styleHints().colorScheme()
            detected = scheme == Qt.ColorScheme.Dark or palette_dark
        except Exception:
            detected = palette_dark
    app.setProperty("eyenineSystemDark", detected)
    return detected


def _cosmic_system_dark() -> bool | None:
    """Read COSMIC's authoritative theme-mode setting when COSMIC is active."""
    if sys.platform != "linux":
        return None
    desktop = ":".join(
        value for value in (
            os.getenv("XDG_CURRENT_DESKTOP", ""),
            os.getenv("XDG_SESSION_DESKTOP", ""),
        ) if value
    ).casefold()
    if "cosmic" not in desktop:
        return None
    config_home = os.getenv("HOST_XDG_CONFIG_HOME") or os.getenv("XDG_CONFIG_HOME")
    if config_home:
        root = Path(config_home).expanduser()
    else:
        root = Path.home() / ".config"
    try:
        value = (root / "cosmic" / "com.system76.CosmicTheme.Mode" / "v1" / "is_dark").read_text(
            encoding="utf-8"
        ).strip().casefold()
    except OSError:
        return None
    if value == "true":
        return True
    if value == "false":
        return False
    return None


def _portal_system_dark() -> bool | None:
    """Ask the cross-desktop settings portal (1 = dark, 2 = light)."""
    if sys.platform != "linux":
        return None
    try:
        from PySide6.QtDBus import QDBus, QDBusConnection, QDBusMessage

        bus = QDBusConnection.sessionBus()
        if not bus.isConnected():
            return None
        message = QDBusMessage.createMethodCall(
            "org.freedesktop.portal.Desktop",
            "/org/freedesktop/portal/desktop",
            "org.freedesktop.portal.Settings",
            "Read",
        )
        message.setArguments(["org.freedesktop.appearance", "color-scheme"])
        reply = bus.call(message, QDBus.CallMode.Block, 750)
        if reply.type() == QDBusMessage.MessageType.ErrorMessage or not reply.arguments():
            return None
        value = reply.arguments()[0]
        while callable(getattr(value, "variant", None)):
            value = value.variant()
        scheme = int(value)
    except (ImportError, OSError, RuntimeError, TypeError, ValueError):
        return None
    return True if scheme == 1 else False if scheme == 2 else None


def apply_theme(app: QApplication, preference: str) -> dict[str, Any]:
    colors = DARK if effective_dark(app, preference) else LIGHT
    app.setPalette(_palette(colors))
    app.setStyleSheet(_stylesheet(colors))
    app.setProperty("eyenineColors", colors)
    return colors


def _palette(c: dict[str, Any]) -> QPalette:
    palette = QPalette()
    palette.setColor(QPalette.Window, QColor(c["bg"]))
    palette.setColor(QPalette.WindowText, QColor(c["text"]))
    palette.setColor(QPalette.Base, QColor(c["surface"]))
    palette.setColor(QPalette.AlternateBase, QColor(c["surface_alt"]))
    palette.setColor(QPalette.Text, QColor(c["text"]))
    palette.setColor(QPalette.Button, QColor(c["surface"]))
    palette.setColor(QPalette.ButtonText, QColor(c["text"]))
    palette.setColor(QPalette.Highlight, QColor(c["primary_soft"]))
    palette.setColor(QPalette.HighlightedText, QColor(c["text"]))
    palette.setColor(QPalette.PlaceholderText, QColor(c["disabled"]))
    palette.setColor(QPalette.Link, QColor(c["primary"]))
    palette.setColor(QPalette.LinkVisited, QColor(c["primary_hover"]))
    return palette


def _stylesheet(c: dict[str, Any]) -> str:
    asset_theme = "dark" if c["is_dark"] else "light"
    caret = resource_path("ui", f"caret-down-{asset_theme}.png").as_posix()
    chevron_up = resource_path("ui", f"chevron-up-{asset_theme}.png").as_posix()
    chevron_down = resource_path("ui", f"chevron-down-{asset_theme}.png").as_posix()
    return f"""
    * {{ font-family: Inter, "Segoe UI", "SF Pro Text", sans-serif; font-size: 14px; }}
    QMainWindow, QDialog, QWizard, QWidget#AppRoot {{ background: {c['bg']}; color: {c['text']}; }}
    QStackedWidget, QScrollArea, QScrollArea > QWidget > QWidget {{ background: {c['bg']}; }}
    QLabel {{ color: {c['text']}; background: transparent; }}
    QLabel[muted="true"], QLabel[role="secondary"], QLabel[role="caption"] {{ color: {c['muted']}; }}
    QLabel[heading="true"], QLabel[role="display"], QLabel[role="heading"] {{
        color: {c['text']}; font-family: Manrope; font-size: 26px; font-weight: 700;
    }}
    QLabel[subheading="true"] {{ font-family: Manrope; font-size: 17px; font-weight: 600; }}
    QLabel[eyebrow="true"] {{ color: {c['muted']}; font-size: 12px; font-weight: 700; }}
    QLabel[technical="true"], QLabel[role="technical"], QLineEdit[technical="true"],
    QSpinBox[technical="true"], QDoubleSpinBox[technical="true"] {{ font-family: "JetBrains Mono"; }}
    QFrame#AppHeader {{ background: {c['surface']}; border: none; border-bottom: 1px solid {c['border']}; }}
    QFrame[card="true"] {{ background: {c['surface']}; border: 1px solid {c['border']}; border-radius: 10px; }}
    QFrame[card="true"]:hover {{ border-color: {c['border_strong']}; }}
    QPushButton {{
        min-height: 34px; padding: 0 15px; color: {c['primary']}; background: {c['surface']};
        border: 1px solid {c['border_strong']}; border-radius: 7px; font-weight: 600;
    }}
    QPushButton:hover {{ background: {c['surface_alt']}; border-color: {c['primary']}; }}
    QPushButton:pressed {{ background: {c['surface_sunken']}; }}
    QPushButton:focus {{ border: 2px solid {c['focus']}; }}
    QPushButton:disabled {{ color: {c['disabled']}; background: {c['surface_alt']}; border-color: {c['border']}; }}
    QPushButton[primary="true"] {{
        color: {c['primary_foreground']}; background: {c['primary']}; border-color: {c['primary']};
    }}
    QPushButton[primary="true"]:hover {{ background: {c['primary_hover']}; border-color: {c['primary_hover']}; }}
    QPushButton[primary="true"]:pressed {{ background: {c['primary_pressed']}; border-color: {c['primary_pressed']}; }}
    QPushButton[danger="true"] {{ color: {c['down']}; background: {c['surface']}; border-color: {c['down']}; }}
    QPushButton[danger="true"]:hover {{ color: {c['primary_foreground']}; background: {c['down']}; }}
    QPushButton[nav="true"] {{
        min-height: 32px; padding: 0 12px; border: none; background: transparent; color: {c['muted']};
    }}
    QPushButton[nav="true"]:hover {{ background: {c['surface_alt']}; color: {c['text']}; }}
    QPushButton[nav="true"]:checked {{ background: {c['primary_soft']}; color: {c['primary']}; }}
    QFrame[viewSwitcher="true"] {{
        background: {c['surface_alt']}; border: 1px solid {c['border']}; border-radius: 7px;
    }}
    QPushButton[viewToggle="true"] {{
        min-height: 0; padding: 0; border: none; border-radius: 5px;
        background: transparent; color: {c['muted']}; font-size: 18px; font-weight: 500;
    }}
    QPushButton[viewToggle="true"]:hover {{ background: {c['surface']}; color: {c['text']}; }}
    QPushButton[viewToggle="true"]:checked {{
        background: {c['surface']}; color: {c['primary']}; border: 1px solid {c['border_strong']};
    }}
    QPushButton[viewToggle="true"]:focus {{ border: 2px solid {c['focus']}; }}
    QFrame[matrixHeader="true"] {{
        background: {c['surface_alt']}; border: none; border-bottom: 1px solid {c['border']};
        border-top-left-radius: 7px; border-top-right-radius: 7px;
    }}
    QFrame[matrixRow="true"] {{
        background: transparent; border: none; border-bottom: 1px solid {c['border']};
    }}
    QFrame[matrixRow="true"]:hover {{ background: {c['surface_alt']}; }}
    QFrame[matrixIdentity="true"] {{ background: transparent; border: 1px solid transparent; border-radius: 6px; }}
    QFrame[matrixIdentity="true"]:hover {{ background: {c['surface']}; border-color: {c['border']}; }}
    QFrame[matrixIdentity="true"]:focus {{ border: 2px solid {c['focus']}; }}
    QLabel[endpointTypeIcon="true"] {{
        color: {c['primary']}; background: {c['primary_soft']}; border-radius: 7px;
        font-size: 16px; font-weight: 700;
    }}
    QLabel[matrixName="true"] {{ font-size: 13px; font-weight: 650; }}
    QLabel[matrixTarget="true"] {{ font-size: 11px; }}
    QLabel[matrixCurrent="true"] {{ font-size: 11px; font-weight: 700; }}
    QLabel[matrixState="up"] {{ color: {c['up']}; }}
    QLabel[matrixState="down"] {{ color: {c['down']}; }}
    QLabel[matrixState="degraded"] {{ color: {c['degraded']}; }}
    QLabel[matrixState="paused"], QLabel[matrixState="unknown"] {{ color: {c['muted']}; }}
    QLineEdit, QTextEdit, QPlainTextEdit, QComboBox, QSpinBox, QDoubleSpinBox {{
        min-height: 32px; padding: 3px 9px; color: {c['text']}; background: {c['surface']};
        border: 1px solid {c['border_strong']}; border-radius: 6px;
        selection-background-color: {c['primary_soft']}; selection-color: {c['text']};
    }}
    QLineEdit:focus, QTextEdit:focus, QPlainTextEdit:focus, QComboBox:focus, QSpinBox:focus, QDoubleSpinBox:focus {{
        border: 2px solid {c['focus']};
    }}
    QLineEdit:disabled, QTextEdit:disabled, QComboBox:disabled, QSpinBox:disabled, QDoubleSpinBox:disabled {{
        color: {c['disabled']}; background: {c['surface_alt']}; border-color: {c['border']};
    }}
    QComboBox {{ padding-right: 34px; }}
    QComboBox::drop-down {{
        subcontrol-origin: padding; subcontrol-position: top right; width: 30px;
        border: none; border-left: 1px solid {c['border']};
    }}
    QComboBox::drop-down:hover {{ background: {c['surface_alt']}; }}
    QComboBox::down-arrow {{ image: url("{caret}"); width: 12px; height: 8px; }}
    QComboBox QAbstractItemView {{
        color: {c['text']}; background: {c['surface']}; border: 1px solid {c['border_strong']};
        selection-background-color: {c['primary_soft']}; selection-color: {c['text']};
    }}
    QSpinBox, QDoubleSpinBox {{ padding-right: 30px; }}
    QSpinBox::up-button, QDoubleSpinBox::up-button {{
        subcontrol-origin: padding; subcontrol-position: top right; width: 26px;
        background: {c['surface_alt']}; border: none; border-left: 1px solid {c['border']};
        border-bottom: 1px solid {c['border']}; border-top-right-radius: 4px;
    }}
    QSpinBox::down-button, QDoubleSpinBox::down-button {{
        subcontrol-origin: padding; subcontrol-position: bottom right; width: 26px;
        background: {c['surface_alt']}; border: none; border-left: 1px solid {c['border']};
        border-bottom-right-radius: 4px;
    }}
    QSpinBox::up-button:hover, QSpinBox::down-button:hover,
    QDoubleSpinBox::up-button:hover, QDoubleSpinBox::down-button:hover {{ background: {c['primary_soft']}; }}
    QSpinBox::up-arrow, QDoubleSpinBox::up-arrow {{ image: url("{chevron_up}"); width: 10px; height: 6px; }}
    QSpinBox::down-arrow, QDoubleSpinBox::down-arrow {{ image: url("{chevron_down}"); width: 10px; height: 6px; }}
    QCheckBox, QRadioButton {{ spacing: 7px; }}
    QCheckBox::indicator, QRadioButton::indicator {{ width: 17px; height: 17px; }}
    QScrollArea {{ border: none; background: transparent; }}
    QScrollBar:vertical {{ border: none; background: {c['surface_alt']}; width: 11px; margin: 0; }}
    QScrollBar::handle:vertical {{ background: {c['border_strong']}; border-radius: 5px; min-height: 28px; }}
    QScrollBar::handle:vertical:hover {{ background: {c['unknown']}; }}
    QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
    QTableWidget {{
        color: {c['text']}; background: {c['surface']}; alternate-background-color: {c['bg']};
        border: none; gridline-color: {c['surface_sunken']}; font-family: "JetBrains Mono"; font-size: 12px;
    }}
    QTableWidget::item:selected {{ background: {c['primary_soft']}; color: {c['text']}; }}
    QHeaderView::section {{
        background: {c['surface_alt']}; color: {c['muted']}; padding: 9px; border: none;
        border-bottom: 1px solid {c['border']}; font-family: Inter; font-weight: 600;
    }}
    QToolTip {{ background: {c['text']}; color: {c['surface']}; border: none; padding: 6px; }}
    QWizard, QWizardPage {{ background: {c['bg']}; }}
    QWizardPage QLabel#qt_wizard_title {{ font-family: Manrope; font-size: 20px; font-weight: 600; }}
    QWizardPage QLabel#qt_wizard_subtitle {{ color: {c['muted']}; }}
    QGroupBox {{
        background: {c['surface']}; border: 1px solid {c['border']}; border-radius: 10px;
        margin-top: 12px; padding: 16px 12px 12px 12px; font-weight: 600;
    }}
    QGroupBox::title {{
        subcontrol-origin: margin; left: 12px; padding: 0 5px; color: {c['muted']}; background: {c['surface']};
    }}
    """
