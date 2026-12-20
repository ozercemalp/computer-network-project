# TCP Game

Turn-based simplified TCP protocol game built with Python, standard TCP sockets (client–server), and a **PySide6 (Qt Widgets)** desktop interface with a live packet timeline graph.

Two player programs communicate over a TCP socket connection (Player A acts as the **Server** listening for a connection; Player B acts as the **Client** connecting to it). Both sides exchange simulated TCP headers (`seq`, `ack`, `rwnd`, `length`) or `ERROR` notifications, validate every packet silently in the background, enforce Go-Back-N with fast retransmit after 3 duplicate ACKs, handle `rwnd = 0` flow control and Rule 3 response timeouts, keep synchronized scores, and render a live packet timeline diagram.

## Quick start

Extract the ZIP and open a terminal in the folder containing `requirements.txt`. With Python 3.12 and a virtual environment active, run

```bash
python -m pip install -r requirements.txt
python -m tcp_game
```

For the Auto demo, choose **Server — Player A**, leave both machine behavior switches off and keep automatic launch on. For two players on one computer, choose **Two-player mode** and **Play on This Computer**. The setup sections below explain how to create a virtual environment.

## Project layout

| Path                        | Role                                                                                                              |
| --------------------------- | ----------------------------------------------------------------------------------------------------------------- |
| `tcp_game/protocol.py`    | Simulated TCP packet fields, validation rules, flow control (`rwnd`), 3 duplicate ACKs, and Go-Back-N state     |
| `tcp_game/game.py`        | Turn order, silent error tracking, Scenarios 1–3 & Wrong `ERROR` scoring, Rule 3 timeout penalty, and rollback |
| `tcp_game/auto_player.py` | Machine player move selection, demo switches, and headless socket peer runner                                     |
| `tcp_game/transport.py`   | Client–server TCP socket endpoints and JSON-lines message framing                                                |
| `tcp_game/host_addresses.py` | Finds local IPv4 addresses and checks Host Game and Join Game inputs                                          |
| `tcp_game/timeline.py`    | Live PySide6 (`QPainter`) packet timeline graph widget and PNG export                                           |
| `tcp_game/ui.py`          | PySide6 Qt Widgets setup dialog, main game window, 4 packet input boxes, controls, and log                        |
| `tcp_game/__main__.py`    | CLI launcher (`python -m tcp_game`)                                                                             |
| `tests/`                  | Automated unit, demo-scenario, live-socket, and PySide6 UI tests                                                  |

## Requirements

- **Python 3.10 – 3.14** (PySide6 6.x provides prebuilt wheels for Python 3.10–3.14; Python 3.12 is recommended)
- **PySide6** (`PySide6-Essentials>=6.7`, or full `PySide6`)

---

## Setup & Run on Linux (Fedora / GNOME)

On Fedora, if your default `python3` is a newer release without PySide6 wheels yet (e.g., Python 3.15), create the virtual environment with `python3.12` (or `uv`).

### Option A: Using `uv` (fastest)

```bash
uv venv --python 3.12 .venv
source .venv/bin/activate
uv pip install -r requirements.txt
```

### Option B: Using standard `venv` and `pip`

```bash
python3.12 -m venv .venv
source .venv/bin/activate
pip install --upgrade pip
pip install -r requirements.txt
```

### Launch the game

```bash
python -m tcp_game
```

> **Fedora / Wayland note:** PySide6 runs natively on GNOME Wayland. If you ever encounter display scaling or window issues on Wayland, you can run with XWayland:
>
> ```bash
> QT_QPA_PLATFORM=xcb python -m tcp_game
> ```

---

## Setup & Run on Windows (10 / 11)

1. Install **Python 3.12** from [python.org](https://www.python.org/downloads/windows/) (check **"Add python.exe to PATH"** during installation).
2. Open **PowerShell** (or **Command Prompt**) in the project folder.

### PowerShell

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r requirements.txt
python -m tcp_game
```

If PowerShell blocks activation, use the virtual environment directly after creating it.

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m tcp_game
```

### Command Prompt (`cmd.exe`)

```cmd
py -3.12 -m venv .venv
.venv\Scripts\activate.bat
python -m pip install --upgrade pip
pip install -r requirements.txt
python -m tcp_game
```

> **Windows Firewall note:** On first launch as Server, Windows Defender Firewall may prompt to allow Python on private networks. For local demos on `127.0.0.1`, loopback connections work immediately even if you only allow private/local access.

---

## How to Run Each Game Mode

### 1. Using the Startup Setup Dialog (recommended)

Run `python -m tcp_game` with no arguments:

- **Auto mode (Human vs. Machine):**

  1. Select **Auto mode (Human vs. Machine)** and **Server — Player A**.
  2. For the **live demo**, leave both machine switches **unchecked** (`Machine may send deliberate impossible packets` and `Machine may pretend packet loss`). For normal play, check either or both.
  3. Keep **Automatically launch machine opponent as a separate socket process** checked and click **Start Game**. This starts Player A's window as the TCP server and automatically launches Player B (the machine) in a separate OS process connecting over localhost TCP sockets.

  - *(To watch both windows side by side in Auto mode, uncheck auto-launch in Window 1 and start a second `python -m tcp_game` selecting Auto mode → Client → "Control this window with the Machine".)*
- **Two-player mode (Human vs. Human):**
  Select **Two-player mode (Human vs. Human)** and choose one of three setup options:

  - **Play on This Computer:** Opens both Player A (Server) and Player B (Client) windows side by side and connects them automatically over localhost TCP sockets.
  - **Host Game** starts Player A on the selected **Host Address** and **Port** (default `5000`). Keep the detected address, pick another one from the dropdown, or type an IPv4 address assigned to this computer. Click **Host Game**, then **Copy** in the game window to copy the address and port for B.
  - **Join Game** connects Player B. Paste A's **Share Address** into **Host Address**, or enter A's IP address or hostname and set **Port** separately.

| Host Address | Who can join |
| --- | --- |
| Detected address or another local IPv4 address | A player who can reach that address. For a LAN game, choose the address on the network both players use. |
| `127.0.0.1` | A second instance on the same computer. |
| `0.0.0.0` | The server listens on all IPv4 interfaces. Give B the suggested **Share Address** or another reachable address on A's computer. |

If only localhost is available, both players must use the same computer. Reopen the dropdown after switching networks to refresh the list. An invalid or unassigned address disables **Host Game** and shows the reason. If another program is using the port, setup reopens so you can choose a different one.

### 2. Direct CLI Launch (fast for live demos)

**Auto mode (Demo preset — machine errors and loss-pretending OFF):**

```bash
python -m tcp_game --mode auto --role server --port 5000
```

**Auto mode (Normal play — machine errors and loss-pretending ON):**

```bash
python -m tcp_game --mode auto --role server --port 5000 --allow-impossible --allow-pretend-loss
```

**Two-player mode (two separate processes):**

```bash
# Terminal 1 — Player A (Server)
python -m tcp_game --mode two_player --role server --port 5000

# Terminal 2 — Player B (Client)
python -m tcp_game --mode two_player --role client --host 127.0.0.1 --port 5000
```

### Useful Demo Controls in the UI

- **4 Packet Fields (`seq`, `ack`, `rwnd`, `length`):** Accept any signed integer (including `0` and negative values such as `rwnd = -100` to test impossible packets). Press `Enter` to move across fields and submit from `length`.
- **Response Timeout (Rule 3):** Defaults to `60 s` and can be adjusted live (e.g., lowered to `10 s` to demonstrate the `rwnd = 0` timeout penalty quickly). Both windows stay synchronized automatically.
- **Machine max packet length** defaults to 10 bytes. Set it in Player A’s Auto setup or pass `--max-packet-length 25` on the server for a 25-byte maximum. Once connected, enter the assigned value under **Game Controls & Settings** and press Enter. The machine stays within the free window, and the setting survives **Reset Game**.
- **Auto Mode Switches:** Can be toggled live from the right panel and sync immediately to the machine peer.
- **Export PNG / Save Log / Reset Game:** Export the full timeline diagram (including headers, cancelled packet markings, scenario banners, and score footer) as a PNG for the report, save the text log, or reset cleanly to `seq=0, ack=0, rwnd=100` (`0 – 0`) between demo cases.

---

## Implemented Protocol & Game Rules Summary

- **Starting state.** Both players start with `seq = 0`, `ack = 0`, `rwnd = 100` and zero points. We apply the same window rule from the first packet onward. A has received no data, so A can advertise 100 or more and send 1–100 bytes.
- **Receive window and data length.** Each player advertises how much data they can receive. A window may grow, but it can shrink by at most the number of bytes received and must stay nonnegative. For example, A can open with `(0, 0, 200, 10)`. B can then send up to 200 bytes. A's first payload still has to fit in B's initial 100-byte window.
- **Sequence & ACK rules:** Monotonic cumulative `ack` aligned to real sent segment boundaries (allowing delayed/reordered arrival before 3 duplicate ACKs); `seq` must advance contiguously (`seq == next_seq`) except when retransmitting immediately after 3 duplicate ACKs.
- **3 duplicate ACKs & Go-Back-N:** Count ACKs actually sent, including when the first ACK is zero. On the fourth matching ACK the sender goes back to the first missing byte. Each turn can replay at most one original segment. ACKs can advance only as far as the replay has reached.
- **Flow control & `rwnd = 0`:** Sender must respect the peer's advertised window (`seq + length <= peer_ack + peer_rwnd`). When a side advertises `rwnd = 0`, the peer must wait and the `rwnd = 0` advertiser must send a consecutive reopening packet with `rwnd > 0`; if the advertiser times out, the advertiser loses 1 point; if the peer sends anyway, that packet is impossible and catchable with `ERROR`.
- **Silent validation, `ERROR`, and rollback (Rule 2):** Invalid packets are checked silently in the background until Scenario 1 (`+1` catcher), Scenario 2 (`+1` offender), or Scenario 3 (`-1` both) resolves, at which point all packets from the impossible packet onward are cancelled and state rolls back to the last valid state. Wrong `ERROR` costs `-1` to its sender, is void, and the game continues.

Two details matter during the demo.

- If all the advertised space is already in use and no retransmission fits, the advertiser takes another turn to update the ACK or window. Since the game requires at least one byte per packet, we treat a move that would leave **neither** player room to send as impossible. For example, after A sends 100 bytes, B can advertise zero and send 99 bytes, leaving one byte for B's reopening packet.
- Player A orders the moves over TCP. Player B applies its move when the server sends it back. Reset starts a new round, so an old reply cannot enter the new timeline. In Auto mode, allow the machine to check a full window before entering the follow-up.

---

## Running the Tests

Install `pytest` into the virtual environment and run the test suite:

```bash
# Linux
uv pip install pytest   # or: pip install pytest
QT_QPA_PLATFORM=offscreen pytest -v
```

```powershell
# Windows (PowerShell)
pip install pytest
$env:QT_QPA_PLATFORM="offscreen"; pytest -v
```
