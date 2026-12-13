# TCP Game Test Suite

The suite covers cases 1–5 in both modes and case 6 in two-player mode. In the Auto demo both machine switches are off. The machine always catches a human error, so the missed-error case applies only to two human players.

## Running the Tests

### Linux (Fedora / GNOME)

Using the project virtual environment (`.venv`):

```bash
# Run the complete suite (headless Qt offscreen platform)
QT_QPA_PLATFORM=offscreen .venv/bin/pytest -v

# Run individual test modules
QT_QPA_PLATFORM=offscreen .venv/bin/python -m pytest -v tests/test_demo_*gui.py
QT_QPA_PLATFORM=offscreen .venv/bin/pytest -v tests/test_protocol_and_examples.py
QT_QPA_PLATFORM=offscreen .venv/bin/pytest -v tests/test_game_scenarios.py
QT_QPA_PLATFORM=offscreen .venv/bin/pytest -v tests/test_transport_and_ui.py
```

If `.venv` is activated (`source .venv/bin/activate`), replace `.venv/bin/pytest` with `pytest`.

### Windows (PowerShell)

```powershell
# With .venv activated (.\.venv\Scripts\Activate.ps1)
$env:QT_QPA_PLATFORM = "offscreen"
pytest -v
```

### Windows (Command Prompt)

```cmd
.venv\Scripts\activate.bat
set QT_QPA_PLATFORM=offscreen
pytest -v
```

## What Each File Tests

| File | Scope |
| --- | --- |
| `tests/test_demo_two_player_gui.py` | Starts the regular GUI from the entry point, selects Play on This Computer, runs all six cases with unequal segment sizes, and compares turns, scores and rendered timelines. Also crosses client replies with a reset, timeout or zero-window update. |
| `tests/test_demo_auto_gui.py` | Starts the machine process from a GUI configuration. Checks replay, premature ACKs, full and zero windows, the real adjustable timer, rapid follow-ups, reset during a reply and binding a specific interface. |
| `tests/test_host_*.py` | Host and Join address validation, interface changes, occupied ports, incorrect targets, recovery and local TCP connections. A second physical computer is outside the automated suite. |
| `tests/test_protocol_and_examples.py` | Slide 6 normal exchange, Slide 11 Scenario 1 + rollback, Slide 16 full 15-packet 3-dup-ACK & Go-Back-N trace, retransmit timing bounds (not earlier / not later), Packet #1 loss & repeated loss of retransmit, exhaustive field boundaries (`seq`, `ack`, `rwnd`, `length`, turn order), small `rwnd` with unacked bytes in flight, both lecture variants of delayed/reordered ACK advancement, and `rwnd = 0` rules. |
| `tests/test_game_scenarios.py` | Two-player Cases 5 & 6 (Wrong `ERROR`, Scenarios 1–3, swapped A/B roles, impossible `rwnd = 0`), Auto mode Cases 1–5 (demo switches OFF), both Auto switches ON/OFF deterministically (seeded RNG), and engine reset. |
| `tests/test_transport_and_ui.py` | Real localhost TCP socket Auto-mode Cases 1–5 + live config switch toggles + Scenario 2 follow-up + disconnect cleanup + unreachable-port handling + LAN IPv4 / `host:port` parsing; offscreen PySide6 two-window tests for Slide 16 (Cases 1–3), Flow control / `rwnd = 0` / server-authoritative timeout (Case 4), `ERROR` & missed errors (Cases 5–6), Reset, timeline PNG export, disconnect cleanup, Auto-mode peer subprocess launch & teardown, and GUI `Play on This Computer` / `Host Game` / `Join Game` setup flows. |

## Requirements and test assumptions

The revised project handout governs requirements, behavior and grading. Section 6 awards 10 points per applicable case, totaling 50 in Auto mode and 60 in two-player mode. The packet timeline is mandatory.

- **Opening packet.** We treat 100 as each player's initial receive window and apply Rule 1 to every packet. A has received zero bytes, so the first window can stay at 100 or grow. With `seq = 0`, `ack = 0` and a length of 10, B gains one point for challenging 99 and loses one for challenging 200. The same rules apply after cancellation or reset.
- **Independent windows.** A can advertise 200 while sending only 1–100 bytes in the opening packet. If B replies with 10 bytes and A accepts them, the next window A advertises must be at least 190. A retransmission at sequence zero is still part of the current exchange.
- **Zero window.** Rule 3 leaves the choice of who must respond to the implementation. We give the next turn to the player who advertised zero because only that player can reopen the window. A timeout costs that player one point. If the peer sends data first, the advertiser can earn a point with `ERROR`.
- **Delayed or reordered packets.** We allow a delayed packet to arrive before the third duplicate ACK. The receiver can then acknowledge the newly contiguous data. An advancing ACK resets the duplicate count.
- **First packet loss:** Four matching ACK values must be received. B's first transmitted ACK 0 establishes the baseline. A's initial internal state contributes no transmitted ACK. A consecutive window update does not report a new loss.
- **Exhausted windows:** The handout requires positive data lengths. Our game therefore reserves room for one byte if the sender must issue a consecutive window update. A positive advertised window can also be full because of outstanding data. A due retransmission takes priority if it fits.
- **Rule 2 scoring for Scenarios 1 & 2:** Following the instructor's Slide 10 recap and Slide 12 / Handout §3 table, Scenario 1 (`+1` catcher) and Scenario 2 (`+1` offender) award `+1` only (not `-1` to the other side); Scenario 3 deducts `-1` from both sides.
- **Interface and timeline.** Sections 2–4 require text input and a visual timeline. The PySide6 tests verify four text fields, `Send ERROR`, turn labels, scores and the graph in both windows.
