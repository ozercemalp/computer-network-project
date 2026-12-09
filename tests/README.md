# Tests

Pytest suite covering packet validation, game rules, computer opponent logic, client-server TCP sockets, and headless PySide6 UI flows.

## Running

### Linux

```bash
QT_QPA_PLATFORM=offscreen pytest -v
```

Run a single test module:

```bash
QT_QPA_PLATFORM=offscreen pytest -v tests/test_protocol_and_examples.py
QT_QPA_PLATFORM=offscreen pytest -v tests/test_game_scenarios.py
QT_QPA_PLATFORM=offscreen pytest -v tests/test_transport_and_ui.py
```

### Windows (PowerShell)

```powershell
$env:QT_QPA_PLATFORM = "offscreen"
pytest -v
```

### Windows (Command Prompt)

```cmd
set QT_QPA_PLATFORM=offscreen
pytest -v
```

## Modules

- `tests/test_protocol_and_examples.py` - Sequence/ACK validation, field boundaries, duplicate ACKs, Go-Back-N retransmission, delayed/reordered ACK advancement, and `rwnd` / zero-window rules.
- `tests/test_game_scenarios.py` - Two-player and Auto mode scoring, `ERROR` and missed-error rollback, timeout penalties, reset, and Auto mode behavior switches.
- `tests/test_transport_and_ui.py` - Localhost TCP socket integration, disconnect cleanup, LAN address parsing, and offscreen PySide6 UI tests (packet input, `ERROR`, turn indicators, timeline sync, PNG export, and setup dialog flows).
