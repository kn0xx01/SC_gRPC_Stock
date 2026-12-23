# VelocityOne Flightstick — Star Citizen gRPC Dual-Motor Suite (Stock Firmware)

Self-contained Windows package for **stock Turtle Beach VelocityOne Flightstick firmware (1.1.6)** over **wired USB HID** (`VID 0x10F5 / PID 0x7055`, **PC Mode**).

- **Zero firmware flashing required** — communicates directly via `hidapi.dll` using stock Output Report ID 3 command `0x21` (Motor 1 Base `0..250`, Motor 2 Grip `0..254`).
- **Zero third-party Python packages required** — uses only Python 3 standard library (`tkinter`, `ctypes`, `socket`, `json`) + the bundled `hidapi.dll`.
- **No FlightStick Studio Gateway required** — both apps connect directly to the Flightstick USB HID interface in shared mode (Star Citizen / DirectInput continue reading axes & buttons normally).
- **Safe by design** — never sends command `0x07` (OTA erase) and never sends custom-firmware LED/OLED/profile packets (`0x23`–`0x26`).

---

## Requirements

1. **Windows** with **Python 3.10+** installed (with `tkinter`, included in the standard python.org Windows installer).
2. **Turtle Beach VelocityOne Flightstick** connected directly via USB-C and set to **PC Mode** in the stick's FMD menu.
3. For live telemetry in Star Citizen: enable **Game Telemetry** in Star Citizen settings (default `127.0.0.1:2942`) and enter your telemetry **Passphrase** in the bridge toolbar if configured.

---

## Quick Launchers

| File | Purpose |
| :--- | :--- |
| **`start_sc_bridge.bat`** | Launches **Star Citizen gRPC Dual-Motor Bridge** (`sc_grpc_bridge.py`) with live telemetry, Auto/Manual ship profiles, Mock SC Server (`:2943`), gain sliders, and SC Keybinds inspector. |
| **`start_motor_editor.bat`** | Launches **Dual-Motor Haptics Editor** (`motor_editor.py`) to edit the 22 research synth patterns, macro/graph curves, Ship Style × Size profiles, 15-event test sequence, and Star Citizen event bindings. |
| **`test_motors_stock.bat`** | Runs `test_rumble_pc.py` in a console window to verify Base (M1) and Grip (M2) motors directly on stock firmware. |

> **Tip:** Both GUI launchers hide the console window automatically. Pass `--console` (e.g. `python sc_grpc_bridge.py --console`) if you want console output while troubleshooting.

---

## Motor Engines Included

You can switch between both motor engines in `sc_grpc_bridge.py` using the toolbar button (**Engine: Synth + Profiles** / **Engine: Curve Profiles (v2)**):

1. **Synth + Ship Profiles (Default)** — Driven by `motor_sequences.json` + `sc_motor_bindings.json` (edited directly in `motor_editor.py`):
   - **7 Ship Style × Size Profiles:** `Golem OX (Light Cargo)`, `MISC Fortune (Light Industrial)`, `Drake Cutter (Light Overall)`, `Light Combat`, `Light Military`, `Medium Balanced`, `Large Cargo`, plus any custom profiles you save.
   - **Auto-detects your Star Citizen ship** (or switch to Manual Override in the bridge or Motor Editor).
   - **22 Research DSP Synth Patterns** + legacy macro patterns, transient ducking, smart G-force ranges (threshold + hysteresis + onset delay), and 55% Grip comfort cap.
2. **Curve Profiles (v2)** — Driven by `profiles/motor_profiles.json` + `profiles/sc_rules.json` via `sc_core.RuleEngine`:
   - Evaluates curve-based dual-motor profiles (`m1_points` / `m2_points`) against Star Citizen telemetry rules.

After editing patterns or bindings in `motor_editor.py`, click **Reload Profiles** in `sc_grpc_bridge.py`.

---

## Stock Firmware Motor Safeguards (`flightstick_hid.py`)

- **ERM breakaway floor:** Maps active levels cleanly above breakaway friction (`135..250` on Base M1, `135..254` on Grip M2).
- **Motor 2 UART5 rate limit & nudge-stop:** Rate-limits Grip M2 level changes to ~75 ms and performs a `0 → 1 → 0` stop nudge so a dropped internal `0xC1` frame can never leave the grip motor spinning.
- **Stock 2.5 s watchdog recovery:** Re-sends held levels every ~45 ms (without delaying real M2 level changes) so continuous effects recover seamlessly before the ERM spins down.

---

## Included Files

```text
SC_gRPC_Stock/
├── start_sc_bridge.bat          # Launch SC gRPC Bridge (no console)
├── start_motor_editor.bat       # Launch Dual-Motor Haptics Editor (no console)
├── test_motors_stock.bat        # Hardware motor check (CLI)
├── sc_grpc_bridge.py            # Star Citizen gRPC Telemetry -> Dual-Motor Bridge
├── motor_editor.py              # Dual-Motor Haptics Editor & SC Event Binder
├── motor_sequences.py           # Dual-Motor DSP synth engine & library loader
├── motor_sequences.json         # Saved motor patterns & 7 Ship Style x Size profiles
├── sc_motor_bindings.json       # SC event bindings, G-force ranges & comfort rules
├── sc_bridge_settings.json      # Bridge endpoint, gains & engine mode settings
├── flightstick_hid.py           # Stock-firmware USB HID driver (Report 1 + Report 3 0x21)
├── hidapi.dll                   # Native Windows HIDAPI library
├── test_rumble_pc.py            # Stock 1.1.6 CLI motor test tool
├── profiles/
│   ├── motor_profiles.json      # Studio v2 curve-based dual-motor profiles
│   └── sc_rules.json            # Motor-only telemetry rules for v2 engine
├── sc_core/                     # Pure-Python v2 motor model, catalog & rule engine
└── sdk_schema/
    └── sc_telemetry_catalog.json
```
