"""Auto demo with a real Qt window and the machine in a separate TCP process."""

import os
import time
from contextlib import contextmanager

import pytest

from tcp_game.protocol import Packet


def _wait_for(win, condition, timeout=4):
    from PySide6.QtWidgets import QApplication

    deadline = time.monotonic() + timeout
    while not condition() and time.monotonic() < deadline:
        QApplication.processEvents()
        time.sleep(0.005)
    assert condition(), win.log_view.toPlainText()


@contextmanager
def _auto_game(host="127.0.0.1", *, max_packet_length=None):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    from tcp_game.ui import SetupDialog, create_session_windows

    app = QApplication.instance() or QApplication([])
    setup = SetupDialog()
    setup.show()
    setup.auto_radio.click()
    setup.server_radio.click()
    setup.host_edit.setText(host)
    if max_packet_length is not None:
        setup.max_packet_length_spin.setValue(max_packet_length)
    setup.start_btn.click()
    assert setup.result() == setup.DialogCode.Accepted
    config = setup.build_config()
    assert config.spawn_auto_peer and config.host == host
    assert not config.allow_impossible and not config.allow_pretend_loss
    config.port = 0  # Let the OS choose an unused port.
    (win,) = create_session_windows(config)
    try:
        win.show()
        _wait_for(win, lambda: win.send_packet_btn.isEnabled(), timeout=6)
        assert win._peer_process is not None and win._peer_process.poll() is None
        assert win.timeline.isVisible()
        assert win.timeout_spin.value() == 60
        yield win
    finally:
        win.close()
        app.processEvents()


def _send(win, packet):
    assert win.send_packet_btn.isEnabled()
    for field, value in packet.to_dict().items():
        getattr(win, f"{field}_edit").setText(str(value))
    win.send_packet_btn.click()
    assert win.timeline._canvas._entries[-1].packet == packet


def _exchange(win, packet, expected_reply, scores=(0, 0)):
    before = len(win.timeline._canvas._entries)
    _send(win, packet)
    assert not win.send_packet_btn.isEnabled()
    _wait_for(win, lambda: win.send_packet_btn.isEnabled())
    added = win.timeline._canvas._entries[before:]
    assert [(e.sender, e.packet) for e in added] == [("A", packet), ("B", expected_reply)]
    assert win.engine.pending_error is None
    assert win.score_label.text() == f"Player A: {scores[0]}   |   Player B: {scores[1]}"
    assert "Your turn (Player A)" in win.turn_label.text()


def _check_machine_catch(win, packet):
    _wait_for(win, lambda: win.timeline._canvas._entries[-1].kind == "resolution")
    bad, error, result = win.timeline._canvas._entries[-3:]
    assert bad.packet == packet and bad.cancelled
    assert error.kind == "error_valid" and error.sender == "B"
    assert "Scenario 1" in result.note
    assert win.score_label.text() == "Player A: 0   |   Player B: 1"
    assert win.send_packet_btn.isEnabled()


def test_auto_max_packet_length_in_setup_and_live():
    with _auto_game(max_packet_length=40) as win:
        limit = win.max_packet_length_spin
        assert limit.isVisible() and limit.minimum() == 1 and limit.value() == 40
        # A keeps ACK 0, leaving only 20 bytes free for B's third reply.
        _exchange(win, Packet(0, 0, 100, 10), Packet(0, 10, 100, 40))
        _exchange(win, Packet(10, 0, 100, 10), Packet(40, 20, 100, 40))
        _exchange(win, Packet(20, 0, 100, 10), Packet(80, 30, 100, 20))

        # A lower limit also caps retransmissions. Raising it cannot merge segments.
        limit.setValue(7)
        _exchange(win, Packet(30, 0, 100, 10), Packet(0, 40, 100, 7))
        limit.setValue(125)
        _exchange(win, Packet(40, 7, 100, 10), Packet(7, 50, 100, 33))

        win.reset_btn.click()
        _exchange(win, Packet(0, 0, 200, 10), Packet(0, 10, 100, 125))


def test_auto_duplicate_acks_and_go_back_n():
    """Cases 2 and 3. Retransmit on the fourth ACK 10, one segment per turn."""
    with _auto_game() as win:
        for seq, ack, reply_seq in [
            (0, 0, 0), (10, 10, 10), (20, 10, 20), (30, 10, 30), (40, 10, 10)
        ]:
            _exchange(win, Packet(seq, ack, 100, 10), Packet(reply_seq, seq + 10, 100, 10))

        # ACK 40 cannot skip the two packets B still has to replay (slide 23).
        early = Packet(50, 40, 100, 10)
        _send(win, early)
        _check_machine_catch(win, early)
        for seq, ack in [(50, 20), (60, 30), (70, 40)]:
            _exchange(win, Packet(seq, ack, 100, 10), Packet(ack, seq + 10, 100, 10), (0, 1))


def test_auto_accepts_large_opening_and_enforces_new_window():
    with _auto_game() as win:
        _exchange(win, Packet(0, 0, 200, 10), Packet(0, 10, 100, 10))
        bad = Packet(10, 10, 189, 10)
        _send(win, bad)
        _check_machine_catch(win, bad)
        _exchange(win, Packet(10, 10, 190, 10), Packet(10, 20, 100, 10), (0, 1))


def test_auto_accepts_growth_and_checks_the_new_shrink_limit():
    with _auto_game() as win:
        _exchange(win, Packet(0, 0, 100, 10), Packet(0, 10, 100, 10))
        _exchange(win, Packet(10, 10, 200, 10), Packet(10, 20, 100, 10))
        bad = Packet(20, 20, 189, 10)
        _send(win, bad)
        _check_machine_catch(win, bad)
        _exchange(win, Packet(20, 20, 190, 10), Packet(20, 30, 100, 10), (0, 1))


def test_auto_small_window_zero_timeout_and_reopen():
    """Case 4. Run the real adjustable response timer while the machine waits."""
    with _auto_game() as win:
        for seq in range(0, 100, 10):
            _exchange(win, Packet(seq, seq, 100 - seq, 10), Packet(seq, seq + 10, 100, 10))
        # If both directions fill up there is no byte left for a reopening move.
        blocked = Packet(100, 100, 0, 100)
        _send(win, blocked)
        _check_machine_catch(win, blocked)
        # Changing the limit in either direction must update the active timer.
        win.timeout_spin.setValue(5)
        assert "00:05" in win.timer_label.text()
        win.timeout_spin.setValue(60)
        assert "01:00" in win.timer_label.text()
        win.timeout_spin.setValue(5)
        _send(win, Packet(100, 100, 0, 10))
        _wait_for(win, lambda: win.send_packet_btn.isEnabled())
        assert "reopen" in win.turn_label.text()
        _wait_for(win, lambda: win.timeline._canvas._entries[-1].kind == "timeout", timeout=8)
        event = win.timeline._canvas._entries[-1]
        assert event.kind == "timeout" and event.sender == "A"
        assert win.score_label.text() == "Player A: -1   |   Player B: 1"
        # B receives both consecutive packets and may send at most five bytes.
        _exchange(win, Packet(110, 100, 5, 10), Packet(100, 120, 100, 5), (-1, 1))

        # Repeating ACK 100 fills the entire five-byte window. B cannot send
        # again until A acknowledges the delayed segment or offers more space.
        before = len(win.timeline._canvas._entries)
        _send(win, Packet(120, 100, 5, 10))
        _wait_for(win, lambda: win.send_packet_btn.isEnabled())
        assert win.engine.current_turn() == "A"
        assert len(win.timeline._canvas._entries) == before + 1
        _exchange(win, Packet(130, 105, 20, 10), Packet(105, 140, 100, 10), (-1, 1))


def test_auto_catches_impossible_zero_even_with_immediate_reopen():
    with _auto_game() as win:
        _exchange(win, Packet(0, 0, 100, 10), Packet(0, 10, 100, 10))
        impossible = Packet(10, 10, 0, 10)  # Only 10 bytes received, minimum rwnd is 90.
        _send(win, impossible)
        # A quick follow-up must never resolve Scenario 3 ahead of B's ERROR.
        assert not win.send_packet_btn.isEnabled()
        win.send_packet_btn.click()
        assert len(win.timeline._canvas._entries) == 3
        _check_machine_catch(win, impossible)
        _exchange(win, Packet(10, 10, 90, 10), Packet(10, 20, 100, 10), (0, 1))


def test_auto_reset_during_machine_reply_discards_previous_game():
    with _auto_game() as win:
        _send(win, Packet(0, 0, 100, 10))
        win.reset_btn.click()
        _wait_for(win, lambda: win.send_packet_btn.isEnabled())
        assert not win.timeline._canvas._entries
        _exchange(win, Packet(0, 0, 100, 20), Packet(0, 20, 100, 10))
        _exchange(win, Packet(20, 10, 100, 5), Packet(10, 25, 100, 10))


def test_auto_machine_connects_to_selected_interface():
    from tcp_game.host_addresses import local_ipv4_addresses

    host = next((ip for ip in local_ipv4_addresses() if not ip.startswith("127.")), None)
    if not host:
        pytest.skip("No active non-loopback IPv4 address on this computer")
    with _auto_game(host) as win:
        assert win.transport._listen_sock.getsockname()[0] == host
        _exchange(win, Packet(0, 0, 100, 10), Packet(0, 10, 100, 10))
