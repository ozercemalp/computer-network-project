"""Command-line entry point for launching the TCP Game GUI or headless Auto peer."""

from __future__ import annotations

import argparse
import sys

from tcp_game.auto_player import MAX_LENGTH_SETTING, AutoSettings, HeadlessAutoPeer
from tcp_game.protocol import MIN_LENGTH


def _packet_length(value: str) -> int:
    length = int(value)
    if not MIN_LENGTH <= length <= MAX_LENGTH_SETTING:
        raise argparse.ArgumentTypeError(f"expected {MIN_LENGTH} to {MAX_LENGTH_SETTING} bytes")
    return length


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m tcp_game",
        description="Turn-based TCP Game (PySide6 desktop UI + client-server sockets).",
    )
    parser.add_argument(
        "--role",
        choices=("server", "client"),
        help="Network role: server (Player A, listens) or client (Player B, connects).",
    )
    parser.add_argument(
        "--mode",
        choices=("auto", "two_player"),
        default="auto",
        help="Game mode (default: auto).",
    )
    parser.add_argument(
        "--control",
        choices=("human", "auto"),
        default=None,
        help="Whether this process is controlled by a human or by the machine.",
    )
    parser.add_argument(
        "--host",
        default="127.0.0.1",
        help="Bind address for server or target host for client (default: 127.0.0.1).",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=5000,
        help="TCP port (default: 5000).",
    )
    parser.add_argument(
        "--timeout",
        type=int,
        default=60,
        help="Rule 3 quick-response timeout in seconds (default: 60).",
    )
    parser.add_argument(
        "--max-packet-length",
        type=_packet_length,
        default=AutoSettings.default_chunk_size,
        metavar="BYTES",
        help="Maximum machine packet length in Auto mode (set on the server, default: %(default)s bytes).",
    )
    parser.add_argument(
        "--allow-impossible",
        action="store_true",
        help="Allow the machine in Auto mode to send deliberate impossible packets.",
    )
    parser.add_argument(
        "--allow-pretend-loss",
        action="store_true",
        help="Allow the machine in Auto mode to pretend packet loss.",
    )
    parser.add_argument(
        "--no-spawn-peer",
        action="store_true",
        help="Do not auto-spawn the machine client when starting Server in Auto mode.",
    )
    parser.add_argument(
        "--headless",
        action="store_true",
        help="Run a machine-controlled Auto peer without opening a Qt window.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.headless:
        role = args.role or "client"
        peer = HeadlessAutoPeer(
            role=role,
            host=args.host,
            port=args.port,
            settings=AutoSettings(
                allow_impossible_packets=args.allow_impossible,
                allow_pretend_loss=args.allow_pretend_loss,
                default_chunk_size=args.max_packet_length,
            ),
            timeout_seconds=args.timeout,
        )
        try:
            peer.run()
        except KeyboardInterrupt:
            peer.stop()
        return 0

    from tcp_game.ui import SessionConfig, launch_gui

    if args.role is None:
        config = SessionConfig(
            mode=args.mode,
            host=args.host,
            port=args.port,
            timeout_seconds=args.timeout,
            max_packet_length=args.max_packet_length,
            allow_impossible=args.allow_impossible,
            allow_pretend_loss=args.allow_pretend_loss,
            spawn_auto_peer=not args.no_spawn_peer,
        )
        return launch_gui(initial_config=config, show_dialog=True)

    control = args.control or "human"
    if args.mode == "two_player":
        control = "human"
    spawn_peer = (
        args.mode == "auto"
        and args.role == "server"
        and control == "human"
        and not args.no_spawn_peer
    )
    config = SessionConfig(
        mode=args.mode,
        role=args.role,
        control=control,
        host=args.host,
        port=args.port,
        timeout_seconds=args.timeout,
        max_packet_length=args.max_packet_length,
        allow_impossible=args.allow_impossible,
        allow_pretend_loss=args.allow_pretend_loss,
        spawn_auto_peer=spawn_peer,
    )
    return launch_gui(initial_config=config, show_dialog=False)


if __name__ == "__main__":
    sys.exit(main())
