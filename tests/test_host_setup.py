"""Exercise the setup controls and recovery from failed binds."""

from __future__ import annotations

import os
import socket
import time
from functools import partial

import pytest


@pytest.fixture
def app():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


@pytest.fixture
def setup(app, monkeypatch):
    from tcp_game import ui

    addresses = ["127.0.0.1", "192.168.1.42", "192.0.2.42"]
    monkeypatch.setattr(ui, "local_ipv4_addresses", lambda: addresses.copy())
    monkeypatch.setattr(ui, "detect_lan_ipv4", lambda: "192.0.2.42")
    dialog = ui.SetupDialog()
    dialog.show()
    dialog.two_player_radio.click()
    dialog.host_game_radio.click()
    app.processEvents()
    yield dialog
    dialog.close()
    app.processEvents()


def test_host_picker_and_share_preview(app, setup):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    combo = setup.bind_combo
    assert combo.isVisible() and combo.isEditable()
    assert [combo.itemText(i) for i in range(combo.count())] == [
        "192.0.2.42", "127.0.0.1", "192.168.1.42", "0.0.0.0", ""
    ]
    assert setup.build_config().host == "192.0.2.42"
    assert setup.share_addr_value.text() == "192.0.2.42:5000"
    setup.port_spin.setValue(5123)

    def choose(text):
        combo.showPopup()
        app.processEvents()
        view = combo.view()
        index = combo.model().index(combo.findText(text), 0)
        QTest.mouseClick(
            view.viewport(), Qt.MouseButton.LeftButton, pos=view.visualRect(index).center()
        )
        app.processEvents()

    for ip in ("127.0.0.1", "192.168.1.42", "0.0.0.0"):
        choose(ip)
        cfg = setup.build_config()
        assert cfg.host == ip
        assert cfg.share_host == ("192.0.2.42" if ip == "0.0.0.0" else ip)
        assert setup.share_addr_value.text() == f"{cfg.share_host}:5123"

    choose("")  # Custom IP address
    assert combo.currentText() == ""
    assert not setup.start_btn.isEnabled()
    QTest.keyClicks(combo.lineEdit(), "192.168.1.42")
    assert setup.start_btn.isEnabled()
    assert setup.share_addr_value.text() == "192.168.1.42:5123"
    setup.start_btn.click()
    assert setup.result() == setup.DialogCode.Accepted
    assert setup.build_config().host == "192.168.1.42"


def test_invalid_host_never_starts_or_leaks_into_other_modes(setup):
    for text in ("", "256.0.0.1", "10.0.0.99", "127.0.0.1:5000", "::1", "wrong"):
        setup.bind_combo.setEditText(text)
        assert not setup.start_btn.isEnabled()
        assert setup.share_addr_value.text() == "—"
        assert setup.bind_hint.text()
        with pytest.raises(ValueError):
            setup.build_config()

    setup.join_game_radio.click()
    assert not setup.bind_combo.isVisible()
    assert not setup.share_addr_value.isVisible()
    assert setup.start_btn.isEnabled()
    setup.join_host_edit.setText("192.0.2.12:8123")
    assert setup.build_config().host == "192.0.2.12"
    setup.local_two_player_radio.click()
    assert setup.build_config().host == "127.0.0.1"
    setup.auto_radio.click()
    assert setup.build_config().spawn_auto_peer
    assert setup.build_config().host == "127.0.0.1"
    setup.two_player_radio.click()
    setup.host_game_radio.click()
    assert setup.bind_combo.currentText() == "wrong"
    assert not setup.start_btn.isEnabled()
    setup.bind_combo.setEditText(" localhost ")
    assert setup.start_btn.isEnabled()
    assert setup.build_config().host == "127.0.0.1"


def test_missing_interface_blocks_start_and_updates_wildcard_preview(setup, monkeypatch):
    monkeypatch.setattr("tcp_game.ui.local_ipv4_addresses", lambda: ["127.0.0.1"])
    setup.start_btn.click()
    assert setup.isVisible()
    assert not setup.start_btn.isEnabled()
    assert "not assigned" in setup.bind_hint.text()
    setup.bind_combo.setEditText("0.0.0.0")
    assert setup.share_addr_value.text() == "127.0.0.1:5000"
    assert setup.build_config().host == "0.0.0.0"
    assert setup.build_config().share_host == "127.0.0.1"


def test_new_interface_is_available_without_leaving_setup(setup, monkeypatch):
    ips = ["127.0.0.1", "192.0.2.42", "192.168.10.2"]
    monkeypatch.setattr("tcp_game.ui.local_ipv4_addresses", lambda: ips.copy())
    combo = setup.bind_combo
    combo.showPopup()
    combo.hidePopup()
    assert combo.findText("192.168.10.2") >= 0
    assert combo.findText("192.168.1.42") == -1
    assert setup.build_config().host == "192.0.2.42"

    combo.setEditText("192.168.10.3")
    assert not setup.start_btn.isEnabled()
    ips.append("192.168.10.3")
    combo.lineEdit().editingFinished.emit()
    assert setup.start_btn.isEnabled()
    assert setup.share_addr_value.text() == "192.168.10.3:5000"
    assert setup.build_config().host == "192.168.10.3"


def test_invalid_join_keeps_setup_open(setup, monkeypatch):
    errors = []
    monkeypatch.setattr(
        "tcp_game.ui.QMessageBox.warning", lambda parent, title, text: errors.append(text)
    )
    setup.join_game_radio.click()
    setup.join_host_edit.setText("0.0.0.0:5000")
    setup.start_btn.click()
    assert setup.isVisible()
    assert "Share Address" in errors[-1]
    setup.join_host_edit.setText("127.0.0.1:5000")
    setup.start_btn.click()
    assert setup.result() == setup.DialogCode.Accepted


def test_refused_join_explains_how_to_check_the_address(app, setup, monkeypatch):
    from tcp_game import ui

    monkeypatch.setattr(ui, "SocketTransport", partial(ui.SocketTransport, connect_timeout=0.1))
    # Reserve a port without calling listen(), so there is no game to join.
    with socket.socket() as unused:
        unused.bind(("127.0.0.1", 0))
        target = f"127.0.0.1:{unused.getsockname()[1]}"
        setup.join_game_radio.click()
        setup.join_host_edit.setText(target)
        setup.start_btn.click()
        (client,) = ui.create_session_windows(setup.build_config())
        try:
            deadline = time.monotonic() + 4
            while not client._connection_issue and time.monotonic() < deadline:
                app.processEvents()
                time.sleep(0.01)
            assert client.conn_label.text() == "Could not join game"
            assert "address and port" in client.turn_label.text()
            assert f"Could not connect to {target}" in client.log_view.toPlainText()
            assert "Peer disconnected" not in client.log_view.toPlainText()
            assert not client.send_packet_btn.isEnabled()
        finally:
            client.close()


def test_busy_port_returns_to_setup_without_starting_a_stray_client(app, monkeypatch):
    from tcp_game import ui

    errors = []
    attempts = []

    with socket.socket() as occupied:
        occupied.bind(("127.0.0.1", 0))
        occupied.listen(1)
        port = occupied.getsockname()[1]

        def run_dialog(dialog):
            attempts.append(dialog)
            if len(attempts) == 1:
                return dialog.DialogCode.Accepted
            return dialog.DialogCode.Rejected

        monkeypatch.setattr(ui.SetupDialog, "exec", run_dialog)
        monkeypatch.setattr(
            ui.QMessageBox, "critical", lambda parent, title, text: errors.append(text)
        )
        config = ui.SessionConfig(
            mode="two_player", two_player_setup="host", host="127.0.0.1", port=port
        )
        assert ui.launch_gui(config) == 0
        assert len(attempts) == 2 and attempts[0] is attempts[1]
        assert len(errors) == 1 and str(port) in errors[0] and "in use" in errors[0]
        retry = attempts[1].build_config()
        assert retry.host == config.host and retry.port == port

    # The same address and port should become usable once the first host exits.
    (win,) = ui.create_session_windows(retry)
    try:
        assert win.transport.bound_port == port
        assert win._share_address == f"127.0.0.1:{port}"
    finally:
        win.close()
