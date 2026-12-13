"""Tests for protocol validation rules, boundaries, delayed ACKs, and worked examples."""

from __future__ import annotations

import pytest

from tcp_game.game import GameEngine
from tcp_game.protocol import Packet, ProtocolState


def test_slide_6_normal_three_packet_exchange() -> None:
    """Case 1 / Slide 6: Starting state, exact fields, turn order, and scores."""
    engine = GameEngine()
    assert engine.current_turn() == "A"
    assert engine.scores == {"A": 0, "B": 0}

    r1 = engine.submit_packet("A", Packet(seq=0, ack=0, rwnd=100, length=10))
    assert r1.accepted and not r1.announced
    assert engine.current_turn() == "B"
    assert engine.scores == {"A": 0, "B": 0}

    r2 = engine.submit_packet("B", Packet(seq=0, ack=10, rwnd=100, length=20))
    assert r2.accepted and not r2.announced
    assert engine.current_turn() == "A"
    assert engine.scores == {"A": 0, "B": 0}

    r3 = engine.submit_packet("A", Packet(seq=10, ack=20, rwnd=100, length=10))
    assert r3.accepted and not r3.announced
    assert engine.current_turn() == "B"
    assert engine.pending_error is None
    assert engine.scores == {"A": 0, "B": 0}
    assert engine.protocol.endpoint("A").next_seq == 20
    assert engine.protocol.endpoint("A").last_ack_sent == 20
    assert engine.protocol.endpoint("B").next_seq == 20
    assert engine.protocol.endpoint("B").last_ack_sent == 10


def test_slide_11_scenario_1_rwnd_violation_and_rollback() -> None:
    """Case 5 / Slide 11: A shrinks rwnd below 80 after receiving 20 bytes; B catches it; A retries."""
    engine = GameEngine()

    engine.submit_packet("A", Packet(seq=0, ack=0, rwnd=100, length=10))
    engine.submit_packet("B", Packet(seq=0, ack=10, rwnd=100, length=20))

    # Packet 3: impossible rwnd=50 (min allowed is 100 - 20 = 80). Must stay silent!
    r3 = engine.submit_packet("A", Packet(seq=10, ack=20, rwnd=50, length=10))
    assert r3.accepted and not r3.announced
    assert engine.pending_error is not None
    assert engine.scores == {"A": 0, "B": 0}
    assert engine.current_turn() == "B"
    assert r3.entry is not None and not r3.entry.cancelled

    # Packet 4: B declares ERROR -> Scenario 1, B +1, packet 3 cancelled, A sends again.
    r4 = engine.submit_error("B")
    assert r4.accepted and r4.announced
    assert r4.event_type == "scenario_1"
    assert engine.scores == {"A": 0, "B": 1}
    assert engine.pending_error is None
    assert engine.current_turn() == "A"
    assert r3.entry.cancelled is True

    # Packet 5: A resends valid packet from last valid state with rwnd=80.
    r5 = engine.submit_packet("A", Packet(seq=10, ack=20, rwnd=80, length=10))
    assert r5.accepted and not r5.announced
    assert engine.pending_error is None
    assert engine.protocol.endpoint("A").last_rwnd_sent == 80
    assert engine.protocol.endpoint("A").next_seq == 20
    assert engine.current_turn() == "B"


def test_slide_16_three_dup_acks_and_go_back_n_full_trace() -> None:
    """Cases 2 & 3 / Handout §3 / Slide 16: Full 10-packet trace + Go-Back-N replay (11-15)."""
    engine = GameEngine()

    trace = [
        ("A", Packet(seq=0, ack=0, rwnd=100, length=10)),   # 1: bytes 0-9
        ("B", Packet(seq=0, ack=10, rwnd=100, length=20)),  # 2: original ack=10
        ("A", Packet(seq=10, ack=20, rwnd=100, length=10)), # 3: bytes 10-19 (lost)
        ("B", Packet(seq=20, ack=10, rwnd=100, length=5)),  # 4: 1st dup ack=10
        ("A", Packet(seq=20, ack=25, rwnd=100, length=10)), # 5: bytes 20-29
        ("B", Packet(seq=25, ack=10, rwnd=100, length=5)),  # 6: 2nd dup ack=10
        ("A", Packet(seq=30, ack=30, rwnd=100, length=10)), # 7: bytes 30-39
        ("B", Packet(seq=30, ack=10, rwnd=100, length=5)),  # 8: 3rd dup ack=10 -> must retransmit
        ("A", Packet(seq=10, ack=35, rwnd=100, length=10)), # 9: retransmit bytes 10-19
        ("B", Packet(seq=35, ack=20, rwnd=100, length=5)),  # 10: B accepts 10-19
        # Go-Back-N replay of packets 5 and 7, one per turn:
        ("A", Packet(seq=20, ack=40, rwnd=100, length=10)), # 11: resend bytes 20-29
        ("B", Packet(seq=40, ack=30, rwnd=100, length=5)),  # 12: B accepts 20-29
        ("A", Packet(seq=30, ack=45, rwnd=100, length=10)), # 13: resend bytes 30-39
        ("B", Packet(seq=45, ack=40, rwnd=100, length=5)),  # 14: B accepts 30-39
        ("A", Packet(seq=40, ack=50, rwnd=100, length=10)), # 15: back to new data 40-49
    ]

    for idx, (side, pkt) in enumerate(trace, start=1):
        assert engine.current_turn() == side, f"Packet #{idx} wrong turn"
        res = engine.submit_packet(side, pkt)
        assert res.accepted, f"Packet #{idx} should be accepted"
        assert not res.announced, f"Packet #{idx} should not announce an error"
        assert engine.pending_error is None, f"Packet #{idx} ({pkt}) unexpectedly flagged invalid"
        assert engine.scores == {"A": 0, "B": 0}, f"Packet #{idx} should not change score"

        if idx == 4:
            assert engine.protocol.endpoint("A").dup_ack_count == 1
            assert engine.protocol.endpoint("A").must_retransmit is False
        elif idx == 6:
            assert engine.protocol.endpoint("A").dup_ack_count == 2
            assert engine.protocol.endpoint("A").must_retransmit is False
        elif idx == 8:
            assert engine.protocol.endpoint("A").dup_ack_count == 3
            assert engine.protocol.endpoint("A").must_retransmit is True
            assert engine.protocol.endpoint("A").retransmit_seq == 10
        elif idx == 9:
            assert engine.protocol.endpoint("A").must_retransmit is False
            assert engine.protocol.endpoint("A").dup_ack_count == 0
            assert engine.protocol.endpoint("A").next_seq == 20
        elif idx == 10:
            assert engine.protocol.endpoint("A").snd_una == 20
            assert engine.protocol.endpoint("A").next_seq == 20

    assert engine.scores == {"A": 0, "B": 0}
    assert engine.protocol.endpoint("A").next_seq == 50
    assert engine.protocol.endpoint("A").highest_seq_end == 50
    assert engine.protocol.endpoint("B").last_ack_sent == 40
    assert engine.current_turn() == "B"


def test_retransmit_timing_not_earlier_not_later() -> None:
    """Case 2 & 3: Retransmitting after 1-2 dup ACKs is impossible; ignoring 3rd dup ACK or skipping GBN is impossible."""
    state = ProtocolState()
    packets = [
        ("A", Packet(0, 0, 100, 10)),
        ("B", Packet(0, 10, 100, 20)),
        ("A", Packet(10, 20, 100, 10)),
        ("B", Packet(20, 10, 100, 5)),  # 1st dup
    ]
    for side, pkt in packets:
        assert state.validate_packet(side, pkt).is_valid
        state.apply_packet(side, pkt)

    # Too early after 1 dup ACK.
    assert not state.validate_packet("A", Packet(10, 25, 100, 10)).is_valid

    state.apply_packet("A", Packet(20, 25, 100, 10))
    state.apply_packet("B", Packet(25, 10, 100, 5))  # 2nd dup

    # Too early after 2 dup ACKs.
    assert not state.validate_packet("A", Packet(10, 30, 100, 10)).is_valid

    # Continue with new data, then receive 3rd dup ACK.
    state.apply_packet("A", Packet(30, 30, 100, 10))
    state.apply_packet("B", Packet(30, 10, 100, 5))  # 3rd dup

    # Too late: continuing with seq=40 or wrong seq=20 instead of seq=10 is impossible.
    assert not state.validate_packet("A", Packet(40, 35, 100, 10)).is_valid
    assert not state.validate_packet("A", Packet(20, 35, 100, 10)).is_valid

    # Retransmitting seq=10 is valid; after ack=20, skipping packet 5 (seq=40) is impossible.
    assert state.validate_packet("A", Packet(10, 35, 100, 10)).is_valid
    assert not state.validate_packet("A", Packet(10, 35, 100, 30)).is_valid
    state.apply_packet("A", Packet(10, 35, 100, 10))
    for ack in (30, 40):
        assert not state.validate_packet("B", Packet(35, ack, 100, 5)).is_valid
    state.apply_packet("B", Packet(35, 20, 100, 5))
    assert not state.validate_packet("A", Packet(20, 40, 100, 20)).is_valid
    assert not state.validate_packet("A", Packet(40, 40, 100, 10)).is_valid
    assert not state.validate_packet("A", Packet(10, 40, 100, 10)).is_valid
    assert state.validate_packet("A", Packet(20, 40, 100, 10)).is_valid


def test_third_duplicate_allows_replay_even_when_no_new_byte_fits():
    game = GameEngine()
    for i, (seq, size) in enumerate(((0, 10), (10, 20), (30, 30), (60, 50))):
        assert game.submit_packet("A", Packet(seq, i, 100, size)).accepted
        assert game.submit_packet("B", Packet(i, 10, 100, 1)).accepted
        assert game.pending_error is None
    # B's right edge is 110, but A replays from 10 instead of sending at 110.
    assert game.current_turn() == game.protocol.expected_sender() == "A"
    assert game.protocol.available_window_for("A") == 100
    assert game.protocol.validate_packet("A", Packet(10, 4, 100, 20)).is_valid
    assert not game.protocol.validate_packet("A", Packet(10, 4, 100, 21)).is_valid


def test_zero_window_cannot_consume_the_last_byte_needed_to_reopen():
    game = GameEngine()
    game.submit_packet("A", Packet(0, 0, 100, 100))
    original = game.protocol.copy()
    bad = game.submit_packet("B", Packet(0, 100, 0, 100))
    assert bad.accepted and not bad.announced
    assert game.pending_error and game.protocol == original
    assert game.submit_error("A").event_type == "scenario_1"
    assert game.scores == {"A": 1, "B": 0}
    assert game.protocol == original and game.current_turn() == "B"
    for side, pkt in [
        ("B", Packet(0, 100, 0, 99)),
        ("B", Packet(99, 100, 1, 1)),
        ("A", Packet(100, 100, 100, 1)),
    ]:
        assert game.submit_packet(side, pkt).accepted
        assert game.pending_error is None
        assert game.current_turn() == game.protocol.expected_sender()


def test_shrinking_window_below_outstanding_data_needs_an_update():
    game = GameEngine()
    for side, pkt in [
        ("A", Packet(0, 0, 100, 10)),
        ("B", Packet(0, 0, 100, 10)),
        ("A", Packet(10, 10, 100, 90)),
        ("B", Packet(10, 0, 10, 10)),
    ]:
        assert game.submit_packet(side, pkt).accepted
        assert game.pending_error is None
    assert game.current_turn() == game.protocol.expected_sender() == "B"
    assert game.timeout_penalized_side() == "B"
    assert game.submit_packet("B", Packet(20, 100, 10, 1)).accepted
    assert game.pending_error is None and game.current_turn() == "A"
    assert game.protocol.available_window_for("A") == 10


def test_pretending_loss_of_packet_1_and_retransmitted_packet_lost_again() -> None:
    """Pretending Packet #1 was lost triggers fast retransmit on 3rd dup; losing retransmit needs 3 fresh dups."""
    state = ProtocolState()

    # Packet #1 lost. Initial state is not an ACK received over the wire.
    state.apply_packet("A", Packet(0, 0, 100, 10))
    state.apply_packet("B", Packet(0, 0, 100, 5))   # first actual ACK 0
    assert state.endpoint("A").dup_ack_count == 0
    state.apply_packet("A", Packet(10, 5, 100, 10))
    state.apply_packet("B", Packet(5, 0, 100, 5))   # 1st dup ack=0
    assert state.endpoint("A").dup_ack_count == 1
    assert not state.endpoint("A").must_retransmit
    state.apply_packet("A", Packet(20, 10, 100, 10))
    state.apply_packet("B", Packet(10, 0, 100, 5))  # 2nd dup ack=0
    assert state.endpoint("A").dup_ack_count == 2
    assert not state.endpoint("A").must_retransmit
    assert not state.validate_packet("A", Packet(0, 15, 100, 10)).is_valid
    state.apply_packet("A", Packet(30, 15, 100, 10))
    state.apply_packet("B", Packet(15, 0, 100, 5))  # 3rd dup ack=0
    assert state.endpoint("A").must_retransmit is True
    assert state.endpoint("A").retransmit_seq == 0

    # A retransmits seq=0, len=10; B pretends that retransmission was ALSO lost!
    assert state.validate_packet("A", Packet(0, 20, 100, 10)).is_valid
    state.apply_packet("A", Packet(0, 20, 100, 10))
    assert state.endpoint("A").dup_ack_count == 0
    assert state.endpoint("A").must_retransmit is False

    state.apply_packet("B", Packet(20, 0, 100, 5))  # 1st fresh dup
    assert state.endpoint("A").dup_ack_count == 1
    assert not state.endpoint("A").must_retransmit
    state.apply_packet("A", Packet(10, 25, 100, 10))
    state.apply_packet("B", Packet(25, 0, 100, 5))  # 2nd fresh dup
    state.apply_packet("A", Packet(20, 30, 100, 10))
    state.apply_packet("B", Packet(30, 0, 100, 5))  # 3rd fresh dup -> retransmit again!
    assert state.endpoint("A").must_retransmit is True
    assert state.endpoint("A").retransmit_seq == 0
    assert state.validate_packet("A", Packet(0, 35, 100, 10)).is_valid


@pytest.mark.parametrize(
    "pkt,expected_valid",
    [
        # Packet #1 boundaries (starting state seq=0, ack=0, rwnd=100, peer_rwnd=100).
        (Packet(seq=0, ack=0, rwnd=100, length=1), True),     # min valid length=1
        (Packet(seq=0, ack=0, rwnd=100, length=100), True),   # max valid length=100
        (Packet(seq=0, ack=0, rwnd=100, length=0), False),    # length=0 invalid
        (Packet(seq=0, ack=0, rwnd=100, length=-1), False),   # negative length invalid
        (Packet(seq=0, ack=0, rwnd=100, length=101), False),  # exceeds peer rwnd=100
        (Packet(seq=-1, ack=0, rwnd=100, length=10), False),  # negative seq
        (Packet(seq=1, ack=0, rwnd=100, length=10), False),   # skipped initial seq=0
        (Packet(seq=0, ack=-1, rwnd=100, length=10), False),  # negative ack
        (Packet(seq=0, ack=1, rwnd=100, length=10), False),   # ack unsent bytes on pkt 1
        (Packet(seq=0, ack=0, rwnd=-100, length=10), False),  # Negative receive window
        (Packet(seq=0, ack=0, rwnd=-1, length=10), False),    # rwnd=-1
        (Packet(seq=0, ack=0, rwnd=99, length=10), False),    # shrank with 0 bytes received
        (Packet(seq=0, ack=0, rwnd=101, length=10), True),
        (Packet(seq=0, ack=0, rwnd=200, length=10), True),
        (Packet(seq=0, ack=0, rwnd=200, length=101), False),  # B still offers only 100 bytes
    ],
)
def test_invalid_field_boundaries_on_first_packet(pkt: Packet, expected_valid: bool) -> None:
    """Exhaustive boundary checks for seq, ack, rwnd, and length on Packet #1."""
    state = ProtocolState()
    assert state.validate_packet("A", pkt).is_valid is expected_valid


def test_opening_window_follows_valid_history_across_retry_and_reset():
    game = GameEngine()
    large = Packet(0, 0, 200, 10)
    sent = game.submit_packet("A", Packet(0, 0, 99, 10))
    assert sent.accepted and not sent.announced
    assert game.submit_error("B").event_type == "scenario_1"
    assert game.current_turn() == "A" and game.protocol.last_packet is None

    game.submit_packet("A", large)
    assert game.pending_error is None
    assert game.protocol.available_window_for("B") == 200
    assert game.protocol.available_window_for("A") == 90
    # B can repeat ACK 0 for a lost opening and still increase its window.
    game.submit_packet("B", large)
    assert game.pending_error is None
    assert game.protocol.endpoint("B").last_rwnd_sent == 200
    game.reset()
    assert game.protocol.available_window_for("B") == 100
    assert game.protocol.validate_packet("A", large).is_valid
    assert not game.protocol.validate_packet("A", Packet(0, 0, 99, 10)).is_valid


def test_turn_order_and_rwnd_boundary_edges() -> None:
    """Turn guards, rwnd shrinking on lost packet, exact min_rwnd boundary, and rwnd=0 reopen bounds."""
    engine = GameEngine()

    # Before Packet #1: B cannot send a packet; neither side can send ERROR.
    assert engine.submit_packet("B", Packet(0, 0, 100, 10)).accepted is False
    assert engine.submit_error("A").accepted is False
    assert engine.submit_error("B").accepted is False

    # A sends Packet #1; A cannot send two packets in a row on a normal turn.
    assert engine.submit_packet("A", Packet(0, 0, 100, 10)).accepted is True
    assert engine.submit_packet("A", Packet(10, 0, 100, 10)).accepted is False

    # B pretends Packet #1 was lost (ack=0): B claims packet did not arrive, so rwnd cannot shrink below 100.
    assert not engine.protocol.validate_packet("B", Packet(0, 0, 99, 10)).is_valid
    assert engine.protocol.validate_packet("B", Packet(0, 0, 100, 10)).is_valid

    # B accepts Packet #1 (ack=10): exact lower boundary is 100 - 10 = 90; 89 is impossible.
    assert not engine.protocol.validate_packet("B", Packet(0, 10, 89, 10)).is_valid
    assert engine.protocol.validate_packet("B", Packet(0, 10, 90, 10)).is_valid

    # Reach rwnd=0 on B cleanly (90 bytes received when prev rwnd=90 -> min_rwnd=0), then test reopen bounds.
    engine.submit_packet("B", Packet(0, 10, 90, 10))
    engine.submit_packet("A", Packet(10, 10, 100, 90))
    assert not engine.protocol.validate_packet("B", Packet(10, 100, -1, 10)).is_valid
    assert engine.protocol.validate_packet("B", Packet(10, 100, 0, 10)).is_valid
    engine.submit_packet("B", Packet(10, 100, 0, 10))

    # A reopening window must be positive and may exceed the starting value.
    assert not engine.protocol.validate_packet("B", Packet(20, 100, -1, 10)).is_valid
    assert not engine.protocol.validate_packet("B", Packet(20, 100, 0, 10)).is_valid
    assert engine.protocol.validate_packet("B", Packet(20, 100, 101, 10)).is_valid
    assert engine.protocol.validate_packet("B", Packet(20, 100, 1, 10)).is_valid
    assert engine.protocol.validate_packet("B", Packet(20, 100, 100, 10)).is_valid


def test_small_rwnd_with_unacked_bytes_in_flight() -> None:
    """Case 4: Flow control enforces seq + length <= peer_ack + peer_rwnd when bytes are unacked."""
    state = ProtocolState()

    # Shrink B's rwnd legitimately to 25 (100 - 75 = 25).
    state.apply_packet("A", Packet(0, 0, 100, 75))
    state.apply_packet("B", Packet(0, 75, 25, 10))  # peer_ack=75, peer_rwnd=25 -> window edge=100

    # A sends 10 bytes [75, 85); B pretends lost (ack=75, rwnd=25).
    state.apply_packet("A", Packet(75, 10, 100, 10))
    state.apply_packet("B", Packet(10, 75, 25, 5))

    # A sends 10 more bytes [85, 95) (20 unacked <= 25); B sends 2nd dup (ack=75, rwnd=25).
    state.apply_packet("A", Packet(85, 15, 100, 10))
    state.apply_packet("B", Packet(15, 75, 25, 5))

    # Only 5 bytes of B's advertised window remain ([95, 100)): len=6 is impossible, len=5 is valid!
    assert not state.validate_packet("A", Packet(95, 20, 100, 6)).is_valid
    assert state.validate_packet("A", Packet(95, 20, 100, 5)).is_valid


def test_ack_requires_a_transmitted_segment_boundary() -> None:
    """A cumulative ACK may only advance to a boundary that was actually sent."""
    state = ProtocolState()

    state.apply_packet("A", Packet(0, 0, 100, 10))
    state.apply_packet("B", Packet(0, 10, 100, 10))
    state.apply_packet("A", Packet(10, 10, 100, 10))
    state.apply_packet("B", Packet(10, 10, 100, 10))  # 1st dup ack=10
    state.apply_packet("A", Packet(20, 20, 100, 10))

    # Neither 15 nor 25 is a segment boundary.
    assert not state.validate_packet("B", Packet(20, 15, 100, 10)).is_valid
    assert not state.validate_packet("B", Packet(20, 25, 100, 10)).is_valid
    # Ack beyond sent bytes (40) or backward (0) is impossible.
    assert not state.validate_packet("B", Packet(20, 40, 100, 10)).is_valid
    assert not state.validate_packet("B", Packet(20, 0, 100, 10)).is_valid


def test_ack_advances_after_delayed_or_reordered_delivery() -> None:
    """A delayed segment can advance the ACK to 20 or 30 before three duplicate ACKs."""
    # Variant A: Packet 2 [10,20) arrives late before 3 dup ACKs; receiver ACKs only [10,20) -> ack=20.
    e_late = GameEngine()
    e_late.submit_packet("A", Packet(0, 0, 100, 10))    # Pkt 1 [0,10)
    e_late.submit_packet("B", Packet(0, 10, 100, 10))   # ack=10
    e_late.submit_packet("A", Packet(10, 10, 100, 10))  # Pkt 2 [10,20) delayed
    e_late.submit_packet("B", Packet(10, 10, 100, 10))  # 1st dup ack=10
    e_late.submit_packet("A", Packet(20, 20, 100, 10))  # Pkt 3 [20,30)
    r_ack20 = e_late.submit_packet("B", Packet(20, 20, 100, 10))  # Pkt 2 arrived late!
    assert r_ack20.accepted and e_late.pending_error is None
    assert e_late.protocol.endpoint("A").dup_ack_count == 0
    assert e_late.protocol.endpoint("A").must_retransmit is False
    assert e_late.protocol.endpoint("A").next_seq == 30
    # A continues cleanly at seq=30.
    r_next = e_late.submit_packet("A", Packet(30, 30, 100, 10))
    assert r_next.accepted and e_late.pending_error is None

    # Variant B: Packet 2 [10,20) arrives after Packet 3 [20,30); receiver cumulatively ACKs both -> ack=30.
    e_reord = GameEngine()
    e_reord.submit_packet("A", Packet(0, 0, 100, 10))
    e_reord.submit_packet("B", Packet(0, 10, 100, 10))
    e_reord.submit_packet("A", Packet(10, 10, 100, 10))
    e_reord.submit_packet("B", Packet(10, 10, 100, 10))  # 1st dup ack=10
    e_reord.submit_packet("A", Packet(20, 20, 100, 10))
    r_ack30 = e_reord.submit_packet("B", Packet(20, 30, 100, 10))  # reordered cumulative ack=30!
    assert r_ack30.accepted and e_reord.pending_error is None
    assert e_reord.protocol.endpoint("A").dup_ack_count == 0
    assert e_reord.protocol.endpoint("A").must_retransmit is False
    assert e_reord.protocol.endpoint("A").snd_una == 30
    assert e_reord.submit_packet("A", Packet(30, 30, 100, 10)).accepted
    assert e_reord.pending_error is None


def test_window_can_grow_beyond_initial_value_but_not_shrink_past_received_bytes() -> None:
    """Revised Rule 1 and slide 8 give a lower bound of 10 after receiving 10 at 20."""
    state = ProtocolState()
    state.apply_packet("A", Packet(0, 0, 100, 80))
    state.apply_packet("B", Packet(0, 80, 20, 10))
    state.apply_packet("A", Packet(80, 10, 100, 10))

    assert state.validate_packet("B", Packet(10, 90, 10, 10)).is_valid
    assert state.validate_packet("B", Packet(10, 90, 20, 10)).is_valid
    assert state.validate_packet("B", Packet(10, 90, 100, 10)).is_valid
    assert not state.validate_packet("B", Packet(10, 90, 9, 10)).is_valid
    assert not state.validate_packet("B", Packet(10, 90, 5, 10)).is_valid
    assert state.validate_packet("B", Packet(10, 90, 101, 10)).is_valid
    assert state.validate_packet("B", Packet(10, 90, 200, 10)).is_valid


def test_expanded_window_sets_both_send_limit_and_next_shrink_limit():
    game = GameEngine()
    game.submit_packet("A", Packet(0, 0, 100, 10))
    game.submit_packet("B", Packet(0, 10, 110, 5))
    assert game.pending_error is None
    assert game.submit_error("A").event_type == "wrong_error"
    assert game.scores == {"A": -1, "B": 0}
    assert game.protocol.validate_packet("A", Packet(10, 5, 100, 110)).is_valid
    assert not game.protocol.validate_packet("A", Packet(10, 5, 100, 111)).is_valid
    game.submit_packet("A", Packet(10, 5, 100, 10))
    assert game.protocol.validate_packet("B", Packet(5, 20, 100, 5)).is_valid
    assert not game.protocol.validate_packet("B", Packet(5, 20, 99, 5)).is_valid


def test_rwnd_zero_reopen_illegal_send_and_timeout_penalty() -> None:
    """The advertiser must reopen a zero window and takes the timeout penalty. The peer must wait."""
    engine = GameEngine(timeout_seconds=15)

    # A sends 100 bytes; B's buffer fills completely -> B validly advertises rwnd=0!
    engine.submit_packet("A", Packet(0, 0, 100, 100))
    r_z = engine.submit_packet("B", Packet(0, 100, 0, 10))
    assert r_z.accepted and not r_z.announced
    assert engine.pending_error is None
    assert engine.visible_zero_window_advertiser == "B"
    assert engine.current_turn() == "B"
    assert engine.timeout_penalized_side() == "B"

    # Rule 3 timeout while B hasn't reopened rwnd -> B loses 1 point!
    t_res = engine.apply_timeout()
    assert t_res.accepted and t_res.announced
    assert engine.scores == {"A": 0, "B": -1}
    assert engine.visible_zero_window_advertiser == "B"

    # If A ignores rwnd=0 and sends anyway -> impossible packet; B replies ERROR -> B gains +1!
    r_bad = engine.submit_packet("A", Packet(100, 10, 100, 10))
    assert r_bad.accepted and not r_bad.announced
    assert engine.pending_error is not None
    r_err = engine.submit_error("B")
    assert r_err.event_type == "scenario_1"
    assert engine.scores == {"A": 0, "B": 0}
    assert engine.visible_zero_window_advertiser == "B"
    assert engine.current_turn() == "B"

    # B sending rwnd=0 again fails to reopen the window -> impossible!
    r_still_zero = engine.submit_packet("B", Packet(10, 100, 0, 10))
    assert r_still_zero.accepted and not r_still_zero.announced
    assert engine.pending_error is not None
    r_catch = engine.submit_error("A")
    assert r_catch.event_type == "scenario_1"
    assert engine.scores == {"A": 1, "B": 0}
    assert engine.visible_zero_window_advertiser == "B"

    # B validly reopens rwnd=40 (consecutive packet from B).
    r_open = engine.submit_packet("B", Packet(10, 100, 40, 10))
    assert r_open.accepted and not r_open.announced
    assert engine.pending_error is None
    assert engine.visible_zero_window_advertiser is None
    assert engine.current_turn() == "A"

    # A now receives both of B's packets (bytes 0-19) and must respect rwnd=40.
    assert not engine.protocol.validate_packet("A", Packet(100, 20, 100, 41)).is_valid
    r_resume = engine.submit_packet("A", Packet(100, 20, 80, 40))
    assert r_resume.accepted and not r_resume.announced
    assert engine.pending_error is None
