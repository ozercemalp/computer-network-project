"""Live packet exchange timeline graph widget (PySide6 / QPainter)."""

from __future__ import annotations

import math
from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, QTimer
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetrics,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
)
from PySide6.QtWidgets import (
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from tcp_game.game import TimelineEntry

# Layout constants for clean slide-style TCP segment diagrams.
HEADER_HEIGHT = 48
ARROW_ROW_HEIGHT = 68
BANNER_MIN_HEIGHT = 48
ARROW_SLOPE = 20
TOP_PADDING = 18
BOTTOM_PADDING = 28


def _lifeline_positions(width: int) -> tuple[float, float]:
    margin = max(78.0, min(130.0, width * 0.16))
    return margin, max(margin + 240.0, width - margin)


def _draw_arrow_head(
    painter: QPainter, tip: QPointF, tail: QPointF, color: QColor, size: float = 10.0
) -> None:
    dx = tip.x() - tail.x()
    dy = tip.y() - tail.y()
    angle = math.atan2(dy, dx)
    p1 = QPointF(
        tip.x() - size * math.cos(angle - math.pi / 6.5),
        tip.y() - size * math.sin(angle - math.pi / 6.5),
    )
    p2 = QPointF(
        tip.x() - size * math.cos(angle + math.pi / 6.5),
        tip.y() - size * math.sin(angle + math.pi / 6.5),
    )
    path = QPainterPath()
    path.moveTo(tip)
    path.lineTo(p1)
    path.lineTo(p2)
    path.closeSubpath()
    painter.save()
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(color)
    painter.drawPath(path)
    painter.restore()


class _TimelineHeader(QWidget):
    """Pinned Player A / Player B header aligned with the timeline lifelines."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._label_a = "Player A (Server)"
        self._label_b = "Player B (Client)"
        self._content_width: int | None = None
        self.setFixedHeight(HEADER_HEIGHT)

    def set_labels(self, label_a: str, label_b: str) -> None:
        self._label_a = label_a
        self._label_b = label_b
        self.update()

    def set_content_width(self, width: int) -> None:
        if self._content_width != width:
            self._content_width = width
            self.update()

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing)
        painter.fillRect(0, 0, self.width(), self.height(), QColor("#f8fafc"))
        w = self._content_width if self._content_width is not None else self.width()
        self.draw_header(painter, w, self.height())
        painter.setPen(QPen(QColor("#cbd5e1"), 1))
        painter.drawLine(0, self.height() - 1, self.width(), self.height() - 1)
        painter.end()

    def draw_header(self, painter: QPainter, width: int, height: int) -> None:
        painter.fillRect(0, 0, width, height, QColor("#f8fafc"))
        x_a, x_b = _lifeline_positions(width)

        box_w = 152.0
        box_h = 30.0
        box_y = (height - box_h) / 2.0

        font = QFont()
        font.setPointSize(10)
        font.setBold(True)
        painter.setFont(font)

        for cx, label, fill, border, text_color in (
            (x_a, self._label_a, "#eff6ff", "#2563eb", "#1e3a8a"),
            (x_b, self._label_b, "#f0fdfa", "#0d9488", "#134e4a"),
        ):
            rect = QRectF(cx - box_w / 2.0, box_y, box_w, box_h)
            painter.setPen(QPen(QColor(border), 1.5))
            painter.setBrush(QColor(fill))
            painter.drawRoundedRect(rect, 6, 6)
            painter.setPen(QColor(text_color))
            painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, label)

        painter.setPen(QPen(QColor("#cbd5e1"), 1))
        painter.drawLine(0, height - 1, width, height - 1)


class TimelineCanvas(QWidget):
    """Scrollable canvas rendering lifelines, diagonal packet arrows, and event banners."""

    def __init__(self, parent: QWidget | None = None, on_resized=None) -> None:
        super().__init__(parent)
        self._entries: list[TimelineEntry] = []
        self._on_resized = on_resized
        self.setMinimumWidth(520)
        self._update_canvas_height()

    def set_entries(self, entries: list[TimelineEntry]) -> None:
        self._entries = list(entries)
        self._update_canvas_height()
        self.update()

    def _row_height(self, entry: TimelineEntry, width: int) -> int:
        if entry.kind in ("resolution", "timeout"):
            font = QFont()
            font.setPointSize(9)
            font.setBold(True)
            fm = QFontMetrics(font)
            text_w = max(200, width - 84)
            rect = fm.boundingRect(
                0,
                0,
                text_w,
                500,
                Qt.TextFlag.TextWordWrap,
                entry.note,
            )
            return max(BANNER_MIN_HEIGHT, rect.height() + 30)
        return ARROW_ROW_HEIGHT

    def _compute_total_height(self, width: int) -> int:
        if not self._entries:
            return 280
        total = TOP_PADDING + BOTTOM_PADDING
        for entry in self._entries:
            total += self._row_height(entry, width)
        return max(280, total)

    def _update_canvas_height(self) -> None:
        w = max(520, self.width())
        self.setMinimumHeight(self._compute_total_height(w))

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._update_canvas_height()
        if self._on_resized is not None:
            self._on_resized(self.width())

    def sizeHint(self) -> QSize:  # noqa: N802
        return QSize(640, self._compute_total_height(640))

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing)
        self.draw_body(painter, self.width(), self.height())
        painter.end()

    def draw_body(self, painter: QPainter, width: int, height: int) -> None:
        painter.fillRect(0, 0, width, height, QColor("#ffffff"))
        x_a, x_b = _lifeline_positions(width)

        # Draw vertical lifelines for Player A and Player B.
        lifeline_pen = QPen(QColor("#94a3b8"), 2.0)
        painter.setPen(lifeline_pen)
        painter.drawLine(QPointF(x_a, 0), QPointF(x_a, height))
        painter.drawLine(QPointF(x_b, 0), QPointF(x_b, height))

        if not self._entries:
            empty_font = QFont()
            empty_font.setPointSize(10)
            empty_font.setItalic(True)
            painter.setFont(empty_font)
            painter.setPen(QColor("#64748b"))
            painter.drawText(
                QRectF(x_a + 16, 40, x_b - x_a - 32, 120),
                Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap,
                "No packets exchanged yet.\n\n"
                "Both players start at seq = 0, ack = 0, rwnd = 100 (Score 0 – 0).\n"
                "Player A sends Packet #1.",
            )
            return

        y = float(TOP_PADDING)
        for entry in self._entries:
            row_h = self._row_height(entry, width)
            if entry.kind in ("resolution", "timeout"):
                self._draw_banner(painter, entry, y, row_h, width)
            else:
                self._draw_arrow_row(painter, entry, y, x_a, x_b)
            y += row_h

    def _draw_arrow_row(
        self,
        painter: QPainter,
        entry: TimelineEntry,
        y: float,
        x_a: float,
        x_b: float,
    ) -> None:
        from_a = entry.sender == "A"
        start_x = x_a if from_a else x_b
        end_x = x_b if from_a else x_a
        start_y = y + 26.0
        end_y = start_y + ARROW_SLOPE

        if entry.kind == "packet":
            if entry.cancelled:
                color = QColor("#dc2626")
                pen_style = Qt.PenStyle.DashLine
                label = (
                    f"{entry.packet.format_short()}   [CANCELLED]"
                    if entry.packet
                    else "[CANCELLED]"
                )
            else:
                color = QColor("#1d4ed8") if from_a else QColor("#0f766e")
                pen_style = Qt.PenStyle.SolidLine
                label = entry.packet.format_short() if entry.packet else ""
        elif entry.kind == "error_valid":
            color = QColor("#b91c1c")
            pen_style = Qt.PenStyle.SolidLine
            label = "ERROR"
        else:  # error_wrong
            color = QColor("#d97706")
            pen_style = Qt.PenStyle.DashLine
            label = "ERROR  (void, -1 pt)"

        # Draw packet sequence badge outside the sender's lifeline.
        if entry.packet_number is not None:
            badge_font = QFont()
            badge_font.setPointSize(9)
            badge_font.setBold(True)
            painter.setFont(badge_font)
            badge_w = 34.0
            badge_h = 22.0
            badge_x = (x_a - badge_w - 10.0) if from_a else (x_b + 10.0)
            badge_rect = QRectF(badge_x, start_y - badge_h / 2.0, badge_w, badge_h)
            painter.setPen(QPen(color, 1.2))
            painter.setBrush(QColor("#f8fafc"))
            painter.drawRoundedRect(badge_rect, 4, 4)
            painter.setPen(color)
            painter.drawText(
                badge_rect,
                Qt.AlignmentFlag.AlignCenter,
                f"#{entry.packet_number}",
            )

        # Draw the diagonal arrow line.
        pen = QPen(color, 2.2, pen_style)
        painter.setPen(pen)
        p_start = QPointF(start_x, start_y)
        p_end = QPointF(end_x, end_y)
        painter.drawLine(p_start, p_end)
        _draw_arrow_head(painter, p_end, p_start, color, size=10.5)

        # Draw the label cleanly centered above the diagonal arrow.
        label_font = QFont("Monospace")
        label_font.setStyleHint(QFont.StyleHint.TypeWriter)
        label_font.setPointSize(9)
        label_font.setBold(entry.kind != "packet")
        label_font.setStrikeOut(entry.kind == "packet" and entry.cancelled)
        painter.setFont(label_font)

        fm = QFontMetrics(label_font)
        text_w = fm.horizontalAdvance(label) + 14
        text_h = fm.height() + 4
        mid_x = (start_x + end_x) / 2.0
        mid_y = (start_y + end_y) / 2.0 - 18.0

        pill = QRectF(mid_x - text_w / 2.0, mid_y - text_h / 2.0, text_w, text_h)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(255, 255, 255, 235))
        painter.drawRoundedRect(pill, 4, 4)
        painter.setPen(color)
        painter.drawText(pill, Qt.AlignmentFlag.AlignCenter, label)

    def _draw_banner(
        self,
        painter: QPainter,
        entry: TimelineEntry,
        y: float,
        row_h: int,
        width: int,
    ) -> None:
        if entry.kind == "timeout":
            bg = QColor("#fffbeb")
            border = QColor("#f59e0b")
            fg = QColor("#92400e")
        elif "Scenario 3" in entry.note:
            bg = QColor("#fef2f2")
            border = QColor("#ef4444")
            fg = QColor("#991b1b")
        else:
            bg = QColor("#ecfdf5")
            border = QColor("#10b981")
            fg = QColor("#065f46")

        rect = QRectF(28.0, y + 6.0, width - 56.0, row_h - 12.0)
        painter.setPen(QPen(border, 1.4))
        painter.setBrush(bg)
        painter.drawRoundedRect(rect, 7, 7)

        font = QFont()
        font.setPointSize(9)
        font.setBold(True)
        painter.setFont(font)
        painter.setPen(fg)
        text_rect = rect.adjusted(10, 4, -10, -4)
        painter.drawText(
            text_rect,
            Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap,
            entry.note,
        )


class TimelineWidget(QWidget):
    """Complete live packet timeline panel with pinned header and PNG export."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._scores: dict[str, int] = {"A": 0, "B": 0}

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        # Toolbar row above the diagram.
        toolbar = QHBoxLayout()
        toolbar.setContentsMargins(8, 6, 8, 6)
        title = QLabel("Packet Timeline Graph")
        title_font = QFont()
        title_font.setPointSize(11)
        title_font.setBold(True)
        title.setFont(title_font)
        toolbar.addWidget(title)
        toolbar.addStretch(1)

        self.export_btn = QPushButton("Export PNG…")
        self.export_btn.clicked.connect(self._prompt_export_png)
        toolbar.addWidget(self.export_btn)
        layout.addLayout(toolbar)

        self._header = _TimelineHeader(self)
        layout.addWidget(self._header)

        self._canvas = TimelineCanvas(self, on_resized=self._header.set_content_width)
        self._scroll = QScrollArea(self)
        self._scroll.setWidgetResizable(True)
        self._scroll.setWidget(self._canvas)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self._scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        layout.addWidget(self._scroll, stretch=1)

    def set_player_labels(self, label_a: str, label_b: str) -> None:
        self._header.set_labels(label_a, label_b)

    def set_entries(
        self, entries: list[TimelineEntry], scores: dict[str, int] | None = None
    ) -> None:
        if scores is not None:
            self._scores = dict(scores)
        self._canvas.set_entries(entries)
        # Scroll to the newest packet after Qt updates the canvas geometry.
        QTimer.singleShot(0, self._scroll_to_bottom)

    def _scroll_to_bottom(self) -> None:
        sb = self._scroll.verticalScrollBar()
        sb.setValue(sb.maximum())

    def render_to_pixmap(self, width: int = 860) -> QPixmap:
        """Render the complete timeline (header + all rows + score footer) to a QPixmap."""
        body_h = self._canvas._compute_total_height(width)
        footer_h = 36
        total_h = HEADER_HEIGHT + body_h + footer_h

        pixmap = QPixmap(width, total_h)
        pixmap.fill(QColor("#ffffff"))

        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing)

        self._header.draw_header(painter, width, HEADER_HEIGHT)

        painter.save()
        painter.translate(0, HEADER_HEIGHT)
        self._canvas.draw_body(painter, width, body_h)
        painter.restore()

        # Draw footer with final score summary.
        footer_y = HEADER_HEIGHT + body_h
        painter.fillRect(0, footer_y, width, footer_h, QColor("#f8fafc"))
        painter.setPen(QPen(QColor("#cbd5e1"), 1))
        painter.drawLine(0, footer_y, width, footer_y)
        footer_font = QFont()
        footer_font.setPointSize(10)
        footer_font.setBold(True)
        painter.setFont(footer_font)
        painter.setPen(QColor("#0f172a"))
        painter.drawText(
            QRectF(0, footer_y, width, footer_h),
            Qt.AlignmentFlag.AlignCenter,
            f"Score — Player A: {self._scores['A']}   |   Player B: {self._scores['B']}",
        )

        painter.end()
        return pixmap

    def export_png(self, path: str | Path) -> bool:
        """Save the full timeline diagram to a PNG file."""
        pixmap = self.render_to_pixmap()
        return pixmap.save(str(path), "PNG")

    def _prompt_export_png(self) -> None:
        filename, _ = QFileDialog.getSaveFileName(
            self,
            "Export Timeline Graph",
            "tcp_game_timeline.png",
            "PNG Images (*.png)",
        )
        if not filename:
            return
        if not filename.lower().endswith(".png"):
            filename += ".png"
        if not self.export_png(filename):
            QMessageBox.warning(self, "Export Failed", f"Could not save image to {filename}.")
