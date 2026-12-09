# TCP Game

A turn-based networking game built on a simplified TCP protocol, using Python TCP sockets and a PySide6 (Qt Widgets) desktop interface with a live packet timeline.

Two player instances communicate over a client-server TCP socket connection (Player A listens as the server; Player B connects as the client). Players take turns sending simulated TCP headers (`seq`, `ack`, `rwnd`, `length`) or `ERROR` messages while both programs validate packets in the background, enforce Go-Back-N with fast retransmit after 3 duplicate ACKs, manage flow control (`rwnd`), track scores, and draw the live packet exchange timeline.

## Project structure

| Path | Description |
| --- | --- |
| `tcp_game/protocol.py` | Packet model, validation checks, flow control (`rwnd`), duplicate ACKs, and Go-Back-N state |
| `tcp_game/game.py` | Turn order, silent error tracking, `ERROR` resolution, scoring, response timeout, and rollback |
| `tcp_game/auto_player.py` | Computer opponent move generation, behavior toggles, and headless socket peer |
| `tcp_game/transport.py` | Client-server TCP sockets, JSON-lines message framing, and LAN address helpers |
| `tcp_game/timeline.py` | Live `QPainter` packet timeline widget and PNG export |
| `tcp_game/ui.py` | PySide6 setup dialog, main window, packet inputs, controls, and log |
| `tcp_game/__main__.py` | Command-line entry point (`python -m tcp_game`) |
| `tests/` | Protocol, game scenario, socket, and headless PySide6 UI tests |

## Requirements

- Python 3.10 - 3.14 (Python 3.12 recommended)
- PySide6 (`PySide6-Essentials>=6.7`)

## Setup and Run

### Linux

Using `venv` and `pip` (use `python3.12` if your system default Python does not yet have PySide6 wheels):

```bash
python3.12 -m venv .venv
source .venv/bin/activate
pip install --upgrade pip
pip install -r requirements.txt
python -m tcp_game
```

Or using `uv`:

```bash
uv venv --python 3.12 .venv
source .venv/bin/activate
uv pip install -r requirements.txt
python -m tcp_game
```

If you run into Wayland scaling issues on GNOME, launch under XWayland with:

```bash
QT_QPA_PLATFORM=xcb python -m tcp_game
```

### Windows

Install Python 3.12 from [python.org](https://www.python.org/downloads/windows/) (enable **Add python.exe to PATH**), then open PowerShell or Command Prompt in the project directory.

PowerShell:

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r requirements.txt
python -m tcp_game
```

Command Prompt:

```cmd
py -3.12 -m venv .venv
.venv\Scripts\activate.bat
python -m pip install --upgrade pip
pip install -r requirements.txt
python -m tcp_game
```

On first launch when hosting a server, allow Python through Windows Defender Firewall on private networks if prompted.

## Game Modes

Launch `python -m tcp_game` to open the setup dialog:

- **Auto mode (human vs. machine):** Play as Player A against a computer opponent launched automatically in a separate client process over localhost sockets. Machine options allow toggling deliberate invalid packets and simulated packet loss.
- **Two-player mode (human vs. human):**
  - **Play on This Computer:** Opens both Player A and Player B windows side by side and connects them automatically on `127.0.0.1`.
  - **Host Game:** Binds Player A on `0.0.0.0:<port>` and displays the LAN `<ip>:<port>` address (with a Copy button) to share with Player B.
  - **Join Game:** Connects Player B using the host's address and port (accepts either separate host and port or `host:port` pasted into the address field).

You can also skip the setup dialog via CLI flags:

```bash
# Auto mode (Server + automatic machine client)
python -m tcp_game --mode auto --role server --port 5000

# Auto mode with deliberate invalid packets and simulated loss enabled
python -m tcp_game --mode auto --role server --port 5000 --allow-impossible --allow-pretend-loss

# Two-player mode in two terminals
python -m tcp_game --mode two_player --role server --port 5000
python -m tcp_game --mode two_player --role client --host 127.0.0.1 --port 5000
```

## Protocol Summary

- **Initial state:** Both sides start at `seq = 0`, `ack = 0`, `rwnd = 100`, score `0 - 0`. Player A sends first.
- **Packet constraints:** `length >= 1`, `0 <= rwnd <= 100`, and `rwnd` cannot shrink by more than the bytes received since the previous advertised `rwnd`.
- **Acknowledgments & Go-Back-N:** Cumulative `ack` must stay monotonic and match sent segment boundaries (delayed/reordered arrival before 3 duplicate ACKs is allowed). Fast retransmit triggers immediately after 3 duplicate ACKs, retransmitting outstanding segments in order, one packet per turn.
- **Flow control & `rwnd = 0`:** Transmissions must fit within the peer's advertised window (`seq + length <= peer_ack + peer_rwnd`). After advertising `rwnd = 0`, that side must send a follow-up packet with `rwnd > 0` before the response timer expires; otherwise it loses 1 point. Sending data into a peer's zero window is invalid and catchable with `ERROR`.
- **Error handling & scoring:** Packets are checked silently until an error sequence completes:
  - Receiver catches an invalid packet with `ERROR`: `+1` to receiver.
  - Receiver misses it and the sender reveals it with `ERROR`: `+1` to sender.
  - Neither player notices: `-1` to both players.
  - All invalid/subsequent packets in that sequence are cancelled and state rolls back to the last valid packet.
  - Calling `ERROR` on a valid packet: `-1` to caller, `ERROR` is ignored, and play continues.

## Tests

```bash
# Linux
pip install pytest
QT_QPA_PLATFORM=offscreen pytest -v
```

```powershell
# Windows (PowerShell)
pip install pytest
$env:QT_QPA_PLATFORM = "offscreen"
pytest -v
```
