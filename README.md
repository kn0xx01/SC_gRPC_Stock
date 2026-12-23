# SC_gRPC_Stock — VelocityOne Flightstick Dual-Motor Haptics for Star Citizen

> **Unofficial, stock-firmware dual-motor haptics bridge and pattern editor for the Turtle Beach VelocityOne Flightstick (`VID 0x10F5 / PID 0x7055`, PC Mode) with Star Citizen gRPC telemetry.**

---

## What It Is

`SC_gRPC_Stock` is a self-contained Windows desktop suite that brings **live, telemetry-driven dual-motor rumble feedback** from **Star Citizen** to the **Turtle Beach VelocityOne Flightstick** running **unmodified stock firmware (1.1.6)**.

It includes:
- **`sc_grpc_bridge.py` (SC gRPC Bridge):** Connects to Star Citizen's local gRPC telemetry stream, decodes flight/combat/ship/actor events, and drives both vibration motors (Base M1 + Grip M2) in real time. Includes a built-in **Mock SC Server (`:2943`)** so you can test every event without launching the game.
- **`motor_editor.py` (Dual-Motor Haptics Editor):** A visual editor to design, preview, and test haptic waveforms, 22 research-based dual-motor DSP synth patterns, Ship Style × Size profiles, and Star Citizen event bindings (including smart G-force ranges, hysteresis, onset delay, transient ducking, and grip comfort capping).
- **`test_rumble_pc.py` (CLI Motor Check):** A quick command-line tool to verify both motors respond on stock firmware before using the bridge.

### Key Highlights
- **Zero firmware flashing** — runs entirely on stock VelocityOne Flightstick firmware (`1.1.6`, PC Mode).
- **Zero third-party Python packages** — uses only the Python 3 standard library (`tkinter`, `ctypes`, `socket`, `struct`, `json`) plus the bundled `hidapi.dll`.
- **Standalone** — no background gateway service or external daemon required.
- **Non-blocking shared HID access** — Star Citizen and DirectInput continue reading axes, hats, and buttons normally while haptics run.
- **Motor-only stock scope** — targets Base Motor 1 and Grip Motor 2 exclusively (custom-firmware RGB LED, OLED, and profile-write extensions are intentionally excluded).

---

## How It Works

```text
Star Citizen (or built-in Mock Server :2943)
   │  plaintext HTTP/2 + protobuf gRPC
   │  /sc.game.telemetry.v1.GameTelemetryService/TelemetryStream
   ▼
sc_grpc_bridge.py  (pure-Python HTTP/2 + protobuf decoder)
   │  decoded vehicle, flight, weapons, FFB, annunciator & actor state
   ▼
Dual-Motor Engine (switchable live in the bridge)
   ├── Synth + Ship Profiles  (motor_sequences.json + sc_motor_bindings.json)
   └── Curve Profiles v2      (profiles/motor_profiles.json + profiles/sc_rules.json)
   │  normalized (M1 Base, M2 Grip) levels in 0.0..1.0
   ▼
flightstick_hid.py  (RumbleRouter + stock-firmware safeguards)
   │  ERM breakaway mapping, M2 75 ms change limit, 0->1->0 stop nudge,
   │  45 ms watchdog keep-alive
   ▼
hidapi.dll  →  USB HID Interface 0 (VID 0x10F5 / PID 0x7055, PC Mode)
   Output Report ID 3 (41 bytes):
     [0x03, 0x21, 0x01, level, 0x00...]  →  Motor 1 (Base, large ERM, 0..250)
     [0x03, 0x21, 0x02, level, 0x00...]  →  Motor 2 (Grip, small ERM, 0..254)
```

### 1. Telemetry Ingestion (Zero Dependencies)
- `sc_grpc_bridge.py` implements a lightweight **plaintext HTTP/2 server-streaming gRPC client** using standard Python sockets and a minimal embedded protobuf schema matching Star Citizen's `TelemetryStreamResponse`.
- It supports optional Bearer passphrase authentication (`authorization: Bearer <passphrase>`) and automatically waits/reconnects while `StarCitizen.exe` is closed or restarting.
- A built-in **Mock SC Server** (`127.0.0.1:2943`) streams real HTTP/2 + protobuf frames for events like gunfire, shield/hull hits, boost, stick shaker, landing gear, touchdown/takeoff, engines on/off, master mode switches, quantum travel, missile lock, and G-force ramps.

### 2. Dual-Motor Haptic Synthesis & Rules
You can switch between two motor engines live from the bridge toolbar:
1. **Synth + Ship Profiles (Default)** — uses `motor_sequences.json` and `sc_motor_bindings.json` (editable in `motor_editor.py`):
   - **22 dual-motor DSP synth formulas** with 1st-order crossover splitting (low-frequency body to Base M1, high-frequency detail to Grip M2), roughness, fatigue guard, gate/gamma shaping, and ERM inertia modeling.
   - **7 Ship Style × Size presets** (`Golem OX (Light Cargo)`, `MISC Fortune (Light Industrial)`, `Drake Cutter (Light Overall)`, `Light Combat`, `Light Military`, `Medium Balanced`, `Large Cargo`), plus user-saved custom profiles.
   - **Auto-detects your active ship** from telemetry (`vehicle.state.name` / `class_name`) or lets you select a manual override.
   - **Comfort & priority arbitration:** `P0 > P1 > P2` priority tiers, transient ducking, smart G-force trigger ranges (threshold + hysteresis + sustained onset delay), and a default **55% Grip comfort cap**.
2. **Curve Profiles (v2)** — uses `profiles/motor_profiles.json` and `profiles/sc_rules.json` via `sc_core.RuleEngine`:
   - Evaluates point-and-curve dual-motor profiles (`m1_points` / `m2_points` with step, linear, ease, or Bézier interpolation) against typed Star Citizen telemetry rules.

After saving changes in `motor_editor.py`, click **Reload Profiles** in `sc_grpc_bridge.py` to apply them live.

### 3. Stock-Firmware USB HID Control & Safeguards
The VelocityOne Flightstick exposes no DirectInput force feedback (HID PID) usage page in PC mode. Instead, `flightstick_hid.py` uses the stock firmware's **Output Report ID 3, command `0x21`** handler (41-byte report, zero flash writes) and handles the hardware quirks of stock firmware `1.1.6`:
- **ERM breakaway floor:** Active outputs map above breakaway friction (`135..250` on Base M1, `135..254` on Grip M2) while `0` remains fully off.
- **Motor 2 UART5 rate limiting:** Grip M2 is driven internally by the base MCU over UART5 at an ~80 ms cadence, so level changes are rate-limited to `>= 75 ms` to avoid dropped/garbled frames.
- **Motor 2 `0 → 1 → 0` nudge-stop:** When stopping Grip M2, a brief silent `1/255` nudge forces the base MCU to send a fresh `0xC1` stop frame so a dropped UART packet cannot leave the grip motor spinning.
- **Stock ~2.5 s watchdog recovery:** Stock firmware cuts both motors after ~2.5 s of accumulated drive time. A fast `~45 ms` keep-alive for held levels seamlessly restarts drive before the ERM spins down, tracked independently so it never delays real M2 level changes.
- **Strict command allowlist:** Only sends Report ID 3 command `0x21` (motor channel `1` or `2`). It **never** sends command `0x07` (OTA/recovery flash erase) and never sends custom-firmware commands (`0x23`–`0x26`).

---

## Requirements

1. **Windows** (x64) with **Python 3.10+** (including `tkinter`, bundled with the standard python.org Windows installer).
2. **Turtle Beach VelocityOne Flightstick** plugged in via USB-C and set to **PC Mode** in the stick's FMD menu.
3. For live telemetry: enable **Game Telemetry** in Star Citizen's settings (default `127.0.0.1:2942`) and enter your telemetry **Passphrase** in the bridge toolbar if one is set.

---

## Quick Start

| Launcher | Purpose |
| :--- | :--- |
| **`start_sc_bridge.bat`** | Launch **SC gRPC Dual-Motor Bridge** (`sc_grpc_bridge.py`). |
| **`start_motor_editor.bat`** | Launch **Dual-Motor Haptics Editor** (`motor_editor.py`). |
| **`test_motors_stock.bat`** | Run `test_rumble_pc.py` in a console to test M1 (Base) and M2 (Grip) directly. |

> **Tip:** Both GUI launchers hide the console window automatically. Pass `--console` (for example, `python sc_grpc_bridge.py --console`) if you want terminal output for troubleshooting.

### First-Time Test (Without Star Citizen)
1. Plug in your VelocityOne Flightstick in **PC Mode**.
2. Run **`test_motors_stock.bat`** to confirm both Base (M1) and Grip (M2) vibrate and stop cleanly.
3. Run **`start_sc_bridge.bat`** and verify the header chip shows **USB HID** connected.
4. Click **Mock SC Server (:2943)** and trigger events in the **Mock Events** panel (Gunfire, Shield Hit, Gear Cycle, G-Force Ramp, etc.).

### Using with Live Star Citizen
1. Launch **`start_sc_bridge.bat`**.
2. Confirm endpoint is `127.0.0.1` / `2942` and enter your Star Citizen Game Telemetry **Passphrase** (if enabled in game).
3. Click **Connect**. The status chip turns green (`STREAMING`) once Star Citizen is running and broadcasting telemetry.
4. *(Optional)* Open the **SC Keybinds** tab and load your `actionmaps.xml` to inspect VelocityOne button mappings.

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
├── hidapi.dll                   # Native Windows HIDAPI library (x64)
├── test_rumble_pc.py            # Stock 1.1.6 CLI motor test tool
├── profiles/
│   ├── motor_profiles.json      # Studio v2 curve-based dual-motor profiles
│   └── sc_rules.json            # Motor-only telemetry rules for v2 engine
├── sc_core/                     # Pure-Python v2 motor model, catalog & rule engine
└── sdk_schema/
    └── sc_telemetry_catalog.json # Star Citizen telemetry field catalog
```

*(Note: `sc_grpc_bridge.log`, `sc_grpc_dump.jsonl`, and `__pycache__/` are created locally at runtime and excluded from Git via `.gitignore`.)*

---

## Troubleshooting

- **Stick shows offline / write failed:** Confirm the Flightstick is in **PC Mode** (not Xbox mode), plugged directly into USB-C, and not exclusively locked by another updater/recovery utility.
- **`gRPC: Bad/Missing Passphrase!`:** Double-check the telemetry passphrase set in Star Citizen's settings matches the **Passphrase** field in the bridge toolbar (case-sensitive).
- **Motor 2 feels delayed or misses very rapid ticks:** This is a hardware limit of the stock base-to-grip serial link (~80 ms poll cadence). Use the Base motor (M1) for fast punches and keep Grip (M2) pulses `>= 150 ms`.
- **No `tkinter` error:** Re-run the python.org Windows installer and ensure **tcl/tk and IDLE** is checked.

---

## Disclaimer

- **Unofficial Community Project:** This software is an independent, unofficial tool and is **not affiliated with, endorsed by, or supported by Turtle Beach** or **Cloud Imperium Games (Star Citizen)**. All product names, trademarks, and brand references belong to their respective owners.
- **Undocumented Vendor Protocol:** Motor control relies on the stock firmware's undocumented USB HID Output Report ID 3 command `0x21` observed on VelocityOne Flightstick firmware `1.1.6` (PC Mode). Future firmware updates from Turtle Beach may change, restrict, or break this behavior.
- **No Warranty — Use at Your Own Risk:** This software is provided **"AS IS"**, without warranty of any kind, express or implied. By using it, you accept full responsibility for any hardware wear, unexpected vibration behavior, discomfort, or damage.
- **Motor Wear & Thermal Caution:** The Base and Grip motors are brushed DC ERM actuators. Prolonged continuous operation at high intensity can generate heat and accelerate motor wear. Keep master/grip gains moderate (default grip comfort cap is `55%`), allow rest periods between heavy sessions, and stop the motors immediately if you notice excessive heat, odor, or unusual noise.
- **No Firmware Modification:** This repository does **not** contain custom firmware, firmware patchers, or flashing tools, and does **not** modify your device's flash memory. It intentionally avoids recovery/OTA commands (`0x07`).
- **Telemetry Privacy:** Your Star Citizen telemetry passphrase and local `actionmaps.xml` path are stored only locally on your PC in `sc_bridge_settings.json` if you enter them—**do not commit or share `sc_bridge_settings.json` after adding a passphrase or personal file path.**
