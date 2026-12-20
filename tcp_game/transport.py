"""Client-server TCP socket transport and JSON-lines message framing."""

from __future__ import annotations

import json
import socket
import threading
import time
from typing import Any, Callable, Literal

from tcp_game.protocol import Packet, Side

Role = Literal["server", "client"]
MessageHandler = Callable[[dict[str, Any]], None]
StatusHandler = Callable[[str], None]


def detect_lan_ipv4() -> str:
    """Return this machine's best local LAN IPv4 address, or 127.0.0.1 if unavailable."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.connect(("10.255.255.255", 1))
            candidate = str(probe.getsockname()[0])
            if candidate and not candidate.startswith("127.") and candidate != "0.0.0.0":
                return candidate
    except OSError:
        pass

    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            candidate = str(info[4][0])
            if (
                candidate
                and not candidate.startswith("127.")
                and not candidate.startswith("169.254.")
                and candidate != "0.0.0.0"
            ):
                return candidate
    except OSError:
        pass

    return "127.0.0.1"


def parse_host_and_port(raw_host: str, default_port: int) -> tuple[str, int]:
    """Parse 'host' or 'host:port' into (host, port)."""
    text = raw_host.strip()
    if ":" in text and text.count(":") == 1:
        host_part, port_part = text.rsplit(":", 1)
        if port_part.isascii() and port_part.isdecimal() and len(port_part) <= 5:
            port_num = int(port_part)
            if 1 <= port_num <= 65535:
                return host_part.strip(), port_num
    return text, default_port


def encode_message(message: dict[str, Any]) -> bytes:
    """Serialize a protocol message as a single UTF-8 JSON line."""
    return (json.dumps(message, separators=(",", ":")) + "\n").encode("utf-8")


def decode_message(raw_line: bytes) -> dict[str, Any]:
    """Parse one UTF-8 JSON line into a message dictionary."""
    data = json.loads(raw_line.decode("utf-8"))
    if not isinstance(data, dict) or "type" not in data:
        raise ValueError("Invalid message: expected JSON object with 'type' field.")
    return data


def make_hello_message(
    mode: str,
    timeout_seconds: int,
    allow_impossible: bool = False,
    allow_pretend_loss: bool = False,
    max_packet_length: int | None = None,
) -> dict[str, Any]:
    settings = make_config_message(
        timeout_seconds, allow_impossible, allow_pretend_loss, max_packet_length
    )
    return {**settings, "type": "hello", "mode": mode}


def make_packet_message(sender: Side, packet: Packet) -> dict[str, Any]:
    return {
        "type": "packet",
        "sender": sender,
        **packet.to_dict(),
    }


def make_error_message(sender: Side) -> dict[str, Any]:
    return {
        "type": "error",
        "sender": sender,
    }


def make_timeout_message(penalized: Side) -> dict[str, Any]:
    return {
        "type": "timeout",
        "penalized": penalized,
    }


def make_config_message(
    timeout_seconds: int,
    allow_impossible: bool,
    allow_pretend_loss: bool,
    max_packet_length: int | None = None,
) -> dict[str, Any]:
    message = {
        "type": "config",
        "timeout_seconds": int(timeout_seconds),
        "allow_impossible": bool(allow_impossible),
        "allow_pretend_loss": bool(allow_pretend_loss),
    }
    if max_packet_length is not None:
        message["max_packet_length"] = int(max_packet_length)
    return message


def make_reset_message() -> dict[str, Any]:
    return {"type": "reset"}


def make_bye_message() -> dict[str, Any]:
    return {"type": "bye"}


class SocketTransport:
    """Handles one client or server TCP socket endpoint with background reading."""

    def __init__(
        self,
        role: Role,
        host: str = "127.0.0.1",
        port: int = 5000,
        on_message: MessageHandler | None = None,
        on_connected: Callable[[tuple[str, int]], None] | None = None,
        on_disconnected: StatusHandler | None = None,
        on_error: StatusHandler | None = None,
        connect_timeout: float = 5.0,
    ) -> None:
        self.role = role
        self.host = host
        self.port = port
        self.on_message = on_message
        self.on_connected = on_connected
        self.on_disconnected = on_disconnected
        self.on_error = on_error
        self.connect_timeout = connect_timeout

        self._listen_sock: socket.socket | None = None
        self._conn_sock: socket.socket | None = None
        self._send_lock = threading.Lock()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._bound_port: int = port
        # Accessed by the game event loop only, never by the socket reader.
        self.round_id = 0
        self.awaiting_echo = False
        self.ordered = True

    def send_hello(self, **settings: Any) -> None:
        """A round number tells the client that this server orders moves."""
        self.send({**make_hello_message(**settings), "round": self.round_id})

    def request_move(self, message: dict[str, Any]) -> bool:
        """Return True if the client must wait for the server to commit this move."""
        if self.role != "client" or not self.ordered:
            return False
        if not self.awaiting_echo:
            self.awaiting_echo = self.send({**message, "round": self.round_id})
        return True

    def reset_round(self) -> None:
        """Start a new game without closing the socket."""
        self.round_id += 1
        self.send({**make_reset_message(), "round": self.round_id})

    def confirm_wait(self) -> None:
        """Release the human's next input once the machine has checked a full window."""
        if self.ordered:
            self.send({"type": "wait", "round": self.round_id})

    def accept_message(self, message: dict[str, Any]) -> bool:
        """Order client moves alongside local events on the server's game thread.

        B only applies its move when the echo arrives. TCP then gives both
        engines the same order, even when a timeout or window update crosses it.
        A reset supersedes all outstanding requests from the previous round.
        """
        kind = message["type"]
        if self.role == "client":
            if kind == "hello":
                self.ordered = "round" in message
            if kind in ("hello", "reset"):
                self.round_id = message.get("round", 0)
                self.awaiting_echo = False
            elif message.get("sender") == "B":
                self.awaiting_echo = False
        elif "round" in message:
            if message["round"] != self.round_id:
                return False
            if kind == "reset":
                self.reset_round()
            elif kind in ("packet", "error"):
                self.send(message)
        return True

    @property
    def bound_port(self) -> int:
        return self._bound_port

    @property
    def is_connected(self) -> bool:
        return self._conn_sock is not None and not self._stop_event.is_set()

    def start(self) -> None:
        """Start listening (server) or connecting (client) on a background thread."""
        if self.role == "server":
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            try:
                # Windows SO_REUSEADDR can let a second game take an active port.
                if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
                    sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
                else:
                    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                sock.bind((self.host, self.port))
                sock.listen(1)
                sock.settimeout(0.5)
                self._bound_port = int(sock.getsockname()[1])
            except Exception:
                sock.close()
                raise
            self._listen_sock = sock

        self._thread = threading.Thread(
            target=self._run,
            name=f"tcp-game-{self.role}",
            daemon=True,
        )
        self._thread.start()

    def send(self, message: dict[str, Any]) -> bool:
        """Send a JSON-line message to the connected peer."""
        payload = encode_message(message)
        with self._send_lock:
            sock = self._conn_sock
            if sock is None:
                return False
            try:
                sock.sendall(payload)
                return True
            except OSError as exc:
                self._emit_error(f"Send failed: {exc}")
                return False

    def _close_sockets(self) -> None:
        with self._send_lock:
            if self._conn_sock is not None:
                try:
                    self._conn_sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
                try:
                    self._conn_sock.close()
                except OSError:
                    pass
                self._conn_sock = None
        if self._listen_sock is not None:
            try:
                self._listen_sock.close()
            except OSError:
                pass
            self._listen_sock = None

    def close(self) -> None:
        """Close sockets and stop the background reader thread."""
        self._stop_event.set()
        self._close_sockets()
        if self._thread is not None and self._thread is not threading.current_thread():
            self._thread.join(timeout=2.0)

    def _run(self) -> None:
        try:
            if self.role == "server":
                peer_addr = self._accept_client()
            else:
                peer_addr = self._connect_to_server()
            if peer_addr is None or self._stop_event.is_set():
                return
            if self.on_connected:
                self.on_connected(peer_addr)
            self._read_loop()
        except OSError as exc:
            if not self._stop_event.is_set():
                self._emit_error(str(exc))
        finally:
            self._close_sockets()
            if not self._stop_event.is_set() and self.on_disconnected:
                self.on_disconnected("Peer disconnected.")

    def _accept_client(self) -> tuple[str, int] | None:
        listener = self._listen_sock
        if listener is None:
            return None
        while not self._stop_event.is_set():
            try:
                conn, addr = listener.accept()
                conn.settimeout(0.5)
                with self._send_lock:
                    self._conn_sock = conn
                return (str(addr[0]), int(addr[1]))
            except socket.timeout:
                continue
            except OSError:
                if self._stop_event.is_set():
                    return None
                raise
        return None

    def _connect_to_server(self) -> tuple[str, int] | None:
        deadline = time.monotonic() + self.connect_timeout
        last_exc: OSError | None = None
        while not self._stop_event.is_set():
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            sock.settimeout(2.0)
            try:
                sock.connect((self.host, self.port))
                sock.settimeout(0.5)
                with self._send_lock:
                    self._conn_sock = sock
                return (self.host, self.port)
            except ConnectionRefusedError as exc:
                sock.close()
                last_exc = exc
                if time.monotonic() >= deadline:
                    raise
                time.sleep(0.15)
            except (OSError, UnicodeError) as exc:
                sock.close()
                if isinstance(exc, UnicodeError):
                    raise OSError("Invalid server hostname.") from exc
                raise
        if last_exc is not None:
            raise last_exc
        return None

    def _read_loop(self) -> None:
        buffer = b""
        while not self._stop_event.is_set():
            sock = self._conn_sock
            if sock is None:
                return
            try:
                chunk = sock.recv(4096)
            except socket.timeout:
                continue
            except OSError:
                return
            if not chunk:
                return
            buffer += chunk
            while b"\n" in buffer:
                line, buffer = buffer.split(b"\n", 1)
                if not line.strip():
                    continue
                try:
                    msg = decode_message(line)
                except (UnicodeDecodeError, ValueError, json.JSONDecodeError) as exc:
                    self._emit_error(f"Malformed message from peer: {exc}")
                    continue
                if self.on_message:
                    self.on_message(msg)

    def _emit_error(self, detail: str) -> None:
        if self.on_error:
            self.on_error(detail)
