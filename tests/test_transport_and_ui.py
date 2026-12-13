"""Integration tests for real localhost TCP sockets, Auto peers, and offscreen PySide6 UI."""

from __future__ import annotations

import os
import queue
import random
import socket
import time
from pathlib import Path
from typing import Callable

from tcp_game.auto_player import AutoSettings, HeadlessAutoPeer
from tcp_game.game import GameEngine
from tcp_game.protocol import Packet
from tcp_game.transport import (
    SocketTransport,
    detect_lan_ipv4,
    make_bye_message,
    make_config_message,
    make_error_message,
    make_hello_message,
    make_packet_message,
    make_reset_message,
    make_timeout_message,
    parse_host_and_port,
)


def _wait_until(
    predicate: Callable[[], bool],
    *,
    pump: Callable[[], None] | None = None,
    timeout: float = 3.0,
    desc: str = "condition",
) -> None:
    """Deterministically poll predicate with a strict bounded deadline."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if pump is not None:
            pump()
        if predicate():
            return
        time.sleep(0.01)
    if pump is not None:
        pump()
    assert predicate(), f"Timed out after {timeout:.1f}s waiting for {desc}"


def _wait_for_message(q: queue.Queue, expected_type: str, timeout: float = 3.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        remaining = max(0.01, min(0.05, deadline - time.monotonic()))
        try:
            msg = q.get(timeout=remaining)
        except queue.Empty:
            continue
        if msg.get("type") == expected_type:
            return msg
    raise AssertionError(f"Timed out waiting for message type={expected_type!r}")


# ---------------------------------------------------------------------------
# Real localhost TCP socket tests (HeadlessAutoPeer & SocketTransport)
# ---------------------------------------------------------------------------


def test_real_socket_auto_mode_all_demo_cases_1_through_5() -> None:
    """Real TCP sockets: Server Human vs Client HeadlessAutoPeer across Cases 1-5 + reset."""
    inbox: queue.Queue[dict] = queue.Queue()
    connected: queue.Queue[tuple[str, int]] = queue.Queue()

    server = SocketTransport(
        role="server",
        host="127.0.0.1",
        port=0,
        on_message=inbox.put,
        on_connected=connected.put,
    )
    server.start()
    peer = HeadlessAutoPeer(
        role="client",
        host="127.0.0.1",
        port=server.bound_port,
        settings=AutoSettings(
            allow_impossible_packets=False,
            allow_pretend_loss=False,
            default_chunk_size=25,
        ),
        reply_delay=0.0,
    )
    peer_thread = peer.start_background()

    try:
        connected.get(timeout=3.0)
        srv_engine = GameEngine(timeout_seconds=30)
        server.send(make_hello_message("auto", timeout_seconds=30))

        def human_send(pkt: Packet) -> Packet:
            res = srv_engine.submit_packet("A", pkt)
            assert res.accepted
            server.send(make_packet_message("A", pkt))
            reply = Packet.from_dict(_wait_for_message(inbox, "packet"))
            srv_engine.submit_packet("B", reply)
            return reply

        # Case 1: Normal exchange.
        assert human_send(Packet(0, 0, 100, 10)) == Packet(0, 10, 100, 25)

        # Cases 2 & 3: 3 dup ACKs (ack=25) -> fast retransmit seq=25 -> Go-Back-N replay.
        assert human_send(Packet(10, 25, 100, 10)) == Packet(25, 20, 100, 25)  # orig ack=25
        assert human_send(Packet(20, 25, 100, 10)) == Packet(50, 30, 100, 25)  # 1st dup
        assert human_send(Packet(30, 25, 100, 10)) == Packet(75, 40, 100, 25)  # 2nd dup
        assert human_send(Packet(40, 25, 100, 10)) == Packet(25, 50, 100, 25)  # 3rd dup -> retransmit!
        assert human_send(Packet(50, 50, 100, 10)) == Packet(50, 60, 100, 25)  # GBN replay
        assert human_send(Packet(60, 75, 100, 10)) == Packet(75, 70, 100, 25)  # GBN replay

        # Case 4: Small rwnd (100 -> 75 -> 50 -> 25 -> 5) and rwnd=0 + timeout + reopen.
        assert human_send(Packet(70, 100, 75, 10)) == Packet(100, 80, 100, 25)
        assert human_send(Packet(80, 125, 50, 10)) == Packet(125, 90, 100, 25)
        assert human_send(Packet(90, 150, 25, 10)) == Packet(150, 100, 100, 25)
        assert human_send(Packet(100, 175, 5, 10)) == Packet(175, 110, 100, 5)  # clamped to rwnd=5!

        # A advertises rwnd=0 -> Machine must NOT send; timeout penalizes A.
        assert srv_engine.submit_packet("A", Packet(110, 180, 0, 10)).accepted
        server.send(make_packet_message("A", Packet(110, 180, 0, 10)))
        _wait_until(
            lambda: peer.engine.visible_zero_window_advertiser == "A",
            desc="peer receives rwnd=0",
        )
        assert inbox.empty()  # Machine waited!

        srv_engine.apply_timeout("A")
        server.send(make_timeout_message("A"))
        _wait_until(lambda: peer.engine.scores == {"A": -1, "B": 0}, desc="timeout score sync")

        # A reopens rwnd=12 -> Machine acknowledges both consecutive packets (110-129) and respects rwnd=12.
        assert human_send(Packet(120, 180, 12, 10)) == Packet(180, 130, 100, 12)

        # Case 5: Wrong ERROR (-1 A) + impossible packet caught by Machine (+1 B).
        assert srv_engine.submit_error("A").event_type == "wrong_error"
        server.send(make_error_message("A"))
        _wait_until(lambda: peer.engine.scores == {"A": -2, "B": 0}, desc="wrong error sync")

        bad = Packet(130, 192, -1, 10)  # a negative window is impossible
        srv_engine.submit_packet("A", bad)
        server.send(make_packet_message("A", bad))
        err_msg = _wait_for_message(inbox, "error")
        assert err_msg["sender"] == "B"
        assert srv_engine.submit_error("B").event_type == "scenario_1"
        _wait_until(lambda: peer.engine.scores == srv_engine.scores, desc="scenario 1 score sync")
        assert srv_engine.scores == {"A": -2, "B": 1}

        # Config sync & Reset over live socket.
        server.send(make_config_message(15, False, False))
        server.send(make_reset_message())
        srv_engine.reset()
        _wait_until(
            lambda: peer.engine.timeout_seconds == 15
            and peer.engine.scores == {"A": 0, "B": 0}
            and peer.engine.protocol.endpoint("B").next_seq == 0,
            desc="config and reset sync",
        )
    finally:
        peer.stop()
        server.close()
        peer_thread.join(timeout=2.0)


def test_real_socket_auto_mode_live_switches_and_scenario_2_followup() -> None:
    """Live socket config toggles both Auto switches; missed machine trap triggers Scenario 2 + valid retry."""
    inbox: queue.Queue[dict] = queue.Queue()
    connected: queue.Queue[tuple[str, int]] = queue.Queue()

    server = SocketTransport(
        role="server",
        host="127.0.0.1",
        port=0,
        on_message=inbox.put,
        on_connected=connected.put,
    )
    server.start()
    peer = HeadlessAutoPeer(
        role="client",
        host="127.0.0.1",
        port=server.bound_port,
        settings=AutoSettings(
            allow_impossible_packets=False,
            allow_pretend_loss=False,
            impossible_probability=1.0,
            pretend_loss_probability=1.0,
        ),
        reply_delay=0.0,
        rng=random.Random(13),
    )
    peer_thread = peer.start_background()

    try:
        connected.get(timeout=3.0)
        srv_engine = GameEngine()
        server.send(make_hello_message("auto", 60, allow_impossible=False, allow_pretend_loss=False))

        # Turn 1: switches OFF -> valid packet with ack=10.
        srv_engine.submit_packet("A", Packet(0, 0, 100, 10))
        server.send(make_packet_message("A", Packet(0, 0, 100, 10)))
        p2 = Packet.from_dict(_wait_for_message(inbox, "packet"))
        srv_engine.submit_packet("B", p2)
        assert p2 == Packet(0, 10, 100, 10)

        # Toggle allow_pretend_loss ON over socket -> Machine repeats ack=10 legally (0 pts).
        server.send(make_config_message(60, allow_impossible=False, allow_pretend_loss=True))
        _wait_until(lambda: peer.auto_player.settings.allow_pretend_loss is True, desc="pretend_loss switch")

        srv_engine.submit_packet("A", Packet(10, 10, 100, 10))
        server.send(make_packet_message("A", Packet(10, 10, 100, 10)))
        p4 = Packet.from_dict(_wait_for_message(inbox, "packet"))
        srv_engine.submit_packet("B", p4)
        assert p4.ack == 10  # pretended loss!
        assert srv_engine.pending_error is None
        assert srv_engine.scores == {"A": 0, "B": 0}

        # Toggle allow_impossible ON (and pretend_loss OFF) -> Machine sends deliberate impossible packet.
        server.send(make_config_message(60, allow_impossible=True, allow_pretend_loss=False))
        _wait_until(
            lambda: peer.auto_player.settings.allow_impossible_packets is True,
            desc="allow_impossible switch",
        )

        srv_engine.submit_packet("A", Packet(20, 20, 100, 10))
        server.send(make_packet_message("A", Packet(20, 20, 100, 10)))
        p_bad = Packet.from_dict(_wait_for_message(inbox, "packet"))
        srv_engine.submit_packet("B", p_bad)
        assert srv_engine.pending_error is not None and srv_engine.pending_error.offender == "B"

        # Turn off impossible packets before human misses so the retry after Scenario 2 is cleanly valid.
        server.send(make_config_message(60, allow_impossible=False, allow_pretend_loss=False))
        _wait_until(
            lambda: peer.auto_player.settings.allow_impossible_packets is False,
            desc="disable impossible switch",
        )

        # Human misses B's impossible packet -> Machine sends ERROR (Scenario 2: +1 B) AND immediately resends!
        srv_engine.submit_packet("A", Packet(30, 20, 100, 10))
        server.send(make_packet_message("A", Packet(30, 20, 100, 10)))

        err_msg = _wait_for_message(inbox, "error")
        assert err_msg["sender"] == "B"
        assert srv_engine.submit_error("B").event_type == "scenario_2"
        assert srv_engine.scores == {"A": 0, "B": 1}

        retry_pkt = Packet.from_dict(_wait_for_message(inbox, "packet"))
        srv_engine.submit_packet("B", retry_pkt)
        assert srv_engine.pending_error is None
        _wait_until(lambda: peer.engine.scores == srv_engine.scores, desc="peer scenario 2 sync")
    finally:
        peer.stop()
        server.close()
        peer_thread.join(timeout=2.0)


def test_real_socket_disconnect_cleanup_and_connection_refused() -> None:
    """Disconnect cleanup closes sockets/threads cleanly; unreachable port reports network error quickly."""
    disconnected = queue.Queue()
    connected = queue.Queue()
    server = SocketTransport(
        role="server",
        host="127.0.0.1",
        port=0,
        on_connected=connected.put,
        on_disconnected=disconnected.put,
    )
    server.start()
    peer = HeadlessAutoPeer(
        role="client",
        host="127.0.0.1",
        port=server.bound_port,
        reply_delay=0.0,
    )
    peer_thread = peer.start_background()
    try:
        connected.get(timeout=3.0)
        assert server.is_connected

        # Send bye to HeadlessAutoPeer -> peer exits loop, closes socket, server detects disconnect & cleans up!
        server.send(make_bye_message())
        peer_thread.join(timeout=2.0)
        assert not peer_thread.is_alive()
        assert disconnected.get(timeout=2.0) == "Peer disconnected."
        assert not server.is_connected
    finally:
        peer.stop()
        server.close()

    # Connecting to an unbound localhost port reports error cleanly within bounded connect_timeout.
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        unused_port = int(probe.getsockname()[1])

    errors = queue.Queue()
    client = SocketTransport(
        role="client",
        host="127.0.0.1",
        port=unused_port,
        on_error=errors.put,
        connect_timeout=0.25,
    )
    client.start()
    try:
        err_text = errors.get(timeout=2.0)
        assert err_text
        assert not client.is_connected
    finally:
        client.close()


# ---------------------------------------------------------------------------
# Offscreen PySide6 UI tests (Two-Window & Auto-Mode Subprocess)
# ---------------------------------------------------------------------------


def _make_qt_pair(timeout_seconds: int = 30):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    from tcp_game.ui import MainWindow, SessionConfig

    app = QApplication.instance() or QApplication([])
    pump = app.processEvents

    win_a = MainWindow(
        SessionConfig(
            mode="two_player",
            role="server",
            host="127.0.0.1",
            port=0,
            timeout_seconds=timeout_seconds,
        ),
        auto_start_network=True,
    )
    assert win_a.transport is not None
    win_b = MainWindow(
        SessionConfig(
            mode="two_player",
            role="client",
            host="127.0.0.1",
            port=win_a.transport.bound_port,
            timeout_seconds=timeout_seconds,
        ),
        auto_start_network=True,
    )
    _wait_until(
        lambda: win_a._connected and win_b._connected,
        pump=pump,
        timeout=3.0,
        desc="two MainWindows connect",
    )
    return app, pump, win_a, win_b


def _ui_send_packet(win, peer_win, pump, pkt: Packet) -> None:
    expected_entries = len(win.engine.entries) + 1
    win.seq_edit.setText(str(pkt.seq))
    win.ack_edit.setText(str(pkt.ack))
    win.rwnd_edit.setText(str(pkt.rwnd))
    win.length_edit.setText(str(pkt.length))
    win.send_packet_btn.click()
    _wait_until(
        lambda: len(win.engine.entries) >= expected_entries
        and len(peer_win.engine.entries) == len(win.engine.entries),
        pump=pump,
        timeout=3.0,
        desc=f"sync packet {pkt}",
    )


def _ui_send_error(win, peer_win, pump) -> None:
    prev_len = len(win.engine.entries)
    win.send_error_btn.click()
    _wait_until(
        lambda: len(win.engine.entries) > prev_len
        and len(peer_win.engine.entries) == len(win.engine.entries),
        pump=pump,
        timeout=3.0,
        desc="sync ERROR",
    )


def _assert_windows_in_sync(win_a, win_b) -> None:
    assert win_a.engine.scores == win_b.engine.scores
    assert win_a.score_label.text() == win_b.score_label.text()
    entries_a = win_a.timeline._canvas._entries
    entries_b = win_b.timeline._canvas._entries
    assert len(entries_a) == len(entries_b)
    for ea, eb in zip(entries_a, entries_b):
        assert (ea.kind, ea.sender, ea.packet, ea.cancelled) == (
            eb.kind,
            eb.sender,
            eb.packet,
            eb.cancelled,
        )


def test_pyside6_two_windows_cases_1_2_3_worked_slide_16_exchange() -> None:
    """Two connected PySide6 windows replay Slide 16 (Cases 1, 2, 3) verifying turn labels, scores, and timeline."""
    _, pump, win_a, win_b = _make_qt_pair()
    try:
        # Initial turn indicators & button states before Packet #1.
        assert "Your turn (Player A)" in win_a.turn_label.text()
        assert "Waiting for Player A" in win_b.turn_label.text()
        assert win_a.send_packet_btn.isEnabled() and not win_a.send_error_btn.isEnabled()
        assert not win_b.send_packet_btn.isEnabled() and not win_b.send_error_btn.isEnabled()

        trace = [
            ("A", Packet(0, 0, 100, 10)),
            ("B", Packet(0, 10, 100, 20)),
            ("A", Packet(10, 20, 100, 10)),
            ("B", Packet(20, 10, 100, 5)),  # 1st dup ack=10
            ("A", Packet(20, 25, 100, 10)),
            ("B", Packet(25, 10, 100, 5)),  # 2nd dup ack=10
            ("A", Packet(30, 30, 100, 10)),
            ("B", Packet(30, 10, 100, 5)),  # 3rd dup ack=10
            ("A", Packet(10, 35, 100, 10)), # retransmit 10-19
            ("B", Packet(35, 20, 100, 5)),
            ("A", Packet(20, 40, 100, 10)), # GBN replay 20-29
            ("B", Packet(40, 30, 100, 5)),
            ("A", Packet(30, 45, 100, 10)), # GBN replay 30-39
            ("B", Packet(45, 40, 100, 5)),
            ("A", Packet(40, 50, 100, 10)), # resume new data 40-49
        ]
        for side, pkt in trace:
            sender_w, peer_w = (win_a, win_b) if side == "A" else (win_b, win_a)
            assert f"Your turn (Player {side})" in sender_w.turn_label.text()
            assert f"Waiting for Player {side}" in peer_w.turn_label.text()
            _ui_send_packet(sender_w, peer_w, pump, pkt)
            _assert_windows_in_sync(win_a, win_b)

        assert win_a.score_label.text() == "Player A: 0   |   Player B: 0"
        assert len(win_a.timeline._canvas._entries) == 15
        assert all(not e.cancelled for e in win_a.timeline._canvas._entries)
        assert "Your turn (Player B)" in win_b.turn_label.text()
    finally:
        win_b.close()
        win_a.close()
        pump()


def test_pyside6_two_windows_case_4_flow_control_rwnd_zero_and_timeout() -> None:
    """Two connected PySide6 windows test rwnd=0 turn banners, timeout penalty on advertiser, illegal send, and reopen."""
    _, pump, win_a, win_b = _make_qt_pair(timeout_seconds=20)
    try:
        # Fill B's 100-byte buffer -> B validly advertises rwnd=0.
        _ui_send_packet(win_a, win_b, pump, Packet(0, 0, 100, 100))
        _ui_send_packet(win_b, win_a, pump, Packet(0, 100, 0, 10))

        # Turn indicators clearly show B must reopen rwnd > 0; A still has controls unlocked to test illegal send/ERROR.
        assert "YOU must reopen rwnd > 0" in win_b.turn_label.text()
        assert "waiting for Player B to reopen rwnd > 0" in win_a.turn_label.text()
        assert win_b.send_packet_btn.isEnabled() and not win_b.send_error_btn.isEnabled()
        assert win_a.send_packet_btn.isEnabled() and win_a.send_error_btn.isEnabled()

        # Server-authoritative Rule 3 timeout penalizes B (the rwnd=0 advertiser) in both windows!
        prev_len = len(win_a.engine.entries)
        win_a._seconds_remaining = 1
        win_a._on_countdown_tick()
        _wait_until(
            lambda: len(win_a.engine.entries) > prev_len
            and len(win_b.engine.entries) == len(win_a.engine.entries),
            pump=pump,
            desc="rwnd=0 timeout sync",
        )
        assert win_a.score_label.text() == "Player A: 0   |   Player B: -1"
        _assert_windows_in_sync(win_a, win_b)

        # A illegally sends into rwnd=0 -> silent until B clicks Send ERROR (+1 B, packet cancelled, rwnd=0 stays).
        _ui_send_packet(win_a, win_b, pump, Packet(100, 10, 100, 10))
        assert win_a.score_label.text() == "Player A: 0   |   Player B: -1"
        assert not win_a.timeline._canvas._entries[-1].cancelled

        _ui_send_error(win_b, win_a, pump)
        assert win_a.score_label.text() == "Player A: 0   |   Player B: 0"
        _assert_windows_in_sync(win_a, win_b)
        assert "YOU must reopen rwnd > 0" in win_b.turn_label.text()

        # B reopens with rwnd=25; turn returns cleanly to A.
        _ui_send_packet(win_b, win_a, pump, Packet(10, 100, 25, 10))
        assert "Your turn (Player A)" in win_a.turn_label.text()
        assert "Waiting for Player A" in win_b.turn_label.text()
        _assert_windows_in_sync(win_a, win_b)
    finally:
        win_b.close()
        win_a.close()
        pump()


def test_pyside6_two_windows_cases_5_6_reset_export_and_disconnect(tmp_path: Path) -> None:
    """Two PySide6 windows test Scenario 1, Wrong ERROR, Scenarios 2 & 3, Reset, PNG export, and Disconnect cleanup."""
    _, pump, win_a, win_b = _make_qt_pair(timeout_seconds=30)
    try:
        # Case 5 (Slide 11 Scenario 1): silent impossible rwnd=50, B clicks Send ERROR -> +1 B, rollback to A.
        _ui_send_packet(win_a, win_b, pump, Packet(0, 0, 100, 10))
        _ui_send_packet(win_b, win_a, pump, Packet(0, 10, 100, 20))
        _ui_send_packet(win_a, win_b, pump, Packet(10, 20, 50, 10))  # impossible!

        # Must be completely silent in both windows before B acts.
        assert win_a.score_label.text() == "Player A: 0   |   Player B: 0"
        assert win_b.score_label.text() == "Player A: 0   |   Player B: 0"
        assert all(not e.cancelled for e in win_a.timeline._canvas._entries)
        assert all(not e.cancelled for e in win_b.timeline._canvas._entries)

        _ui_send_error(win_b, win_a, pump)
        assert win_a.score_label.text() == "Player A: 0   |   Player B: 1"
        assert win_a.timeline._canvas._entries[2].cancelled is True
        assert "Your turn (Player A)" in win_a.turn_label.text()
        _assert_windows_in_sync(win_a, win_b)

        # Retry valid packet + Case 5 Wrong ERROR by B -> -1 B (back to 0-0), still B's turn!
        _ui_send_packet(win_a, win_b, pump, Packet(10, 20, 80, 10))
        _ui_send_error(win_b, win_a, pump)
        assert win_a.score_label.text() == "Player A: 0   |   Player B: 0"
        assert "Your turn (Player B)" in win_b.turn_label.text()
        assert win_b.timeline._canvas._entries[-1].kind == "error_wrong"
        _assert_windows_in_sync(win_a, win_b)

        # B sends a proper packet so play continues.
        _ui_send_packet(win_b, win_a, pump, Packet(20, 20, 100, 5))

        # Case 6 Scenario 2: A sends impossible seq=99 (silent), B replies normally (still silent!), A clicks ERROR -> +1 A!
        idx_s2_start = len(win_a.timeline._canvas._entries)
        _ui_send_packet(win_a, win_b, pump, Packet(99, 25, 80, 10))
        _ui_send_packet(win_b, win_a, pump, Packet(25, 20, 100, 5))
        assert win_a.score_label.text() == "Player A: 0   |   Player B: 0"
        assert not win_a.timeline._canvas._entries[idx_s2_start].cancelled
        assert not win_a.timeline._canvas._entries[idx_s2_start + 1].cancelled

        _ui_send_error(win_a, win_b, pump)
        assert win_a.score_label.text() == "Player A: 1   |   Player B: 0"
        assert win_a.timeline._canvas._entries[idx_s2_start].cancelled is True
        assert win_a.timeline._canvas._entries[idx_s2_start + 1].cancelled is True
        assert win_a.timeline._canvas._entries[-1].kind == "resolution"
        assert "Your turn (Player A)" in win_a.turn_label.text()
        _assert_windows_in_sync(win_a, win_b)

        # Case 6 Scenario 3: A sends impossible ack=99 (silent), B replies normally (silent), A replies normally -> both -1!
        idx_s3_start = len(win_a.timeline._canvas._entries)
        _ui_send_packet(win_a, win_b, pump, Packet(20, 99, 80, 10))
        _ui_send_packet(win_b, win_a, pump, Packet(25, 30, 100, 5))
        assert win_a.score_label.text() == "Player A: 1   |   Player B: 0"

        _ui_send_packet(win_a, win_b, pump, Packet(30, 30, 80, 10))
        assert win_a.score_label.text() == "Player A: 0   |   Player B: -1"
        assert all(
            win_a.timeline._canvas._entries[i].cancelled
            for i in range(idx_s3_start, idx_s3_start + 3)
        )
        assert "Your turn (Player A)" in win_a.turn_label.text()
        _assert_windows_in_sync(win_a, win_b)

        # Resume cleanly from last valid state (seq=20, ack=25).
        _ui_send_packet(win_a, win_b, pump, Packet(20, 25, 80, 10))
        assert win_a.engine.pending_error is None
        assert win_b.engine.pending_error is None

        # Export timeline PNG.
        out_png = tmp_path / "full_scenarios_timeline.png"
        assert win_a.timeline.export_png(out_png)
        assert out_png.exists() and out_png.stat().st_size > 2000

        # Reset button syncs both windows to clean initial state and accepts fresh Packet #1.
        win_a.reset_btn.click()
        _wait_until(
            lambda: len(win_a.engine.entries) == 0 and len(win_b.engine.entries) == 0,
            pump=pump,
            desc="reset both windows",
        )
        assert win_a.score_label.text() == "Player A: 0   |   Player B: 0"
        assert win_b.score_label.text() == "Player A: 0   |   Player B: 0"
        assert "Your turn (Player A)" in win_a.turn_label.text()
        assert "Waiting for Player A" in win_b.turn_label.text()
        _ui_send_packet(win_a, win_b, pump, Packet(0, 0, 100, 10))
        assert win_a.engine.pending_error is None

        # Disconnect cleanup: closing Client window cleanly updates Server UI, stops timers, closes transport!
        win_b.close()
        _wait_until(
            lambda: not win_a._connected and win_a.conn_label.text() == "Disconnected",
            pump=pump,
            timeout=3.0,
            desc="server detects client disconnect",
        )
        assert "Session disconnected" in win_a.turn_label.text()
        assert not win_a.send_packet_btn.isEnabled()
        assert not win_a.send_error_btn.isEnabled()
        assert not win_a._countdown_timer.isActive()
        assert win_a.transport is not None and not win_a.transport.is_connected
    finally:
        win_b.close()
        win_a.close()
        pump()


def test_pyside6_auto_mode_spawns_real_peer_subprocess_and_handles_demo_cases() -> None:
    """MainWindow in Auto mode spawns a separate socket subprocess, handles Cases 1 & 5, Reset, and teardown."""
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

    from PySide6.QtWidgets import QApplication
    from tcp_game.ui import MainWindow, SessionConfig

    app = QApplication.instance() or QApplication([])
    pump = app.processEvents

    win = MainWindow(
        SessionConfig(
            mode="auto",
            role="server",
            control="human",
            host="127.0.0.1",
            port=0,
            timeout_seconds=30,
            allow_impossible=False,
            allow_pretend_loss=False,
            spawn_auto_peer=True,
        ),
        auto_start_network=True,
    )

    try:
        _wait_until(lambda: win._connected, pump=pump, timeout=5.0, desc="auto peer connect")
        assert win._peer_process is not None and win._peer_process.poll() is None

        # Case 1: Human enters Packet #1 via UI -> subprocess machine replies Packet #2.
        win.seq_edit.setText("0")
        win.ack_edit.setText("0")
        win.rwnd_edit.setText("100")
        win.length_edit.setText("10")
        win.send_packet_btn.click()

        _wait_until(lambda: len(win.engine.entries) >= 2, pump=pump, timeout=4.0, desc="auto reply")
        assert win.engine.entries[1].sender == "B"
        assert win.engine.entries[1].packet == Packet(0, 10, 100, 10)
        assert win.score_label.text() == "Player A: 0   |   Player B: 0"
        assert "Your turn (Player A)" in win.turn_label.text()

        # Case 5: Wrong ERROR by Human -> -1 A, still Human's turn.
        win.send_error_btn.click()
        pump()
        assert win.score_label.text() == "Player A: -1   |   Player B: 0"
        assert "Your turn (Player A)" in win.turn_label.text()

        # Case 5: Human sends impossible packet (length=0) -> Machine catches with ERROR (+1 B), rolls back!
        win.seq_edit.setText("10")
        win.ack_edit.setText("10")
        win.rwnd_edit.setText("100")
        win.length_edit.setText("0")
        win.send_packet_btn.click()

        _wait_until(
            lambda: win.engine.scores == {"A": -1, "B": 1},
            pump=pump,
            timeout=4.0,
            desc="auto catches impossible packet",
        )
        assert win.score_label.text() == "Player A: -1   |   Player B: 1"
        assert "Your turn (Player A)" in win.turn_label.text()
        assert any(e.kind == "packet" and e.cancelled for e in win.timeline._canvas._entries)

        # Reset button clears game cleanly and fresh Packet #1 gets a valid Packet #2 from subprocess.
        win.reset_btn.click()
        pump()
        assert win.score_label.text() == "Player A: 0   |   Player B: 0"
        assert len(win.timeline._canvas._entries) == 0

        win.seq_edit.setText("0")
        win.ack_edit.setText("0")
        win.rwnd_edit.setText("100")
        win.length_edit.setText("10")
        win.send_packet_btn.click()
        _wait_until(
            lambda: len(win.engine.entries) >= 2,
            pump=pump,
            timeout=4.0,
            desc="auto reply after reset",
        )
        assert win.engine.entries[1].packet == Packet(0, 10, 100, 10)
    finally:
        proc = win._peer_process
        win.close()
        pump()
        if proc is not None:
            assert proc.poll() is not None, "Auto peer subprocess should terminate on close()"


def test_parse_host_and_port_and_lan_ip_detection(monkeypatch) -> None:
    """Host:port parsing and LAN IPv4 detection handle LAN IPs and offline fallbacks cleanly."""
    assert parse_host_and_port("192.168.1.42:5123", 5000) == ("192.168.1.42", 5123)
    assert parse_host_and_port(" 192.168.1.42 ", 5000) == ("192.168.1.42", 5000)
    assert parse_host_and_port("host.local:6000", 5000) == ("host.local", 6000)
    assert parse_host_and_port("", 5000) == ("", 5000)

    # Verify real call returns a valid non-empty IPv4 string.
    detected = detect_lan_ipv4()
    assert len(detected.split(".")) == 4

    # Mock UDP probe returning a LAN IPv4 address.
    class FakeUDPSock:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def connect(self, addr):
            return None

        def getsockname(self):
            return ("192.168.1.77", 54321)

    monkeypatch.setattr("tcp_game.transport.socket.socket", lambda *a, **kw: FakeUDPSock())
    assert detect_lan_ipv4() == "192.168.1.77"


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def test_pyside6_setup_dialog_play_on_this_computer_opens_and_connects_both_windows() -> None:
    """GUI flow: Two-player -> Play on This Computer opens both windows and connects automatically."""
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication, QFrame
    from tcp_game.ui import SessionConfig, SetupDialog, create_session_windows

    app = QApplication.instance() or QApplication([])
    pump = app.processEvents

    port = _find_free_port()
    dlg = SetupDialog(SessionConfig(mode="auto", port=port))
    dlg.two_player_radio.setChecked(True)
    pump()

    assert dlg.two_player_box.isVisibleTo(dlg)
    assert not dlg.role_box.isVisibleTo(dlg)
    assert dlg.local_two_player_radio.isChecked()
    assert not dlg.host_edit.isVisibleTo(dlg)
    assert not dlg.join_host_edit.isVisibleTo(dlg)
    assert dlg.start_btn.text() == "Start Both Windows"

    cfg = dlg.build_config()
    dlg.close()
    assert cfg.mode == "two_player"
    assert cfg.two_player_setup == "local"
    assert cfg.port == port

    windows = create_session_windows(cfg)
    assert len(windows) == 2
    win_a, win_b = windows
    try:
        _wait_until(
            lambda: win_a._connected and win_b._connected,
            pump=pump,
            timeout=3.0,
            desc="Play on This Computer auto-connect",
        )
        # Verify refined neutral desktop header (replaces old dark navy banner).
        header = win_a.findChild(QFrame, "gameHeader")
        assert header is not None
        assert "#f8fafc" in header.styleSheet()
        assert "#0f172a" not in header.styleSheet().split("QLabel")[0]

        # Exchange two packets via the actual GUI widgets to confirm end-to-end sync.
        _ui_send_packet(win_a, win_b, pump, Packet(0, 0, 100, 10))
        _ui_send_packet(win_b, win_a, pump, Packet(0, 10, 100, 20))
        _assert_windows_in_sync(win_a, win_b)
        assert win_a.score_label.text() == "Player A: 0   |   Player B: 0"
        assert "Your turn (Player A)" in win_a.turn_label.text()
    finally:
        win_b.close()
        win_a.close()
        pump()


def test_pyside6_setup_dialog_host_game_and_join_game_flow(monkeypatch) -> None:
    """Choose all interfaces, share the LAN address and join via localhost."""
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    from tcp_game.ui import SessionConfig, SetupDialog, create_session_windows

    app = QApplication.instance() or QApplication([])
    pump = app.processEvents

    port = _find_free_port()

    # 1. Host Game via SetupDialog
    monkeypatch.setattr("tcp_game.ui.local_ipv4_addresses", lambda: ["127.0.0.1", "192.168.1.42"])
    host_dlg = SetupDialog(SessionConfig(mode="two_player", port=port), lan_ip="192.168.1.42")
    host_dlg.host_game_radio.setChecked(True)
    pump()

    assert host_dlg.share_addr_value.isVisibleTo(host_dlg)
    assert host_dlg.share_addr_value.text() == f"192.168.1.42:{port}"
    assert host_dlg.start_btn.text() == "Host Game"
    assert host_dlg.build_config().host == "192.168.1.42"
    host_dlg.bind_combo.setCurrentIndex(host_dlg.bind_combo.findText("0.0.0.0"))

    host_cfg = host_dlg.build_config()
    host_dlg.close()
    assert host_cfg.mode == "two_player"
    assert host_cfg.role == "server"
    assert host_cfg.host == "0.0.0.0"
    assert host_cfg.two_player_setup == "host"
    assert host_cfg.share_host == "192.168.1.42"

    host_windows = create_session_windows(host_cfg)
    assert len(host_windows) == 1
    win_host = host_windows[0]
    win_join = None
    try:
        assert win_host.transport is not None
        bound_port = win_host.transport.bound_port
        expected_share = f"192.168.1.42:{bound_port}"
        assert f"Share to join: {expected_share}" == win_host.conn_label.text()
        assert win_host.copy_addr_btn.isVisibleTo(win_host)
        assert expected_share in win_host.log_view.toPlainText()

        # Clicking Copy puts host:port onto the clipboard.
        win_host.copy_addr_btn.click()
        pump()
        clipboard = QApplication.clipboard()
        if clipboard is not None:
            assert clipboard.text() == expected_share

        # 2. Join Game via SetupDialog (enter host:port string directly into Host Address)
        join_dlg = SetupDialog(SessionConfig(mode="two_player"))
        join_dlg.join_game_radio.setChecked(True)
        pump()
        assert join_dlg.join_host_edit.isVisibleTo(join_dlg)
        assert join_dlg.join_host_edit.text() == ""
        assert not join_dlg.timeout_spin.isVisibleTo(join_dlg)
        assert join_dlg.start_btn.text() == "Join Game"

        join_dlg.join_host_edit.setText(f"127.0.0.1:{bound_port}")
        join_cfg = join_dlg.build_config()
        join_dlg.close()
        assert join_cfg.role == "client"
        assert join_cfg.host == "127.0.0.1"
        assert join_cfg.port == bound_port
        assert join_cfg.two_player_setup == "join"

        join_windows = create_session_windows(join_cfg)
        assert len(join_windows) == 1
        win_join = join_windows[0]

        _wait_until(
            lambda: win_host._connected and win_join._connected,
            pump=pump,
            timeout=3.0,
            desc="Join Game connects to Host Game",
        )
        assert not win_host.copy_addr_btn.isVisibleTo(win_host)
        assert win_host.conn_label.text().startswith("Connected (")
        assert win_join.conn_label.text().startswith("Connected (")

        # Verify packet exchange over the Host/Join socket connection.
        _ui_send_packet(win_host, win_join, pump, Packet(0, 0, 100, 10))
        _ui_send_packet(win_join, win_host, pump, Packet(0, 10, 100, 15))
        _assert_windows_in_sync(win_host, win_join)
    finally:
        if win_join is not None:
            win_join.close()
        win_host.close()
        pump()

