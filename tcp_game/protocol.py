"""Simulated TCP packet fields, state tracking, and validation rules."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

Side = Literal["A", "B"]

INITIAL_SEQ = 0
INITIAL_ACK = 0
INITIAL_RWND = 100  # Starting advertisement, not an upper bound (revised Rule 1).
MIN_LENGTH = 1
DUP_ACK_THRESHOLD = 3  # 3 duplicate ACKs = same ACK number received 4 times


def other_side(side: Side) -> Side:
    """Return the opposing player side."""
    return "B" if side == "A" else "A"


@dataclass(frozen=True)
class Packet:
    """Four simulated TCP fields exchanged on a normal turn."""

    seq: int
    ack: int
    rwnd: int
    length: int

    def format_short(self) -> str:
        return f"seq={self.seq}  ack={self.ack}  rwnd={self.rwnd}  len={self.length}"

    def to_dict(self) -> dict[str, int]:
        return {
            "seq": self.seq,
            "ack": self.ack,
            "rwnd": self.rwnd,
            "length": self.length,
        }

    @classmethod
    def from_dict(cls, data: dict[str, object]) -> Packet:
        return cls(
            seq=int(data["seq"]),
            ack=int(data["ack"]),
            rwnd=int(data["rwnd"]),
            length=int(data["length"]),
        )


@dataclass(frozen=True)
class ValidationResult:
    """Result of checking a candidate packet against the current protocol state."""

    is_valid: bool
    reason: str = ""


@dataclass
class EndpointState:
    """Tracks one player's simulated TCP send and receive state."""

    next_seq: int = INITIAL_SEQ
    highest_seq_end: int = INITIAL_SEQ
    last_ack_sent: int = INITIAL_ACK
    last_rwnd_sent: int = INITIAL_RWND
    snd_una: int = INITIAL_SEQ
    dup_ack_count: int = 0
    must_retransmit: bool = False
    retransmit_seq: int | None = None
    valid_ack_boundaries: set[int] = field(default_factory=lambda: {INITIAL_SEQ})
    unacked_segments: list[tuple[int, int]] = field(default_factory=list)
    pending_incoming_segments: list[tuple[int, int]] = field(default_factory=list)

    @property
    def send_cursor(self) -> int:
        """Next byte to send, including a fast retransmit that has not started yet."""
        return self.snd_una if self.must_retransmit else self.next_seq

    def replay_length(self) -> int | None:
        """Bytes left in the original segment at the Go-Back-N cursor."""
        seq = self.send_cursor
        if seq < self.highest_seq_end:
            for start, length in self.unacked_segments:
                if start <= seq < start + length:
                    return start + length - seq
        return None

    def copy(self) -> EndpointState:
        return EndpointState(
            next_seq=self.next_seq,
            highest_seq_end=self.highest_seq_end,
            last_ack_sent=self.last_ack_sent,
            last_rwnd_sent=self.last_rwnd_sent,
            snd_una=self.snd_una,
            dup_ack_count=self.dup_ack_count,
            must_retransmit=self.must_retransmit,
            retransmit_seq=self.retransmit_seq,
            valid_ack_boundaries=set(self.valid_ack_boundaries),
            unacked_segments=list(self.unacked_segments),
            pending_incoming_segments=list(self.pending_incoming_segments),
        )


@dataclass
class ProtocolState:
    """Full valid TCP-like connection history shared by both sides."""

    endpoints: dict[Side, EndpointState] = field(
        default_factory=lambda: {"A": EndpointState(), "B": EndpointState()}
    )
    last_packet_sender: Side | None = None
    last_packet: Packet | None = None
    zero_window_advertiser: Side | None = None

    def copy(self) -> ProtocolState:
        return ProtocolState(
            endpoints={
                "A": self.endpoints["A"].copy(),
                "B": self.endpoints["B"].copy(),
            },
            last_packet_sender=self.last_packet_sender,
            last_packet=self.last_packet,
            zero_window_advertiser=self.zero_window_advertiser,
        )

    def endpoint(self, side: Side) -> EndpointState:
        return self.endpoints[side]

    def expected_sender(self) -> Side:
        """Return which side is expected to transmit next under TCP rules."""
        if self.last_packet_sender is None:
            return "A"
        peer = other_side(self.last_packet_sender)
        return peer if self.available_window_for(peer) else self.last_packet_sender

    def available_window_for(self, sender: Side, seq: int | None = None) -> int:
        """Compute how many bytes sender may transmit starting at seq."""
        peer = self.endpoints[other_side(sender)]
        start_seq = self.endpoints[sender].send_cursor if seq is None else seq
        window_right_edge = peer.last_ack_sent + peer.last_rwnd_sent
        return max(0, window_right_edge - start_seq)

    def needs_window_update(self, sender: Side, packet: Packet) -> bool:
        """Will the peer need another ACK/window advertisement before it can send?"""
        if packet.rwnd == 0:
            return True
        peer = self.endpoints[other_side(sender)]
        if packet.rwnd < 0 or packet.ack < 0 or packet.ack + packet.rwnd > peer.send_cursor:
            return False
        # A third duplicate opens a retransmission turn even if no NEW data fits.
        return not (
            packet.ack == peer.snd_una
            and peer.dup_ack_count == DUP_ACK_THRESHOLD - 1
            and self.last_packet_sender != sender
        )

    def min_valid_rwnd(self, sender: Side, ack: int) -> int:
        """Compute the lowest legal rwnd value for sender given its candidate ack."""
        me = self.endpoints[sender]

        # A consecutive window update can also acknowledge delayed data.
        if self.last_packet is None or self.last_packet_sender == sender:
            return max(0, me.last_rwnd_sent - max(0, ack - me.last_ack_sent))

        peer_pkt = self.last_packet
        delta_ack = max(0, ack - me.last_ack_sent)

        if delta_ack > 0:
            # Sender accepted in-order bytes (possibly cumulatively on delayed arrival).
            bytes_accepted = max(peer_pkt.length, delta_ack)
            return max(0, me.last_rwnd_sent - bytes_accepted)

        # ack did not advance (pretended loss or out-of-order segment).
        if peer_pkt.seq == me.last_ack_sent:
            # Peer sent the exact next expected byte, yet sender repeated its old ack:
            # sender claims that segment did not arrive, so its buffer could not shrink.
            return me.last_rwnd_sent

        if peer_pkt.seq > me.last_ack_sent:
            # Out-of-order segment: TCP may drop it (GBN) or buffer it (shrinking rwnd).
            return max(0, me.last_rwnd_sent - peer_pkt.length)

        return me.last_rwnd_sent

    def validate_packet(self, sender: Side, packet: Packet) -> ValidationResult:
        """Check whether packet is possible in TCP given the connection history."""
        me = self.endpoints[sender]
        peer_side = other_side(sender)
        peer = self.endpoints[peer_side]

        # 1. Fixed rule: length must be at least 1.
        if packet.length < MIN_LENGTH:
            return ValidationResult(
                False,
                f"length must be at least {MIN_LENGTH} (got {packet.length}).",
            )

        # 2. Zero-window flow-control rule (instructor's explicit rule):
        #    When peer advertised rwnd = 0, sender must wait for peer to reopen rwnd > 0.
        if self.zero_window_advertiser == peer_side:
            return ValidationResult(
                False,
                f"Player {peer_side} advertised rwnd=0; Player {sender} cannot send data until "
                f"Player {peer_side} reopens rwnd > 0.",
            )

        # 3. Sequence number & Go-Back-N / Fast Retransmit rules.
        if packet.seq < 0:
            return ValidationResult(
                False,
                f"seq cannot be negative (got {packet.seq}).",
            )

        if me.must_retransmit:
            assert me.retransmit_seq is not None
            if packet.seq != me.retransmit_seq:
                return ValidationResult(
                    False,
                    f"After 3 duplicate ACKs, Player {sender} must retransmit starting at "
                    f"seq={me.retransmit_seq} (got seq={packet.seq}).",
                )
        else:
            if packet.seq != me.next_seq:
                if packet.seq < me.next_seq:
                    return ValidationResult(
                        False,
                        f"Retransmission at seq={packet.seq} is not allowed before 3 duplicate ACKs "
                        f"(expected seq={me.next_seq}).",
                    )
                return ValidationResult(
                    False,
                    f"Sequence number jumped ahead: expected seq={me.next_seq}, got seq={packet.seq}.",
                )

        # 4. Flow control: packet must fit inside peer's advertised receive window.
        window_right_edge = peer.last_ack_sent + peer.last_rwnd_sent
        if packet.seq + packet.length > window_right_edge:
            avail = max(0, window_right_edge - packet.seq)
            return ValidationResult(
                False,
                f"Data [{packet.seq}, {packet.seq + packet.length}) exceeds Player {peer_side}'s "
                f"advertised receive window (peer ack={peer.last_ack_sent}, rwnd={peer.last_rwnd_sent}, "
                f"max length from seq={packet.seq} is {avail}).",
            )

        replay = me.replay_length()
        if replay is not None and packet.length > replay:
            return ValidationResult(
                False, f"Go-Back-N must replay one segment per turn, up to {replay} bytes here."
            )

        # 5. Acknowledgment number rules (cumulative, monotonic, valid sent boundary).
        if packet.ack < 0:
            return ValidationResult(
                False,
                f"ack cannot be negative (got {packet.ack}).",
            )
        if packet.ack < me.last_ack_sent:
            return ValidationResult(
                False,
                f"ack cannot move backward: previous ack was {me.last_ack_sent}, got {packet.ack}.",
            )
        if packet.ack > peer.highest_seq_end:
            return ValidationResult(
                False,
                f"ack={packet.ack} acknowledges bytes Player {peer_side} has not sent "
                f"(highest sent byte end is {peer.highest_seq_end}).",
            )
        if packet.ack > peer.send_cursor:
            return ValidationResult(
                False, f"Go-Back-N has only retransmitted up to ACK {peer.send_cursor}."
            )
        if packet.ack not in peer.valid_ack_boundaries:
            return ValidationResult(
                False,
                f"ack={packet.ack} does not align with any segment boundary sent by "
                f"Player {peer_side}.",
            )

        # 6. Rule 1 allows window growth and limits how far it may shrink.
        if packet.rwnd < 0:
            return ValidationResult(False, f"rwnd cannot be negative (got {packet.rwnd}).")

        # If sender previously advertised rwnd=0 and is sending the reopening packet,
        # it must advertise rwnd > 0 to break the deadlock.
        if self.zero_window_advertiser == sender and packet.rwnd == 0:
            return ValidationResult(
                False,
                f"Player {sender} must advertise rwnd > 0 to reopen a zero receive window.",
            )

        min_rwnd = self.min_valid_rwnd(sender, packet.ack)
        if packet.rwnd < min_rwnd:
            return ValidationResult(
                False,
                f"rwnd shrank too much: previous rwnd was {me.last_rwnd_sent}, minimum allowed "
                f"next rwnd is {min_rwnd} (got {packet.rwnd}).",
            )

        # Every turn must carry data. If the peer cannot reply, the advertiser
        # must have room to carry its own follow-up without overrunning the peer.
        if (
            packet.seq + packet.length == window_right_edge
            and self.needs_window_update(sender, packet)
        ):
            return ValidationResult(
                False, "Leave at least one byte for the required window update."
            )

        return ValidationResult(True)

    def apply_packet(self, sender: Side, packet: Packet) -> None:
        """Advance connection state using a validated packet from sender."""
        me = self.endpoints[sender]
        peer_side = other_side(sender)
        peer = self.endpoints[peer_side]

        had_previous_ack = me.highest_seq_end > 0
        is_window_update = self.last_packet_sender == sender

        # Update sender's own send/receive state.
        if me.must_retransmit:
            me.must_retransmit = False
            me.retransmit_seq = None
            me.dup_ack_count = 0

        seg_end = packet.seq + packet.length
        me.next_seq = seg_end
        if seg_end > me.highest_seq_end:
            me.highest_seq_end = seg_end
            me.unacked_segments.append((packet.seq, packet.length))
        me.valid_ack_boundaries.add(seg_end)

        me.last_ack_sent = packet.ack
        me.last_rwnd_sent = packet.rwnd
        me.pending_incoming_segments.clear()
        peer.pending_incoming_segments.append((packet.seq, packet.length))

        # Update peer's ACK tracking and duplicate-ACK counter.
        if packet.ack > peer.snd_una:
            peer.snd_una = packet.ack
            peer.dup_ack_count = 0
            peer.unacked_segments = [
                (s, length)
                for (s, length) in peer.unacked_segments
                if s + length > peer.snd_una
            ]
        elif (
            packet.ack == peer.snd_una
            and peer.snd_una < peer.highest_seq_end
            and had_previous_ack
            and not is_window_update
        ):
            peer.dup_ack_count += 1
            if peer.dup_ack_count == DUP_ACK_THRESHOLD:
                peer.must_retransmit = True
                peer.retransmit_seq = peer.snd_una

        # Update zero-window tracker.
        if packet.rwnd == 0:
            self.zero_window_advertiser = sender
        else:
            self.zero_window_advertiser = None

        self.last_packet_sender = sender
        self.last_packet = packet
