"""Turn-based simplified TCP protocol game package."""

from tcp_game.auto_player import AutoAction, AutoPlayer, AutoSettings, HeadlessAutoPeer
from tcp_game.game import GameEngine, PendingError, TimelineEntry, TurnOutcome
from tcp_game.protocol import (
    DUP_ACK_THRESHOLD,
    INITIAL_ACK,
    INITIAL_RWND,
    INITIAL_SEQ,
    MAX_RWND,
    MIN_LENGTH,
    Packet,
    ProtocolState,
    Side,
    ValidationResult,
    other_side,
)

__all__ = [
    "AutoAction",
    "AutoPlayer",
    "AutoSettings",
    "DUP_ACK_THRESHOLD",
    "GameEngine",
    "HeadlessAutoPeer",
    "INITIAL_ACK",
    "INITIAL_RWND",
    "INITIAL_SEQ",
    "MAX_RWND",
    "MIN_LENGTH",
    "Packet",
    "PendingError",
    "ProtocolState",
    "Side",
    "TimelineEntry",
    "TurnOutcome",
    "ValidationResult",
    "other_side",
]
