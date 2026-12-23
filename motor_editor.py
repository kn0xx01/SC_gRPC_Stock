#!/usr/bin/env python3
"""motor_editor.py - Dual-Motor Haptic Synth Editor, Profile Switcher & SC Binder
(Stock Firmware Edition — Direct USB HID, zero flashing, no Studio Gateway required).

Hides the Windows console window automatically on launch (pass --console to keep it).

Features:
  1. Direct USB HID motor control for Turtle Beach VelocityOne Flightstick on
     stock 1.1.6 firmware (VID 0x10F5 / PID 0x7055, PC mode, Output Report ID 3 0x21).
  2. Switchable Ship Profiles (Golem OX Light Cargo, MISC Fortune Light Industrial,
     Drake Cutter Light Overall, Combat, Military, Large Cargo, plus custom profiles).
  3. Dual-Motor Synth DSP Engine (22 research space-sim patterns with crossover split,
     fatigue guard, ERM inertia preview, peak Hz/duty/fatigue metrics, and 15-event
     live test sequence).
  4. Full compatibility with macro patterns (kick_fade, pulse, tap, ramp_up,
     burst, constant, custom_points graph editing).
  5. Star Citizen event bindings, Auto/Manual ship profile mode, transient ducking,
     and G-force range rules saved to sc_motor_bindings.json.
"""

import copy
import json
import os
import re
import sys
import time
import tkinter as tk
from tkinter import messagebox, simpledialog, ttk
from typing import Dict, List, Optional, Tuple

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import flightstick_hid as fhid  # noqa: E402
import motor_sequences as ms  # noqa: E402

fhid.hide_console_window()

BG = "#141820"
PANEL = "#1b212c"
PANEL2 = "#222a38"
FIELD = "#0d1117"
TEXT = "#e2e8f0"
MUTED = "#94a3b8"
ACCENT = "#38bdf8"
M1_COLOR = "#3b82f6"
M1_FILL = "#1d4ed8"
M2_COLOR = "#f97316"
M2_FILL = "#c2410c"
OK_COLOR = "#4ade80"
WARN_COLOR = "#fbbf24"
ERR_COLOR = "#f87171"


def slugify(name: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "_", name.strip().lower()).strip("_")
    return s or f"pat_{int(time.time())}"


class MotorEditorApp:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.root.title("VelocityOne Flightstick — Dual-Motor Haptics Editor (Stock Firmware USB)")
        self.root.geometry("1340x860")
        self.root.minsize(1120, 720)
        self.root.configure(bg=BG)

        self.hid = fhid.FlightStickHID()
        self.router = fhid.RumbleRouter(
            self.hid,
            fhid.RumbleTuning(watchdog_keepalive_s=0.045),
        )

        self.lib: dict = ms.load_library()
        self.patterns: List[dict] = self.lib["patterns"]
        self.profiles: Dict[str, dict] = self.lib["profiles"]
        self.active_profile_name: str = self.lib.get("active_profile", "Drake Cutter (Light Overall)")
        if self.active_profile_name not in self.profiles and self.profiles:
            self.active_profile_name = next(iter(self.profiles))
        self.active_params: Dict[str, int] = dict(
            self.profiles.get(self.active_profile_name, {}).get("params", ms.DEFAULT_SYNTH_PARAMS)
        )
        self.bindings: dict = ms.load_bindings()

        self.filtered_indices: List[int] = list(range(len(self.patterns)))
        self.current_idx: int = 0 if self.patterns else -1
        self.playing: bool = False
        self.play_t0: float = 0.0
        self.usb_live: bool = False
        self._loading_form: bool = False
        self._seq_queue: List[int] = []
        self._seq_pos: int = 0
        self._seq_wait_until: float = 0.0

        self.m1_points: List[List[float]] = [[0.0, 0.0], [0.25, 1.0], [0.6, 0.2], [1.0, 0.0]]
        self.m2_points: List[List[float]] = [[0.0, 0.0], [0.25, 0.8], [0.6, 0.1], [1.0, 0.0]]
        self._drag_pt: Optional[Tuple[str, int]] = None
        self._event_vars: Dict[str, Tuple[tk.BooleanVar, tk.StringVar, tk.StringVar]] = {}
        self._range_rows: List[dict] = []
        self._synth_vars: Dict[str, tk.IntVar] = {}
        self._synth_val_lbls: Dict[str, tk.Label] = {}

        self._build_ui()
        self._connect_usb()
        self._sync_profile_ui()
        self._refresh_listbox()
        if self.patterns:
            self._select_pattern(0)
        self._tick()

    # ------------------------------------------------------------------ UI Build

    def _build_ui(self):
        style = ttk.Style()
        style.theme_use("clam")
        style.configure("TNotebook", background=BG, borderwidth=0)
        style.configure("TNotebook.Tab", background="#263142", foreground="#cbd5e1", padding=(14, 6), font=("Segoe UI", 9, "bold"))
        style.map("TNotebook.Tab", background=[("selected", "#0284c7")], foreground=[("selected", "#ffffff")])
        style.configure("TLabelframe", background=PANEL, foreground=TEXT)
        style.configure("TLabelframe.Label", background=PANEL, foreground=ACCENT, font=("Segoe UI", 9, "bold"))

        # Top header bar
        top = tk.Frame(self.root, bg=PANEL, padx=12, pady=7)
        top.pack(fill="x", padx=10, pady=(8, 4))

        tk.Label(top, text="Dual-Motor Haptics Editor (Stock FW)", bg=PANEL, fg=TEXT, font=("Segoe UI", 12, "bold")).pack(side="left")
        self.usb_lbl = tk.Label(top, text="USB HID: Checking...", bg=PANEL, fg=WARN_COLOR, font=("Segoe UI", 9, "bold"))
        self.usb_lbl.pack(side="left", padx=(16, 8))
        tk.Button(top, text="Reconnect USB", command=self._connect_usb, bg="#0284c7", fg="#fff", relief="flat", padx=10, pady=3).pack(side="left")

        tk.Button(top, text="STOP ALL MOTORS", command=self._stop_all, bg="#dc2626", fg="#fff", relief="flat", padx=12, pady=4, font=("Segoe UI", 9, "bold")).pack(side="right")
        self.usb_live_var = tk.BooleanVar(value=False)
        tk.Checkbutton(
            top, text="Send Live to Stick (USB)", variable=self.usb_live_var,
            command=self._on_usb_toggle, bg=PANEL, fg=OK_COLOR, selectcolor=FIELD,
            activebackground=PANEL, font=("Segoe UI", 9, "bold"),
        ).pack(side="right", padx=(0, 12))

        # Global Profile Switcher Bar
        pbar = tk.Frame(self.root, bg=PANEL2, padx=12, pady=6)
        pbar.pack(fill="x", padx=10, pady=(0, 4))

        tk.Label(pbar, text="Active Profile:", bg=PANEL2, fg=ACCENT, font=("Segoe UI", 9, "bold")).pack(side="left")
        self.profile_var = tk.StringVar(value=self.active_profile_name)
        self.profile_cb = ttk.Combobox(pbar, textvariable=self.profile_var, values=list(self.profiles.keys()), width=28, state="readonly")
        self.profile_cb.pack(side="left", padx=(6, 12))
        self.profile_cb.bind("<<ComboboxSelected>>", self._on_profile_selected)

        tk.Label(pbar, text="Ship Style:", bg=PANEL2, fg=MUTED, font=("Segoe UI", 8, "bold")).pack(side="left")
        self.style_var = tk.StringVar(value="Overall")
        self.style_cb = ttk.Combobox(pbar, textvariable=self.style_var, values=list(ms.SHIP_STYLES), width=11, state="readonly")
        self.style_cb.pack(side="left", padx=(4, 10))
        self.style_cb.bind("<<ComboboxSelected>>", self._on_style_size_change)

        tk.Label(pbar, text="Size:", bg=PANEL2, fg=MUTED, font=("Segoe UI", 8, "bold")).pack(side="left")
        self.size_var = tk.StringVar(value="Light")
        self.size_cb = ttk.Combobox(pbar, textvariable=self.size_var, values=list(ms.SHIP_SIZES), width=9, state="readonly")
        self.size_cb.pack(side="left", padx=(4, 12))
        self.size_cb.bind("<<ComboboxSelected>>", self._on_style_size_change)

        tk.Button(pbar, text="Save Profile", command=self._save_profile_current, bg="#059669", fg="#fff", relief="flat", padx=8, pady=2, font=("Segoe UI", 8, "bold")).pack(side="left", padx=2)
        tk.Button(pbar, text="Save As...", command=self._save_profile_as, bg="#2563eb", fg="#fff", relief="flat", padx=8, pady=2, font=("Segoe UI", 8)).pack(side="left", padx=2)
        tk.Button(pbar, text="Delete", command=self._delete_profile, bg="#7f1d1d", fg="#fff", relief="flat", padx=8, pady=2, font=("Segoe UI", 8)).pack(side="left", padx=2)

        self.profile_desc_lbl = tk.Label(pbar, text="", bg=PANEL2, fg=MUTED, font=("Segoe UI", 8))
        self.profile_desc_lbl.pack(side="right", padx=(8, 0))

        # Notebook
        self.nb = ttk.Notebook(self.root)
        self.nb.pack(fill="both", expand=True, padx=10, pady=(2, 4))

        tab_ed = tk.Frame(self.nb, bg=BG)
        tab_sc = tk.Frame(self.nb, bg=BG)
        self.nb.add(tab_ed, text="1. Dual-Motor Pattern Editor")
        self.nb.add(tab_sc, text="2. SC Motor Bindings, Ship Profiles & Smart Triggers")

        self._build_editor_tab(tab_ed)
        self._build_sc_tab(tab_sc)

        self.status_lbl = tk.Label(self.root, text="Ready (Direct Stock-Firmware USB HID)", bg=FIELD, fg=MUTED, anchor="w", padx=10, pady=5, font=("Segoe UI", 8))
        self.status_lbl.pack(fill="x")

    def _build_editor_tab(self, parent: tk.Frame):
        # Left: Pattern Catalog
        left = ttk.LabelFrame(parent, text="Motor Patterns Library")
        left.pack(side="left", fill="y", padx=(0, 8), pady=6)

        frow = tk.Frame(left, bg=PANEL)
        frow.pack(fill="x", padx=8, pady=(6, 2))
        self.filter_var = tk.StringVar(value="All")
        for val in ("All", "Research", "SC / Custom"):
            tk.Radiobutton(
                frow, text=val, variable=self.filter_var, value=val,
                command=self._refresh_listbox, bg=PANEL, fg=TEXT,
                selectcolor=FIELD, activebackground=PANEL, font=("Segoe UI", 8),
            ).pack(side="left", padx=2)

        wrap = tk.Frame(left, bg=PANEL)
        wrap.pack(fill="both", expand=True, padx=8, pady=4)
        sb = tk.Scrollbar(wrap)
        sb.pack(side="right", fill="y")
        self.pat_list = tk.Listbox(
            wrap, width=30, bg=FIELD, fg=TEXT, selectbackground="#0284c7",
            selectforeground="#fff", font=("Segoe UI", 9), relief="flat",
            exportselection=False, yscrollcommand=sb.set,
        )
        self.pat_list.pack(side="left", fill="both", expand=True)
        sb.config(command=self.pat_list.yview)
        self.pat_list.bind("<<ListboxSelect>>", self._on_list_select)

        brow = tk.Frame(left, bg=PANEL)
        brow.pack(fill="x", padx=8, pady=(2, 8))
        for txt, cmd, col in [
            ("+Synth", self._new_synth_pattern, "#0284c7"),
            ("+Macro", self._new_pattern, "#059669"),
            ("Dup", self._dup_pattern, "#4f46e5"),
            ("Del", self._del_pattern, "#dc2626"),
        ]:
            tk.Button(brow, text=txt, command=cmd, bg=col, fg="#fff", relief="flat", padx=5, pady=4, font=("Segoe UI", 8, "bold")).pack(side="left", expand=True, fill="x", padx=2)

        # Center: Dual-Track Waveform Preview + Metrics + Live Motor Bars
        mid = ttk.LabelFrame(parent, text="Dual-Motor Waveform & ERM Output Preview")
        mid.pack(side="left", fill="both", expand=True, padx=(0, 8), pady=6)

        self.wave_canvas = tk.Canvas(mid, width=480, height=320, bg=FIELD, highlightthickness=0, cursor="crosshair")
        self.wave_canvas.pack(fill="both", expand=True, padx=8, pady=(8, 4))
        self.wave_canvas.bind("<Configure>", self._redraw_waveform)
        self.wave_canvas.bind("<Button-1>", self._on_wave_click)
        self.wave_canvas.bind("<B1-Motion>", self._on_wave_drag)
        self.wave_canvas.bind("<ButtonRelease-1>", lambda _e: setattr(self, "_drag_pt", None))
        self.wave_canvas.bind("<Button-3>", self._on_wave_right_click)

        # Metrics bar
        self.metrics_lbl = tk.Label(
            mid, text="Base peak: 0/255 | Handle peak: 0/255 | Duty: 0% / 0% | Fatigue: 0 (low)",
            bg=PANEL2, fg=TEXT, font=("Consolas", 8, "bold"), anchor="w", padx=10, pady=5,
        )
        self.metrics_lbl.pack(fill="x", padx=8, pady=(0, 4))

        # Graph Edit bar
        self.pt_bar = tk.Frame(mid, bg=PANEL, padx=10, pady=2)
        self.pt_bar.pack(fill="x")
        self.edit_curve_var = tk.StringVar(value="m1")
        tk.Label(self.pt_bar, text="Graph Edit:", bg=PANEL, fg=MUTED, font=("Segoe UI", 8, "bold")).pack(side="left")
        tk.Radiobutton(self.pt_bar, text="M1 (Blue)", variable=self.edit_curve_var, value="m1", bg=PANEL, fg=M1_COLOR, selectcolor=FIELD, activebackground=PANEL).pack(side="left", padx=4)
        tk.Radiobutton(self.pt_bar, text="M2 (Orange)", variable=self.edit_curve_var, value="m2", bg=PANEL, fg=M2_COLOR, selectcolor=FIELD, activebackground=PANEL).pack(side="left", padx=4)
        tk.Button(self.pt_bar, text="Shape -> Points", command=self._convert_shape_to_points, bg="#263142", fg=TEXT, relief="flat", padx=8, pady=2, font=("Segoe UI", 8)).pack(side="left", padx=8)
        tk.Button(self.pt_bar, text="JSON Import/Export", command=self._open_json_dialog, bg="#263142", fg=ACCENT, relief="flat", padx=8, pady=2, font=("Segoe UI", 8, "bold")).pack(side="right")

        bars = tk.Frame(mid, bg=PANEL, padx=10, pady=6)
        bars.pack(fill="x")
        self.m1_lbl = tk.Label(bars, text="Base M1: 0% (PWM 0)", bg=PANEL, fg=M1_COLOR, font=("Segoe UI", 9, "bold"), width=24, anchor="w")
        self.m1_lbl.grid(row=0, column=0, sticky="w")
        self.m1_bar = tk.Canvas(bars, height=16, bg=FIELD, highlightthickness=0)
        self.m1_bar.grid(row=0, column=1, sticky="ew", padx=(8, 0), pady=3)

        self.m2_lbl = tk.Label(bars, text="Grip M2: 0% (PWM 0)", bg=PANEL, fg=M2_COLOR, font=("Segoe UI", 9, "bold"), width=24, anchor="w")
        self.m2_lbl.grid(row=1, column=0, sticky="w")
        self.m2_bar = tk.Canvas(bars, height=16, bg=FIELD, highlightthickness=0)
        self.m2_bar.grid(row=1, column=1, sticky="ew", padx=(8, 0), pady=3)
        bars.columnconfigure(1, weight=1)

        # Transport buttons
        tbar = tk.Frame(mid, bg=PANEL, padx=10, pady=8)
        tbar.pack(fill="x")
        self.play_btn = tk.Button(tbar, text="Play Preview", command=self._toggle_play, bg="#059669", fg="#fff", relief="flat", padx=12, pady=6, font=("Segoe UI", 9, "bold"))
        self.play_btn.pack(side="left", padx=(0, 6))
        tk.Button(tbar, text="Test on Stick (USB)", command=self._test_once_usb, bg="#0284c7", fg="#fff", relief="flat", padx=12, pady=6, font=("Segoe UI", 9, "bold")).pack(side="left", padx=(0, 6))
        tk.Button(tbar, text="Run 15-Event Sequence", command=self._run_test_sequence, bg="#7c3aed", fg="#fff", relief="flat", padx=12, pady=6, font=("Segoe UI", 9, "bold")).pack(side="left", padx=(0, 6))
        self.seq_lbl = tk.Label(tbar, text="", bg=PANEL, fg=WARN_COLOR, font=("Segoe UI", 8, "bold"))
        self.seq_lbl.pack(side="left", padx=6)

        # Right: Scrollable Pattern Settings
        right = ttk.LabelFrame(parent, text="Pattern Settings")
        right.pack(side="right", fill="y", pady=6)

        rc_wrap = tk.Frame(right, bg=PANEL, width=420)
        rc_wrap.pack(fill="both", expand=True)
        rc_wrap.pack_propagate(False)

        rc = tk.Canvas(rc_wrap, bg=PANEL, highlightthickness=0)
        rsb = tk.Scrollbar(rc_wrap, orient="vertical", command=rc.yview)
        rf = tk.Frame(rc, bg=PANEL, padx=10, pady=8)
        rf.bind("<Configure>", lambda _e: rc.configure(scrollregion=rc.bbox("all")))
        rc.create_window((0, 0), window=rf, anchor="nw", width=400)
        rc.configure(yscrollcommand=rsb.set)
        rc.pack(side="left", fill="both", expand=True)
        rsb.pack(side="right", fill="y")

        tk.Label(rf, text="Pattern Name:", bg=PANEL, fg=MUTED, font=("Segoe UI", 8, "bold")).pack(anchor="w")
        self.name_var = tk.StringVar()
        tk.Entry(rf, textvariable=self.name_var, bg=FIELD, fg=TEXT, insertbackground=TEXT, relief="flat").pack(fill="x", pady=(2, 6), ipady=3)

        tk.Label(rf, text="Description:", bg=PANEL, fg=MUTED, font=("Segoe UI", 8, "bold")).pack(anchor="w")
        self.desc_var = tk.StringVar()
        tk.Entry(rf, textvariable=self.desc_var, bg=FIELD, fg=TEXT, insertbackground=TEXT, relief="flat").pack(fill="x", pady=(2, 6), ipady=3)

        # Shape selector
        srow = tk.Frame(rf, bg=PANEL)
        srow.pack(fill="x", pady=(2, 6))
        tk.Label(srow, text="Shape:", bg=PANEL, fg=MUTED, font=("Segoe UI", 8, "bold"), width=7, anchor="w").pack(side="left")
        self.shape_var = tk.StringVar(value="synth")
        scb = ttk.Combobox(srow, textvariable=self.shape_var, values=list(ms.PATTERN_SHAPES), state="readonly")
        scb.pack(side="left", fill="x", expand=True)
        scb.bind("<<ComboboxSelected>>", self._on_shape_change)

        # Target Motors
        mrow = tk.Frame(rf, bg=PANEL)
        mrow.pack(fill="x", pady=(0, 6))
        tk.Label(mrow, text="Motors:", bg=PANEL, fg=MUTED, font=("Segoe UI", 8, "bold")).pack(side="left")
        self.motors_var = tk.StringVar(value="both")
        for val, lbl in [("both", "Both"), ("m1", "Base (M1)"), ("m2", "Grip (M2)")]:
            tk.Radiobutton(mrow, text=lbl, variable=self.motors_var, value=val, command=self._redraw_waveform, bg=PANEL, fg=TEXT, selectcolor=FIELD, activebackground=PANEL, font=("Segoe UI", 8)).pack(side="left", padx=4)

        # --- Synth Section ---
        self.synth_frame = ttk.LabelFrame(rf, text="Dual-Motor Synth DSP")
        self.synth_frame.pack(fill="x", pady=(2, 6))

        frow2 = tk.Frame(self.synth_frame, bg=PANEL, padx=6, pady=4)
        frow2.pack(fill="x")
        tk.Label(frow2, text="Formula:", bg=PANEL, fg=MUTED, font=("Segoe UI", 8, "bold")).pack(side="left")
        self._formula_keys = list(ms.SYNTH_FORMULAS.keys())
        self._formula_labels = [f"{ms.SYNTH_FORMULAS[k][1]}: {ms.SYNTH_FORMULAS[k][0]}" for k in self._formula_keys]
        self.formula_var = tk.StringVar(value=self._formula_labels[0])
        fcb = ttk.Combobox(frow2, textvariable=self.formula_var, values=self._formula_labels, state="readonly")
        fcb.pack(side="left", fill="x", expand=True, padx=(6, 0))
        fcb.bind("<<ComboboxSelected>>", lambda _e: self._redraw_waveform())

        self.use_profile_var = tk.BooleanVar(value=True)
        tk.Checkbutton(
            self.synth_frame, text="Follow Active Ship Profile (uncheck for per-pattern sliders)",
            variable=self.use_profile_var, command=self._on_use_profile_toggle,
            bg=PANEL, fg=OK_COLOR, selectcolor=FIELD, activebackground=PANEL, font=("Segoe UI", 8),
        ).pack(anchor="w", padx=6, pady=(0, 4))

        sl_grid = tk.Frame(self.synth_frame, bg=PANEL, padx=6, pady=2)
        sl_grid.pack(fill="x")
        for idx, (k, lbl, lo, hi, def_v, unit) in enumerate(ms.SYNTH_SLIDER_SPECS):
            r = idx // 2
            c = idx % 2
            cell = tk.Frame(sl_grid, bg=PANEL)
            cell.grid(row=r, column=c, sticky="ew", padx=4, pady=1)
            hdr = tk.Frame(cell, bg=PANEL)
            hdr.pack(fill="x")
            tk.Label(hdr, text=lbl, bg=PANEL, fg=TEXT, font=("Segoe UI", 7)).pack(side="left")
            vl = tk.Label(hdr, text=f"{def_v} {unit}", bg=PANEL, fg=ACCENT, font=("Consolas", 7, "bold"))
            vl.pack(side="right")
            var = tk.IntVar(value=def_v)
            self._synth_vars[k] = var
            self._synth_val_lbls[k] = vl
            tk.Scale(
                cell, from_=lo, to=hi, orient="horizontal", variable=var, showvalue=False,
                command=lambda _v, key=k, u=unit: self._on_synth_slider(key, u),
                bg=PANEL, troughcolor=FIELD, highlightthickness=0, sliderlength=12, width=10,
            ).pack(fill="x")
        sl_grid.columnconfigure(0, weight=1)
        sl_grid.columnconfigure(1, weight=1)

        # --- Macro Section ---
        self.macro_frame = ttk.LabelFrame(rf, text="Macro Shape Parameters")
        self.macro_frame.pack(fill="x", pady=(2, 6))
        self.m1_pct_var = tk.IntVar(value=70)
        self.m2_pct_var = tk.IntVar(value=55)
        for lbl, var, col in [("Base M1 %:", self.m1_pct_var, M1_COLOR), ("Grip M2 %:", self.m2_pct_var, M2_COLOR)]:
            row = tk.Frame(self.macro_frame, bg=PANEL, padx=6)
            row.pack(fill="x", pady=1)
            tk.Label(row, text=lbl, bg=PANEL, fg=col, font=("Segoe UI", 8, "bold"), width=11, anchor="w").pack(side="left")
            tk.Scale(row, from_=0, to=100, orient="horizontal", variable=var, command=lambda _v: self._redraw_waveform(), bg=PANEL, fg=TEXT, troughcolor=FIELD, highlightthickness=0).pack(side="left", fill="x", expand=True)

        pd = tk.Frame(self.macro_frame, bg=PANEL, padx=6, pady=4)
        pd.pack(fill="x")
        tk.Label(pd, text="Period (ms):", bg=PANEL, fg=MUTED, font=("Segoe UI", 8, "bold")).pack(side="left")
        self.period_var = tk.IntVar(value=400)
        tk.Spinbox(pd, from_=60, to=5000, increment=50, textvariable=self.period_var, command=self._redraw_waveform, width=6, bg=FIELD, fg=TEXT, relief="flat").pack(side="left", padx=(4, 12))
        tk.Label(pd, text="Duty %:", bg=PANEL, fg=MUTED, font=("Segoe UI", 8, "bold")).pack(side="left")
        self.duty_var = tk.IntVar(value=40)
        tk.Spinbox(pd, from_=10, to=100, increment=5, textvariable=self.duty_var, command=self._redraw_waveform, width=5, bg=FIELD, fg=TEXT, relief="flat").pack(side="left", padx=4)

        # Repeat Box
        rep = ttk.LabelFrame(rf, text="Repeat")
        rep.pack(fill="x", pady=(2, 8))
        self.repeat_mode_var = tk.StringVar(value="count")
        self.repeat_count_var = tk.IntVar(value=1)
        self.repeat_ms_var = tk.IntVar(value=1000)

        tk.Radiobutton(rep, text="Off (1 Cycle / Once)", variable=self.repeat_mode_var, value="off", command=self._on_repeat_change, bg=PANEL, fg=TEXT, selectcolor=FIELD, activebackground=PANEL, font=("Segoe UI", 8)).pack(anchor="w", padx=6, pady=1)
        r1 = tk.Frame(rep, bg=PANEL, padx=6, pady=1)
        r1.pack(fill="x")
        tk.Radiobutton(r1, text="Count:", variable=self.repeat_mode_var, value="count", command=self._on_repeat_change, bg=PANEL, fg=TEXT, selectcolor=FIELD, activebackground=PANEL, font=("Segoe UI", 8)).pack(side="left")
        self.cnt_spin = tk.Spinbox(r1, from_=1, to=99, textvariable=self.repeat_count_var, width=4, bg=FIELD, fg=TEXT, relief="flat")
        self.cnt_spin.pack(side="left", padx=4)
        for x in (1, 2, 3):
            tk.Button(r1, text=f"{x}x", command=lambda n=x: self._set_repeat_count(n), bg="#263142", fg=TEXT, relief="flat", padx=5, font=("Segoe UI", 8)).pack(side="left", padx=2)

        r2 = tk.Frame(rep, bg=PANEL, padx=6, pady=1)
        r2.pack(fill="x")
        tk.Radiobutton(r2, text="Duration (ms):", variable=self.repeat_mode_var, value="duration", command=self._on_repeat_change, bg=PANEL, fg=TEXT, selectcolor=FIELD, activebackground=PANEL, font=("Segoe UI", 8)).pack(side="left")
        self.dur_spin = tk.Spinbox(r2, from_=100, to=60000, increment=250, textvariable=self.repeat_ms_var, width=7, bg=FIELD, fg=TEXT, relief="flat")
        self.dur_spin.pack(side="left", padx=4)

        tk.Radiobutton(rep, text="Continuous Loop", variable=self.repeat_mode_var, value="continuous", command=self._on_repeat_change, bg=PANEL, fg=TEXT, selectcolor=FIELD, activebackground=PANEL, font=("Segoe UI", 8)).pack(anchor="w", padx=6, pady=1)

        tk.Button(right, text="Save Pattern to Library", command=self._save_current, bg="#0284c7", fg="#fff", relief="flat", pady=8, font=("Segoe UI", 10, "bold")).pack(fill="x", padx=8, pady=(0, 8))

    def _build_sc_tab(self, parent: tk.Frame):
        hdr = tk.Frame(parent, bg=PANEL, padx=12, pady=8)
        hdr.pack(fill="x", pady=(6, 6))
        tk.Label(hdr, text="Star Citizen Event Bindings, Auto/Manual Ship Profiles & Mixer (sc_motor_bindings.json)", bg=PANEL, fg=TEXT, font=("Segoe UI", 9, "bold")).pack(side="left")
        tk.Button(hdr, text="Save SC Motor Bindings", command=self._save_sc_bindings, bg="#059669", fg="#fff", relief="flat", padx=14, pady=5, font=("Segoe UI", 9, "bold")).pack(side="right", padx=(6, 0))
        tk.Button(hdr, text="Apply Research Defaults", command=self._apply_research_binding_defaults, bg="#0284c7", fg="#fff", relief="flat", padx=10, pady=5, font=("Segoe UI", 8, "bold")).pack(side="right")

        # SC Ship Profile & Mixer Comfort Controls
        pmf = ttk.LabelFrame(parent, text="SC Ship Profile Mode & Mixer Comfort Rules")
        pmf.pack(fill="x", pady=(0, 6))
        pmi = tk.Frame(pmf, bg=PANEL, padx=12, pady=6)
        pmi.pack(fill="x")

        self.sc_prof_mode_var = tk.StringVar(value=str(self.bindings.get("profile_mode", "auto")))
        tk.Label(pmi, text="Profile Mode:", bg=PANEL, fg=TEXT, font=("Segoe UI", 8, "bold")).pack(side="left")
        tk.Radiobutton(pmi, text="Auto (by SC Ship)", variable=self.sc_prof_mode_var, value="auto", bg=PANEL, fg=OK_COLOR, selectcolor=FIELD, activebackground=PANEL, font=("Segoe UI", 8, "bold")).pack(side="left", padx=6)
        tk.Radiobutton(pmi, text="Manual Override:", variable=self.sc_prof_mode_var, value="manual", bg=PANEL, fg=WARN_COLOR, selectcolor=FIELD, activebackground=PANEL, font=("Segoe UI", 8, "bold")).pack(side="left", padx=(6, 2))

        self.sc_manual_prof_var = tk.StringVar(value=str(self.bindings.get("manual_profile_name", self.active_profile_name)))
        self.sc_manual_prof_cb = ttk.Combobox(pmi, textvariable=self.sc_manual_prof_var, values=list(self.profiles.keys()), width=26, state="readonly")
        self.sc_manual_prof_cb.pack(side="left", padx=(2, 16))

        self.duck_en_var = tk.BooleanVar(value=bool(self.bindings.get("ducking_enabled", True)))
        tk.Checkbutton(pmi, text="Transient Ducking", variable=self.duck_en_var, bg=PANEL, fg=TEXT, selectcolor=FIELD, activebackground=PANEL, font=("Segoe UI", 8, "bold")).pack(side="left")
        self.duck_pct_var = tk.IntVar(value=int(self.bindings.get("ducking_pct", 40)))
        tk.Spinbox(pmi, from_=10, to=80, increment=5, textvariable=self.duck_pct_var, width=4, bg=FIELD, fg=TEXT, relief="flat").pack(side="left", padx=(4, 14))

        tk.Label(pmi, text="Handle Cap %:", bg=PANEL, fg=M2_COLOR, font=("Segoe UI", 8, "bold")).pack(side="left")
        self.hcap_var = tk.IntVar(value=int(self.bindings.get("handle_cap_pct", 55)))
        tk.Spinbox(pmi, from_=25, to=100, increment=5, textvariable=self.hcap_var, width=4, bg=FIELD, fg=TEXT, relief="flat").pack(side="left", padx=4)

        # Smart G-Force Trigger Bar
        gf = ttk.LabelFrame(parent, text="Smart G-Force Trigger (Prevents chatter & constant numbing buzz)")
        gf.pack(fill="x", pady=(0, 6))
        gfi = tk.Frame(gf, bg=PANEL, padx=12, pady=6)
        gfi.pack(fill="x")

        self.g_thresh_var = tk.DoubleVar(value=float(self.bindings.get("g_force_threshold", 6.5)))
        self.g_hyst_var = tk.DoubleVar(value=float(self.bindings.get("g_force_hysteresis", 0.4)))
        self.g_onset_var = tk.IntVar(value=int(self.bindings.get("g_force_onset_ms", 400)))

        tk.Label(gfi, text="Trigger Threshold (G):", bg=PANEL, fg=TEXT, font=("Segoe UI", 8, "bold")).pack(side="left")
        tk.Spinbox(gfi, from_=1.5, to=12.0, increment=0.5, textvariable=self.g_thresh_var, width=6, bg=FIELD, fg=TEXT, relief="flat").pack(side="left", padx=(6, 16))
        tk.Label(gfi, text="Hysteresis Clear Drop (G):", bg=PANEL, fg=TEXT, font=("Segoe UI", 8, "bold")).pack(side="left")
        tk.Spinbox(gfi, from_=0.2, to=3.0, increment=0.2, textvariable=self.g_hyst_var, width=6, bg=FIELD, fg=TEXT, relief="flat").pack(side="left", padx=(6, 16))
        tk.Label(gfi, text="Sustained Onset Delay (ms):", bg=PANEL, fg=TEXT, font=("Segoe UI", 8, "bold")).pack(side="left")
        tk.Spinbox(gfi, from_=0, to=2000, increment=50, textvariable=self.g_onset_var, width=7, bg=FIELD, fg=TEXT, relief="flat").pack(side="left", padx=6)

        # G-Force Range Assignments
        grf = ttk.LabelFrame(parent, text="G-Force Range Assignments (Unmatched ranges = No Motor)")
        grf.pack(fill="x", pady=(0, 6))
        gr_hdr = tk.Frame(grf, bg=PANEL, padx=12, pady=3)
        gr_hdr.pack(fill="x")
        tk.Label(gr_hdr, text="Assign different patterns per G-range (e.g. 6.5-10.5G vs 10.6-35G):", bg=PANEL, fg=MUTED, font=("Segoe UI", 8)).pack(side="left")
        tk.Button(gr_hdr, text="+ Add G-Range", command=lambda: self._add_range_row(), bg="#0284c7", fg="#fff", relief="flat", padx=8, pady=2, font=("Segoe UI", 8, "bold")).pack(side="right")
        self.ranges_frame = tk.Frame(grf, bg=PANEL, padx=12, pady=3)
        self.ranges_frame.pack(fill="x")
        for rng in self.bindings.get("g_force_ranges", []):
            self._add_range_row(rng)

        # Event list
        wrap = tk.Frame(parent, bg=PANEL)
        wrap.pack(fill="both", expand=True, pady=(0, 6))
        c = tk.Canvas(wrap, bg=PANEL, highlightthickness=0)
        sb = tk.Scrollbar(wrap, orient="vertical", command=c.yview)
        inner = tk.Frame(c, bg=PANEL, padx=12, pady=6)
        inner.bind("<Configure>", lambda _e: c.configure(scrollregion=c.bbox("all")))
        c.create_window((0, 0), window=inner, anchor="nw")
        c.configure(yscrollcommand=sb.set)
        c.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")

        id_to_name = {p["id"]: p.get("name", p["id"]) for p in self.patterns}
        pat_names = [p.get("name", p["id"]) for p in self.patterns]
        self._sc_combos: List[ttk.Combobox] = []
        ev_map = self.bindings.get("events", {})
        for row_idx, (ev_key, ev_label, def_prio, ev_desc) in enumerate(ms.SC_MOTOR_CATALOG):
            cur = ev_map.get(ev_key, {"pattern_id": "", "enabled": False, "priority": def_prio})
            en_var = tk.BooleanVar(value=bool(cur.get("enabled", False)))
            cur_pid = str(cur.get("pattern_id", ""))
            pat_var = tk.StringVar(value=id_to_name.get(cur_pid, cur_pid))
            prio_var = tk.StringVar(value=str(cur.get("priority", def_prio)))
            self._event_vars[ev_key] = (en_var, pat_var, prio_var)

            tk.Checkbutton(inner, variable=en_var, bg=PANEL, fg=OK_COLOR, selectcolor=FIELD, activebackground=PANEL, activeforeground=OK_COLOR).grid(row=row_idx, column=0, padx=(0, 6), pady=3)
            tk.Label(inner, text=ev_label, bg=PANEL, fg=TEXT, font=("Segoe UI", 8, "bold"), width=28, anchor="w").grid(row=row_idx, column=1, sticky="w", padx=(0, 8))
            cb = ttk.Combobox(inner, textvariable=pat_var, values=pat_names, width=32, state="readonly")
            cb.grid(row=row_idx, column=2, padx=(0, 8), pady=3)
            self._sc_combos.append(cb)
            ttk.Combobox(inner, textvariable=prio_var, values=["P0", "P1", "P2"], width=5, state="readonly").grid(row=row_idx, column=3, padx=(0, 8))
            tk.Button(inner, text="Test", command=lambda pv=pat_var: self._test_pattern_by_name(pv.get()), bg="#263142", fg=TEXT, relief="flat", padx=8, pady=1, font=("Segoe UI", 8)).grid(row=row_idx, column=4, padx=(0, 12))
            tk.Label(inner, text=ev_desc, bg=PANEL, fg=MUTED, font=("Segoe UI", 8), anchor="w").grid(row=row_idx, column=5, sticky="w")

    # ------------------------------------------------------------------ Profiles

    def _sync_profile_ui(self):
        names = list(self.profiles.keys())
        self.profile_cb["values"] = names
        if hasattr(self, "sc_manual_prof_cb"):
            self.sc_manual_prof_cb["values"] = names
        prof = self.profiles.get(self.active_profile_name) or {}
        st = prof.get("style", "Overall")
        sz = prof.get("size", "Light")
        self.profile_var.set(self.active_profile_name)
        self.style_var.set(st)
        self.size_var.set(sz)
        self.profile_desc_lbl.config(text=ms.STYLE_DESCRIPTIONS.get(st, ""))
        self.active_params = dict(prof.get("params") or ms.compute_profile_params(st, sz))
        if self.use_profile_var.get():
            self._load_synth_sliders(self.active_params)

    def _on_profile_selected(self, _evt=None):
        name = self.profile_var.get()
        if name in self.profiles:
            self.active_profile_name = name
            self.lib["active_profile"] = name
            ms.save_library(self.lib)
            self._sync_profile_ui()
            self._redraw_waveform()
            self.status_lbl.config(text=f"Switched active profile to '{name}'", fg=ACCENT)

    def _on_style_size_change(self, _evt=None):
        st = self.style_var.get()
        sz = self.size_var.get()
        self.profile_desc_lbl.config(text=ms.STYLE_DESCRIPTIONS.get(st, ""))
        if st != "Custom":
            self.active_params = ms.compute_profile_params(st, sz)
            self._load_synth_sliders(self.active_params)
            self._redraw_waveform()
            self.status_lbl.config(text=f"Loaded {sz} {st} parameters (click 'Save Profile' or 'Save As...' to persist).", fg=ACCENT)

    def _save_profile_current(self):
        params = self._read_synth_sliders()
        self.active_params = dict(params)
        self.profiles[self.active_profile_name] = {
            "style": self.style_var.get(),
            "size": self.size_var.get(),
            "params": params,
        }
        self.lib["profiles"] = self.profiles
        self.lib["active_profile"] = self.active_profile_name
        ms.save_library(self.lib)
        self.status_lbl.config(text=f"Saved profile '{self.active_profile_name}' to motor_sequences.json", fg=OK_COLOR)

    def _save_profile_as(self):
        name = simpledialog.askstring("Save Profile As", "Enter new profile name (e.g. 'Drake Cutter Military Test'):", parent=self.root)
        if not name or not name.strip():
            return
        name = name.strip()
        params = self._read_synth_sliders()
        self.active_params = dict(params)
        self.profiles[name] = {
            "style": self.style_var.get(),
            "size": self.size_var.get(),
            "params": params,
        }
        self.active_profile_name = name
        self.lib["profiles"] = self.profiles
        self.lib["active_profile"] = name
        ms.save_library(self.lib)
        self._sync_profile_ui()
        self.status_lbl.config(text=f"Created profile '{name}'", fg=OK_COLOR)

    def _delete_profile(self):
        if len(self.profiles) <= 1:
            messagebox.showwarning("Cannot Delete", "At least one profile must remain.")
            return
        name = self.active_profile_name
        if not messagebox.askyesno("Delete Profile", f"Delete profile '{name}'?"):
            return
        self.profiles.pop(name, None)
        self.active_profile_name = next(iter(self.profiles))
        self.lib["profiles"] = self.profiles
        self.lib["active_profile"] = self.active_profile_name
        ms.save_library(self.lib)
        self._sync_profile_ui()
        self._redraw_waveform()

    # ------------------------------------------------------------------ Synth Sliders

    def _load_synth_sliders(self, params: Dict[str, int]):
        self._loading_form = True
        try:
            for k, _lbl, _lo, _hi, def_v, unit in ms.SYNTH_SLIDER_SPECS:
                val = int(params.get(k, def_v))
                self._synth_vars[k].set(val)
                self._synth_val_lbls[k].config(text=f"{val} {unit}")
        finally:
            self._loading_form = False

    def _read_synth_sliders(self) -> Dict[str, int]:
        return {k: int(self._synth_vars[k].get()) for k, *_ in ms.SYNTH_SLIDER_SPECS}

    def _on_synth_slider(self, key: str, unit: str):
        if self._loading_form:
            return
        val = int(self._synth_vars[key].get())
        self._synth_val_lbls[key].config(text=f"{val} {unit}")
        if self.use_profile_var.get():
            self.active_params[key] = val
            self.style_var.set("Custom")
            self.profile_desc_lbl.config(text=ms.STYLE_DESCRIPTIONS["Custom"])
        self._redraw_waveform()

    def _on_use_profile_toggle(self):
        if self.use_profile_var.get():
            self._load_synth_sliders(self.active_params)
        elif 0 <= self.current_idx < len(self.patterns):
            p = self.patterns[self.current_idx]
            self._load_synth_sliders(p.get("synth_params") or self.active_params)
        self._redraw_waveform()

    def _on_shape_change(self, _evt=None):
        is_synth = (self.shape_var.get() == "synth")
        if is_synth:
            self.macro_frame.pack_forget()
            self.synth_frame.pack(fill="x", pady=(2, 6), before=self.synth_frame.master.winfo_children()[-1])
        else:
            self.synth_frame.pack_forget()
            self.macro_frame.pack(fill="x", pady=(2, 6), before=self.macro_frame.master.winfo_children()[-1])
        self._redraw_waveform()

    def _open_json_dialog(self):
        """Import or export JSON compatible with dual-motor-stick-haptics.html."""
        dlg = tk.Toplevel(self.root)
        dlg.title("Synth Settings JSON (HTML Editor Compatible)")
        dlg.geometry("560x260")
        dlg.configure(bg=PANEL)

        cur_fkey = self._current_formula_key()
        cur_name = ms.SYNTH_FORMULAS[cur_fkey][0]
        payload = {"pattern": cur_name, **self._read_synth_sliders()}

        tk.Label(dlg, text="Copy out or paste JSON from dual-motor-stick-haptics.html:", bg=PANEL, fg=TEXT, font=("Segoe UI", 9, "bold")).pack(anchor="w", padx=10, pady=(8, 4))
        txt = tk.Text(dlg, height=8, bg=FIELD, fg=TEXT, insertbackground=TEXT, font=("Consolas", 9))
        txt.pack(fill="both", expand=True, padx=10, pady=4)
        txt.insert("1.0", json.dumps(payload, indent=2))

        def _apply():
            try:
                obj = json.loads(txt.get("1.0", "end").strip())
                params = self._read_synth_sliders()
                for k, *_ in ms.SYNTH_SLIDER_SPECS:
                    if k in obj:
                        params[k] = int(obj[k])
                if self.use_profile_var.get():
                    self.active_params = dict(params)
                self._load_synth_sliders(params)
                if "pattern" in obj:
                    target = str(obj["pattern"]).lower().replace("\u2011", "-").replace("\u2013", "-")
                    for idx, fk in enumerate(self._formula_keys):
                        dn = ms.SYNTH_FORMULAS[fk][0].lower()
                        if dn == target or fk == target:
                            self.formula_var.set(self._formula_labels[idx])
                            break
                self._redraw_waveform()
                self.status_lbl.config(text="Applied JSON synth settings.", fg=OK_COLOR)
                dlg.destroy()
            except Exception as exc:
                messagebox.showerror("Invalid JSON", str(exc), parent=dlg)

        brow = tk.Frame(dlg, bg=PANEL)
        brow.pack(fill="x", padx=10, pady=8)
        tk.Button(brow, text="Apply JSON", command=_apply, bg="#059669", fg="#fff", relief="flat", padx=12, pady=4, font=("Segoe UI", 9, "bold")).pack(side="right")
        tk.Button(brow, text="Close", command=dlg.destroy, bg="#334155", fg="#fff", relief="flat", padx=12, pady=4).pack(side="right", padx=6)

    # ------------------------------------------------------------------ Direct USB HID

    def _connect_usb(self):
        try:
            info = self.hid.connect()
            self.usb_lbl.config(text=f"USB HID: Connected ({info})", fg=OK_COLOR)
            self.status_lbl.config(text=f"Connected directly to Flightstick over USB ({info}).", fg=OK_COLOR)
        except Exception as exc:
            self.usb_lbl.config(text=f"USB HID: Offline ({exc})", fg=ERR_COLOR)
            self.status_lbl.config(text=f"Flightstick USB offline: {exc}", fg=WARN_COLOR)

    def _on_usb_toggle(self):
        self.usb_live = bool(self.usb_live_var.get())
        if self.usb_live and not self.hid.connected:
            self._connect_usb()
        if not self.usb_live:
            self.router.emergency_stop()

    def _stop_all(self):
        self.playing = False
        self._seq_queue.clear()
        self.seq_lbl.config(text="")
        self.play_btn.config(text="Play Preview", bg="#059669")
        self.router.emergency_stop()
        self.status_lbl.config(text="All motors stopped.", fg=WARN_COLOR)

    def _test_once_usb(self):
        self._seq_queue.clear()
        self.seq_lbl.config(text="")
        if not self.hid.connected:
            self._connect_usb()
        self.usb_live_var.set(True)
        self.usb_live = True
        self.playing = True
        self.play_t0 = time.monotonic()
        self.play_btn.config(text="Stop Preview", bg="#dc2626")

    def _run_test_sequence(self):
        id_to_idx = {p["id"]: i for i, p in enumerate(self.patterns)}
        q = [id_to_idx[pid] for pid in ms.TEST_SEQUENCE_IDS if pid in id_to_idx]
        if not q:
            self.status_lbl.config(text="No research sequence patterns found.", fg=ERR_COLOR)
            return
        self.filter_var.set("All")
        self._refresh_listbox()
        self._seq_queue = q
        self._seq_pos = 0
        self._seq_wait_until = 0.0
        self._start_seq_step()

    def _start_seq_step(self):
        if self._seq_pos >= len(self._seq_queue):
            self._seq_queue.clear()
            self.playing = False
            self.play_btn.config(text="Play Preview", bg="#059669")
            self.seq_lbl.config(text="Sequence finished")
            self.status_lbl.config(text="15-event flight test sequence finished.", fg=OK_COLOR)
            return
        idx = self._seq_queue[self._seq_pos]
        self._select_pattern(idx)
        self.playing = True
        self.play_t0 = time.monotonic()
        self.play_btn.config(text="Stop Preview", bg="#dc2626")
        name = self.patterns[idx].get("name", "")
        self.seq_lbl.config(text=f"Seq {self._seq_pos + 1}/{len(self._seq_queue)}: {name}")
        self.status_lbl.config(text=f"Testing {self._seq_pos + 1}/{len(self._seq_queue)}: {name}", fg=ACCENT)

    # ------------------------------------------------------------------ Pattern List CRUD

    def _refresh_listbox(self):
        flt = self.filter_var.get()
        self.pat_list.delete(0, tk.END)
        self.filtered_indices = []
        for i, p in enumerate(self.patterns):
            is_res = str(p.get("id", "")).startswith("res_") or p.get("shape") == "synth"
            if flt == "Research" and not is_res:
                continue
            if flt == "SC / Custom" and is_res:
                continue
            self.filtered_indices.append(i)
            self.pat_list.insert(tk.END, p.get("name", p["id"]))
        pat_names = [p.get("name", p["id"]) for p in self.patterns]
        for cb in getattr(self, "_sc_combos", []):
            cb["values"] = pat_names
        for r in getattr(self, "_range_rows", []):
            r["cb"]["values"] = pat_names

    def _on_list_select(self, _e=None):
        sel = self.pat_list.curselection()
        if sel:
            lb_idx = int(sel[0])
            if 0 <= lb_idx < len(self.filtered_indices):
                self._select_pattern(self.filtered_indices[lb_idx])

    def _current_formula_key(self) -> str:
        lbl = self.formula_var.get()
        if lbl in self._formula_labels:
            return self._formula_keys[self._formula_labels.index(lbl)]
        return self._formula_keys[0]

    def _select_pattern(self, idx: int):
        if not (0 <= idx < len(self.patterns)):
            return
        self.current_idx = idx
        if idx in self.filtered_indices:
            lb_pos = self.filtered_indices.index(idx)
            self.pat_list.selection_clear(0, tk.END)
            self.pat_list.selection_set(lb_pos)
            self.pat_list.see(lb_pos)
        p = self.patterns[idx]
        self._loading_form = True
        try:
            self.name_var.set(p.get("name", ""))
            self.desc_var.set(p.get("description", ""))
            self.motors_var.set(p.get("motors", "both"))
            self.m1_pct_var.set(int(p.get("m1_pct", 70)))
            self.m2_pct_var.set(int(p.get("m2_pct", 55)))
            self.shape_var.set(p.get("shape", "pulse"))
            self.period_var.set(int(p.get("period_ms", 400)))
            self.duty_var.set(int(p.get("duty_pct", 40)))
            self.repeat_mode_var.set(p.get("repeat_mode", "continuous"))
            self.repeat_count_var.set(int(p.get("repeat_count", 1)))
            self.repeat_ms_var.set(int(p.get("repeat_ms", 1000)))
            self.m1_points = copy.deepcopy(p.get("m1_points") or [[0.0, 0.0], [0.25, 1.0], [0.6, 0.2], [1.0, 0.0]])
            self.m2_points = copy.deepcopy(p.get("m2_points") or [[0.0, 0.0], [0.25, 0.8], [0.6, 0.1], [1.0, 0.0]])
            fkey = p.get("synth_formula", "engine_start")
            if fkey in self._formula_keys:
                self.formula_var.set(self._formula_labels[self._formula_keys.index(fkey)])
            use_p = bool(p.get("use_active_profile", True))
            self.use_profile_var.set(use_p)
            params = self.active_params if use_p else (p.get("synth_params") or self.active_params)
            for k, _lbl, _lo, _hi, def_v, unit in ms.SYNTH_SLIDER_SPECS:
                val = int(params.get(k, def_v))
                self._synth_vars[k].set(val)
                self._synth_val_lbls[k].config(text=f"{val} {unit}")
        finally:
            self._loading_form = False
        self._on_shape_change()
        self._on_repeat_change()

    def _form_to_pattern(self) -> dict:
        existing = self.patterns[self.current_idx] if 0 <= self.current_idx < len(self.patterns) else {}
        name = self.name_var.get().strip() or "New Pattern"
        shape = self.shape_var.get()
        out = {
            "id": existing.get("id") or slugify(name),
            "name": name,
            "description": self.desc_var.get().strip(),
            "motors": self.motors_var.get(),
            "m1_pct": max(0, min(100, int(self.m1_pct_var.get()))),
            "m2_pct": max(0, min(100, int(self.m2_pct_var.get()))),
            "shape": shape,
            "period_ms": max(40, int(self.period_var.get() or 400)),
            "duty_pct": max(5, min(100, int(self.duty_var.get() or 40))),
            "repeat_mode": self.repeat_mode_var.get(),
            "repeat_count": max(1, int(self.repeat_count_var.get() or 1)),
            "repeat_ms": max(50, int(self.repeat_ms_var.get() or 1000)),
        }
        if shape == "synth":
            fkey = self._current_formula_key()
            out["synth_formula"] = fkey
            out["use_active_profile"] = bool(self.use_profile_var.get())
            out["synth_params"] = self._read_synth_sliders()
            out["period_ms"] = int(round(ms.pattern_cycle_duration_s(out, self.active_params) * 1000))
        elif shape == "custom_points":
            out["m1_points"] = copy.deepcopy(sorted(self.m1_points, key=lambda pt: pt[0]))
            out["m2_points"] = copy.deepcopy(sorted(self.m2_points, key=lambda pt: pt[0]))
        return out

    def _save_current(self):
        if self.current_idx < 0:
            self._new_pattern()
            return
        pat = self._form_to_pattern()
        self.patterns[self.current_idx] = pat
        self.lib["patterns"] = self.patterns
        ms.save_library(self.lib)
        self._refresh_listbox()
        self._select_pattern(self.current_idx)
        self.status_lbl.config(text=f"Saved '{pat['name']}' to motor_sequences.json", fg=OK_COLOR)

    def _new_synth_pattern(self):
        n = len(self.patterns) + 1
        pat = ms.make_synth_pattern("engine_start", pat_id=f"custom_synth_{n}", name=f"Custom Synth {n}", synth_params=self.active_params)
        self.patterns.append(pat)
        self.lib["patterns"] = self.patterns
        ms.save_library(self.lib)
        self.filter_var.set("All")
        self._refresh_listbox()
        self._select_pattern(len(self.patterns) - 1)

    def _new_pattern(self):
        n = len(self.patterns) + 1
        pat = ms._pat(f"custom_motor_{n}", f"Custom Motor {n}", "both", 70, 50, "pulse", 400, 40, "count", 2)
        self.patterns.append(pat)
        self.lib["patterns"] = self.patterns
        ms.save_library(self.lib)
        self.filter_var.set("All")
        self._refresh_listbox()
        self._select_pattern(len(self.patterns) - 1)

    def _dup_pattern(self):
        if not (0 <= self.current_idx < len(self.patterns)):
            return
        src = copy.deepcopy(self.patterns[self.current_idx])
        src["id"] = f"{src['id']}_copy_{int(time.time()) % 1000}"
        src["name"] = f"{src['name']} (Copy)"
        self.patterns.append(src)
        self.lib["patterns"] = self.patterns
        ms.save_library(self.lib)
        self._refresh_listbox()
        self._select_pattern(len(self.patterns) - 1)

    def _del_pattern(self):
        if not (0 <= self.current_idx < len(self.patterns)):
            return
        name = self.patterns[self.current_idx].get("name", "")
        if not messagebox.askyesno("Delete Pattern", f"Delete '{name}'?"):
            return
        self.patterns.pop(self.current_idx)
        self.lib["patterns"] = self.patterns
        ms.save_library(self.lib)
        self._refresh_listbox()
        if self.patterns:
            self._select_pattern(min(self.current_idx, len(self.patterns) - 1))
        else:
            self.current_idx = -1

    def _set_repeat_count(self, n: int):
        self.repeat_mode_var.set("count")
        self.repeat_count_var.set(n)
        self._on_repeat_change()

    def _on_repeat_change(self):
        rm = self.repeat_mode_var.get()
        self.cnt_spin.config(state="normal" if rm == "count" else "disabled")
        self.dur_spin.config(state="normal" if rm == "duration" else "disabled")
        self._redraw_waveform()

    def _toggle_play(self):
        self._seq_queue.clear()
        self.seq_lbl.config(text="")
        self.playing = not self.playing
        if self.playing:
            self.play_t0 = time.monotonic()
            self.play_btn.config(text="Stop Preview", bg="#dc2626")
        else:
            self.play_btn.config(text="Play Preview", bg="#059669")
            self.router.emergency_stop()

    def _test_pattern_by_name(self, pat_name_or_id: str):
        for i, p in enumerate(self.patterns):
            if p.get("name") == pat_name_or_id or p.get("id") == pat_name_or_id:
                self.filter_var.set("All")
                self._refresh_listbox()
                self._select_pattern(i)
                self.playing = True
                self.play_t0 = time.monotonic()
                self.play_btn.config(text="Stop Preview", bg="#dc2626")
                self.nb.select(0)
                return

    # ------------------------------------------------------------------ SC Bindings Tab

    def _add_range_row(self, rng: Optional[dict] = None):
        rng = rng or {"min_g": 6.5, "max_g": 10.5, "pattern_id": self.patterns[0]["id"] if self.patterns else "", "enabled": True, "priority": "P2"}
        id_to_name = {p["id"]: p.get("name", p["id"]) for p in self.patterns}
        pat_names = [p.get("name", p["id"]) for p in self.patterns]

        row_f = tk.Frame(self.ranges_frame, bg=PANEL)
        row_f.pack(fill="x", pady=2)
        en_var = tk.BooleanVar(value=bool(rng.get("enabled", True)))
        min_var = tk.DoubleVar(value=float(rng.get("min_g", 6.5)))
        max_var = tk.DoubleVar(value=float(rng.get("max_g", 10.5)))
        pid = str(rng.get("pattern_id", ""))
        pat_var = tk.StringVar(value=id_to_name.get(pid, pid))
        prio_var = tk.StringVar(value=str(rng.get("priority", "P2")))

        tk.Checkbutton(row_f, variable=en_var, bg=PANEL, fg=OK_COLOR, selectcolor=FIELD, activebackground=PANEL, activeforeground=OK_COLOR).pack(side="left", padx=(0, 6))
        tk.Label(row_f, text="Min G:", bg=PANEL, fg=MUTED, font=("Segoe UI", 8)).pack(side="left")
        tk.Spinbox(row_f, from_=0.0, to=35.0, increment=0.5, textvariable=min_var, width=5, bg=FIELD, fg=TEXT, relief="flat").pack(side="left", padx=(3, 10))
        tk.Label(row_f, text="Max G:", bg=PANEL, fg=MUTED, font=("Segoe UI", 8)).pack(side="left")
        tk.Spinbox(row_f, from_=0.5, to=50.0, increment=0.5, textvariable=max_var, width=5, bg=FIELD, fg=TEXT, relief="flat").pack(side="left", padx=(3, 12))
        cb = ttk.Combobox(row_f, textvariable=pat_var, values=pat_names, width=30, state="readonly")
        cb.pack(side="left", padx=(0, 8))
        ttk.Combobox(row_f, textvariable=prio_var, values=["P0", "P1", "P2"], width=4, state="readonly").pack(side="left", padx=(0, 8))
        tk.Button(row_f, text="Test", command=lambda pv=pat_var: self._test_pattern_by_name(pv.get()), bg="#263142", fg=TEXT, relief="flat", padx=8, pady=1, font=("Segoe UI", 8)).pack(side="left", padx=(0, 6))

        entry = {"frame": row_f, "en": en_var, "min": min_var, "max": max_var, "pat": pat_var, "prio": prio_var, "cb": cb}
        self._range_rows.append(entry)
        tk.Button(row_f, text="Del", command=lambda e=entry: self._del_range_row(e), bg="#7f1d1d", fg="#fff", relief="flat", padx=6, pady=1, font=("Segoe UI", 8)).pack(side="left")

    def _del_range_row(self, entry: dict):
        entry["frame"].destroy()
        if entry in self._range_rows:
            self._range_rows.remove(entry)

    def _apply_research_binding_defaults(self):
        if not messagebox.askyesno("Apply Research Defaults", "Map all Star Citizen events to the recommended research dual-motor patterns?"):
            return
        defs = ms.default_bindings()
        id_to_name = {p["id"]: p.get("name", p["id"]) for p in self.patterns}
        for ev_key, (en_var, pat_var, prio_var) in self._event_vars.items():
            d = defs["events"].get(ev_key)
            if d:
                en_var.set(bool(d.get("enabled", False)))
                pid = d.get("pattern_id", "")
                pat_var.set(id_to_name.get(pid, pid))
                prio_var.set(str(d.get("priority", "P2")))
        self.duck_en_var.set(True)
        self.duck_pct_var.set(40)
        self.hcap_var.set(55)
        self.status_lbl.config(text="Loaded recommended research SC bindings — click 'Save SC Motor Bindings' to apply.", fg=ACCENT)

    def _save_sc_bindings(self):
        name_to_id = {p.get("name", p["id"]): p["id"] for p in self.patterns}
        self.bindings["g_force_threshold"] = float(self.g_thresh_var.get())
        self.bindings["g_force_hysteresis"] = float(self.g_hyst_var.get())
        self.bindings["g_force_onset_ms"] = int(self.g_onset_var.get())
        self.bindings["ducking_enabled"] = bool(self.duck_en_var.get())
        self.bindings["ducking_pct"] = int(self.duck_pct_var.get())
        self.bindings["handle_cap_pct"] = int(self.hcap_var.get())
        self.bindings["profile_mode"] = self.sc_prof_mode_var.get()
        mp_name = self.sc_manual_prof_var.get()
        self.bindings["manual_profile_name"] = mp_name
        mp = self.profiles.get(mp_name, {})
        self.bindings["manual_style"] = mp.get("style", "Overall")
        self.bindings["manual_size"] = mp.get("size", "Light")

        ranges_out = []
        for r in self._range_rows:
            sel = r["pat"].get()
            ranges_out.append({
                "min_g": float(r["min"].get()),
                "max_g": float(r["max"].get()),
                "pattern_id": name_to_id.get(sel, sel),
                "enabled": bool(r["en"].get()),
                "priority": r["prio"].get(),
            })
        self.bindings["g_force_ranges"] = ranges_out
        ev_out = {}
        for ev_key, (en_var, pat_var, prio_var) in self._event_vars.items():
            sel = pat_var.get()
            ev_out[ev_key] = {
                "pattern_id": name_to_id.get(sel, sel),
                "enabled": bool(en_var.get()),
                "priority": prio_var.get(),
            }
        self.bindings["events"] = ev_out
        ms.save_bindings(self.bindings)
        self.status_lbl.config(text="Saved SC motor bindings, profile mode & mixer rules to sc_motor_bindings.json", fg=OK_COLOR)

    # ------------------------------------------------------------------ Graph Editing & Rendering

    def _convert_shape_to_points(self):
        pat = self._form_to_pattern()
        period_s = ms.pattern_cycle_duration_s(pat, self.active_params)
        p1, p2 = [], []
        n = 12
        for i in range(n + 1):
            frac = i / n
            m1, m2 = ms.eval_motor_pattern(pat, frac * period_s * 0.999, profile_params=self.active_params)
            p1.append([round(frac, 3), round(min(1.0, m1), 3)])
            p2.append([round(frac, 3), round(min(1.0, m2), 3)])
        self.m1_points = p1
        self.m2_points = p2
        self.m1_pct_var.set(100)
        self.m2_pct_var.set(100)
        self.period_var.set(int(round(period_s * 1000)))
        self.shape_var.set("custom_points")
        self._on_shape_change()
        self.status_lbl.config(text="Converted waveform to editable graph points (L-click add/drag, R-click delete).", fg=ACCENT)

    def _canvas_to_pt(self, x: int, y: int) -> Tuple[float, float]:
        w = max(320, self.wave_canvas.winfo_width())
        h = max(200, self.wave_canvas.winfo_height())
        t = max(0.0, min(1.0, (x - 36) / max(1, w - 48)))
        v = max(0.0, min(1.0, ((h - 24) - y) / max(1, h - 44)))
        return round(t, 3), round(v, 3)

    def _pt_to_canvas(self, t: float, v: float) -> Tuple[float, float]:
        w = max(320, self.wave_canvas.winfo_width())
        h = max(200, self.wave_canvas.winfo_height())
        return 36 + (w - 48) * t, (h - 24) - v * (h - 44)

    def _find_nearest_pt(self, x: int, y: int, max_dist: float = 12.0) -> Optional[Tuple[str, int]]:
        best = None
        best_d = max_dist
        for cname, pts in [("m1", self.m1_points), ("m2", self.m2_points)]:
            for idx, (pt_t, pt_v) in enumerate(pts):
                px, py = self._pt_to_canvas(pt_t, pt_v)
                d = ((px - x) ** 2 + (py - y) ** 2) ** 0.5
                if d <= best_d:
                    best_d = d
                    best = (cname, idx)
        return best

    def _on_wave_click(self, evt):
        if self.shape_var.get() != "custom_points":
            return
        hit = self._find_nearest_pt(evt.x, evt.y)
        if hit:
            self._drag_pt = hit
            return
        t, v = self._canvas_to_pt(evt.x, evt.y)
        cname = self.edit_curve_var.get()
        pts = self.m1_points if cname == "m1" else self.m2_points
        pts.append([t, v])
        pts.sort(key=lambda p: p[0])
        self._drag_pt = (cname, pts.index([t, v]))
        self._redraw_waveform()

    def _on_wave_drag(self, evt):
        if self.shape_var.get() != "custom_points" or not self._drag_pt:
            return
        cname, idx = self._drag_pt
        pts = self.m1_points if cname == "m1" else self.m2_points
        if 0 <= idx < len(pts):
            t, v = self._canvas_to_pt(evt.x, evt.y)
            pts[idx] = [t, v]
            self._redraw_waveform()

    def _on_wave_right_click(self, evt):
        if self.shape_var.get() != "custom_points":
            return
        hit = self._find_nearest_pt(evt.x, evt.y)
        if hit:
            cname, idx = hit
            pts = self.m1_points if cname == "m1" else self.m2_points
            if len(pts) > 2:
                pts.pop(idx)
                self._redraw_waveform()

    def _redraw_waveform(self, _evt=None, playhead_frac: Optional[float] = None):
        c = self.wave_canvas
        c.delete("all")
        w = max(360, c.winfo_width())
        h = max(240, c.winfo_height())
        pat = self._form_to_pattern()

        if pat["shape"] == "synth":
            res = ms.synthesize_pattern(pat, profile_params=self.active_params, n_samples=300)
            cb, ch, ob, oh = res["cb"], res["ch"], res["ob"], res["oh"]
            n = len(cb)
            pad_l, pad_r = 40, 14
            track_h = (h - 54) // 2
            tracks = [
                ("Base M1 (large ERM, ~25-65 Hz)", cb, ob, 18, 18 + track_h, M1_COLOR, "#1e3a5f"),
                ("Handle M2 (small ERM, ~90-200 Hz, 55% cap)", ch, oh, 34 + track_h, 34 + 2 * track_h, M2_COLOR, "#5c2614"),
            ]
            for title, cmd, est, y_top, y_bot, line_col, fill_col in tracks:
                c.create_text(pad_l, y_top - 8, text=title, fill=line_col, anchor="w", font=("Segoe UI", 8, "bold"))
                c.create_line(pad_l, y_bot, w - pad_r, y_bot, fill="#334155")
                for frac in (0.5, 1.0):
                    gy = y_bot - frac * (y_bot - y_top - 4)
                    c.create_line(pad_l, gy, w - pad_r, gy, fill="#1f2937", dash=(2, 4))
                c.create_text(pad_l - 4, y_top + 4, text="100%", fill=MUTED, anchor="e", font=("Segoe UI", 7))
                c.create_text(pad_l - 4, y_bot, text="0%", fill=MUTED, anchor="e", font=("Segoe UI", 7))

                poly = [pad_l, y_bot]
                line_pts = []
                span_w = max(1, w - pad_l - pad_r)
                span_h = max(1, y_bot - y_top - 4)
                for i in range(n):
                    x = pad_l + span_w * i / (n - 1)
                    ye = y_bot - est[i] * span_h
                    yc = y_bot - cmd[i] * span_h
                    poly.extend((x, ye))
                    line_pts.extend((x, yc))
                poly.extend((w - pad_r, y_bot))
                if len(poly) >= 6:
                    c.create_polygon(*poly, fill=fill_col, outline="")
                if len(line_pts) >= 4:
                    c.create_line(*line_pts, fill=line_col, width=1.6)

            if playhead_frac is not None and 0.0 <= playhead_frac <= 1.0:
                px = pad_l + (w - pad_l - pad_r) * playhead_frac
                c.create_line(px, 14, px, h - 18, fill="#ffffff", width=1.5, dash=(3, 2))

            c.create_text(pad_l, h - 8, text="0.0 s", fill=MUTED, anchor="w", font=("Segoe UI", 8))
            c.create_text(w - pad_r, h - 8, text=f"{res['duration_s']:.2f} s  (line = command, fill = ERM output)", fill=MUTED, anchor="e", font=("Segoe UI", 8))

            lvl = res["fatigue_level"]
            fcol = OK_COLOR if lvl == "low" else (WARN_COLOR if lvl == "moderate" else ERR_COLOR)
            self.metrics_lbl.config(
                text=(
                    f"Base peak: {res['base_peak_pwm']}/255 (~{res['base_est_hz']} Hz)  |  "
                    f"Handle peak: {res['handle_peak_pwm']}/255 (~{res['handle_est_hz']} Hz)  |  "
                    f"Duty: {res['base_duty_pct']}% / {res['handle_duty_pct']}%  |  "
                    f"Fatigue: {res['fatigue_score']} ({lvl})"
                ),
                fg=fcol,
            )
            return

        # Classic / custom_points single-canvas rendering
        period_s = max(0.04, pat["period_ms"] / 1000.0)
        span_s = period_s * (2 if pat["repeat_mode"] == "continuous" else max(1, min(4, pat["repeat_count"])))
        if pat["repeat_mode"] == "duration":
            span_s = max(0.2, min(4.0, pat["repeat_ms"] / 1000.0))

        for frac in (0.25, 0.5, 0.75):
            y = int(h - 24 - frac * (h - 44))
            c.create_line(36, y, w - 12, y, fill="#1f2937", dash=(2, 4))
        c.create_text(18, 20, text="100%", fill=MUTED, font=("Segoe UI", 7))
        c.create_text(18, h - 24, text="0%", fill=MUTED, font=("Segoe UI", 7))
        c.create_text(w // 2, h - 10, text=f"Preview span: {span_s*1000:.0f} ms (Base M1 = Blue, Grip M2 = Orange)", fill=MUTED, font=("Segoe UI", 8))

        pts1, pts2 = [], []
        samples = 140
        max1, max2, on1, on2 = 0.0, 0.0, 0, 0
        for i in range(samples + 1):
            t = span_s * i / samples
            m1, m2 = ms.eval_motor_pattern(pat, t, profile_params=self.active_params)
            max1, max2 = max(max1, m1), max(max2, m2)
            if m1 > 0:
                on1 += 1
            if m2 > 0:
                on2 += 1
            x = 36 + (w - 48) * i / samples
            pts1.extend((x, (h - 24) - m1 * (h - 44)))
            pts2.extend((x, (h - 24) - m2 * (h - 44)))
        if len(pts1) >= 4:
            c.create_line(*pts1, fill=M1_COLOR, width=2)
            c.create_line(*pts2, fill=M2_COLOR, width=2)

        if pat["shape"] == "custom_points":
            for _cname, pts, col in [("m1", self.m1_points, M1_COLOR), ("m2", self.m2_points, M2_COLOR)]:
                for pt_t, pt_v in pts:
                    px, py = self._pt_to_canvas(pt_t, pt_v)
                    c.create_oval(px - 5, py - 5, px + 5, py + 5, fill=col, outline="#ffffff", width=1)

        self.metrics_lbl.config(
            text=(
                f"Base peak: {int(max1*255)}/255  |  Handle peak: {int(max2*255)}/255  |  "
                f"Duty: {int(100*on1/(samples+1))}% / {int(100*on2/(samples+1))}%  |  (Macro shape)"
            ),
            fg=TEXT,
        )

    # ------------------------------------------------------------------ 50 Hz Tick

    def _tick(self):
        now = time.monotonic()
        pat = self._form_to_pattern()
        m1, m2 = 0.0, 0.0

        if self._seq_queue and not self.playing and self._seq_wait_until > 0.0 and now >= self._seq_wait_until:
            self._seq_wait_until = 0.0
            self._seq_pos += 1
            self._start_seq_step()
            pat = self._form_to_pattern()

        if self.playing:
            elapsed = now - self.play_t0
            seq_mode = bool(self._seq_queue)
            cyc_s = ms.pattern_cycle_duration_s(pat, self.active_params)
            done = (elapsed >= cyc_s) if seq_mode else ms.is_pattern_finished(pat, elapsed, self.active_params)
            if done:
                self.playing = False
                if seq_mode:
                    self._seq_wait_until = now + 0.85
                else:
                    self.play_btn.config(text="Play Preview", bg="#059669")
                    self.status_lbl.config(text=f"Pattern '{pat['name']}' finished.", fg=ACCENT)
            else:
                m1, m2 = ms.eval_motor_pattern(pat, elapsed, profile_params=self.active_params)
                if pat["shape"] == "synth" and cyc_s > 0:
                    self._redraw_waveform(playhead_frac=(elapsed % cyc_s) / cyc_s)

        if self.usb_live and self.hid.connected:
            m1_pwm, m2_pwm = self.router.apply_levels(m1, m2, now)
            if not self.hid.connected:
                self.usb_lbl.config(text="USB HID: Disconnected", fg=ERR_COLOR)
        else:
            if self.router.last_m1_pwm != 0 or self.router.last_m2_pwm != 0:
                self.router.emergency_stop()
            m1_pwm = self.router.tuning.map_pwm(1, m1)
            m2_pwm = self.router.tuning.map_pwm(2, m2)

        self.m1_lbl.config(text=f"Base M1: {int(m1*100):3d}% (PWM {m1_pwm})")
        self.m2_lbl.config(text=f"Grip M2: {int(m2*100):3d}% (PWM {m2_pwm})")
        for bar, val, col in [(self.m1_bar, m1, M1_COLOR), (self.m2_bar, m2, M2_COLOR)]:
            bar.delete("all")
            bw = max(10, bar.winfo_width())
            bar.create_rectangle(0, 0, int(bw * val), 16, fill=col, outline="")

        self.root.after(20, self._tick)

    def on_close(self):
        self.router.emergency_stop()
        self.hid.close()
        self.root.destroy()


def main():
    root = tk.Tk()
    app = MotorEditorApp(root)
    root.protocol("WM_DELETE_WINDOW", app.on_close)
    root.mainloop()


if __name__ == "__main__":
    main()
