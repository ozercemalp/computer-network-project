"""Play from the actual startup dialog over localhost, including crossed moves."""

import os
import time

import pytest

from tcp_game.protocol import Packet
from test_transport_and_ui import (
    _find_free_port,
    _make_qt_pair,
    _ui_send_error,
    _ui_send_packet,
    _wait_until,
)


def _check_windows(a, b, turn, scores, *, closed=False):
    """Compare the displayed state with the expected turn, score and complete history."""
    assert a.engine.protocol == b.engine.protocol
    assert a.engine.pending_error == b.engine.pending_error
    assert a.engine.entries == b.engine.entries
    for window in (a, b):
        assert window.engine.current_turn() == turn
        assert window.timeline._canvas._entries == a.engine.entries
        assert window.timeline._scores == window.engine.scores == {"A": scores[0], "B": scores[1]}
        assert window.score_label.text() == f"Player A: {scores[0]}   |   Player B: {scores[1]}"
        if closed:
            label = "YOU must reopen" if window.side == turn else f"waiting for Player {turn} to reopen"
        else:
            label = f"Your turn (Player {turn})" if window.side == turn else f"Waiting for Player {turn}"
            assert window.send_packet_btn.isEnabled() == (window.side == turn)
        assert label in window.turn_label.text()


def _play_demo(a, b, pump):
    """Reverse the loss direction from slide 16 and use unequal segment sizes."""
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    def packet(sender, *fields, turn=None, scores=(0, 0), pending=False, closed=False):
        peer = b if sender is a else a
        assert sender.send_packet_btn.isEnabled()
        sent = Packet(*fields)
        _ui_send_packet(sender, peer, pump, sent)
        _check_windows(a, b, turn or peer.side, scores, closed=closed)
        assert (a.engine.pending_error is not None) == pending
        last = next(e for e in reversed(a.engine.entries) if e.kind == "packet")
        assert (last.sender, last.packet) == (sender.side, sent)
        if pending:
            assert not last.cancelled
            assert all("=>" not in w.log_view.toPlainText().splitlines()[-1] for w in (a, b))

    def error(sender, turn, scores):
        assert sender.send_error_btn.isEnabled()
        _ui_send_error(sender, b if sender is a else a, pump)
        _check_windows(a, b, turn, scores)
        assert a.engine.pending_error is None

    _check_windows(a, b, "A", (0, 0))
    packet(a, 0, 0, 100, 10)
    packet(b, 0, 10, 100, 10)
    # Cases 1–3. A repeats ACK 10. B first sends new data, then replays all three packets.
    for seq, ack, length in [(10, 15, 7), (17, 20, 8), (25, 25, 9)]:
        packet(a, ack - 5, 10, 100, 5)
        packet(b, seq, ack, 100, length)
    packet(a, 25, 10, 100, 5)
    assert b.engine.protocol.endpoint("B").must_retransmit
    for seq, ack, length in [(10, 30, 7), (17, 35, 8), (25, 40, 9)]:
        packet(b, seq, ack, 100, length)
        packet(a, ack, seq + length, 100, 5)

    # Case 4. A advertises 8, then 0, and lets the actual adjustable timer expire.
    packet(b, 34, 45, 100, 92)
    packet(a, 45, 126, 8, 5)
    packet(b, 126, 50, 100, 8)
    # Send close to the previous timer's next tick. A must still get five full seconds.
    _wait_until(
        lambda: 0 < a._countdown_timer.remainingTime() < 200,
        pump=pump, desc="near the next countdown tick",
    )
    started = time.monotonic()
    packet(a, 50, 134, 0, 5, turn="A", closed=True)
    _wait_until(
        lambda: all(w.engine.entries[-1].kind == "timeout" for w in (a, b)),
        pump=pump, timeout=8, desc="real zero-window timeout on both timelines",
    )
    assert time.monotonic() - started >= 4.9
    _check_windows(a, b, "A", (-1, 0), closed=True)
    packet(a, 55, 134, 25, 5, scores=(-1, 0))

    # Case 5. B's window can shrink by 10, but not 11. Reject the first try only.
    packet(b, 134, 60, 89, 5, scores=(-1, 0), pending=True)
    error(a, "B", (0, 0))
    packet(b, 134, 60, 90, 5)
    error(a, "A", (-1, 0))
    assert a.engine.entries[-1].kind == "error_wrong"
    packet(a, 60, 139, 25, 5, scores=(-1, 0))

    # Case 6. B reports its own bad ACK, then both players miss B's invalid window.
    packet(b, 139, 66, 100, 5, scores=(-1, 0), pending=True)
    packet(a, 65, 144, 25, 5, scores=(-1, 0), pending=True)
    error(b, "B", (-1, 1))
    packet(b, 139, 65, 84, 5, scores=(-1, 1), pending=True)  # minimum 90 - 5 = 85
    packet(a, 65, 144, 25, 5, scores=(-1, 1), pending=True)
    packet(b, 144, 70, 100, 5, turn="B", scores=(-2, 0))
    packet(b, 139, 65, 100, 5, scores=(-2, 0))
    assert [e.packet_number for e in a.engine.entries if e.cancelled] == [21, 24, 26, 27, 29, 30, 31]
    assert a.timeline.render_to_pixmap().toImage() == b.timeline.render_to_pixmap().toImage()

    # B resets while A is drafting a packet. Enter must not send stale values.
    fields = (a.seq_edit, a.ack_edit, a.rwnd_edit, a.length_edit)
    for field, value in zip(fields, ("65", "144", "25", "5")):
        QTest.keyClicks(field, value)
        assert field.text() == value
    b.reset_btn.click()
    _wait_until(lambda: not a.engine.entries and not b.engine.entries, pump=pump, desc="B resets")
    _check_windows(a, b, "A", (0, 0))
    assert all(not field.text() for field in fields)
    for field, value in zip(fields, ("0", "0", "100", "10")):
        QTest.keyClicks(field, value)
        QTest.keyClick(field, Qt.Key.Key_Return)
    _wait_until(lambda: bool(b.engine.entries), pump=pump, desc="keyboard entry after reset")
    _check_windows(a, b, "B", (0, 0))
    (first,) = a.engine.entries
    assert first.packet_number == 1 and first.packet == Packet(0, 0, 100, 10)


def test_same_pc_demo_through_startup_dialog():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QApplication

    from tcp_game.__main__ import main
    from tcp_game.ui import MainWindow, SetupDialog

    app = QApplication.instance() or QApplication([])
    port = _find_free_port()
    failures = []
    completed = False

    def start():
        dialog = app.activeModalWidget()
        assert isinstance(dialog, SetupDialog)
        dialog.two_player_radio.click()
        dialog.local_two_player_radio.click()
        dialog.port_spin.setValue(port)
        dialog.timeout_spin.setValue(5)
        dialog.start_btn.click()
        QTimer.singleShot(0, play)

    def play():
        nonlocal completed
        try:
            windows = [w for w in app.topLevelWidgets() if isinstance(w, MainWindow) and w.isVisible()]
            a, b = sorted(windows, key=lambda w: w.side)
            _wait_until(lambda: a._connected and b._connected, pump=app.processEvents, desc="local pair")
            for w in (a, b):
                assert w.transport.is_connected and w.config.host == "127.0.0.1"
                assert w.config.port == port and w.timeout_spin.value() == 5
                assert w.timeline.isVisible() and "Connected" in w.conn_label.text()
            _play_demo(a, b, app.processEvents)
            completed = True
        except BaseException as exc:
            # Qt callbacks do not propagate assertions back through app.exec().
            failures.append(exc)
        finally:
            app.closeAllWindows()
            app.quit()

    watchdog = QTimer()
    watchdog.setSingleShot(True)
    watchdog.timeout.connect(lambda: app.exit(1))
    watchdog.start(20000)
    QTimer.singleShot(0, start)
    try:
        result = main([])  # Normal launch with no command-line overrides.
    finally:
        watchdog.stop()
        app.closeAllWindows()
    if failures:
        raise failures[0]
    assert result == 0 and completed


@pytest.fixture
def pair():
    _, pump, a, b = _make_qt_pair()
    try:
        yield a, b, pump
    finally:
        b.close()
        a.close()
        pump()


def _send_now(window, *fields):
    """Queue a move without yielding to Qt until the other player also acts."""
    assert window.send_packet_btn.isEnabled()
    for name, value in Packet(*fields).to_dict().items():
        getattr(window, f"{name}_edit").setText(str(value))
    window.send_packet_btn.click()


def test_wrong_error_on_window_growth_by_either_player(pair):
    a, b, pump = pair
    _ui_send_packet(a, b, pump, Packet(0, 0, 200, 10))
    _check_windows(a, b, "B", (0, 0))
    _ui_send_error(b, a, pump)
    _check_windows(a, b, "B", (0, -1))
    assert not a.engine.entries[0].cancelled
    assert a.engine.entries[-1].kind == "error_wrong"

    _ui_send_packet(b, a, pump, Packet(0, 10, 200, 10))
    _ui_send_error(a, b, pump)
    _check_windows(a, b, "A", (-1, -1))
    assert a.engine.entries[-1].kind == "error_wrong"


def test_zero_window_reopen_crosses_illegal_send(pair):
    a, b, pump = pair
    _ui_send_packet(a, b, pump, Packet(0, 0, 100, 100))
    _ui_send_packet(b, a, pump, Packet(0, 100, 0, 5))
    _send_now(a, 100, 5, 100, 10)
    _send_now(b, 5, 100, 100, 10)
    _wait_until(
        lambda: len(a.engine.entries) == len(b.engine.entries) == 4,
        pump=pump, desc="both crossed packets arrive",
    )
    _check_windows(a, b, "A", (0, 0))
    # A's illegal send was first on the server. B missed it and A can report it.
    _ui_send_error(a, b, pump)
    _check_windows(a, b, "B", (1, 0), closed=True)
    _ui_send_packet(b, a, pump, Packet(5, 100, 100, 10))
    _check_windows(a, b, "A", (1, 0))


def test_client_reset_crosses_server_packet(pair):
    a, b, pump = pair
    _ui_send_packet(a, b, pump, Packet(0, 0, 100, 10))
    _ui_send_packet(b, a, pump, Packet(0, 10, 100, 20))
    _send_now(a, 10, 20, 100, 10)
    b.reset_btn.click()
    _wait_until(
        lambda: not a.engine.entries and not b.engine.entries,
        pump=pump, desc="client reset discards the in-flight packet",
    )
    _ui_send_packet(a, b, pump, Packet(0, 0, 100, 5))
    _check_windows(a, b, "B", (0, 0))
    assert len(b.engine.entries) == 1 and not b.engine.pending_error


def test_client_reply_crosses_server_timeout(pair):
    a, b, pump = pair
    _ui_send_packet(a, b, pump, Packet(0, 0, 100, 10))
    _send_now(b, 0, 10, 100, 20)
    a._seconds_remaining = 1
    a._on_countdown_tick()
    _wait_until(
        lambda: len(a.engine.entries) == len(b.engine.entries) == 3,
        pump=pump, desc="both receive the timeout and reply",
    )
    _check_windows(a, b, "A", (0, -1))
    assert [entry.kind for entry in a.engine.entries] == ["packet", "timeout", "packet"]
