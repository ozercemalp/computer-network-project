"""Turn order, ERROR handling, scoring, and rollback for the TCP game."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

from tcp_game.protocol import Packet, ProtocolState, Side, other_side

EntryKind = Literal["packet", "error_valid", "error_wrong", "resolution", "timeout"]
PendingStage = Literal["awaiting_receiver_response", "awaiting_offender_followup"]


@dataclass
class PendingError:
    """Hidden state for an unaddressed impossible packet until a scenario resolves."""

    offender: Side
    first_bad_entry_id: int
    bad_packet: Packet
    reason: str
    stage: PendingStage = "awaiting_receiver_response"


@dataclass
class TimelineEntry:
    """Single visible event in the game log and timeline graph."""

    entry_id: int
    kind: EntryKind
    sender: Side | None = None
    packet: Packet | None = None
    packet_number: int | None = None
    cancelled: bool = False
    note: str = ""


@dataclass
class TurnOutcome:
    """Structured result returned by GameEngine after each move or timeout."""

    accepted: bool
    event_type: Literal[
        "packet",
        "scenario_1",
        "scenario_2",
        "scenario_3",
        "wrong_error",
        "timeout",
        "rejected",
    ]
    announced: bool = False
    announcement: str = ""
    scores: dict[Side, int] = field(default_factory=lambda: {"A": 0, "B": 0})
    cancelled_entry_ids: list[int] = field(default_factory=list)
    entry: TimelineEntry | None = None
    resolution_entry: TimelineEntry | None = None


class GameEngine:
    """Coordinates protocol validation, silent error tracking, scoring, and rollback."""

    def __init__(self, timeout_seconds: int = 60) -> None:
        self.timeout_seconds = timeout_seconds
        self.protocol = ProtocolState()
        self.scores: dict[Side, int] = {"A": 0, "B": 0}
        self.entries: list[TimelineEntry] = []
        self.pending_error: PendingError | None = None

        # Visible turn / zero-window tracking so hidden impossible packets are never leaked.
        self._visual_last_sender: Side | None = None
        self._visual_zero_window_advertiser: Side | None = None
        self.window_update_sender: Side | None = None
        self._can_declare_error = False
        self._has_started: bool = False
        self._next_entry_id: int = 1
        self._next_packet_number: int = 1

    def reset(self) -> None:
        """Reset the game back to the initial starting state (seq=0, ack=0, rwnd=100, 0-0)."""
        self.protocol = ProtocolState()
        self.scores = {"A": 0, "B": 0}
        self.entries.clear()
        self.pending_error = None
        self._visual_last_sender = None
        self._visual_zero_window_advertiser = None
        self.window_update_sender = None
        self._can_declare_error = False
        self._has_started = False
        self._next_entry_id = 1
        self._next_packet_number = 1

    @property
    def has_started(self) -> bool:
        return self._has_started

    @property
    def visible_zero_window_advertiser(self) -> Side | None:
        return self._visual_zero_window_advertiser

    def current_turn(self) -> Side:
        """Return the side expected to send next from the players' visible perspective."""
        if self.pending_error and self.pending_error.stage == "awaiting_offender_followup":
            return self.pending_error.offender
        if self.window_update_sender is not None:
            return self.window_update_sender
        if self._visual_last_sender is None:
            return "A"
        return other_side(self._visual_last_sender)

    def timeout_penalized_side(self) -> Side:
        """Return which side loses 1 point if the Rule 3 response timer expires now."""
        return self.current_turn()

    def machine_should_wait_for_window(self, advertiser: Side) -> bool:
        """An impossible window must be challenged before the advertiser can continue."""
        return self.window_update_sender == advertiser and self.pending_error is None

    def can_send_packet(self, side: Side) -> bool:
        """Return True if side is allowed by the UI/turn rules to transmit a packet now."""
        if not self._has_started:
            return side == "A"
        if self.pending_error and self.pending_error.stage == "awaiting_offender_followup":
            return side == self.pending_error.offender
        if self.window_update_sender is not None:
            # Advertiser must reopen rwnd > 0; peer may also attempt an illegal send
            # (which the advertiser can catch with ERROR per the instructor's rule).
            return True
        return side == self.current_turn()

    def can_send_error(self, side: Side) -> bool:
        """Return True if side is allowed to declare ERROR now."""
        if not self._can_declare_error:
            return False
        if self.pending_error and self.pending_error.stage == "awaiting_offender_followup":
            return side == self.pending_error.offender
        if self.window_update_sender is not None:
            # Peer may challenge the packet even when no data can be sent.
            # The advertiser just sent the last packet and cannot declare ERROR on itself.
            return side != self.window_update_sender
        return side == self.current_turn()

    def submit_packet(self, sender: Side, packet: Packet) -> TurnOutcome:
        """Process a normal packet from sender."""
        if not self.can_send_packet(sender):
            return TurnOutcome(
                accepted=False,
                event_type="rejected",
                announcement=f"Not Player {sender}'s turn to send a packet.",
                scores=dict(self.scores),
            )

        self._has_started = True
        self._can_declare_error = True
        entry = self._add_entry(
            kind="packet",
            sender=sender,
            packet=packet,
            packet_number=self._next_packet_number,
        )
        self._next_packet_number += 1

        # Case A: An earlier impossible packet is already pending resolution.
        if self.pending_error is not None:
            pending = self.pending_error
            if pending.stage == "awaiting_receiver_response":
                if sender != pending.offender:
                    # Victim missed the error and replied with a normal packet.
                    # Stay silent: offender now gets one turn to send ERROR (Scenario 2)
                    # or continue normally (Scenario 3).
                    pending.stage = "awaiting_offender_followup"
                    self._visual_last_sender = sender
                    self.window_update_sender = None
                    self._visual_zero_window_advertiser = (
                        sender if packet.rwnd == 0 else None
                    )
                    return TurnOutcome(
                        accepted=True,
                        event_type="packet",
                        announced=False,
                        scores=dict(self.scores),
                        entry=entry,
                    )

                # Offender sent a second consecutive packet (e.g., after impossible rwnd=0)
                # without anyone catching the error -> Scenario 3.
                return self._resolve_scenario_3(pending, entry)

            # stage == "awaiting_offender_followup": offender also continued normally -> Scenario 3.
            return self._resolve_scenario_3(pending, entry)

        # Case B: No pending error; silently validate packet against last valid protocol state.
        # Derive the visible turn from the advertised values even for a trap.
        self._visual_last_sender = sender
        self._visual_zero_window_advertiser = sender if packet.rwnd == 0 else None
        self.window_update_sender = (
            sender if self.protocol.needs_window_update(sender, packet) else None
        )
        validation = self.protocol.validate_packet(sender, packet)
        if validation.is_valid:
            self.protocol.apply_packet(sender, packet)
            return TurnOutcome(
                accepted=True,
                event_type="packet",
                announced=False,
                scores=dict(self.scores),
                entry=entry,
            )

        # Impossible packet! Keep protocol state clean (last valid state) and stay silent.
        self.pending_error = PendingError(
            offender=sender,
            first_bad_entry_id=entry.entry_id,
            bad_packet=packet,
            reason=validation.reason,
            stage="awaiting_receiver_response",
        )
        return TurnOutcome(
            accepted=True,
            event_type="packet",
            announced=False,
            scores=dict(self.scores),
            entry=entry,
        )

    def submit_error(self, sender: Side) -> TurnOutcome:
        """Process an ERROR notification from sender."""
        if not self.can_send_error(sender):
            return TurnOutcome(
                accepted=False,
                event_type="rejected",
                announcement=f"Player {sender} cannot send ERROR right now.",
                scores=dict(self.scores),
            )

        # One challenge per packet. After a void ERROR the next move must be data.
        self._can_declare_error = False
        if self.pending_error is None:
            self.scores[sender] -= 1
            entry = self._add_entry(
                kind="error_wrong",
                sender=sender,
                packet_number=self._next_packet_number,
                cancelled=True,
                note=f"Wrong ERROR by Player {sender} (-1 pt); ERROR is void.",
            )
            self._next_packet_number += 1
            announcement = (
                f"Wrong ERROR! No impossible packet was sent. "
                f"Player {sender} loses 1 point (Score A {self.scores['A']} – {self.scores['B']} B). "
                f"The ERROR is void; Player {self.current_turn()} must send a proper packet."
            )
            return TurnOutcome(
                accepted=True,
                event_type="wrong_error",
                announced=True,
                announcement=announcement,
                scores=dict(self.scores),
                entry=entry,
            )

        pending = self.pending_error
        victim = other_side(pending.offender)

        # Scenario 1: Receiver immediately catches offender's impossible packet.
        if pending.stage == "awaiting_receiver_response" and sender == victim:
            self.scores[victim] += 1
            error_entry = self._add_entry(
                kind="error_valid",
                sender=sender,
                packet_number=self._next_packet_number,
                note=f"Caught Player {pending.offender}'s impossible packet (+1 pt to Player {victim}).",
            )
            self._next_packet_number += 1
            cancelled = self._cancel_from(pending.first_bad_entry_id, exclude_id=error_entry.entry_id)
            self._restore_visual_state_after_rollback()
            self.pending_error = None
            announcement = (
                f"Scenario 1: Player {victim} caught Player {pending.offender}'s impossible packet "
                f"({pending.reason.rstrip('.')}). Player {victim} gains 1 point "
                f"(Score A {self.scores['A']} – {self.scores['B']} B). "
                f"Cancelled packets discarded; Player {self.current_turn()} sends again from the last valid state."
            )
            res_entry = self._add_entry(kind="resolution", note=announcement)
            return TurnOutcome(
                accepted=True,
                event_type="scenario_1",
                announced=True,
                announcement=announcement,
                scores=dict(self.scores),
                cancelled_entry_ids=cancelled,
                entry=error_entry,
                resolution_entry=res_entry,
            )

        # Scenario 2: Receiver missed offender's impossible packet, and offender reports ERROR.
        if pending.stage == "awaiting_offender_followup" and sender == pending.offender:
            self.scores[pending.offender] += 1
            error_entry = self._add_entry(
                kind="error_valid",
                sender=sender,
                packet_number=self._next_packet_number,
                note=f"Player {victim} missed the error; Player {pending.offender} reported it (+1 pt).",
            )
            self._next_packet_number += 1
            cancelled = self._cancel_from(pending.first_bad_entry_id, exclude_id=error_entry.entry_id)
            self._restore_visual_state_after_rollback()
            self.pending_error = None
            announcement = (
                f"Scenario 2: Player {victim} missed Player {pending.offender}'s impossible packet "
                f"({pending.reason.rstrip('.')}) and Player {pending.offender} reported it with ERROR! "
                f"Player {pending.offender} gains 1 point "
                f"(Score A {self.scores['A']} – {self.scores['B']} B). "
                f"Cancelled packets discarded; Player {self.current_turn()} sends again from the last valid state."
            )
            res_entry = self._add_entry(kind="resolution", note=announcement)
            return TurnOutcome(
                accepted=True,
                event_type="scenario_2",
                announced=True,
                announcement=announcement,
                scores=dict(self.scores),
                cancelled_entry_ids=cancelled,
                entry=error_entry,
                resolution_entry=res_entry,
            )

        return TurnOutcome(
            accepted=False,
            event_type="rejected",
            announcement=f"Player {sender} cannot send ERROR in this state.",
            scores=dict(self.scores),
        )

    def apply_timeout(self, penalized: Side | None = None) -> TurnOutcome:
        """Apply Rule 3 quick-response penalty (-1 pt to the side that must send)."""
        if not self._has_started:
            return TurnOutcome(
                accepted=False,
                event_type="rejected",
                announcement="Game has not started yet.",
                scores=dict(self.scores),
            )

        target = self.timeout_penalized_side() if penalized is None else penalized
        self.scores[target] -= 1
        if self._visual_zero_window_advertiser == target:
            reason = (
                f"Rule 3 timeout ({self.timeout_seconds}s): Player {target} advertised rwnd=0 "
                f"and did not reopen the receive window in time. "
                f"Player {target} loses 1 point (Score A {self.scores['A']} – {self.scores['B']} B)."
            )
        else:
            reason = (
                f"Rule 3 timeout ({self.timeout_seconds}s): Player {target} did not respond in time. "
                f"Player {target} loses 1 point (Score A {self.scores['A']} – {self.scores['B']} B)."
            )
        entry = self._add_entry(kind="timeout", sender=target, note=reason)
        return TurnOutcome(
            accepted=True,
            event_type="timeout",
            announced=True,
            announcement=reason,
            scores=dict(self.scores),
            entry=entry,
        )

    def _resolve_scenario_3(
        self, pending: PendingError, trigger_entry: TimelineEntry
    ) -> TurnOutcome:
        self.scores["A"] -= 1
        self.scores["B"] -= 1
        cancelled = self._cancel_from(pending.first_bad_entry_id)
        self._restore_visual_state_after_rollback()
        self.pending_error = None
        announcement = (
            f"Scenario 3: Nobody noticed Player {pending.offender}'s impossible packet "
            f"({pending.reason.rstrip('.')}). Both players lose 1 point "
            f"(Score A {self.scores['A']} – {self.scores['B']} B). "
            f"Cancelled packets discarded; Player {self.current_turn()} sends again from the last valid state."
        )
        res_entry = self._add_entry(kind="resolution", note=announcement)
        return TurnOutcome(
            accepted=True,
            event_type="scenario_3",
            announced=True,
            announcement=announcement,
            scores=dict(self.scores),
            cancelled_entry_ids=cancelled,
            entry=trigger_entry,
            resolution_entry=res_entry,
        )

    def _cancel_from(self, first_entry_id: int, exclude_id: int | None = None) -> list[int]:
        cancelled_ids: list[int] = []
        for entry in self.entries:
            if entry.entry_id >= first_entry_id and entry.entry_id != exclude_id:
                if entry.kind == "packet":
                    entry.cancelled = True
                    cancelled_ids.append(entry.entry_id)
        return cancelled_ids

    def _restore_visual_state_after_rollback(self) -> None:
        self._visual_last_sender = self.protocol.last_packet_sender
        self._visual_zero_window_advertiser = self.protocol.zero_window_advertiser
        self._can_declare_error = False
        self.window_update_sender = (
            self._visual_last_sender
            if self.protocol.expected_sender() == self._visual_last_sender else None
        )

    def _add_entry(
        self,
        kind: EntryKind,
        sender: Side | None = None,
        packet: Packet | None = None,
        packet_number: int | None = None,
        cancelled: bool = False,
        note: str = "",
    ) -> TimelineEntry:
        entry = TimelineEntry(
            entry_id=self._next_entry_id,
            kind=kind,
            sender=sender,
            packet=packet,
            packet_number=packet_number,
            cancelled=cancelled,
            note=note,
        )
        self._next_entry_id += 1
        self.entries.append(entry)
        return entry
