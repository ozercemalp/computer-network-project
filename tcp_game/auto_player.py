"""Computer player move selection and demo settings for Auto mode."""

from __future__ import annotations

import queue
import random
import threading
import time
from dataclasses import dataclass
from typing import Any, Literal

from tcp_game.game import GameEngine
from tcp_game.protocol import MAX_RWND, MIN_LENGTH, Packet, Side, other_side
from tcp_game.transport import (
    Role,
    SocketTransport,
    make_bye_message,
    make_error_message,
    make_hello_message,
    make_packet_message,
)

ActionKind = Literal["packet", "error", "wait"]


@dataclass(frozen=True)
class AutoSettings:
    """Configurable switches for Auto mode (both OFF during the demo)."""

    allow_impossible_packets: bool = False
    allow_pretend_loss: bool = False
    impossible_probability: float = 0.25
    pretend_loss_probability: float = 0.20
    default_chunk_size: int = 10


@dataclass(frozen=True)
class AutoAction:
    """Decision produced by the machine player."""

    kind: ActionKind
    packet: Packet | None = None
    reason: str = ""


class AutoPlayer:
    """Builds valid (or optionally deliberate impossible) TCP game moves."""

    def __init__(
        self,
        side: Side,
        settings: AutoSettings | None = None,
        rng: random.Random | None = None,
    ) -> None:
        self.side = side
        self.settings = settings or AutoSettings()
        self.rng = rng or random.Random()
        self._valid_packets_sent = 0

    def reset(self) -> None:
        self._valid_packets_sent = 0

    def decide(self, engine: GameEngine) -> AutoAction:
        """Decide the machine's next action given the current game state."""
        peer_side = other_side(self.side)
        pending = engine.pending_error

        # 1. Machine NEVER misses a human's impossible packet (instructor's explicit rule).
        if (
            pending is not None
            and pending.offender == peer_side
            and pending.stage == "awaiting_receiver_response"
        ):
            return AutoAction(kind="error", reason=f"Detected impossible packet: {pending.reason}")

        # 2. If machine sent a deliberate impossible packet and human missed it -> Scenario 2!
        if (
            pending is not None
            and pending.offender == self.side
            and pending.stage == "awaiting_offender_followup"
        ):
            return AutoAction(
                kind="error",
                reason="Human missed deliberate impossible packet; reporting ERROR (Scenario 2).",
            )

        # 3. If human legitimately advertised rwnd = 0, machine MUST wait.
        if engine.visible_zero_window_advertiser == peer_side:
            return AutoAction(
                kind="wait",
                reason=f"Waiting for Player {peer_side} to reopen rwnd > 0.",
            )

        # 4. Otherwise only act when it is the machine's turn.
        if not engine.can_send_packet(self.side):
            return AutoAction(kind="wait", reason="Not machine's turn.")

        # Ensure the peer actually has positive available window before transmitting.
        valid_packet = self._build_valid_packet(engine)
        if valid_packet is None:
            return AutoAction(
                kind="wait",
                reason=f"No available receive window from Player {peer_side}; waiting.",
            )

        # 5. In normal play (not demo), occasionally send a deliberate impossible packet.
        if (
            self.settings.allow_impossible_packets
            and self._valid_packets_sent >= 1
            and self.rng.random() < self.settings.impossible_probability
        ):
            bad_packet = self._build_impossible_packet(engine, valid_packet)
            if bad_packet is not None:
                return AutoAction(
                    kind="packet",
                    packet=bad_packet,
                    reason="Deliberate impossible packet (normal Auto play).",
                )

        self._valid_packets_sent += 1
        return AutoAction(kind="packet", packet=valid_packet, reason="Valid TCP packet.")

    def _build_valid_packet(self, engine: GameEngine) -> Packet | None:
        proto = engine.protocol
        me = proto.endpoint(self.side)
        peer_side = other_side(self.side)

        # Choose seq according to Go-Back-N / Fast Retransmit.
        if me.must_retransmit and me.retransmit_seq is not None:
            seq = me.retransmit_seq
        else:
            seq = me.next_seq

        avail_window = proto.available_window_for(self.side, seq=seq)
        if avail_window < MIN_LENGTH:
            return None

        # Choose length: replay original segment size during Go-Back-N when possible.
        desired_len = self._desired_segment_length(me, seq)
        length = max(MIN_LENGTH, min(desired_len, avail_window))

        # Choose ack using strict Go-Back-N in-order acceptance (or pretend loss if enabled).
        ack = self._choose_ack(me)

        # Choose rwnd obeying Rule 1 (0 <= min_rwnd <= rwnd <= 100, and > 0 if reopening rwnd=0).
        min_rwnd = proto.min_valid_rwnd(self.side, ack)
        rwnd = MAX_RWND
        if rwnd < min_rwnd:
            rwnd = min_rwnd

        candidate = Packet(seq=seq, ack=ack, rwnd=rwnd, length=length)
        check = proto.validate_packet(self.side, candidate)
        if not check.is_valid:
            return None
        return candidate

    def _desired_segment_length(self, me, seq: int) -> int:
        # If retransmitting previously sent data, reuse the original segment boundary.
        if seq < me.highest_seq_end:
            for seg_seq, seg_len in me.unacked_segments:
                if seg_seq == seq:
                    return seg_len
                if seg_seq < seq < seg_seq + seg_len:
                    return (seg_seq + seg_len) - seq
            # Fall back to remaining unacked span if boundaries were merged.
            return min(self.settings.default_chunk_size, me.highest_seq_end - seq)
        return self.settings.default_chunk_size

    def _choose_ack(self, me) -> int:
        ack = me.last_ack_sent
        if not me.pending_incoming_segments:
            return ack

        # Optional loss-pretending behavior (switched OFF in demo).
        if (
            self.settings.allow_pretend_loss
            and self._valid_packets_sent >= 1
            and self.rng.random() < self.settings.pretend_loss_probability
        ):
            return ack

        # Strict Go-Back-N receiver: accept contiguous in-order segments only.
        for seg_seq, seg_len in me.pending_incoming_segments:
            if seg_seq == ack:
                ack = seg_seq + seg_len
        return ack

    def _build_impossible_packet(
        self, engine: GameEngine, valid: Packet
    ) -> Packet | None:
        proto = engine.protocol
        me = proto.endpoint(self.side)
        min_rwnd = proto.min_valid_rwnd(self.side, valid.ack)

        candidates = [
            # Invalid rwnd (> 100)
            Packet(valid.seq, valid.ack, MAX_RWND + 20, valid.length),
            # Invalid negative rwnd
            Packet(valid.seq, valid.ack, -10, valid.length),
            # Invalid length = 0
            Packet(valid.seq, valid.ack, valid.rwnd, 0),
            # Sequence number jump
            Packet(valid.seq + 7, valid.ack, valid.rwnd, valid.length),
            # Acknowledging unsent data
            Packet(valid.seq, valid.ack + 5, valid.rwnd, valid.length),
        ]
        if min_rwnd >= 10:
            # Rule 1 rwnd shrink violation
            candidates.append(Packet(valid.seq, valid.ack, min_rwnd - 10, valid.length))
        if valid.ack >= 5:
            # Backward ack
            candidates.append(Packet(valid.seq, valid.ack - 5, valid.rwnd, valid.length))
        if valid.seq > 0 and not me.must_retransmit:
            # Premature retransmission before 3 duplicate ACKs
            candidates.append(Packet(0, valid.ack, valid.rwnd, valid.length))

        self.rng.shuffle(candidates)
        for bad in candidates:
            if not proto.validate_packet(self.side, bad).is_valid:
                return bad
        return None


class HeadlessAutoPeer:
    """Runs an AutoPlayer as a standalone client or server socket process."""

    def __init__(
        self,
        role: Role,
        host: str = "127.0.0.1",
        port: int = 5000,
        settings: AutoSettings | None = None,
        timeout_seconds: int = 60,
        reply_delay: float = 0.25,
        rng: random.Random | None = None,
    ) -> None:
        self.role = role
        self.side: Side = "A" if role == "server" else "B"
        self.reply_delay = reply_delay
        self.engine = GameEngine(timeout_seconds=timeout_seconds)
        self.auto_player = AutoPlayer(self.side, settings=settings, rng=rng)
        self._events: queue.Queue[tuple[str, Any]] = queue.Queue()
        self._stop_event = threading.Event()

        self.transport = SocketTransport(
            role=role,
            host=host,
            port=port,
            on_message=lambda msg: self._events.put(("message", msg)),
            on_connected=lambda addr: self._events.put(("connected", addr)),
            on_disconnected=lambda reason: self._events.put(("disconnected", reason)),
            on_error=lambda detail: self._events.put(("error", detail)),
        )

    def start_background(self) -> threading.Thread:
        """Start the peer loop in a daemon thread (handy for tests)."""
        self.transport.start()
        thread = threading.Thread(
            target=self.serve_forever,
            name=f"headless-auto-{self.role}",
            daemon=True,
        )
        thread.start()
        return thread

    def run(self) -> None:
        """Start the transport and block until disconnected or stopped."""
        self.transport.start()
        self.serve_forever()

    def stop(self) -> None:
        self._stop_event.set()
        self._events.put(("stop", None))
        self.transport.close()

    def serve_forever(self) -> None:
        """Process socket events and send machine replies until stopped."""
        try:
            while not self._stop_event.is_set():
                try:
                    kind, payload = self._events.get(timeout=0.2)
                except queue.Empty:
                    continue

                if kind in ("stop", "disconnected"):
                    break
                if kind == "error":
                    break
                if kind == "connected":
                    if self.role == "server":
                        s = self.auto_player.settings
                        self.transport.send(
                            make_hello_message(
                                mode="auto",
                                timeout_seconds=self.engine.timeout_seconds,
                                allow_impossible=s.allow_impossible_packets,
                                allow_pretend_loss=s.allow_pretend_loss,
                            )
                        )
                        self._maybe_act()
                elif kind == "message":
                    if not self._handle_message(payload):
                        break
        finally:
            self.transport.close()

    def _handle_message(self, msg: dict[str, Any]) -> bool:
        msg_type = msg.get("type")
        if msg_type == "bye":
            return False

        if msg_type in ("hello", "config"):
            if "timeout_seconds" in msg:
                self.engine.timeout_seconds = max(1, int(msg["timeout_seconds"]))
            prev = self.auto_player.settings
            self.auto_player.settings = AutoSettings(
                allow_impossible_packets=bool(
                    msg.get("allow_impossible", prev.allow_impossible_packets)
                ),
                allow_pretend_loss=bool(
                    msg.get("allow_pretend_loss", prev.allow_pretend_loss)
                ),
                impossible_probability=prev.impossible_probability,
                pretend_loss_probability=prev.pretend_loss_probability,
                default_chunk_size=prev.default_chunk_size,
            )
            self._maybe_act()
            return True

        if msg_type == "reset":
            self.engine.reset()
            self.auto_player.reset()
            self._maybe_act()
            return True

        if msg_type == "packet":
            sender = msg["sender"]
            pkt = Packet.from_dict(msg)
            self.engine.submit_packet(sender, pkt)
            self._maybe_act()
            return True

        if msg_type == "error":
            sender = msg["sender"]
            self.engine.submit_error(sender)
            self._maybe_act()
            return True

        if msg_type == "timeout":
            penalized = msg.get("penalized")
            self.engine.apply_timeout(penalized)
            self._maybe_act()
            return True

        return True

    def _maybe_act(self) -> None:
        # Loop handles immediate follow-ups (e.g., Scenario 2 ERROR -> resend from valid state).
        for _ in range(3):
            if self._stop_event.is_set() or not self.transport.is_connected:
                return
            action = self.auto_player.decide(self.engine)
            if action.kind == "wait":
                return
            if self.reply_delay > 0:
                time.sleep(self.reply_delay)
            if self._stop_event.is_set() or not self.transport.is_connected:
                return
            if action.kind == "error":
                outcome = self.engine.submit_error(self.side)
                if outcome.accepted:
                    self.transport.send(make_error_message(self.side))
            elif action.kind == "packet" and action.packet is not None:
                outcome = self.engine.submit_packet(self.side, action.packet)
                if outcome.accepted:
                    self.transport.send(make_packet_message(self.side, action.packet))
            else:
                return

