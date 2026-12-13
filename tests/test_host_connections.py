"""Host and join from the same computer, using real TCP listeners and Qt controls."""

from __future__ import annotations

import os
import socket
import time
from ipaddress import IPv4Address

import pytest

from tcp_game.protocol import Packet


@pytest.mark.parametrize("bind_ip", ["127.0.0.1", "0.0.0.0", "local-interface"])
def test_host_address_controls_the_listener_and_packet_exchange(bind_ip, monkeypatch):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication, QMessageBox

    from tcp_game.host_addresses import local_ipv4_addresses
    from tcp_game.ui import SessionConfig, SetupDialog, create_session_windows

    app = QApplication.instance() or QApplication([])

    def wait_for(predicate):
        deadline = time.monotonic() + 3
        while not predicate() and time.monotonic() < deadline:
            app.processEvents()
            time.sleep(0.01)
        assert predicate()

    def fail_on_dialog(parent, title, message):
        pytest.fail(f"{title}: {message}")

    monkeypatch.setattr(QMessageBox, "critical", fail_on_dialog)
    if bind_ip == "local-interface":
        addresses = [ip for ip in local_ipv4_addresses() if not IPv4Address(ip).is_loopback]
        if not addresses:
            pytest.skip("No active non-loopback IPv4 address on this computer")
        bind_ip = addresses[0]

    setup = SetupDialog(SessionConfig(mode="two_player"))
    setup.host_game_radio.setChecked(True)
    setup.bind_combo.setEditText(bind_ip)
    config = setup.build_config()
    assert config.host == bind_ip
    assert config.share_host and config.share_host != "0.0.0.0"
    if bind_ip != "0.0.0.0":
        assert config.share_host == bind_ip
    assert setup.share_addr_value.text() == f"{config.share_host}:{config.port}"
    setup.close()

    # Let the OS choose the port atomically, then check the actual endpoint in the UI.
    config.port = 0
    (host,) = create_session_windows(config)
    client = None
    try:
        assert host.transport is not None
        port = host.transport.bound_port
        assert port > 0
        assert host.transport._listen_sock.getsockname() == (bind_ip, port)
        assert f"{config.share_host}:{port}" in host.conn_label.text()
        assert host.copy_addr_btn.isVisibleTo(host)
        if bind_ip not in ("127.0.0.1", "0.0.0.0"):
            # A specific address must restrict the listener, even if the label looks right.
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
                probe.settimeout(1)
                with pytest.raises(ConnectionRefusedError):
                    probe.connect(("127.0.0.1", port))

        join_ip = "127.0.0.1" if bind_ip == "0.0.0.0" else bind_ip
        join = SetupDialog(SessionConfig(mode="two_player"))
        join.join_game_radio.setChecked(True)
        join.join_host_edit.setText(f"{join_ip}:{port}")
        (client,) = create_session_windows(join.build_config())
        join.close()
        wait_for(lambda: host._connected and client._connected)
        assert not host.copy_addr_btn.isVisibleTo(host)

        packets = [Packet(0, 0, 100, 10), Packet(0, 10, 100, 20)]
        for number, (sender, packet) in enumerate(zip((host, client), packets), 1):
            assert sender.send_packet_btn.isEnabled()
            for name, value in packet.to_dict().items():
                getattr(sender, f"{name}_edit").setText(str(value))
            sender.send_packet_btn.click()
            wait_for(lambda n=number: len(host.engine.entries) == len(client.engine.entries) == n)
        assert [e.packet for e in host.engine.entries] == packets
        assert host.engine.entries == client.engine.entries
        assert host.engine.scores == client.engine.scores == {"A": 0, "B": 0}
    finally:
        if client is not None:
            client.close()
        host.close()
        app.processEvents()
