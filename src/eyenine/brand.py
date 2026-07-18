from __future__ import annotations

from pathlib import Path

from PySide6.QtGui import QFont, QFontDatabase, QIcon, QPixmap
from PySide6.QtWidgets import QApplication


RESOURCE_ROOT = Path(__file__).resolve().parent / "resources"


def resource_path(*parts: str) -> Path:
    return RESOURCE_ROOT.joinpath(*parts)


def load_brand_fonts(app: QApplication) -> list[str]:
    """Register the bundled OFL fonts and make Inter the UI default."""
    loaded: list[str] = []
    for path in sorted(resource_path("fonts").glob("*.ttf")):
        font_id = QFontDatabase.addApplicationFont(str(path))
        if font_id >= 0:
            loaded.extend(QFontDatabase.applicationFontFamilies(font_id))
    app.setFont(QFont("Inter", 10))
    return loaded


def app_icon() -> QIcon:
    return QIcon(str(resource_path("icon", "eyenine-app-icon-256.png")))


def logo_pixmap(dark: bool) -> QPixmap:
    name = "eyenine-horizontal-dark-400w.png" if dark else "eyenine-horizontal-400w.png"
    return QPixmap(str(resource_path("logo", name)))


def tray_icon(dark_surface: bool) -> QIcon:
    surface = "light-on-dark" if dark_surface else "dark-on-light"
    icon = QIcon()
    for size in (16, 20, 22, 24, 32, 48, 64):
        path = resource_path("tray", surface, f"eyenine-tray-{size}.png")
        icon.addFile(str(path))
    return icon
