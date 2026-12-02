
import os
import tempfile

from PyQt6.QtCore import Qt, QByteArray, QPointF, QRectF
from PyQt6.QtGui import QColor, QIcon, QPainter, QPen, QPixmap, QPolygonF
from ui import palette as P
from ui.toolbar_icons import TOOLBAR_SVGS


# down-arrow SVG written to a temp file so QSS can reference it via url().
_COMBO_DOWN_SVG = (
    "<svg xmlns='http://www.w3.org/2000/svg' width='16' height='16' viewBox='0 0 16 16'>"
    f"<path fill='none' stroke='{P.TEXT_LABEL}' stroke-width='2' stroke-linecap='round' "
    "stroke-linejoin='round' d='M4 6l4 4 4-4'/></svg>"
)
_COMBO_DOWN_PATH = os.path.join(tempfile.gettempdir(), "storm_combo_down.svg").replace("\\", "/")
try:
    with open(_COMBO_DOWN_PATH, "w") as _f:
        _f.write(_COMBO_DOWN_SVG)
except Exception:
    _COMBO_DOWN_PATH = ""

# svg icon definitions for the vehicle icon picker (same shapes as the map markers).
_ICON_SVGS = {
    "car":     '<svg viewBox="0 0 24 24" xmlns="http://www.w3.org/2000/svg"><rect x="3" y="9" width="18" height="8" rx="2" fill="{c}"/><rect x="6" y="5" width="12" height="7" rx="2" fill="{c}" opacity="0.85"/><circle cx="7.5" cy="18" r="2.2" fill="{c}"/><circle cx="16.5" cy="18" r="2.2" fill="{c}"/></svg>',
    "drone":   '<svg viewBox="0 0 24 24" xmlns="http://www.w3.org/2000/svg"><line x1="7" y1="7" x2="17" y2="17" stroke="{c}" stroke-width="2"/><line x1="17" y1="7" x2="7" y2="17" stroke="{c}" stroke-width="2"/><rect x="10" y="10" width="4" height="4" rx="1" fill="{c}"/><circle cx="5.5" cy="5.5" r="2.5" fill="{c}" opacity="0.85"/><circle cx="18.5" cy="5.5" r="2.5" fill="{c}" opacity="0.85"/><circle cx="5.5" cy="18.5" r="2.5" fill="{c}" opacity="0.85"/><circle cx="18.5" cy="18.5" r="2.5" fill="{c}" opacity="0.85"/></svg>',
    "mesonet": '<svg viewBox="0 0 24 24" xmlns="http://www.w3.org/2000/svg"><rect x="11" y="12" width="2" height="10" rx="1" fill="{c}"/><line x1="3" y1="10" x2="22" y2="10" stroke="{c}" stroke-width="1.5"/><circle cx="12" cy="10" r="1.5" fill="{c}"/><line x1="3" y1="5" x2="3" y2="15" stroke="{c}" stroke-width="3" stroke-linecap="round"/><polygon points="17,10 22,10 22,4" fill="{c}"/></svg>',
    "lidar":   '<svg viewBox="0 0 24 24" xmlns="http://www.w3.org/2000/svg"><rect x="7" y="14" width="10" height="7" fill="{c}"/><line x1="7" y1="14" x2="2" y2="14" stroke="{c}" stroke-width="4" stroke-linecap="square"/><line x1="17" y1="14" x2="22" y2="14" stroke="{c}" stroke-width="4" stroke-linecap="square"/><circle cx="12" cy="11" r="2.5" fill="{c}"/><rect x="11" y="21" width="2" height="3" fill="{c}"/></svg>',
    "radar":   '<svg viewBox="0 0 24 24" xmlns="http://www.w3.org/2000/svg"><circle cx="12" cy="9" r="7" fill="{c}"/><rect x="11" y="16" width="2" height="3" fill="{c}"/><rect x="7" y="19" width="10" height="2" rx="1" fill="{c}"/></svg>',
    "hailcam": '<svg viewBox="0 0 24 24" xmlns="http://www.w3.org/2000/svg"><path d="M21.5,12 L18.1,15.5 L16.8,20.2 L12,19 L7.2,20.2 L5.9,15.5 L2.5,12 L5.9,8.5 L7.2,3.8 L12,5 L16.8,3.8 L18.1,8.5 Z" fill="{c}"/></svg>',
    "balloon": '<svg viewBox="0 0 24 24" xmlns="http://www.w3.org/2000/svg"><path d="M12 1.5 C16 1.5 18.5 4.6 18.5 7.7 C18.5 11.1 15 13.9 12 14.4 C9 13.9 5.5 11.1 5.5 7.7 C5.5 4.6 8 1.5 12 1.5 Z" fill="{c}"/><path d="M12 14.4 C11 16 13 17.4 12 19" stroke="{c}" stroke-width="1.3" fill="none" stroke-linecap="round"/><rect x="9.6" y="19" width="4.8" height="3.6" rx="0.6" fill="{c}" opacity="0.85"/></svg>',
}


def _svg_pixmap(key: str, color: str, size: int = 28) -> QPixmap:
    """Render one of the _ICON_SVGS to a QPixmap at *size* × *size* pixels."""
    try:
        from PyQt6.QtSvg import QSvgRenderer
        svg_bytes = QByteArray(_ICON_SVGS[key].replace("{c}", color).encode())
        renderer = QSvgRenderer(svg_bytes)
        pixmap = QPixmap(size, size)
        pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pixmap)
        renderer.render(painter)
        painter.end()
        return pixmap
    except Exception:
        return QPixmap()


def combo_down_arrow_qss() -> str:
    if not _COMBO_DOWN_PATH:
        return ""
    return (
        f'QComboBox::down-arrow {{'
        f'  image: url("{_COMBO_DOWN_PATH}");'
        f'  width: 10px; height: 10px;'
        f'}}'
    )


def _toolbar_pixmap(key: str, color: str, size: int) -> QPixmap:
    from PyQt6.QtSvg import QSvgRenderer
    svg = (
        '<svg viewBox="0 0 24 24" xmlns="http://www.w3.org/2000/svg" fill="none" '
        f'stroke="{color}" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round">'
        f'{TOOLBAR_SVGS[key]}</svg>'
    )
    # rendered at 2× so the icon stays crisp on HiDPI screens
    pixmap = QPixmap(size * 2, size * 2)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    QSvgRenderer(QByteArray(svg.encode())).render(painter)
    painter.end()
    pixmap.setDevicePixelRatio(2.0)
    return pixmap


def toolbar_icon(key: str, size: int = 14) -> QIcon:
    """Toolbar button icon: secondary text color, dark when the button is checked."""
    icon = QIcon()
    icon.addPixmap(_toolbar_pixmap(key, P.TEXT_SECONDARY, size), QIcon.Mode.Normal, QIcon.State.Off)
    icon.addPixmap(_toolbar_pixmap(key, P.TEXT_BRIGHT, size), QIcon.Mode.Active, QIcon.State.Off)
    icon.addPixmap(_toolbar_pixmap(key, P.BG_BASE, size), QIcon.Mode.Normal, QIcon.State.On)
    icon.addPixmap(_toolbar_pixmap(key, P.BG_BASE, size), QIcon.Mode.Active, QIcon.State.On)
    return icon


def _triangle_icon(pts: list, color: str, w: int = 10, h: int = 10) -> QIcon:
    """A small filled triangle from fractional (x, y) points in [0, 1]."""
    px = QPixmap(w, h)
    px.fill(Qt.GlobalColor.transparent)
    p = QPainter(px)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setBrush(QColor(color))
    p.setPen(Qt.PenStyle.NoPen)
    p.drawPolygon(QPolygonF([QPointF(x * w, y * h) for x, y in pts]))
    p.end()
    return QIcon(px)


_LEFT = [(0.85, 0.1), (0.85, 0.9), (0.15, 0.5)]
_RIGHT = [(0.15, 0.1), (0.15, 0.9), (0.85, 0.5)]


def _calendar_glyph_icon(color: str = P.TEXT_LABEL, w: int = 16, h: int = 16) -> QIcon:
    """A line-drawn calendar: body, header rule and two binder rings."""
    px = QPixmap(w, h)
    px.fill(Qt.GlobalColor.transparent)
    p = QPainter(px)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    pen = QPen(QColor(color))
    pen.setWidthF(1.2)
    p.setPen(pen)
    p.setBrush(Qt.BrushStyle.NoBrush)
    body = QRectF(1.5, 3.5, w - 3.0, h - 5.0)
    p.drawRoundedRect(body, 1.5, 1.5)
    p.drawLine(QPointF(body.left(), body.top() + 3.2), QPointF(body.right(), body.top() + 3.2))
    p.drawLine(QPointF(w * 0.32, 1.0), QPointF(w * 0.32, 4.4))
    p.drawLine(QPointF(w * 0.68, 1.0), QPointF(w * 0.68, 4.4))
    p.end()
    return QIcon(px)
