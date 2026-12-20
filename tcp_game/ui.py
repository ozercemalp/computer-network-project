"""PySide6 Qt Widgets desktop interface for the TCP Game."""

from __future__ import annotations

import errno
import subprocess
import sys
from dataclasses import dataclass, replace
from typing import Any, Literal

from PySide6.QtCore import QObject, QSignalBlocker, Qt, QTimer, Signal
from PySide6.QtGui import QFont, QIntValidator
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QRadioButton,
    QSpinBox,
    QSplitter,
    QStyledItemDelegate,
    QVBoxLayout,
    QWidget,
)

from tcp_game.auto_player import (
    MAX_LENGTH_SETTING,
    AutoPlayer,
    AutoSettings,
    packet_length_from_message,
)
from tcp_game.game import GameEngine, TurnOutcome
from tcp_game.host_addresses import (
    local_ipv4_addresses,
    parse_join_address,
    validate_bind_address,
)
from tcp_game.protocol import MIN_LENGTH, Packet, Side
from tcp_game.timeline import TimelineWidget
from tcp_game.transport import (
    Role,
    SocketTransport,
    detect_lan_ipv4,
    make_bye_message,
    make_config_message,
    make_error_message,
    make_packet_message,
    make_reset_message,
    make_timeout_message,
    parse_host_and_port,
)

GameMode = Literal["auto", "two_player"]
ControlMode = Literal["human", "auto"]
TwoPlayerSetup = Literal["local", "host", "join"]

ACCENT_COLOR = "#2563eb"
TEXT_PRIMARY = "#0f172a"
TEXT_SECONDARY = "#475569"
TEXT_MUTED = "#64748b"


@dataclass
class SessionConfig:
    """Launch configuration for one game window (or local two-window session)."""

    mode: GameMode = "auto"
    role: Role = "server"
    control: ControlMode = "human"
    host: str = "127.0.0.1"
    port: int = 5000
    timeout_seconds: int = 60
    allow_impossible: bool = False
    allow_pretend_loss: bool = False
    spawn_auto_peer: bool = True
    two_player_setup: TwoPlayerSetup | None = None
    share_host: str | None = None
    max_packet_length: int = AutoSettings.default_chunk_size

    @property
    def side(self) -> Side:
        return "A" if self.role == "server" else "B"


def _add_max_packet_length(layout: QVBoxLayout, value: int) -> QSpinBox:
    row = QHBoxLayout()
    row.addWidget(QLabel("Machine max packet length:"))
    spin = QSpinBox()
    spin.setRange(MIN_LENGTH, MAX_LENGTH_SETTING)
    spin.setSuffix(" bytes")
    spin.setKeyboardTracking(False)
    spin.setValue(value)
    row.addWidget(spin)
    layout.addLayout(row)
    return spin


class _NetworkBridge(QObject):
    """Marshals callbacks from the socket thread safely onto the Qt main thread."""

    connected = Signal(str, int)
    disconnected = Signal(str)
    error = Signal(str)
    message_received = Signal(dict)


class _HostAddressCombo(QComboBox):
    about_to_open = Signal()

    def showPopup(self) -> None:  # noqa: N802
        self.about_to_open.emit()
        super().showPopup()


class _AddressDelegate(QStyledItemDelegate):
    """Keep the editor numeric while explaining the options in the popup."""

    def initStyleOption(self, option, index) -> None:
        super().initStyleOption(option, index)
        description = index.data(Qt.ItemDataRole.UserRole)
        if description:
            option.text = f"{option.text}   ({description})" if option.text else description


class SetupDialog(QDialog):
    """Startup dialog to choose game mode, two-player setup, and demo settings."""

    def __init__(
        self,
        initial: SessionConfig | None = None,
        lan_ip: str | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("TCP Game — Session Setup")
        self.setMinimumWidth(470)
        cfg = initial or SessionConfig()
        self._addresses: list[str] = []
        self._lan_ip = "127.0.0.1"

        root = QVBoxLayout(self)
        root.setSpacing(12)

        intro = QLabel(
            "Player A hosts the game and sends the first packet.\n"
            "Player B connects as the client."
        )
        intro.setWordWrap(True)
        root.addWidget(intro)

        # Mode selection.
        mode_box = QGroupBox("Game Mode")
        mode_layout = QVBoxLayout(mode_box)
        self.auto_radio = QRadioButton("Auto mode (Human vs. Machine)")
        self.two_player_radio = QRadioButton("Two-player mode (Human vs. Human)")
        mode_group = QButtonGroup(self)
        mode_group.addButton(self.auto_radio)
        mode_group.addButton(self.two_player_radio)
        if cfg.mode == "auto":
            self.auto_radio.setChecked(True)
        else:
            self.two_player_radio.setChecked(True)
        mode_layout.addWidget(self.auto_radio)
        mode_layout.addWidget(self.two_player_radio)
        root.addWidget(mode_box)

        # Two-player setup selection (shown in Two-player mode).
        self.two_player_box = QGroupBox("Two-Player Setup")
        tp_layout = QVBoxLayout(self.two_player_box)
        tp_layout.setSpacing(6)
        self.local_two_player_radio = QRadioButton("Play on This Computer")
        local_desc = QLabel(
            "Opens both windows and connects them automatically."
        )
        local_desc.setWordWrap(True)
        local_desc.setStyleSheet(f"color: {TEXT_MUTED}; font-size: 11px; margin-left: 22px;")

        self.host_game_radio = QRadioButton("Host Game")
        host_desc = QLabel(
            "Choose a local address and share it with Player B."
        )
        host_desc.setWordWrap(True)
        host_desc.setStyleSheet(f"color: {TEXT_MUTED}; font-size: 11px; margin-left: 22px;")

        self.join_game_radio = QRadioButton("Join Game")
        join_desc = QLabel(
            "Connects as Player B using the host's address and port."
        )
        join_desc.setWordWrap(True)
        join_desc.setStyleSheet(f"color: {TEXT_MUTED}; font-size: 11px; margin-left: 22px;")

        tp_group = QButtonGroup(self)
        tp_group.addButton(self.local_two_player_radio)
        tp_group.addButton(self.host_game_radio)
        tp_group.addButton(self.join_game_radio)
        if cfg.two_player_setup == "host":
            self.host_game_radio.setChecked(True)
        elif cfg.two_player_setup == "join":
            self.join_game_radio.setChecked(True)
        else:
            self.local_two_player_radio.setChecked(True)

        tp_layout.addWidget(self.local_two_player_radio)
        tp_layout.addWidget(local_desc)
        tp_layout.addWidget(self.host_game_radio)
        tp_layout.addWidget(host_desc)
        tp_layout.addWidget(self.join_game_radio)
        tp_layout.addWidget(join_desc)
        root.addWidget(self.two_player_box)

        # Role selection (shown in Auto mode).
        self.role_box = QGroupBox("Network Role")
        role_layout = QVBoxLayout(self.role_box)
        self.server_radio = QRadioButton("Server — Player A (listens, sends first)")
        self.client_radio = QRadioButton("Client — Player B (connects to server)")
        role_group = QButtonGroup(self)
        role_group.addButton(self.server_radio)
        role_group.addButton(self.client_radio)
        if cfg.role == "server":
            self.server_radio.setChecked(True)
        else:
            self.client_radio.setChecked(True)
        role_layout.addWidget(self.server_radio)
        role_layout.addWidget(self.client_radio)
        root.addWidget(self.role_box)

        # Network & timeout settings.
        self.net_box = QGroupBox("Connection && Rules")
        self.net_form = QFormLayout(self.net_box)

        self.host_label = QLabel("Host:")
        self.host_edit = QLineEdit(cfg.host)
        self.net_form.addRow(self.host_label, self.host_edit)

        self.join_host_label = QLabel("Host Address:")
        self.join_host_edit = QLineEdit(
            cfg.host
            if cfg.two_player_setup == "join" and cfg.host not in ("0.0.0.0", "127.0.0.1")
            else ""
        )
        self.join_host_edit.setPlaceholderText("e.g. 192.168.1.42 or 192.168.1.42:5000")
        self.net_form.addRow(self.join_host_label, self.join_host_edit)

        self.bind_label = QLabel("Host Address:")
        self.bind_combo = _HostAddressCombo()
        self.bind_combo.setEditable(True)
        self.bind_combo.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.bind_combo.setCompleter(None)
        self.bind_combo.setItemDelegate(_AddressDelegate(self.bind_combo))
        self.bind_combo.lineEdit().setPlaceholderText("Enter a local IPv4 address")
        self.bind_label.setBuddy(self.bind_combo)
        self._refresh_host_choices(lan_ip)
        if cfg.two_player_setup == "host":
            self.bind_combo.setCurrentText(cfg.host)
        self.net_form.addRow(self.bind_label, self.bind_combo)

        self.bind_hint = QLabel()
        self.bind_hint.setWordWrap(True)
        self.bind_hint.setTextFormat(Qt.TextFormat.PlainText)
        self.net_form.addRow(self.bind_hint)

        self.share_addr_label = QLabel("Share Address:")
        self.share_addr_value = QLabel()
        self.share_addr_value.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        self.share_addr_value.setStyleSheet(
            f"color: {ACCENT_COLOR}; font-weight: bold;"
        )
        self.port_label = QLabel("Port:")
        self.port_spin = QSpinBox()
        self.port_spin.setRange(1024, 65535)
        self.port_spin.setValue(cfg.port if cfg.port >= 1024 else 5000)
        self.net_form.addRow(self.port_label, self.port_spin)
        self.net_form.addRow(self.share_addr_label, self.share_addr_value)

        self.timeout_label = QLabel("Response Timeout (Rule 3):")
        self.timeout_spin = QSpinBox()
        self.timeout_spin.setRange(5, 600)
        self.timeout_spin.setSuffix(" s")
        self.timeout_spin.setValue(cfg.timeout_seconds)
        self.net_form.addRow(self.timeout_label, self.timeout_spin)
        root.addWidget(self.net_box)

        # Auto mode options.
        self.auto_box = QGroupBox("Auto Mode Options (Leave both unchecked for Demo)")
        auto_layout = QVBoxLayout(self.auto_box)
        self.max_packet_length_spin = _add_max_packet_length(auto_layout, cfg.max_packet_length)
        self.allow_impossible_cb = QCheckBox(
            "Machine may send deliberate impossible packets"
        )
        self.allow_impossible_cb.setChecked(cfg.allow_impossible)
        self.allow_pretend_loss_cb = QCheckBox("Machine may pretend packet loss")
        self.allow_pretend_loss_cb.setChecked(cfg.allow_pretend_loss)
        self.spawn_peer_cb = QCheckBox(
            "Automatically launch machine opponent as a separate socket process"
        )
        self.spawn_peer_cb.setChecked(cfg.spawn_auto_peer)
        self.this_window_auto_cb = QCheckBox("Control this window with the Machine (Auto)")
        self.this_window_auto_cb.setChecked(cfg.control == "auto")
        auto_layout.addWidget(self.allow_impossible_cb)
        auto_layout.addWidget(self.allow_pretend_loss_cb)
        auto_layout.addWidget(self.spawn_peer_cb)
        auto_layout.addWidget(self.this_window_auto_cb)
        root.addWidget(self.auto_box)

        self.buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        self.start_btn = self.buttons.button(QDialogButtonBox.StandardButton.Ok)
        self.start_btn.setText("Start Game")
        self.buttons.accepted.connect(self._on_accept_clicked)
        self.buttons.rejected.connect(self.reject)
        root.addWidget(self.buttons)

        self.auto_radio.toggled.connect(self._sync_visibility)
        self.local_two_player_radio.toggled.connect(self._sync_visibility)
        self.host_game_radio.toggled.connect(self._sync_visibility)
        self.join_game_radio.toggled.connect(self._sync_visibility)
        self.server_radio.toggled.connect(self._sync_visibility)
        self.spawn_peer_cb.toggled.connect(self._sync_visibility)
        self.bind_combo.about_to_open.connect(self._refresh_host_preview)
        self.bind_combo.lineEdit().editingFinished.connect(self._refresh_host_preview)
        self.bind_combo.currentTextChanged.connect(self._update_share_preview)
        self.port_spin.valueChanged.connect(self._update_share_preview)
        self._sync_visibility()

    def _refresh_host_choices(self, preferred: str | None = None) -> None:
        addresses = local_ipv4_addresses()
        if addresses == self._addresses:
            return
        previous = self.bind_combo.currentText() if self._addresses else None
        self._addresses = addresses
        lan = [ip for ip in addresses if not ip.startswith("127.")]
        preferred = preferred or detect_lan_ipv4()
        self._lan_ip = preferred if preferred in lan else (lan[0] if lan else "127.0.0.1")
        with QSignalBlocker(self.bind_combo):
            self.bind_combo.clear()
            for ip in dict.fromkeys([self._lan_ip, *addresses]):
                if ip.startswith("127."):
                    description = "This computer only"
                else:
                    description = "Auto-detected" if ip == self._lan_ip else "Local interface"
                self.bind_combo.addItem(ip, description)
            self.bind_combo.addItem("0.0.0.0", "All interfaces")
            self.bind_combo.addItem("", "Custom IP address…")
            if previous is not None:
                self.bind_combo.setCurrentIndex(self.bind_combo.findText(previous))
                if self.bind_combo.currentIndex() < 0:
                    self.bind_combo.setEditText(previous)

    def _refresh_host_preview(self) -> None:
        # A Wi-Fi or VPN change can add or remove addresses during setup.
        self._refresh_host_choices()
        self._update_share_preview()

    def _host_addresses(self) -> tuple[str, str]:
        bind = validate_bind_address(self.bind_combo.currentText(), self._addresses)
        return bind, self._lan_ip if bind == "0.0.0.0" else bind

    def _update_share_preview(self) -> None:
        hosting = self.two_player_radio.isChecked() and self.host_game_radio.isChecked()
        if not hosting:
            self.start_btn.setEnabled(True)
            return
        try:
            bind, share = self._host_addresses()
        except ValueError as exc:
            self.start_btn.setEnabled(False)
            self.share_addr_value.setText("—")
            self.bind_hint.setStyleSheet("color: #b91c1c;")
            self.bind_hint.setText(str(exc))
            return

        self.start_btn.setEnabled(True)
        self.share_addr_value.setText(f"{share}:{self.port_spin.value()}")
        self.bind_hint.setStyleSheet(f"color: {TEXT_SECONDARY};")
        if bind == "0.0.0.0":
            hint = "All interfaces. Give Player B the Share Address below."
            if share.startswith("127."):
                hint = "All interfaces selected. Only a local address is available to share."
        elif bind.startswith("127."):
            hint = "Only a player on this computer can join."
        else:
            hint = "Choose or type an IPv4 address assigned to this computer."
        self.bind_hint.setText(hint)

    def _set_form_row_visible(self, label: QWidget, field: QWidget, visible: bool) -> None:
        label.setVisible(visible)
        field.setVisible(visible)

    def _sync_visibility(self) -> None:
        is_auto = self.auto_radio.isChecked()
        is_two_player = not is_auto
        is_server = self.server_radio.isChecked()
        is_local_tp = is_two_player and self.local_two_player_radio.isChecked()
        is_host_tp = is_two_player and self.host_game_radio.isChecked()
        is_join_tp = is_two_player and self.join_game_radio.isChecked()

        self.two_player_box.setVisible(is_two_player)
        self.role_box.setVisible(is_auto)
        self.auto_box.setVisible(is_auto)

        self._set_form_row_visible(self.host_label, self.host_edit, is_auto)
        self._set_form_row_visible(self.join_host_label, self.join_host_edit, is_join_tp)
        self._set_form_row_visible(self.bind_label, self.bind_combo, is_host_tp)
        self.bind_hint.setVisible(is_host_tp)
        self._set_form_row_visible(self.share_addr_label, self.share_addr_value, is_host_tp)
        self._set_form_row_visible(self.port_label, self.port_spin, True)
        self._set_form_row_visible(self.timeout_label, self.timeout_spin, not is_join_tp)

        self.spawn_peer_cb.setVisible(is_auto and is_server)
        manual_auto_window = is_auto and not (is_server and self.spawn_peer_cb.isChecked())
        self.this_window_auto_cb.setVisible(manual_auto_window)
        if not manual_auto_window:
            self.this_window_auto_cb.setChecked(False)

        if is_local_tp:
            self.start_btn.setText("Start Both Windows")
        elif is_host_tp:
            self.start_btn.setText("Host Game")
            self._refresh_host_choices()
        elif is_join_tp:
            self.start_btn.setText("Join Game")
        else:
            self.start_btn.setText("Start Game")

        self._update_share_preview()
        self.adjustSize()

    def _on_accept_clicked(self) -> None:
        if self.two_player_radio.isChecked() and self.host_game_radio.isChecked():
            self._refresh_host_preview()
            if not self.start_btn.isEnabled():
                self.bind_combo.setFocus()
                return
        if self.two_player_radio.isChecked() and self.join_game_radio.isChecked():
            try:
                parse_join_address(self.join_host_edit.text(), self.port_spin.value())
            except ValueError as exc:
                QMessageBox.warning(self, "Invalid Host Address", str(exc))
                self.join_host_edit.setFocus()
                return
        self.accept()

    def build_config(self) -> SessionConfig:
        port = int(self.port_spin.value())
        timeout = int(self.timeout_spin.value())

        if self.two_player_radio.isChecked():
            if self.local_two_player_radio.isChecked():
                return SessionConfig(
                    mode="two_player",
                    role="server",
                    control="human",
                    host="127.0.0.1",
                    port=port,
                    timeout_seconds=timeout,
                    spawn_auto_peer=False,
                    two_player_setup="local",
                )
            if self.host_game_radio.isChecked():
                bind, share = self._host_addresses()
                return SessionConfig(
                    mode="two_player",
                    role="server",
                    control="human",
                    host=bind,
                    port=port,
                    timeout_seconds=timeout,
                    spawn_auto_peer=False,
                    two_player_setup="host",
                    share_host=share,
                )
            join_host, join_port = parse_join_address(self.join_host_edit.text(), port)
            return SessionConfig(
                mode="two_player",
                role="client",
                control="human",
                host=join_host,
                port=join_port,
                timeout_seconds=timeout,
                spawn_auto_peer=False,
                two_player_setup="join",
            )

        role: Role = "server" if self.server_radio.isChecked() else "client"
        spawn_peer = role == "server" and self.spawn_peer_cb.isChecked()
        control: ControlMode = (
            "auto"
            if (not spawn_peer and self.this_window_auto_cb.isChecked())
            else "human"
        )
        host, parsed_port = parse_host_and_port(self.host_edit.text(), port)
        return SessionConfig(
            mode="auto",
            role=role,
            control=control,
            host=host or "127.0.0.1",
            port=parsed_port,
            timeout_seconds=timeout,
            allow_impossible=self.allow_impossible_cb.isChecked(),
            allow_pretend_loss=self.allow_pretend_loss_cb.isChecked(),
            max_packet_length=self.max_packet_length_spin.value(),
            spawn_auto_peer=spawn_peer,
        )


class MainWindow(QMainWindow):
    """Main desktop game window with live timeline, 4 packet inputs, and controls."""

    def __init__(
        self,
        config: SessionConfig,
        auto_start_network: bool = True,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.config = config
        self.side: Side = config.side
        self.engine = GameEngine(timeout_seconds=config.timeout_seconds)
        self.auto_player: AutoPlayer | None = (
            AutoPlayer(
                self.side,
                settings=AutoSettings(
                    allow_impossible_packets=config.allow_impossible,
                    allow_pretend_loss=config.allow_pretend_loss,
                    default_chunk_size=config.max_packet_length,
                ),
            )
            if config.control == "auto"
            else None
        )
        self.transport: SocketTransport | None = None
        self._peer_process: subprocess.Popen[bytes] | None = None
        self._connected = False
        self._connection_issue: str | None = None
        self._share_address: str = ""
        self._seconds_remaining = config.timeout_seconds
        self._syncing_controls = False
        self._awaiting_window_check = False

        self._bridge = _NetworkBridge(self)
        self._bridge.connected.connect(self._on_connected)
        self._bridge.disconnected.connect(self._on_disconnected)
        self._bridge.error.connect(self._on_network_error)
        self._bridge.message_received.connect(self._on_message_received)

        self._countdown_timer = QTimer(self)
        self._countdown_timer.setInterval(1000)
        self._countdown_timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._countdown_timer.timeout.connect(self._on_countdown_tick)

        self._auto_timer = QTimer(self)
        self._auto_timer.setSingleShot(True)
        self._auto_timer.timeout.connect(self._run_auto_turn)

        self._build_ui()
        self._refresh_ui()

        if auto_start_network:
            self.start_network()

    def _build_ui(self) -> None:
        role_title = "Server (Player A)" if self.config.role == "server" else "Client (Player B)"
        mode_title = "Auto Mode" if self.config.mode == "auto" else "Two-Player Mode"
        self.setWindowTitle(f"TCP Game — {role_title} [{mode_title}]")
        self.resize(1160, 740)

        central = QWidget(self)
        self.setCentralWidget(central)
        main_layout = QVBoxLayout(central)
        main_layout.setContentsMargins(0, 0, 0, 0)
        main_layout.setSpacing(0)

        # Refined neutral desktop header with subtle dividers and one restrained accent color.
        header = QFrame(self)
        header.setObjectName("gameHeader")
        header.setStyleSheet(
            "QFrame#gameHeader { background-color: #f8fafc; border: none; "
            "border-bottom: 1px solid #cbd5e1; }"
            f"QFrame#gameHeader QLabel {{ color: {TEXT_PRIMARY}; background: transparent; }}"
        )
        header_layout = QHBoxLayout(header)
        header_layout.setContentsMargins(14, 9, 14, 9)
        header_layout.setSpacing(14)

        left_info = QVBoxLayout()
        left_info.setSpacing(2)
        self.role_label = QLabel(f"{role_title}  ·  {mode_title}")
        role_font = QFont()
        role_font.setPointSize(10)
        role_font.setBold(True)
        self.role_label.setFont(role_font)

        conn_row = QHBoxLayout()
        conn_row.setContentsMargins(0, 0, 0, 0)
        conn_row.setSpacing(6)
        self.conn_label = QLabel("Starting network…")
        conn_font = QFont()
        conn_font.setPointSize(9)
        self.conn_label.setFont(conn_font)
        self.conn_label.setStyleSheet(f"color: {TEXT_SECONDARY};")
        self.copy_addr_btn = QPushButton("Copy")
        self.copy_addr_btn.setToolTip("Copy host address and port to clipboard")
        self.copy_addr_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.copy_addr_btn.setFixedHeight(22)
        self.copy_addr_btn.setStyleSheet(
            f"QPushButton {{ background-color: #ffffff; color: {ACCENT_COLOR}; "
            "border: 1px solid #cbd5e1; border-radius: 4px; padding: 0px 8px; "
            "font-size: 11px; font-weight: bold; }"
            "QPushButton:hover { background-color: #eff6ff; border-color: #93c5fd; }"
        )
        self.copy_addr_btn.clicked.connect(self._on_copy_share_address)
        self.copy_addr_btn.setVisible(False)
        conn_row.addWidget(self.conn_label)
        conn_row.addWidget(self.copy_addr_btn)
        conn_row.addStretch(1)

        left_info.addWidget(self.role_label)
        left_info.addLayout(conn_row)
        header_layout.addLayout(left_info, stretch=3)

        header_layout.addWidget(self._make_header_divider())

        # Compact inline scoreboard in the center.
        score_col = QVBoxLayout()
        score_col.setSpacing(1)
        score_caption = QLabel("SCORE")
        score_caption.setAlignment(Qt.AlignmentFlag.AlignCenter)
        caption_font = QFont()
        caption_font.setPointSize(7)
        caption_font.setBold(True)
        score_caption.setFont(caption_font)
        score_caption.setStyleSheet(f"color: {TEXT_MUTED}; letter-spacing: 1px;")

        self.score_label = QLabel("Player A: 0   |   Player B: 0")
        score_font = QFont()
        score_font.setPointSize(11)
        score_font.setBold(True)
        self.score_label.setFont(score_font)
        self.score_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.score_label.setStyleSheet(f"color: {TEXT_PRIMARY}; padding: 0px 8px;")
        score_col.addWidget(score_caption)
        score_col.addWidget(self.score_label)
        header_layout.addLayout(score_col, stretch=0)

        header_layout.addWidget(self._make_header_divider())

        # Turn status & countdown timer on the right.
        right_info = QVBoxLayout()
        right_info.setSpacing(2)
        self.turn_label = QLabel("Waiting for connection…")
        self.turn_label.setAlignment(Qt.AlignmentFlag.AlignRight)
        turn_font = QFont()
        turn_font.setPointSize(10)
        turn_font.setBold(True)
        self.turn_label.setFont(turn_font)
        self.turn_label.setStyleSheet(f"color: {TEXT_SECONDARY};")

        self.timer_label = QLabel(f"Response Timer: {self.config.timeout_seconds:02d}s")
        self.timer_label.setAlignment(Qt.AlignmentFlag.AlignRight)
        timer_font = QFont()
        timer_font.setPointSize(9)
        self.timer_label.setFont(timer_font)
        self.timer_label.setStyleSheet(f"color: {TEXT_MUTED};")
        right_info.addWidget(self.turn_label)
        right_info.addWidget(self.timer_label)
        header_layout.addLayout(right_info, stretch=3)

        main_layout.addWidget(header)

        # Main workspace container below the header.
        body = QWidget(self)
        body_layout = QVBoxLayout(body)
        body_layout.setContentsMargins(10, 10, 10, 10)
        body_layout.setSpacing(0)

        # Main horizontal splitter: live timeline on the left, controls & log on the right.
        splitter = QSplitter(Qt.Orientation.Horizontal, self)

        self.timeline = TimelineWidget(self)
        self._update_timeline_labels()
        splitter.addWidget(self.timeline)

        right_panel = QWidget(self)
        right_layout = QVBoxLayout(right_panel)
        right_layout.setContentsMargins(6, 0, 0, 0)
        right_layout.setSpacing(10)

        # 1. Packet Input Card (4 text boxes: seq, ack, rwnd, length + Send / ERROR).
        input_group = QGroupBox("Send Packet")
        input_layout = QVBoxLayout(input_group)
        input_layout.setSpacing(8)

        grid = QGridLayout()
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(8)

        int_validator = QIntValidator(-1_000_000, 1_000_000, self)
        self.seq_edit = self._make_field("0", int_validator)
        self.ack_edit = self._make_field("0", int_validator)
        self.rwnd_edit = self._make_field("100", int_validator)
        self.length_edit = self._make_field("10", int_validator)

        grid.addWidget(QLabel("Sequence Number (seq):"), 0, 0)
        grid.addWidget(self.seq_edit, 0, 1)
        grid.addWidget(QLabel("Acknowledgment (ack):"), 1, 0)
        grid.addWidget(self.ack_edit, 1, 1)
        grid.addWidget(QLabel("Receive Window (rwnd):"), 2, 0)
        grid.addWidget(self.rwnd_edit, 2, 1)
        grid.addWidget(QLabel("Data Length (length):"), 3, 0)
        grid.addWidget(self.length_edit, 3, 1)
        input_layout.addLayout(grid)

        # Fast keyboard flow for live demos: Enter advances across fields and submits on length.
        self.seq_edit.returnPressed.connect(self.ack_edit.setFocus)
        self.ack_edit.returnPressed.connect(self.rwnd_edit.setFocus)
        self.rwnd_edit.returnPressed.connect(self.length_edit.setFocus)
        self.length_edit.returnPressed.connect(self._on_send_packet_clicked)

        btn_row = QHBoxLayout()
        self.send_packet_btn = QPushButton("Send Packet")
        self.send_packet_btn.setMinimumHeight(36)
        self.send_packet_btn.setStyleSheet(
            "QPushButton { background-color: #2563eb; color: #ffffff; font-weight: bold; "
            "border-radius: 5px; padding: 6px 14px; }"
            "QPushButton:hover { background-color: #1d4ed8; }"
            "QPushButton:disabled { background-color: #94a3b8; color: #e2e8f0; }"
        )
        self.send_packet_btn.clicked.connect(self._on_send_packet_clicked)

        self.send_error_btn = QPushButton("Send ERROR")
        self.send_error_btn.setMinimumHeight(36)
        self.send_error_btn.setStyleSheet(
            "QPushButton { background-color: #dc2626; color: #ffffff; font-weight: bold; "
            "border-radius: 5px; padding: 6px 14px; }"
            "QPushButton:hover { background-color: #b91c1c; }"
            "QPushButton:disabled { background-color: #94a3b8; color: #e2e8f0; }"
        )
        self.send_error_btn.clicked.connect(self._on_send_error_clicked)

        btn_row.addWidget(self.send_packet_btn, stretch=2)
        btn_row.addWidget(self.send_error_btn, stretch=1)
        input_layout.addLayout(btn_row)

        self.input_hint_label = QLabel(
            "Start state: seq=0, ack=0, rwnd=100. Enter integers for all 4 fields or send ERROR."
        )
        self.input_hint_label.setWordWrap(True)
        self.input_hint_label.setStyleSheet("color: #64748b; font-size: 11px;")
        input_layout.addWidget(self.input_hint_label)
        right_layout.addWidget(input_group)

        # 2. Game Settings & Demo Controls Card.
        controls_group = QGroupBox("Game Controls && Settings")
        controls_layout = QVBoxLayout(controls_group)
        controls_layout.setSpacing(8)

        timeout_row = QHBoxLayout()
        timeout_row.addWidget(QLabel("Response Timeout (Rule 3):"))
        self.timeout_spin = QSpinBox()
        self.timeout_spin.setRange(5, 600)
        self.timeout_spin.setSuffix(" s")
        self.timeout_spin.setValue(self.config.timeout_seconds)
        self.timeout_spin.valueChanged.connect(self._on_settings_changed)
        timeout_row.addWidget(self.timeout_spin)
        controls_layout.addLayout(timeout_row)

        self.auto_controls = QWidget(controls_group)
        auto_layout = QVBoxLayout(self.auto_controls)
        auto_layout.setContentsMargins(0, 0, 0, 0)
        self.max_packet_length_spin = _add_max_packet_length(
            auto_layout, self.config.max_packet_length
        )
        self.max_packet_length_spin.valueChanged.connect(self._on_settings_changed)

        self.impossible_cb = QCheckBox("Machine may send impossible packets")
        self.impossible_cb.setChecked(self.config.allow_impossible)
        self.impossible_cb.toggled.connect(self._on_settings_changed)

        self.pretend_loss_cb = QCheckBox("Machine may pretend packet loss")
        self.pretend_loss_cb.setChecked(self.config.allow_pretend_loss)
        self.pretend_loss_cb.toggled.connect(self._on_settings_changed)

        auto_layout.addWidget(self.impossible_cb)
        auto_layout.addWidget(self.pretend_loss_cb)
        self.auto_controls.setVisible(self.config.mode == "auto")
        controls_layout.addWidget(self.auto_controls)

        action_row = QHBoxLayout()
        self.reset_btn = QPushButton("Reset Game")
        self.reset_btn.clicked.connect(self._on_reset_clicked)
        self.save_log_btn = QPushButton("Save Log…")
        self.save_log_btn.clicked.connect(self._on_save_log_clicked)
        self.end_btn = QPushButton("End Game")
        self.end_btn.clicked.connect(self.close)
        action_row.addWidget(self.reset_btn)
        action_row.addWidget(self.save_log_btn)
        action_row.addWidget(self.end_btn)
        controls_layout.addLayout(action_row)
        right_layout.addWidget(controls_group)

        # 3. Event Log Card.
        log_group = QGroupBox("Game Log")
        log_layout = QVBoxLayout(log_group)
        self.log_view = QPlainTextEdit()
        self.log_view.setReadOnly(True)
        log_font = QFont("Monospace")
        log_font.setStyleHint(QFont.StyleHint.TypeWriter)
        log_font.setPointSize(9)
        self.log_view.setFont(log_font)
        log_layout.addWidget(self.log_view)
        right_layout.addWidget(log_group, stretch=1)

        splitter.addWidget(right_panel)
        splitter.setStretchFactor(0, 64)
        splitter.setStretchFactor(1, 36)
        body_layout.addWidget(splitter, stretch=1)
        main_layout.addWidget(body, stretch=1)

    @staticmethod
    def _make_header_divider() -> QFrame:
        divider = QFrame()
        divider.setFrameShape(QFrame.Shape.VLine)
        divider.setFixedWidth(1)
        divider.setStyleSheet("background-color: #e2e8f0; border: none;")
        return divider

    def _on_copy_share_address(self) -> None:
        if not self._share_address:
            return
        clipboard = QApplication.clipboard()
        if clipboard is not None:
            clipboard.setText(self._share_address)
        self.copy_addr_btn.setText("Copied")
        QTimer.singleShot(1500, lambda: self.copy_addr_btn.setText("Copy"))

    @staticmethod
    def _make_field(placeholder: str, validator: QIntValidator) -> QLineEdit:
        field = QLineEdit()
        field.setPlaceholderText(f"e.g. {placeholder}")
        field.setValidator(validator)
        return field

    def _update_timeline_labels(self) -> None:
        if self.config.mode == "auto":
            if self.config.control == "human" and self.side == "A":
                self.timeline.set_player_labels("Player A (Human)", "Player B (Machine)")
            elif self.config.control == "human" and self.side == "B":
                self.timeline.set_player_labels("Player A (Machine)", "Player B (Human)")
            elif self.side == "A":
                self.timeline.set_player_labels("Player A (Machine)", "Player B (Human)")
            else:
                self.timeline.set_player_labels("Player A (Human)", "Player B (Machine)")
        else:
            self.timeline.set_player_labels("Player A (Server)", "Player B (Client)")

    def start_network(self) -> None:
        """Start the client or server socket endpoint (and optional auto peer process)."""
        self.transport = SocketTransport(
            role=self.config.role,
            host=self.config.host,
            port=self.config.port,
            on_message=self._bridge.message_received.emit,
            on_connected=lambda addr: self._bridge.connected.emit(addr[0], addr[1]),
            on_disconnected=self._bridge.disconnected.emit,
            on_error=self._bridge.error.emit,
        )
        self.transport.start()

        if self.config.role == "server":
            bound_port = self.transport.bound_port
            if self.config.two_player_setup == "host" or self.config.host == "0.0.0.0":
                share_host = self.config.host
                if share_host == "0.0.0.0":
                    share_host = self.config.share_host or detect_lan_ipv4()
                self._share_address = f"{share_host}:{bound_port}"
                self.conn_label.setText(f"Share to join: {self._share_address}")
                self.conn_label.setStyleSheet(f"color: {ACCENT_COLOR}; font-weight: bold;")
                self.copy_addr_btn.setVisible(True)
                self._append_log(
                    f"Hosting game on {self.config.host}:{bound_port}."
                )
                self._append_log(
                    f"Share this address with Player B: {self._share_address}"
                )
            else:
                self._share_address = ""
                self.copy_addr_btn.setVisible(False)
                self.conn_label.setText(
                    f"Listening on {self.config.host}:{bound_port}…"
                )
                self.conn_label.setStyleSheet(f"color: {TEXT_SECONDARY};")
                self._append_log(
                    f"Server listening on {self.config.host}:{bound_port}."
                )
            if self.config.mode == "auto" and self.config.spawn_auto_peer:
                self._spawn_auto_peer_process(bound_port)
        else:
            self._share_address = ""
            self.copy_addr_btn.setVisible(False)
            self.conn_label.setText(
                f"Connecting to {self.config.host}:{self.config.port}…"
            )
            self.conn_label.setStyleSheet(f"color: {TEXT_SECONDARY};")
            self._append_log(
                f"Connecting to server at {self.config.host}:{self.config.port}…"
            )

    def _spawn_auto_peer_process(self, port: int) -> None:
        cmd = [
            sys.executable,
            "-m",
            "tcp_game",
            "--role",
            "client",
            "--mode",
            "auto",
            "--control",
            "auto",
            "--headless",
            "--host",
            "127.0.0.1" if self.config.host == "0.0.0.0" else self.config.host,
            "--port",
            str(port),
            "--timeout",
            str(self.config.timeout_seconds),
            "--max-packet-length",
            str(self.max_packet_length_spin.value()),
        ]
        if self.config.allow_impossible:
            cmd.append("--allow-impossible")
        if self.config.allow_pretend_loss:
            cmd.append("--allow-pretend-loss")
        self._peer_process = subprocess.Popen(cmd)
        self._append_log("Launched machine opponent (Client / Player B) in a separate process.")

    def _on_connected(self, peer_host: str, peer_port: int) -> None:
        self._connected = True
        self._connection_issue = None
        self.copy_addr_btn.setVisible(False)
        self.conn_label.setText(f"Connected ({peer_host}:{peer_port})")
        self.conn_label.setStyleSheet(f"color: {TEXT_SECONDARY};")
        self._append_log(f"Connected to peer at {peer_host}:{peer_port}.")

        if self.config.role == "server" and self.transport is not None:
            self.transport.send_hello(mode=self.config.mode, **self._session_settings())
        self._refresh_ui()
        self._schedule_auto_if_needed()

    def _on_disconnected(self, reason: str) -> None:
        join_failed = self.config.role == "client" and not self._connected
        self._connected = False
        self._countdown_timer.stop()
        self._auto_timer.stop()
        self.copy_addr_btn.setVisible(False)
        if join_failed:
            self.conn_label.setText("Could not join game")
            self._connection_issue = "Check host address and port"
            reason = (
                f"Could not connect to {self.config.host}:{self.config.port}. "
                "Check that Player A is hosting and confirm the address and port."
            )
        else:
            self.conn_label.setText("Disconnected")
            self._connection_issue = "Session disconnected"
        self.conn_label.setStyleSheet(f"color: {TEXT_MUTED};")
        self._append_log(f"[Connection] {reason}")
        self._refresh_ui()

    def _on_network_error(self, detail: str) -> None:
        self._append_log(f"[Network Error] {detail}")

    def _on_message_received(self, msg: dict[str, Any]) -> None:
        if self.transport and not self.transport.accept_message(msg):
            return
        msg_type = msg.get("type")
        if msg_type == "wait":
            self._awaiting_window_check = False
            self._refresh_ui()
            return
        if msg_type == "bye":
            self._append_log("Peer ended the game.")
            return

        if msg_type in ("hello", "config"):
            self._syncing_controls = True
            try:
                if "mode" in msg and msg["mode"] in ("auto", "two_player"):
                    self.config.mode = msg["mode"]
                    self.auto_controls.setVisible(self.config.mode == "auto")
                    self._update_timeline_labels()
                if "timeout_seconds" in msg:
                    t = max(5, min(600, int(msg["timeout_seconds"])))
                    self.timeout_spin.setValue(t)
                    self._set_timeout(t)
                if "allow_impossible" in msg:
                    self.impossible_cb.setChecked(bool(msg["allow_impossible"]))
                if "allow_pretend_loss" in msg:
                    self.pretend_loss_cb.setChecked(bool(msg["allow_pretend_loss"]))
                self.max_packet_length_spin.setValue(
                    packet_length_from_message(msg, self.max_packet_length_spin.value())
                )
                self._apply_local_auto_settings()
            finally:
                self._syncing_controls = False
            if msg_type == "config":
                self._append_log(
                    f"[Config] Timeout={self.engine.timeout_seconds}s"
                    + (
                        f", Machine max length={self.max_packet_length_spin.value()} bytes, "
                        f"impossible={self.impossible_cb.isChecked()}, "
                        f"pretend_loss={self.pretend_loss_cb.isChecked()}"
                        if self.config.mode == "auto"
                        else ""
                    )
                )
            self._refresh_ui()
            self._schedule_auto_if_needed()
            return

        if msg_type == "reset":
            self._perform_local_reset(announce="Game reset by peer.")
            return

        if msg_type == "packet":
            sender: Side = msg["sender"]
            pkt = Packet.from_dict(msg)
            outcome = self.engine.submit_packet(sender, pkt)
            self._handle_outcome(sender, outcome, packet=pkt)
            if (
                self.auto_player and self.transport and sender != self.side
                and self.engine.machine_should_wait_for_window(sender)
            ):
                self.transport.confirm_wait()
            self._schedule_auto_if_needed()
            return

        if msg_type == "error":
            sender = msg["sender"]
            outcome = self.engine.submit_error(sender)
            self._handle_outcome(sender, outcome)
            self._schedule_auto_if_needed()
            return

        if msg_type == "timeout":
            penalized = msg.get("penalized")
            outcome = self.engine.apply_timeout(penalized)
            self._handle_outcome(penalized, outcome)
            self._schedule_auto_if_needed()

    def _request_move(self, message: dict[str, Any]) -> bool:
        if self.transport and self.transport.request_move(message):
            self._refresh_ui()
            return True
        return False

    def _on_send_packet_clicked(self) -> None:
        if not self._connected or self.config.control != "human":
            return
        fields = (
            ("seq", self.seq_edit.text().strip()),
            ("ack", self.ack_edit.text().strip()),
            ("rwnd", self.rwnd_edit.text().strip()),
            ("length", self.length_edit.text().strip()),
        )
        missing = [name for name, val in fields if not val]
        if missing:
            QMessageBox.warning(
                self,
                "Missing Fields",
                f"Please enter integer values for: {', '.join(missing)}.",
            )
            return
        try:
            packet = Packet(
                seq=int(fields[0][1]),
                ack=int(fields[1][1]),
                rwnd=int(fields[2][1]),
                length=int(fields[3][1]),
            )
        except ValueError:
            QMessageBox.warning(
                self,
                "Invalid Input",
                "All four fields (seq, ack, rwnd, length) must be integers.",
            )
            return

        message = make_packet_message(self.side, packet)
        if not self._request_move(message):
            outcome = self.engine.submit_packet(self.side, packet)
            if not outcome.accepted:
                QMessageBox.information(self, "Turn Order", outcome.announcement)
                return
            if self.transport is not None:
                self.transport.send(message)
            self._handle_outcome(self.side, outcome, packet=packet)

        for field in (self.seq_edit, self.ack_edit, self.rwnd_edit, self.length_edit):
            field.clear()
        self.seq_edit.setFocus()

    def _on_send_error_clicked(self) -> None:
        if not self._connected or self.config.control != "human":
            return
        if self._request_move(make_error_message(self.side)):
            return
        outcome = self.engine.submit_error(self.side)
        if not outcome.accepted:
            QMessageBox.information(self, "Cannot Send ERROR", outcome.announcement)
            return
        if self.transport is not None:
            self.transport.send(make_error_message(self.side))
        self._handle_outcome(self.side, outcome)

    def _set_timeout(self, seconds: int) -> None:
        if self.engine.timeout_seconds != seconds:
            self.engine.timeout_seconds = seconds
            self._seconds_remaining = seconds
            if self._countdown_timer.isActive():
                self._countdown_timer.start()

    def _session_settings(self) -> dict[str, Any]:
        return {
            "timeout_seconds": self.engine.timeout_seconds,
            "allow_impossible": self.impossible_cb.isChecked(),
            "allow_pretend_loss": self.pretend_loss_cb.isChecked(),
            "max_packet_length": (
                self.max_packet_length_spin.value() if self.config.mode == "auto" else None
            ),
        }

    def _on_settings_changed(self) -> None:
        if self._syncing_controls:
            return
        self._set_timeout(self.timeout_spin.value())
        self._apply_local_auto_settings()
        if self._connected and self.transport is not None:
            self.transport.send(make_config_message(**self._session_settings()))
        self._refresh_ui()

    def _apply_local_auto_settings(self) -> None:
        if self.auto_player is None:
            return
        self.auto_player.settings = replace(
            self.auto_player.settings,
            allow_impossible_packets=self.impossible_cb.isChecked(),
            allow_pretend_loss=self.pretend_loss_cb.isChecked(),
            default_chunk_size=self.max_packet_length_spin.value(),
        )

    def _on_reset_clicked(self) -> None:
        if self._connected and self.transport is not None:
            if self._request_move(make_reset_message()):
                return
            self.transport.reset_round()
        self._perform_local_reset(announce="Game reset to starting state (seq=0, ack=0, rwnd=100, Score 0 – 0).")

    def _perform_local_reset(self, announce: str) -> None:
        self._countdown_timer.stop()
        self._auto_timer.stop()
        self.engine.reset()
        self._awaiting_window_check = False
        for field in (self.seq_edit, self.ack_edit, self.rwnd_edit, self.length_edit):
            field.clear()
        if self.auto_player is not None:
            self.auto_player.reset()
        self._seconds_remaining = self.engine.timeout_seconds
        self._append_log(f"--- {announce} ---")
        self._refresh_ui()
        self._schedule_auto_if_needed()

    def _handle_outcome(
        self,
        sender: Side | None,
        outcome: TurnOutcome,
        packet: Packet | None = None,
    ) -> None:
        if not outcome.accepted:
            self._refresh_ui()
            return

        # A human may owe a consecutive packet. Give the machine the chance
        # to catch an impossible advertisement before enabling that follow-up.
        if outcome.event_type != "timeout":
            self._awaiting_window_check = (
                self.config.mode == "auto" and self.config.control == "human"
                and sender == self.side and outcome.event_type == "packet"
                and self.engine.window_update_sender == self.side
            )

        if outcome.entry is not None and outcome.entry.kind == "packet" and packet is not None:
            num = outcome.entry.packet_number
            direction = "A → B" if sender == "A" else "B → A"
            self._append_log(f"#{num}  {direction}:  {packet.format_short()}")
        elif outcome.entry is not None and outcome.entry.kind in ("error_valid", "error_wrong"):
            num = outcome.entry.packet_number
            direction = "A → B" if sender == "A" else "B → A"
            self._append_log(f"#{num}  {direction}:  ERROR")

        if outcome.announced and outcome.announcement:
            self._append_log(f"  => {outcome.announcement}")

        # Reset the Rule 3 response timer whenever a packet, ERROR, or timeout happens.
        if self.engine.has_started and self._connected:
            self._seconds_remaining = self.engine.timeout_seconds
            self._countdown_timer.start()

        self._refresh_ui()

    def _on_countdown_tick(self) -> None:
        if not self._connected or not self.engine.has_started:
            self._countdown_timer.stop()
            return
        self._seconds_remaining = max(0, self._seconds_remaining - 1)
        if self._seconds_remaining == 0:
            # Server (Player A) authoritatively triggers Rule 3 timeouts so scores never drift.
            if self.config.role == "server":
                penalized = self.engine.timeout_penalized_side()
                outcome = self.engine.apply_timeout(penalized)
                if self.transport is not None:
                    self.transport.send(make_timeout_message(penalized))
                self._handle_outcome(penalized, outcome)
                self._schedule_auto_if_needed()
                return
        self._update_timer_label()

    def _schedule_auto_if_needed(self) -> None:
        if self.auto_player is None or not self._connected or not self.transport:
            return
        if self.transport.awaiting_echo:
            return
        if not self.engine.can_send_packet(self.side) and not self.engine.can_send_error(self.side):
            return
        delay_ms = 1000 if self.engine.visible_zero_window_advertiser == self.side else 350
        self._auto_timer.start(delay_ms)

    def _run_auto_turn(self) -> None:
        if self.auto_player is None or not self._connected or not self.transport:
            return
        if self.transport.awaiting_echo:
            return
        action = self.auto_player.decide(self.engine)
        if action.kind == "error":
            if self._request_move(make_error_message(self.side)):
                return
            outcome = self.engine.submit_error(self.side)
            if outcome.accepted and self.transport is not None:
                self.transport.send(make_error_message(self.side))
                self._handle_outcome(self.side, outcome)
        elif action.kind == "packet" and action.packet is not None:
            if self._request_move(make_packet_message(self.side, action.packet)):
                return
            outcome = self.engine.submit_packet(self.side, action.packet)
            if outcome.accepted and self.transport is not None:
                self.transport.send(make_packet_message(self.side, action.packet))
                self._handle_outcome(self.side, outcome, packet=action.packet)
        else:
            return
        self._schedule_auto_if_needed()

    def _refresh_ui(self) -> None:
        scores = self.engine.scores
        self.score_label.setText(f"Player A: {scores['A']}   |   Player B: {scores['B']}")
        self.timeline.set_entries(self.engine.entries, scores=scores)

        is_human = self.config.control == "human"
        pending = self.transport is not None and self.transport.awaiting_echo
        ready = self._connected and is_human and not pending and not self._awaiting_window_check
        can_packet = ready and self.engine.can_send_packet(self.side)
        can_error = ready and self.engine.can_send_error(self.side)
        self.reset_btn.setEnabled(not pending)

        for field in (self.seq_edit, self.ack_edit, self.rwnd_edit, self.length_edit):
            field.setEnabled(can_packet)
        self.send_packet_btn.setEnabled(can_packet)
        self.send_error_btn.setEnabled(can_error)

        if not self._connected:
            if self._connection_issue:
                self.turn_label.setText(self._connection_issue)
                self.turn_label.setStyleSheet(f"color: {TEXT_MUTED};")
            else:
                self.turn_label.setText("Waiting for peer connection…")
                self.turn_label.setStyleSheet(f"color: {TEXT_SECONDARY};")
        else:
            turn = self.engine.current_turn()
            zwa = self.engine.visible_zero_window_advertiser
            if zwa is not None and turn == zwa:
                if zwa == self.side:
                    self.turn_label.setText("rwnd=0 active — YOU must reopen rwnd > 0")
                    self.turn_label.setStyleSheet(f"color: {ACCENT_COLOR};")
                else:
                    self.turn_label.setText(
                        f"rwnd=0 active — waiting for Player {zwa} to reopen rwnd > 0"
                    )
                    self.turn_label.setStyleSheet(f"color: {TEXT_SECONDARY};")
            elif self.engine.window_update_sender == turn:
                self.turn_label.setText(
                    "Window full — update ACK or rwnd" if turn == self.side
                    else f"Waiting for Player {turn} to update ACK or rwnd"
                )
                self.turn_label.setStyleSheet(f"color: {ACCENT_COLOR};")
            elif turn == self.side:
                if is_human:
                    self.turn_label.setText(f"Your turn (Player {self.side})")
                    self.turn_label.setStyleSheet(f"color: {ACCENT_COLOR};")
                else:
                    self.turn_label.setText(f"Machine thinking (Player {self.side})…")
                    self.turn_label.setStyleSheet(f"color: {ACCENT_COLOR};")
            else:
                self.turn_label.setText(f"Waiting for Player {turn}…")
                self.turn_label.setStyleSheet(f"color: {TEXT_SECONDARY};")

        self._update_timer_label()

    def _update_timer_label(self) -> None:
        if not self.engine.has_started:
            self.timer_label.setText(
                f"Response Timer: {self.engine.timeout_seconds}s (starts after Packet #1)"
            )
            self.timer_label.setStyleSheet(f"color: {TEXT_MUTED};")
            return

        mins, secs = divmod(self._seconds_remaining, 60)
        penalized = self.engine.timeout_penalized_side()
        suffix = (
            f"Player {penalized} — reopen rwnd=0"
            if self.engine.visible_zero_window_advertiser == penalized
            else f"Player {penalized}"
        )
        self.timer_label.setText(f"Time left: {mins:02d}:{secs:02d} ({suffix})")
        if self._seconds_remaining <= 5:
            self.timer_label.setStyleSheet(f"color: {ACCENT_COLOR}; font-weight: bold;")
        elif self._seconds_remaining <= 15:
            self.timer_label.setStyleSheet(f"color: {TEXT_PRIMARY}; font-weight: bold;")
        else:
            self.timer_label.setStyleSheet(f"color: {TEXT_SECONDARY};")

    def _append_log(self, line: str) -> None:
        self.log_view.appendPlainText(line)

    def _on_save_log_clicked(self) -> None:
        filename, _ = QFileDialog.getSaveFileName(
            self,
            "Save Game Log",
            "tcp_game_log.txt",
            "Text Files (*.txt)",
        )
        if not filename:
            return
        try:
            with open(filename, "w", encoding="utf-8") as handle:
                handle.write(self.log_view.toPlainText() + "\n")
        except OSError as exc:
            QMessageBox.warning(self, "Save Failed", f"Could not save log:\n{exc}")

    def closeEvent(self, event) -> None:  # noqa: N802
        self._countdown_timer.stop()
        self._auto_timer.stop()
        if self.transport is not None:
            if self._connected:
                self.transport.send(make_bye_message())
            self.transport.close()
        if self._peer_process is not None and self._peer_process.poll() is None:
            self._peer_process.terminate()
            try:
                self._peer_process.wait(timeout=2.0)
            except subprocess.TimeoutExpired:
                self._peer_process.kill()
        super().closeEvent(event)


def _tile_two_windows(win_a: MainWindow, win_b: MainWindow) -> None:
    """Place Player A and Player B windows cleanly side by side on the active screen."""
    screen = QApplication.primaryScreen()
    if screen is None:
        return
    avail = screen.availableGeometry()
    gap = 12
    half_w = max(560, (avail.width() - gap * 3) // 2)
    win_h = max(620, min(780, avail.height() - gap * 2))
    top_y = avail.y() + max(0, (avail.height() - win_h) // 2)
    win_a.resize(half_w, win_h)
    win_b.resize(half_w, win_h)
    win_a.move(avail.x() + gap, top_y)
    win_b.move(avail.x() + gap * 2 + half_w, top_y)


def create_session_windows(config: SessionConfig) -> list[MainWindow]:
    """Create and connect the MainWindow(s) for a SessionConfig using existing sockets."""
    if config.mode == "two_player" and config.two_player_setup == "local":
        server_cfg = SessionConfig(
            mode="two_player",
            role="server",
            control="human",
            host="127.0.0.1",
            port=config.port,
            timeout_seconds=config.timeout_seconds,
            spawn_auto_peer=False,
            two_player_setup="local",
        )
        win_a = MainWindow(config=server_cfg, auto_start_network=True)
        assert win_a.transport is not None
        client_cfg = SessionConfig(
            mode="two_player",
            role="client",
            control="human",
            host="127.0.0.1",
            port=win_a.transport.bound_port,
            timeout_seconds=config.timeout_seconds,
            spawn_auto_peer=False,
            two_player_setup="local",
        )
        win_b = MainWindow(config=client_cfg, auto_start_network=True)
        _tile_two_windows(win_a, win_b)
        return [win_a, win_b]

    return [MainWindow(config=config, auto_start_network=True)]


def launch_gui(initial_config: SessionConfig | None = None, show_dialog: bool = True) -> int:
    """Start the Qt application, optionally showing the setup dialog first."""
    app = QApplication.instance()
    if app is None:
        app = QApplication(sys.argv)
    app.setApplicationName("TCP Game")

    config = initial_config or SessionConfig()
    dialog = SetupDialog(initial=config) if show_dialog else None
    while True:
        if dialog is not None:
            if dialog.exec() != QDialog.DialogCode.Accepted:
                return 0
            config = dialog.build_config()
        try:
            windows = create_session_windows(config)
            break
        except OSError as exc:
            if exc.errno == errno.EADDRINUSE:
                detail = f"Port {config.port} is already in use. Choose another port."
            elif exc.errno == errno.EADDRNOTAVAIL:
                detail = f"{config.host} is no longer available. Choose another local address."
            else:
                detail = f"Could not start the game.\n{exc}"
            QMessageBox.critical(dialog, "Network Error", detail)
            if dialog is None:
                return 1
    for window in windows:
        window.show()
    return app.exec()
