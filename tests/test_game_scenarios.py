"""Tests covering all 6 graded demo cases in Two-Player and Auto modes."""

from __future__ import annotations

import random

from tcp_game.auto_player import AutoPlayer, AutoSettings
from tcp_game.game import GameEngine
from tcp_game.protocol import Packet


# ---------------------------------------------------------------------------
# Two-player mode: Cases 5 & 6 (ERROR, Wrong ERROR, Scenario 2, Scenario 3)
# ---------------------------------------------------------------------------


def test_two_player_wrong_error_penalizes_sender_and_continues() -> None:
    """Case 5: Wrong ERROR costs -1 pt, is void, and the same player must send a proper packet."""
    engine = GameEngine()
    engine.submit_packet("A", Packet(0, 0, 100, 10))

    r_wrong = engine.submit_error("B")
    assert r_wrong.accepted and r_wrong.announced
    assert r_wrong.event_type == "wrong_error"
    assert engine.scores == {"A": 0, "B": -1}
    assert engine.current_turn() == "B"
    assert r_wrong.entry is not None and r_wrong.entry.cancelled
    assert not engine.can_send_error("B")
    assert not engine.submit_error("B").accepted
    assert engine.scores == {"A": 0, "B": -1}

    # B sends a proper packet and the game continues normally.
    r_ok = engine.submit_packet("B", Packet(0, 10, 100, 15))
    assert r_ok.accepted and not r_ok.announced
    assert engine.pending_error is None
    assert engine.current_turn() == "A"


def test_two_player_case_6_scenario_2_missed_error_trapped_by_sender() -> None:
    """Case 6 / Scenario 2: A sends impossible, B replies normally, A sends ERROR -> A +1, rollback."""
    engine = GameEngine()
    engine.submit_packet("A", Packet(0, 0, 100, 10))
    engine.submit_packet("B", Packet(0, 10, 100, 20))

    # A sends impossible seq=99 (stays completely silent).
    r_bad = engine.submit_packet("A", Packet(99, 20, 100, 10))
    assert r_bad.accepted and not r_bad.announced
    assert engine.scores == {"A": 0, "B": 0}
    assert r_bad.entry is not None and not r_bad.entry.cancelled

    # B misses it and replies normally (still completely silent!).
    r_miss = engine.submit_packet("B", Packet(20, 10, 100, 5))
    assert r_miss.accepted and not r_miss.announced
    assert engine.scores == {"A": 0, "B": 0}
    assert engine.current_turn() == "A"
    assert r_miss.entry is not None and not r_miss.entry.cancelled

    # A reports ERROR -> Scenario 2: A gains +1, both bad and miss packets cancelled, A sends again.
    r_trap = engine.submit_error("A")
    assert r_trap.accepted and r_trap.announced
    assert r_trap.event_type == "scenario_2"
    assert engine.scores == {"A": 1, "B": 0}
    assert engine.pending_error is None
    assert engine.current_turn() == "A"
    assert r_bad.entry.cancelled and r_miss.entry.cancelled

    # A resumes cleanly from the last valid state (seq=10, ack=20).
    r_resume = engine.submit_packet("A", Packet(10, 20, 100, 10))
    assert r_resume.accepted and not r_resume.announced
    assert engine.pending_error is None
    assert engine.current_turn() == "B"


def test_two_player_case_6_scenario_3_nobody_notices() -> None:
    """Case 6 / Scenario 3: A sends impossible, B replies normally, A replies normally -> both -1, rollback."""
    engine = GameEngine()
    engine.submit_packet("A", Packet(0, 0, 100, 10))
    engine.submit_packet("B", Packet(0, 10, 100, 20))

    r1 = engine.submit_packet("A", Packet(10, 25, 100, 10))  # impossible ack=25
    r2 = engine.submit_packet("B", Packet(20, 20, 100, 5))   # B missed it
    assert not r1.announced and not r2.announced
    assert engine.scores == {"A": 0, "B": 0}

    r3 = engine.submit_packet("A", Packet(20, 25, 100, 10))  # A missed it too!
    assert r3.accepted and r3.announced
    assert r3.event_type == "scenario_3"
    assert engine.scores == {"A": -1, "B": -1}
    assert engine.pending_error is None
    assert engine.current_turn() == "A"
    assert all(r.entry is not None and r.entry.cancelled for r in (r1, r2, r3))

    # Game resumes cleanly from the last valid state (after packet 2).
    r_ok = engine.submit_packet("A", Packet(10, 20, 90, 10))
    assert r_ok.accepted and not r_ok.announced
    assert engine.pending_error is None
    assert engine.current_turn() == "B"


def test_swapped_roles_b_sends_impossible_packets_scenarios_1_2_3() -> None:
    """Rule 2 applies symmetrically when Player B sends the impossible packet."""
    # Scenario 1: B sends impossible, A catches -> A +1, B sends again.
    e1 = GameEngine()
    e1.submit_packet("A", Packet(0, 0, 100, 10))
    e1.submit_packet("B", Packet(0, 10, -5, 10))  # impossible rwnd=-5
    r = e1.submit_error("A")
    assert r.event_type == "scenario_1"
    assert e1.scores == {"A": 1, "B": 0}
    assert e1.current_turn() == "B"

    # Scenario 2: B sends impossible, A misses, B reports ERROR -> B +1, B sends again.
    e2 = GameEngine()
    e2.submit_packet("A", Packet(0, 0, 100, 10))
    e2.submit_packet("B", Packet(5, 10, 100, 10))  # impossible seq=5
    e2.submit_packet("A", Packet(10, 15, 100, 10))  # A missed it
    r2 = e2.submit_error("B")
    assert r2.event_type == "scenario_2"
    assert e2.scores == {"A": 0, "B": 1}
    assert e2.current_turn() == "B"

    # Scenario 3: B sends impossible, A misses, B continues -> both -1, B sends again.
    e3 = GameEngine()
    e3.submit_packet("A", Packet(0, 0, 100, 10))
    e3.submit_packet("B", Packet(5, 10, 100, 10))  # impossible seq=5
    e3.submit_packet("A", Packet(10, 15, 100, 10))  # A missed it
    r3 = e3.submit_packet("B", Packet(15, 20, 100, 10))  # B missed it too
    assert r3.event_type == "scenario_3"
    assert e3.scores == {"A": -1, "B": -1}
    assert e3.current_turn() == "B"


def test_impossible_rwnd_zero_nobody_notices_scenario_3() -> None:
    """If A sends impossible rwnd=0, B waits, and A sends a second packet -> Scenario 3 (-1 each)."""
    engine = GameEngine()
    engine.submit_packet("A", Packet(0, 0, 100, 10))
    engine.submit_packet("B", Packet(0, 10, 100, 10))

    # Impossible rwnd=0 from A (min allowed is 90).
    r_bad = engine.submit_packet("A", Packet(10, 10, 0, 10))
    assert r_bad.accepted and not r_bad.announced
    assert engine.visible_zero_window_advertiser == "A"

    # B waits; A sends a reopening packet without anyone catching the bad rwnd=0 -> Scenario 3!
    r_reopen = engine.submit_packet("A", Packet(20, 10, 50, 10))
    assert r_reopen.accepted and r_reopen.announced
    assert r_reopen.event_type == "scenario_3"
    assert engine.scores == {"A": -1, "B": -1}
    assert engine.visible_zero_window_advertiser is None
    assert engine.current_turn() == "A"
    assert r_bad.entry is not None and r_bad.entry.cancelled
    assert r_reopen.entry is not None and r_reopen.entry.cancelled


def test_engine_reset_restores_initial_state_and_allows_fresh_game() -> None:
    """Reset wipes scores, timeline entries, pending errors, dup counters, and zero-window state."""
    engine = GameEngine(timeout_seconds=25)
    engine.submit_packet("A", Packet(0, 0, 100, 100))
    engine.submit_packet("B", Packet(0, 100, 0, 10))
    engine.apply_timeout()
    assert engine.scores == {"A": 0, "B": -1}
    assert engine.visible_zero_window_advertiser == "B"

    engine.reset()
    assert engine.scores == {"A": 0, "B": 0}
    assert engine.entries == []
    assert engine.pending_error is None
    assert engine.visible_zero_window_advertiser is None
    assert engine.has_started is False
    assert engine.current_turn() == "A"
    assert engine.timeout_seconds == 25

    r1 = engine.submit_packet("A", Packet(0, 0, 100, 10))
    assert r1.accepted and engine.pending_error is None


# ---------------------------------------------------------------------------
# Auto mode (Demo settings: both switches OFF) -> Cases 1-5
# ---------------------------------------------------------------------------


def _machine_step(engine: GameEngine, bot: AutoPlayer):
    action = bot.decide(engine)
    if action.kind == "packet" and action.packet is not None:
        return action, engine.submit_packet(bot.side, action.packet)
    if action.kind == "error":
        return action, engine.submit_error(bot.side)
    return action, None


def test_auto_mode_demo_case_1_normal_exchange() -> None:
    """Auto Case 1: Valid turns advance seq, ack, rwnd with 0 score change."""
    engine = GameEngine()
    bot = AutoPlayer("B", AutoSettings(allow_impossible_packets=False, allow_pretend_loss=False))

    engine.submit_packet("A", Packet(0, 0, 100, 10))
    act1, res1 = _machine_step(engine, bot)
    assert act1.kind == "packet" and act1.packet == Packet(0, 10, 100, 10)
    assert res1 is not None and res1.accepted and not res1.announced
    assert engine.current_turn() == "A"

    engine.submit_packet("A", Packet(10, 10, 100, 15))
    act2, res2 = _machine_step(engine, bot)
    assert act2.kind == "packet" and act2.packet == Packet(10, 25, 100, 10)
    assert res2 is not None and res2.accepted and not res2.announced
    assert engine.scores == {"A": 0, "B": 0}
    assert engine.current_turn() == "A"


def test_auto_mode_demo_cases_2_and_3_dup_acks_and_go_back_n() -> None:
    """Auto Cases 2 & 3: Human repeats ack=10 three times; Machine fast-retransmits and replays GBN."""
    engine = GameEngine()
    bot = AutoPlayer("B", AutoSettings(allow_impossible_packets=False, allow_pretend_loss=False))

    engine.submit_packet("A", Packet(0, 0, 100, 10))
    act, _ = _machine_step(engine, bot)
    assert act.packet == Packet(0, 10, 100, 10)

    # Original ack=10; B sends bytes 10-19.
    engine.submit_packet("A", Packet(10, 10, 100, 10))
    act, _ = _machine_step(engine, bot)
    assert act.packet == Packet(10, 20, 100, 10)

    # 1st dup ack=10 -> B continues seq=20.
    engine.submit_packet("A", Packet(20, 10, 100, 10))
    act, _ = _machine_step(engine, bot)
    assert act.kind == "packet" and act.packet == Packet(20, 30, 100, 10)

    # 2nd dup ack=10 -> B continues seq=30 (not earlier!).
    engine.submit_packet("A", Packet(30, 10, 100, 10))
    act, _ = _machine_step(engine, bot)
    assert act.kind == "packet" and act.packet == Packet(30, 40, 100, 10)

    # 3rd dup ack=10 -> B MUST immediately retransmit seq=10!
    engine.submit_packet("A", Packet(40, 10, 100, 10))
    act, _ = _machine_step(engine, bot)
    assert act.kind == "packet" and act.packet == Packet(10, 50, 100, 10)

    # Go-Back-N replay one packet per turn: seq=20, then seq=30, then new seq=40.
    engine.submit_packet("A", Packet(50, 20, 100, 10))
    act, _ = _machine_step(engine, bot)
    assert act.kind == "packet" and act.packet == Packet(20, 60, 100, 10)

    engine.submit_packet("A", Packet(60, 30, 100, 10))
    act, _ = _machine_step(engine, bot)
    assert act.kind == "packet" and act.packet == Packet(30, 70, 100, 10)

    engine.submit_packet("A", Packet(70, 40, 100, 10))
    act, _ = _machine_step(engine, bot)
    assert act.kind == "packet" and act.packet == Packet(40, 80, 100, 10)
    assert engine.scores == {"A": 0, "B": 0}


def test_auto_mode_demo_case_4_small_rwnd_and_rwnd_zero() -> None:
    """Auto Case 4: Machine clamps length to small rwnd, waits on rwnd=0, and resumes after reopen."""
    engine = GameEngine(timeout_seconds=10)
    bot = AutoPlayer(
        "B",
        AutoSettings(
            allow_impossible_packets=False,
            allow_pretend_loss=False,
            default_chunk_size=25,
        ),
    )

    a_seq, a_ack = 0, 0
    for next_rwnd in (100, 75, 50, 25, 5):
        r = engine.submit_packet("A", Packet(a_seq, a_ack, next_rwnd, 10))
        assert r.accepted and engine.pending_error is None
        a_seq += 10
        act, _ = _machine_step(engine, bot)
        assert act.kind == "packet" and act.packet is not None
        assert act.packet.length == (5 if next_rwnd == 5 else 25)
        a_ack += act.packet.length

    # A validly advertises rwnd=0 (prev rwnd=5, received 5 bytes).
    r_zero = engine.submit_packet("A", Packet(a_seq, a_ack, 0, 10))
    assert r_zero.accepted and engine.pending_error is None
    assert engine.visible_zero_window_advertiser == "A"
    a_seq += 10

    # Machine MUST wait (never sends into rwnd=0).
    assert bot.decide(engine).kind == "wait"

    # Timeout penalizes A (the rwnd=0 advertiser), not the machine.
    t_res = engine.apply_timeout()
    assert t_res.accepted and engine.scores == {"A": -1, "B": 0}

    # A reopens rwnd=12; machine acknowledges BOTH consecutive packets from A and respects rwnd=12!
    r_reopen = engine.submit_packet("A", Packet(a_seq, a_ack, 12, 10))
    assert r_reopen.accepted and engine.pending_error is None
    assert engine.visible_zero_window_advertiser is None

    act_resume, res_resume = _machine_step(engine, bot)
    assert act_resume.kind == "packet" and act_resume.packet is not None
    assert act_resume.packet.ack == a_seq + 10
    assert act_resume.packet.length == 12
    assert res_resume is not None and res_resume.accepted


def test_auto_mode_demo_case_5_declaring_and_wrong_error() -> None:
    """Auto Case 5: Machine catches human impossible packet (+1 B); human wrong ERROR (-1 A)."""
    engine = GameEngine()
    bot = AutoPlayer("B", AutoSettings(allow_impossible_packets=False, allow_pretend_loss=False))

    engine.submit_packet("A", Packet(0, 0, 100, 10))
    _machine_step(engine, bot)

    # Human sends wrong ERROR on machine's valid packet -> Human loses 1 pt, still Human's turn.
    r_wrong = engine.submit_error("A")
    assert r_wrong.event_type == "wrong_error"
    assert engine.scores == {"A": -1, "B": 0}
    assert engine.current_turn() == "A"

    # Human sends impossible packet (length=0) -> Machine catches with ERROR (+1 B), rolls back.
    engine.submit_packet("A", Packet(10, 10, 100, 0))
    act, res = _machine_step(engine, bot)
    assert act.kind == "error"
    assert res is not None and res.event_type == "scenario_1"
    assert engine.scores == {"A": -1, "B": 1}
    assert engine.current_turn() == "A"


def test_impossible_rwnd_zero_packet_caught_and_wrong_error_during_valid_rwnd_zero() -> None:
    """Edge cases around rwnd=0: impossible rwnd=0 caught by machine; wrong ERROR keeps rwnd=0."""
    engine = GameEngine()
    bot = AutoPlayer("B", AutoSettings(allow_impossible_packets=False, allow_pretend_loss=False))
    engine.submit_packet("A", Packet(0, 0, 100, 10))
    _machine_step(engine, bot)
    engine.submit_packet("A", Packet(10, 10, 0, 10))  # impossible rwnd=0 (min=90)
    act, res = _machine_step(engine, bot)
    assert act.kind == "error"
    assert res is not None and res.event_type == "scenario_1"
    assert engine.scores == {"A": 0, "B": 1}
    assert engine.visible_zero_window_advertiser is None

    # Valid rwnd=0 followed by Wrong ERROR from peer -> peer loses 1 pt, rwnd=0 stays active!
    e2 = GameEngine()
    e2.submit_packet("A", Packet(0, 0, 100, 100))
    e2.submit_packet("B", Packet(0, 100, 0, 10))
    r_wrong = e2.submit_error("A")
    assert r_wrong.event_type == "wrong_error"
    assert e2.scores == {"A": -1, "B": 0}
    assert e2.visible_zero_window_advertiser == "B"
    assert e2.current_turn() == "B"


def test_auto_mode_switches_both_on_and_off_deterministically() -> None:
    """Verify both Auto switches (allow_impossible_packets, allow_pretend_loss) independently and together."""
    # 1. Both OFF: 10 consecutive turns produce strictly valid, in-order packets with 0 errors.
    e_off = GameEngine()
    bot_off = AutoPlayer(
        "B",
        AutoSettings(
            allow_impossible_packets=False,
            allow_pretend_loss=False,
            impossible_probability=1.0,
            pretend_loss_probability=1.0,
        ),
        rng=random.Random(1),
    )
    a_seq, a_ack = 0, 0
    for _ in range(5):
        e_off.submit_packet("A", Packet(a_seq, a_ack, 100, 10))
        a_seq += 10
        act, _ = _machine_step(e_off, bot_off)
        assert act.kind == "packet" and act.packet is not None
        assert act.packet.ack == a_seq  # never pretended loss
        assert e_off.pending_error is None  # never sent impossible packet
        a_ack += act.packet.length
    assert e_off.scores == {"A": 0, "B": 0}

    # 2. allow_pretend_loss=True only: machine repeats previous ack legally (0 score change).
    e_loss = GameEngine()
    bot_loss = AutoPlayer(
        "B",
        AutoSettings(
            allow_impossible_packets=False,
            allow_pretend_loss=True,
            pretend_loss_probability=1.0,
        ),
        rng=random.Random(2),
    )
    e_loss.submit_packet("A", Packet(0, 0, 100, 10))
    act1, _ = _machine_step(e_loss, bot_loss)
    assert act1.packet is not None and act1.packet.ack == 10
    e_loss.submit_packet("A", Packet(10, 10, 100, 10))
    act2, _ = _machine_step(e_loss, bot_loss)
    assert act2.packet is not None and act2.packet.ack == 10  # pretended loss!
    assert e_loss.pending_error is None
    assert e_loss.scores == {"A": 0, "B": 0}

    # 3. allow_impossible_packets=True: human catches (+1 A) AND human misses (Scenario 2 -> +1 B).
    e_catch = GameEngine()
    bot_catch = AutoPlayer(
        "B",
        AutoSettings(allow_impossible_packets=True, allow_pretend_loss=False, impossible_probability=1.0),
        rng=random.Random(42),
    )
    e_catch.submit_packet("A", Packet(0, 0, 100, 10))
    _machine_step(e_catch, bot_catch)
    e_catch.submit_packet("A", Packet(10, 10, 100, 10))
    _machine_step(e_catch, bot_catch)
    assert e_catch.pending_error is not None and e_catch.pending_error.offender == "B"
    assert e_catch.submit_error("A").event_type == "scenario_1"
    assert e_catch.scores == {"A": 1, "B": 0}

    e_miss = GameEngine()
    bot_miss = AutoPlayer(
        "B",
        AutoSettings(allow_impossible_packets=True, allow_pretend_loss=False, impossible_probability=1.0),
        rng=random.Random(7),
    )
    e_miss.submit_packet("A", Packet(0, 0, 100, 10))
    _machine_step(e_miss, bot_miss)
    e_miss.submit_packet("A", Packet(10, 10, 100, 10))
    _machine_step(e_miss, bot_miss)
    assert e_miss.pending_error is not None and e_miss.pending_error.offender == "B"
    e_miss.submit_packet("A", Packet(20, 10, 100, 10))  # Human missed trap
    act_err, res_err = _machine_step(e_miss, bot_miss)
    assert act_err.kind == "error"
    assert res_err is not None and res_err.event_type == "scenario_2"
    assert e_miss.scores == {"A": 0, "B": 1}
    assert e_miss.current_turn() == "B"
