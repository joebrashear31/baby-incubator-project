# /// script
# requires-python = ">=3.11"
# dependencies = ["pyserial>=3.5,<4"]
# ///

"""Native dashboard for the IncubatorMultiProbe Arduino firmware."""

import errno
import json
import math
import os
import subprocess
import sys
import tkinter as tk
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path
from tempfile import NamedTemporaryFile
from time import monotonic
from tkinter import messagebox, ttk

import serial
from serial.tools.list_ports import comports

from temperature_history import TestPlot

THEME_FILE = Path.home() / ".config" / "incubator-dashboard" / "theme"
PROBE_LAYOUT_FILE = THEME_FILE.with_name("probes.json")
PROBES = {
    "air": ("Chamber air", "TMP117"),
    "far": ("Far-side air", "DS18B20 #1"),
    "plate": ("Aluminum plate", "DS18B20 #2"),
}
MAX_PROBE_NAME = 36
THEMES = {
    "dark": ("#14161c", "#21242d", "#2c3444", "#e6eaf4", "#b9c3d6", "#abc7ff", "#102d5a"),
    "light": ("#f8faff", "#edf2fb", "#e1e9f9", "#192338", "#465773", "#0b57d0", "#ffffff"),
}
PROBE_SURFACES = {
    "dark": ("#232d46", "#292742", "#1e3430"),
    "light": ("#e4edff", "#eee8fa", "#e1f2eb"),
}
FAIL_LIMIT = 5
# Firmware kOpenPlateCutoffC: the plate probe latches here during OPEN runs and idle.
OPEN_PLATE_CUTOFF_C = 60.0
SENSOR_NAMES = {"CHAMBER": "chamber-air", "FAR": "far-air", "PLATE": "plate", "PROBE": "extra-probe"}
FAULT_MESSAGES = {
    **{f"{key}_TIMEOUT": f"{FAIL_LIMIT} consecutive {name} readings missed. Heat stopped. "
                         "Restart once readings return."
       for key, name in SENSOR_NAMES.items()},
    "TMP117_FAULT": "TMP117 read failed.",
    "TEST_REQUIRES_TWO_DS18B20": "The Arduino needs both DS18B20 probes on D2 before it enables heat.",
    "DS18B20_FAULT": "A DS18B20 reading failed. Check D2, probe power and ground, and the 4.7 kΩ pull-up.",
    "SENSOR_DISAGREEMENT": "The temperature sensor readings disagree.",
    "SHUTDOWN_LATCHED": "The thermal limit latched. Check temperatures before resetting the Arduino.",
    "E_STOP_LATCHED": "E-Stop is latched. Clearing it leaves the output off.",
    "START_BLOCKED": "The Arduino rejected On. Check the sensor status and clear any latched stop first.",
    "INVALID_OPEN_DUTY": "Use a fixed heater duty between 1% and 100%.",
    "SENSORS_STARTING": "The Arduino is waiting for its first valid sensor readings.",
    "ALREADY_RUNNING": "The Arduino reports that a heat or diagnostic run is already active.",
    "PLATE_ABOVE_CUTOFF": "The plate is still above the 37.5 °C cutoff after a fixed-power test. "
                          "Let it cool before Heat or PID.",
    "LINK_TIMEOUT": "The Arduino stopped after it lost the USB heartbeat.",
}
# Per-sensor reason codes in the DATA line (firmware SensorState.reason).
SENSOR_REASONS = {
    "OK": "reading valid",
    "ABSENT": "no sensor in this slot",
    "PENDING": "no conversion yet",
    "JUMP": "jumped more than 10 °C in one sample",
    "RANGE": "out-of-range value",
    "I2C_TIMEOUT": "the sensor bus timed out",
    "NO_RESPONSE": "the sensor did not answer at address 0x48",
    "WRITE_ERR": "the register request failed",
    "INCOMPLETE": "the sensor returned an incomplete reading",
    "WRONG_ID": "the sensor returned an unexpected device ID",
    "DISCONNECTED_OR_CRC": "probe disconnected or CRC error (-127 °C)",
    "POR_85": "probe returned its 85 °C power-on value",
}
MISSING_STATUSES = {f"{key}_MISSING": name for key, name in SENSOR_NAMES.items()}
REASON_KEYS = ("air", "far", "plate")
MISSING_KEYS = dict(zip(MISSING_STATUSES, REASON_KEYS))

BLOCK_LABELS = {
    **{status: f"Heating · {name} reading missed · holding power"
       for status, name in MISSING_STATUSES.items()},
    **{f"{key}_TIMEOUT": f"Heat stopped · {FAIL_LIMIT} {name} readings missed"
       for key, name in SENSOR_NAMES.items()},
    "TMP117_FAULT": "Heat blocked · TMP117 fault",
    "TEST_REQUIRES_TWO_DS18B20": "Heat blocked · DS18B20 probes missing",
    "DS18B20_FAULT": "Heat blocked · DS18B20 fault",
    "SENSOR_DISAGREEMENT": "Heat blocked · sensor disagreement",
    "SHUTDOWN_LATCHED": "Thermal shutdown latched",
}
LINK_TIMEOUT = 3.2
USB_STARTUP_TIMEOUT = 7.0


def round_fill(image, color, radius):
    width, height = image.width(), image.height()
    image.blank()
    for y in range(height):
        distance = max(0, radius - y, y - (height - radius - 1))
        inset = radius - int(math.sqrt(radius * radius - distance * distance))
        image.put(color, to=(inset, y, width - inset, y + 1))


def available_ports():
    ports = [port for port in comports() if port.vid is not None
             or any(tag in port.device.lower() for tag in ("usbmodem", "usbserial", "wchusb"))
             or port.device.startswith("COM")]
    return sorted(ports, key=lambda port: (port.vid not in (0x2341, 0x2A03),
                                          "usbmodem" not in port.device.lower(), port.device))


def port_is_open_on_mac(device):
    if sys.platform != "darwin":
        return False
    paths = [device]
    if device.startswith("/dev/cu."):
        paths.append(device.replace("/dev/cu.", "/dev/tty.", 1))
    try:
        result = subprocess.run(["/usr/sbin/lsof", "-nP", "-t", *paths],
                                capture_output=True, text=True, timeout=.7, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return bool(result.stdout.strip())


@dataclass(frozen=True)
class Reading:
    air: float
    far: float
    plate: float
    pwm: int = 0
    on: bool = False
    status: str = "OK"
    trigger: str = ""
    estop: bool = False
    target_c: float = 37.0
    cutoff_c: float = 37.5
    fan_target: int | None = None
    fan_duty: int | None = None
    control_mode: str | None = None
    heater_phase: str | None = None
    pid_base_pwm: int | None = None
    arduino_ms: int | None = None
    reasons: tuple[str, str, str] | None = None
    failures: tuple[int, int, int] | None = None

    def cutoff_for(self, key):
        """Return the latch temperature the firmware applies to this sensor now."""
        if key == "plate" and self.control_mode in ("OPEN_LOOP", "IDLE"):
            return OPEN_PLATE_CUTOFF_C
        return self.cutoff_c

    def sensor_fault(self, key):
        """Return (reason, consecutive failures) for a sensor that missed, else None."""
        if self.reasons is None:
            return None
        index = REASON_KEYS.index(key)
        reason = self.reasons[index]
        return None if reason in ("OK", "ABSENT") else (reason, self.failures[index])

    @classmethod
    def parse(cls, line):
        fields = line.split(",")
        if (len(fields) not in (11, 13, 14, 17, 23) or fields[0] != "DATA"
                or fields[5] not in ("0", "1") or fields[10] not in ("0", "1")):
            return None
        try:
            air, far, plate = map(float, fields[1:4])
            pwm = int(fields[4])
            target_c, cutoff_c = map(float, fields[7:9])
            fan_target, fan_duty = map(int, fields[11:13]) if len(fields) >= 13 else (None, None)
            pid_base = int(fields[15]) if len(fields) >= 17 and fields[15] else None
            arduino_ms = int(fields[16]) if len(fields) >= 17 else None
            failures = tuple(map(int, fields[20:23])) if len(fields) == 23 else None
        except ValueError:
            return None
        reasons = tuple(fields[17:20]) if len(fields) == 23 else None
        if reasons is not None and (any(reason not in SENSOR_REASONS for reason in reasons)
                                    or any(not 0 <= count <= 255 for count in failures)):
            return None
        if not 0 <= pwm <= 255 or (pid_base is not None and not 0 <= pid_base <= 255):
            return None
        temperatures = [value if -55 <= value <= 150 else math.nan for value in (air, far, plate)]
        if fan_target is not None and not (0 <= fan_target <= 100 and 0 <= fan_duty <= 100):
            return None
        if not 20 <= target_c < cutoff_c <= 37.5:
            return None
        mode = fields[13] if len(fields) >= 14 else None
        if mode not in (None, "IDLE", "PID", "OPEN_LOOP", "HEAT_TO_TARGET", "TEST"):
            return None
        phase = fields[14] if len(fields) >= 17 else None
        if phase not in (None, "OFF", "SAFETY_STOP", "PID", "WARMUP_FULL", "WARMUP_TAPER",
                         "FIXED_POWER", "HEATER_TEST", "FAN_TEST", "SENSOR_HOLD"):
            return None
        if arduino_ms is not None and not 0 <= arduino_ms <= 0xFFFFFFFF:
            return None
        return cls(*temperatures, pwm, fields[5] == "1", fields[6], fields[9], fields[10] == "1",
                   target_c, cutoff_c, fan_target, fan_duty, mode, phase, pid_base, arduino_ms,
                   reasons, failures)


def validate_limits(values):
    try:
        target, warning, cutoff = (round(float(value) * 100) for value in values)
    except (ValueError, OverflowError):
        return None
    if 2000 <= target and target + 25 <= cutoff <= 3750 and target <= warning < cutoff:
        return target, warning, cutoff
    return None


def load_probe_layout():
    try:
        saved = json.loads(PROBE_LAYOUT_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        saved = {}
    if not isinstance(saved, dict):
        saved = {}
    order = saved.get("order")
    if (not isinstance(order, list) or len(order) != len(PROBES)
            or not all(isinstance(key, str) for key in order) or set(order) != set(PROBES)):
        order = list(PROBES)
    names = saved.get("names")
    if not isinstance(names, dict):
        names = {}
    labels = {}
    for key, (default_name, _) in PROBES.items():
        name = names.get(key)
        name = name.strip() if isinstance(name, str) else ""
        labels[key] = name if name and name.isprintable() and len(name) <= MAX_PROBE_NAME else default_name
    return order, labels


def save_probe_layout(order, names):
    PROBE_LAYOUT_FILE.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=PROBE_LAYOUT_FILE.parent,
                            delete=False) as temporary:
        path = Path(temporary.name)
        try:
            json.dump({"order": order, "names": names}, temporary, ensure_ascii=False)
            temporary.close()
            path.replace(PROBE_LAYOUT_FILE)
        finally:
            path.unlink(missing_ok=True)


class Dashboard:
    def __init__(self, root):
        self.root = root
        root.title("Incubator Control")
        root.geometry("980x800")
        root.minsize(705, 526)
        root.protocol("WM_DELETE_WINDOW", self.close)
        self.style = ttk.Style(root)
        self.style.theme_use("clam")
        self.surface_images = {}
        self.create_styles()
        try:
            self.theme = "light" if THEME_FILE.read_text().strip() == "light" else "dark"
        except OSError:
            self.theme = "dark"
        self.target, self.warning, self.cutoff = (3700, 3715, 3750)
        self.simulation = True
        self.reading = Reading(22.70, 22.60, 22.70, fan_target=0, fan_duty=0, control_mode="IDLE")
        self.port = None
        self.buffer = b""
        self.link_ready = False
        self.opened_at = 0.0
        self.received_bytes = False
        self.legacy_output = False
        self.last_data = 0.0
        self.last_ping = 0.0
        self.last_handshake = 0.0
        self.last_simulation = monotonic()
        self.pending = ""
        self.deadline = 0.0
        self.start_acknowledged = False
        self.last_event = tk.StringVar(root)
        self.probe_status = {}
        self.tmp117_read_error = ""
        self.timeout_detail = ""
        self.off_acknowledged = False
        self.wants_on = False
        self.fan_requested = False
        self.simulation_fan_kick_until = 0.0
        self.fan_setting = tk.DoubleVar(root, value=100)
        self.fan_setting_text = tk.StringVar(root, "100%")
        self.settings_dialog = None
        self.arrange_dialog = None
        self.probe_order, names = load_probe_layout()
        self.note = tk.StringVar(root, "Simulation ready")
        self.output_detail = tk.StringVar(root)
        self.probe_names = {key: tk.StringVar(root, names[key]) for key in PROBES}
        self.temperatures = {key: tk.StringVar(root) for key in PROBES}
        self.probe_cards = {}
        self.test_plot = TestPlot(self)
        self.build()
        self.apply_theme()
        self.refresh()
        root.after(100, self.poll)

    def create_styles(self):
        buttons = ("Power", "EStop", "Connect")
        for name in ("Card", *PROBES, *buttons):
            image = tk.PhotoImage(master=self.root, width=46, height=44)
            self.surface_images[name] = image
            element = f"{name}.surface"
            if name in buttons:
                disabled = tk.PhotoImage(master=self.root, width=46, height=44)
                self.surface_images[name + "Disabled"] = disabled
                self.style.element_create(element, "image", image, ("disabled", disabled),
                                          border=19, sticky="nsew")
                children = self.style.layout("TButton")[0][1]["children"]
                self.style.layout(f"{name}.TButton", [(element, {"sticky": "nsew", "children": children})])
            else:
                self.style.element_create(element, "image", image, border=19, sticky="nsew")
                self.style.layout(f"{name}.TFrame", [(element, {"sticky": "nsew"})])

    def build(self):
        self.viewport = tk.Canvas(self.root, highlightthickness=0, yscrollincrement=24)
        scrollbar = ttk.Scrollbar(self.root, orient="vertical", command=self.viewport.yview)
        scrollbar.pack(side="right", fill="y")
        self.viewport.configure(yscrollcommand=scrollbar.set)
        self.viewport.pack(side="left", fill="both", expand=True)
        shell = ttk.Frame(self.viewport, padding=(24, 18))
        content = self.viewport.create_window(0, 0, window=shell, anchor="nw")
        shell.bind("<Configure>", lambda _event: self.viewport.configure(
            scrollregion=self.viewport.bbox("all")))
        self.viewport.bind("<Configure>", lambda event: self.viewport.itemconfigure(
            content, width=event.width))
        self.root.bind("<MouseWheel>", self.scroll_dashboard)
        self.root.bind("<Button-4>", self.scroll_dashboard)
        self.root.bind("<Button-5>", self.scroll_dashboard)
        header = ttk.Frame(shell)
        header.pack(fill="x", pady=(0, 19))
        ttk.Label(header, text="Incubator control", style="Title.TLabel").pack(side="left")
        self.theme_button = ttk.Button(header, command=self.toggle_theme)
        self.theme_button.pack(side="right", padx=(8, 0))
        self.usb_button = ttk.Button(header, command=self.choose_port, style="Connect.TButton")
        self.usb_button.pack(side="right", padx=(8, 0))
        self.mode_label = ttk.Label(header, style="Mode.TLabel", padding=(10, 5))
        self.mode_label.pack(side="right")

        ttk.Label(shell, text="Temperatures", style="Section.TLabel").pack(anchor="w", pady=(0, 9))
        cards = ttk.Frame(shell)
        cards.pack(fill="x", pady=(0, 14))
        cards.columnconfigure((0, 1, 2), weight=1, uniform="cards")
        for key, (_, chip) in PROBES.items():
            card = ttk.Frame(cards, style=f"{key}.TFrame", padding=(20, 19))
            self.probe_cards[key] = card
            ttk.Label(card, textvariable=self.probe_names[key], wraplength=175,
                      style=f"{key}.Name.TLabel").pack(anchor="w")
            value = ttk.Frame(card, style=f"{key}.Value.TFrame")
            value.pack(anchor="w", pady=(7, 5))
            ttk.Label(value, textvariable=self.temperatures[key],
                      style=f"{key}.Temperature.TLabel").pack(side="left", anchor="s")
            ttk.Label(value, text="°C",
                      style=f"{key}.Unit.TLabel").pack(side="left", anchor="s", pady=(0, 9), padx=(5, 0))
            ttk.Label(card, text=chip, style=f"{key}.Chip.TLabel").pack(anchor="w")
            self.probe_status[key] = ttk.Label(card, style=f"{key}.Chip.TLabel")
            self.probe_status[key].pack(anchor="w", pady=(3, 0))
        self.place_probe_cards()

        controls = ttk.Frame(shell, style="Card.TFrame", padding=(16, 13))
        controls.pack(fill="x")
        status = ttk.Frame(controls, style="ControlBody.TFrame")
        status.pack(side="left", padx=(4, 8))
        self.state_label = ttk.Label(status, style="Card.TLabel")
        self.state_label.pack(anchor="w")
        self.output_label = ttk.Label(status, textvariable=self.output_detail, style="CardMuted.TLabel")
        self.output_label.pack(anchor="w", pady=(3, 0))
        self.estop_button = ttk.Button(controls, text="E-Stop", command=self.estop, style="EStop.TButton")
        self.estop_button.pack(side="right")
        self.power_button = ttk.Button(controls, command=lambda: self.toggle_power(to_target=True),
                                       style="Power.TButton")
        self.power_button.pack(side="right", padx=(8, 10))
        fan_row = ttk.Frame(shell, padding=(4, 8))
        fan_row.pack(fill="x")
        ttk.Label(fan_row, text="Fans", style="Section.TLabel").pack(side="left")
        self.fan_scale = ttk.Scale(fan_row, from_=50, to=100, variable=self.fan_setting,
                                   command=self.update_fan_setting, length=170)
        self.fan_scale.pack(side="left", padx=(10, 6))
        ttk.Label(fan_row, textvariable=self.fan_setting_text, width=5).pack(side="left")
        self.fan_apply = ttk.Button(fan_row, text="Set fan", command=self.apply_fan)
        self.fan_apply.pack(side="left", padx=(4, 6))
        self.fan_off = ttk.Button(fan_row, text="Fan off", command=lambda: self.set_fan(0))
        self.fan_off.pack(side="left")
        self.fan_readout = ttk.Label(shell, style="Muted.TLabel")
        self.fan_readout.pack(anchor="w", padx=4)

        ttk.Label(shell, textvariable=self.note, style="Muted.TLabel", wraplength=620,
                  justify="left").pack(anchor="w", pady=(12, 9))
        self.event_label = ttk.Label(shell, textvariable=self.last_event, style="Muted.TLabel",
                                     wraplength=620, justify="left")
        self.event_label.pack(anchor="w")
        footer = ttk.Frame(shell)
        footer.pack(fill="x")
        ttk.Button(footer, text="Settings…", command=self.settings).pack(side="right")
        ttk.Button(footer, text="Arrange Probes…", command=self.arrange_probes).pack(
            side="right", padx=(0, 8))
        self.reset_button = ttk.Button(footer, text="Clear E-Stop", command=self.clear_estop)

        self.test_plot.build(shell)

    def scroll_dashboard(self, event):
        if isinstance(event.widget, (ttk.Combobox, ttk.Spinbox)):
            return
        if event.num in (4, 5):
            direction = -1 if event.num == 4 else 1
        else:
            direction = -1 if event.delta > 0 else 1
        self.viewport.yview_scroll(direction, "units")

    def place_probe_cards(self):
        for position, key in enumerate(self.probe_order):
            padding = (0 if position == 0 else 6, 0 if position == len(PROBES) - 1 else 6)
            self.probe_cards[key].grid(row=0, column=position, padx=padding, sticky="nsew")

    def arrange_probes(self):
        if self.arrange_dialog is not None and self.arrange_dialog.winfo_exists():
            self.arrange_dialog.lift()
            return
        dialog = tk.Toplevel(self.root)
        self.arrange_dialog = dialog
        dialog.title("Arrange Probes")
        dialog.transient(self.root)
        panel = ttk.Frame(dialog, padding=18)
        panel.pack(fill="both", expand=True)
        ttk.Label(panel, text="Top to bottom here is left to right on the dashboard.",
                  style="Muted.TLabel").pack(anchor="w", pady=(0, 10))

        order = self.probe_order.copy()
        entries = {key: tk.StringVar(dialog, self.probe_names[key].get()) for key in PROBES}
        rows = {}

        def place_rows():
            for position, key in enumerate(order):
                row, up, down = rows[key]
                row.grid_configure(row=position)
                up.state(["disabled"] if position == 0 else ["!disabled"])
                down.state(["disabled"] if position == len(order) - 1 else ["!disabled"])

        def move(key, offset):
            current = order.index(key)
            destination = current + offset
            if 0 <= destination < len(order):
                order[current], order[destination] = order[destination], order[current]
                place_rows()

        list_frame = ttk.Frame(panel)
        list_frame.pack(fill="x")
        list_frame.columnconfigure(0, weight=1)
        for position, (key, (_, chip)) in enumerate(PROBES.items()):
            row = ttk.Frame(list_frame)
            row.grid(row=position, column=0, sticky="ew", pady=4)
            ttk.Label(row, text=chip, width=15).pack(side="left")
            ttk.Entry(row, textvariable=entries[key], width=22).pack(
                side="left", fill="x", expand=True, padx=(0, 8))
            up = ttk.Button(row, text="Move up", command=lambda probe=key: move(probe, -1))
            down = ttk.Button(row, text="Move down", command=lambda probe=key: move(probe, 1))
            up.pack(side="left")
            down.pack(side="left", padx=(6, 0))
            rows[key] = (row, up, down)
        place_rows()
        feedback = ttk.Label(panel, style="Muted.TLabel")
        feedback.pack(anchor="w", pady=(8, 4))

        def save():
            names = {key: field.get().strip() or PROBES[key][0] for key, field in entries.items()}
            if any(len(name) > MAX_PROBE_NAME or not name.isprintable() for name in names.values()):
                feedback.configure(text=f"Use up to {MAX_PROBE_NAME} characters per probe name.")
                return
            try:
                save_probe_layout(order, names)
            except OSError:
                feedback.configure(text="The layout could not be saved. Check your local file permissions.")
                return
            self.probe_order = order
            for key, name in names.items():
                self.probe_names[key].set(name)
            self.place_probe_cards()
            self.test_plot.draw()
            dialog.destroy()

        buttons = ttk.Frame(panel)
        buttons.pack(fill="x", pady=(4, 0))
        ttk.Button(buttons, text="Save", command=save).pack(side="right")
        ttk.Button(buttons, text="Cancel", command=dialog.destroy).pack(side="right", padx=(0, 8))

    def apply_theme(self):
        self.theme_colors = THEMES[self.theme]
        background, card, border, foreground, muted, power, ink = self.theme_colors
        self.root.configure(background=background)
        self.viewport.configure(background=background)
        self.style.configure("TFrame", background=background)
        self.style.configure("ControlBody.TFrame", background=card)
        self.style.configure("TLabel", background=background, foreground=foreground, font=("Helvetica Neue", 13))
        self.style.configure("Title.TLabel", font=("Helvetica Neue", 38, "bold"))
        self.style.configure("Section.TLabel", font=("Helvetica Neue", 15, "bold"))
        self.style.configure("Muted.TLabel", foreground=muted, font=("Helvetica Neue", 12))
        self.style.configure("Mode.TLabel", background=border, foreground=foreground,
                             font=("Helvetica Neue", 12, "bold"))
        self.style.configure("Card.TLabel", background=card, font=("Helvetica Neue", 14, "bold"))
        self.style.configure("CardMuted.TLabel", background=card, foreground=muted)
        round_fill(self.surface_images["Card"], card, 17)
        for key, surface in zip(PROBES, PROBE_SURFACES[self.theme]):
            round_fill(self.surface_images[key], surface, 17)
            self.style.configure(f"{key}.Value.TFrame", background=surface)
            self.style.configure(f"{key}.Name.TLabel", background=surface, font=("Helvetica Neue", 14, "bold"))
            self.style.configure(f"{key}.Temperature.TLabel", background=surface,
                                 font=("Helvetica Neue", 44, "bold"))
            self.style.configure(f"{key}.Unit.TLabel", background=surface, foreground=muted,
                                 font=("Helvetica Neue", 16))
            self.style.configure(f"{key}.Chip.TLabel", background=surface, foreground=muted,
                                 font=("Helvetica Neue", 12))
        self.style.configure("TEntry", fieldbackground=card, foreground=foreground, insertcolor=foreground)
        self.style.configure("TButton", background=card, foreground=foreground,
                             bordercolor=border, padding=(10, 5), font=("Helvetica", 13))
        self.style.map("TButton", background=[("pressed", border), ("active", border)])
        for name, color, text, size in (
            ("Power", power, ink, 15),
            ("EStop", "#b3261e" if self.theme == "light" else "#f9b4ab",
             "#ffffff" if self.theme == "light" else "#5a1513", 15),
            ("Connect", border, foreground, 13),
        ):
            round_fill(self.surface_images[name], color, 19)
            round_fill(self.surface_images[name + "Disabled"], card, 19)
            style = f"{name}.TButton"
            self.style.configure(style, padding=(18, 9), font=("Helvetica Neue", size, "bold"))
            self.style.map(style, foreground=[("disabled", muted), ("!disabled", text)])
        self.theme_button.configure(text="Light mode" if self.theme == "dark" else "Dark mode")
        self.test_plot.draw()

    def toggle_theme(self):
        self.theme = "light" if self.theme == "dark" else "dark"
        self.apply_theme()
        try:
            THEME_FILE.parent.mkdir(parents=True, exist_ok=True)
            THEME_FILE.write_text(self.theme + "\n")
        except OSError:
            self.note.set("Theme changed, but the preference could not be saved.")

    def current(self):
        if self.simulation or (self.port and self.link_ready and monotonic() - self.last_data < LINK_TIMEOUT):
            return self.reading
        return None

    def record_event(self, reason, sample=None):
        timestamp = datetime.now().strftime("%H:%M:%S")
        event = f"{timestamp} · {reason}"
        if sample:
            readings = []
            for key, (_, chip) in PROBES.items():
                value = getattr(sample, key)
                display = f"{value:.2f} °C" if math.isfinite(value) else "unavailable"
                readings.append(f"{chip} {display}")
            event += "\n" + "  ·  ".join(readings)
        self.last_event.set("Last event · " + event)
        self.test_plot.log_event(event.replace("\n", " · "))

    def refresh(self):
        sample = self.current()
        values = {key: getattr(sample, key) if sample else math.nan for key in PROBES}
        for key, value in values.items():
            self.temperatures[key].set(f"{value:.2f}" if math.isfinite(value) else "—")
            color = self.theme_colors[4]
            if not sample:
                label = "No live data"
            elif self.simulation:
                label = "Simulated"
            elif fault := sample.sensor_fault(key):
                reason, count = fault
                label = f"Missed · {reason} · {count}/{FAIL_LIMIT}" if count else f"Waiting · {reason}"
                color = "#ffb4ab" if self.theme == "dark" else "#a51c14"
            elif not math.isfinite(value) or (key == "air" and sample.status == "TMP117_FAULT"):
                label = "Unavailable"
                color = "#ffb4ab" if self.theme == "dark" else "#a51c14"
            elif value >= sample.cutoff_for(key):
                label = "At or above cutoff"
                color = "#ffb4ab" if self.theme == "dark" else "#a51c14"
            elif value >= sample.cutoff_c:
                label = f"Above {sample.cutoff_c:.1f} °C · pad test limit {OPEN_PLATE_CUTOFF_C:.0f} °C"
                color = "#ffb4ab" if self.theme == "dark" else "#a51c14"
            else:
                label = "● Connected"
                color = "#82e3ac" if self.theme == "dark" else "#096332"
            self.probe_status[key].configure(text=label, foreground=color)
        self.mode_label.configure(text=("Arduino USB" if self.link_ready else "Connecting") if self.port else
                                  "Simulation" if self.simulation else "Disconnected")
        self.usb_button.configure(text="Disconnect" if self.port else "Connect USB")
        on = bool(sample and sample.on)
        estop = bool(sample and sample.estop)
        if self.pending:
            state = {"on": "Switching on…", "off": "Switching off…", "estop": "E-Stop requested…",
                     "reset": "Clearing E-Stop…"}[self.pending]
        elif not sample:
            state = "Waiting for Arduino" if self.port else "Disconnected"
        elif estop:
            state = "E-Stop latched"
        elif sample.status != "OK":
            state = BLOCK_LABELS.get(sample.status, "Heat blocked")
        elif on and max(values.values()) >= self.warning / 100:
            state = "Temperature warning"
        elif on:
            state = {
                "WARMUP_FULL": "Warm-up at full power",
                "WARMUP_TAPER": "Tapering to target" if sample.control_mode == "HEAT_TO_TARGET" else "Tapering into PID",
            }.get(sample.heater_phase, {
                "OPEN_LOOP": "Fixed-power heat",
                "HEAT_TO_TARGET": "Full power to target",
            }.get(sample.control_mode, "Heat control enabled"))
        else:
            state = "Heat off"
        self.state_label.configure(text=state)
        self.power_button.configure(text="Heat off" if on else "Heat on")
        enabled = sample and not self.pending and (on or (not estop and sample.status == "OK"))
        can_start_full = sample and sample.control_mode is not None
        self.can_switch_heat = bool(enabled)
        self.power_button.state(["!disabled"] if enabled and (on or can_start_full) else ["disabled"])
        self.estop_button.state(["!disabled"] if self.link_ready or self.simulation else ["disabled"])
        if estop:
            self.reset_button.pack(side="left")
        else:
            self.reset_button.pack_forget()
        self.output_detail.set(f"Heater PWM {sample.pwm}/255  ·  {100 * sample.pwm / 255:.0f}% duty"
                               if sample else "No output command verified")
        if sample and sample.fan_target is not None:
            self.fan_readout.configure(text=f"Q5 target {sample.fan_target}%  ·  PWM command {sample.fan_duty}%")
        else:
            self.fan_readout.configure(
                text="Upload the current sketch for fan control." if sample else "Fan telemetry unavailable.")
        can_start_fans = sample and sample.fan_target is not None and sample.status == "OK" and not estop
        for control in (self.fan_scale, self.fan_apply):
            control.state(["!disabled"] if can_start_fans else ["disabled"])
        can_stop_fans = sample and sample.fan_target is not None and (
            sample.fan_target or sample.fan_duty or self.fan_requested)
        self.fan_off.state(["!disabled"] if can_stop_fans else ["disabled"])
        self.test_plot.sync_controls()

    def update_fan_setting(self, value):
        self.fan_setting_text.set(f"{round(float(value))}%")

    def apply_fan(self):
        self.set_fan(round(self.fan_setting.get()))

    def set_fan(self, target):
        sample = self.current()
        if not sample or sample.fan_target is None:
            return
        if target and (sample.estop or sample.status != "OK"):
            return
        if self.simulation:
            if target and not sample.fan_target:
                self.simulation_fan_kick_until = monotonic() + 1.2
                self.reading = replace(sample, fan_target=target, fan_duty=100)
            else:
                self.reading = replace(sample, fan_target=target,
                                       fan_duty=sample.fan_duty if target else 0)
        else:
            self.fan_requested = target > 0
            self.last_ping = monotonic()
            self.send(f"FAN {target:03d}")
        self.refresh()

    def choose_port(self):
        if self.port:
            self.disconnect()
            return
        dialog = tk.Toplevel(self.root)
        dialog.title("Connect Arduino")
        frame = ttk.Frame(dialog, padding=18)
        frame.pack(fill="both", expand=True)
        ports = []
        ttk.Label(frame, text="Close Arduino Serial Monitor and any other dashboard window.").pack(anchor="w")
        choices = ttk.Combobox(frame, state="readonly", width=42)
        choices.pack(fill="x", pady=(10, 4))
        feedback = ttk.Label(frame, style="Muted.TLabel", wraplength=430)
        feedback.pack(anchor="w", pady=(0, 10))

        def scan():
            ports[:] = available_ports()
            choices.configure(values=[f"{port.device} · {port.description}" for port in ports])
            if ports:
                choices.current(0)
                feedback.configure(text="USB board detected. Select Connect to check the firmware.")
                button.state(["!disabled"])
            else:
                choices.set("")
                feedback.configure(text="No USB serial boards found. Reconnect USB and click Refresh.")
                button.state(["disabled"])

        def connect():
            try:
                self.open_port(ports[choices.current()].device)
            except (OSError, serial.SerialException) as error:
                if (error.errno in (errno.EBUSY, errno.EACCES, errno.EAGAIN)
                        or "exclusively lock" in str(error).lower()):
                    feedback.configure(text="Port is busy or blocked. Close Serial Monitor and other "
                                       "dashboard windows, then try Connect again.")
                elif error.errno == errno.ENOENT:
                    feedback.configure(text="That port disappeared. Click Refresh and select the Arduino again.")
                else:
                    feedback.configure(text=f"Could not open the port. {error}")
                return
            dialog.destroy()
            self.refresh()

        def simulation():
            self.simulation = True
            self.reading = Reading(22.70, 22.60, 22.70, fan_target=0, fan_duty=0, control_mode="IDLE")
            self.test_plot.set_source("Simulation")
            self.last_event.set("")
            self.note.set("Simulation ready")
            dialog.destroy()
            self.refresh()

        button = ttk.Button(frame, text="Connect", command=connect)
        button.pack(side="left")
        ttk.Button(frame, text="Refresh", command=scan).pack(side="left", padx=(8, 0))
        ttk.Button(frame, text="Use Simulation", command=simulation).pack(side="right")
        scan()
        dialog.transient(self.root)
        dialog.grab_set()

    def open_port(self, device):
        if port_is_open_on_mac(device):
            raise OSError(errno.EBUSY, "Port is already open", device)
        self.port = serial.Serial(device, 115200, timeout=0, write_timeout=.2,
                                  exclusive=True if os.name == "posix" else None)
        self.simulation = False
        self.last_event.set("")
        self.tmp117_read_error = ""
        self.test_plot.set_source("Arduino USB")
        self.reading = None
        self.last_data = 0.0
        self.buffer = b""
        self.link_ready = False
        self.received_bytes = False
        self.legacy_output = False
        self.off_acknowledged = False
        self.opened_at = monotonic()
        self.last_handshake = 0.0
        self.note.set("USB port opened. Waiting for the Arduino to restart and send dashboard data…")

    def disconnect(self, note="Arduino disconnected.", send_stop=True):
        self.test_plot.log_event(note)
        port, self.port = self.port, None
        if port:
            try:
                if send_stop and self.link_ready:
                    port.write(b"STOP\n")
            except (OSError, serial.SerialException):
                pass
            try:
                port.close()
            except (OSError, serial.SerialException):
                pass
        self.reading = None
        self.link_ready = False
        self.pending = ""
        self.wants_on = False
        self.fan_requested = False
        self.test_plot.set_source("Disconnected")
        self.note.set(note)
        self.refresh()

    def send(self, command):
        try:
            payload = (command + "\n").encode("ascii")
            if self.port.write(payload) == len(payload):
                if command != "PING":
                    self.test_plot.log_event(f"Sent {command}")
                return True
        except (OSError, serial.SerialException):
            pass
        self.disconnect("USB write failed. The Arduino stops after its link timeout.", send_stop=False)
        return False

    def command(self, state, command):
        if state == "on":
            self.start_acknowledged = False
        self.pending = state
        self.off_acknowledged = False
        self.deadline = monotonic() + LINK_TIMEOUT
        self.send(command)
        self.refresh()

    def toggle_power(self, open_duty=None, *, to_target=False):
        sample = self.current()
        if not sample or self.pending or sample.estop or (sample.status != "OK" and not sample.on):
            return
        if not sample.on and open_duty is not None and (
            not 1 <= open_duty <= 100 or sample.control_mode is None
        ):
            return
        if not sample.on:
            self.last_event.set("")
            self.tmp117_read_error = ""
            self.note.set("Starting heat…")
            self.test_plot.begin_run()
        if self.simulation:
            mode = "IDLE"
            pwm = 0
            if not sample.on and to_target:
                mode, pwm = "HEAT_TO_TARGET", 255
            elif not sample.on and open_duty is not None:
                mode, pwm = "OPEN_LOOP", (open_duty * 255 + 50) // 100
            elif not sample.on:
                mode = "PID"
            self.reading = replace(sample, on=not sample.on, pwm=pwm, control_mode=mode)
            self.note.set("Simulation off" if sample.on else "Simulation on")
        elif sample.on:
            self.wants_on = False
            self.command("off", "HEAT_OFF" if sample.fan_target is not None else "STOP")
        else:
            self.wants_on = True
            self.last_ping = monotonic()
            limits = f"{self.target:04d} {self.cutoff:04d}"
            if to_target:
                command = f"HEAT {limits}"
            elif open_duty is not None:
                command = f"OPEN {open_duty:03d} {limits}"
            else:
                command = f"START {limits}"
            self.command("on", command)
        self.refresh()

    def estop(self):
        self.wants_on = False
        self.fan_requested = False
        if self.simulation:
            self.reading = replace(self.reading, estop=True, on=False, pwm=0, fan_target=0,
                                   fan_duty=0, control_mode="IDLE")
            self.note.set("Simulation E-Stop latched")
        elif self.port:
            self.command("estop", "ESTOP")
        self.refresh()

    def clear_estop(self):
        sample = self.current()
        if not sample or not sample.estop or self.pending:
            return
        if self.simulation:
            self.reading = replace(sample, estop=False, on=False, pwm=0)
            self.note.set("E-Stop cleared. Output is off.")
        else:
            self.command("reset", "RESET_ESTOP")
        self.refresh()

    def receive(self, line):
        if line.startswith(("ACK,", "ERR,", "INFO,")):
            self.test_plot.log_event(f"Arduino {line}")
        if line.startswith("INFO,TMP117_READ_FAILED,"):
            reason = line.rsplit(",", 1)[1]
            self.tmp117_read_error = SENSOR_REASONS.get(reason, reason)
        if line.startswith("INFO,SENSOR_TIMEOUT,"):
            fields = line.split(",")
            code = fields[3] if len(fields) > 3 else ""
            # The DATA line that follows carries <SENSOR>_TIMEOUT and records the event.
            self.timeout_detail = SENSOR_REASONS.get(code, code)
            return
        if line.startswith("INFO,TARGET_REACHED,"):
            self.wants_on = False
            if self.pending == "on":
                self.pending = ""
            if self.reading:
                self.reading = replace(self.reading, on=False, pwm=0, control_mode="IDLE")
            air = line.rsplit(",", 1)[1]
            self.note.set(f"Target reached. Chamber air {air} °C. Heat is off.")
            self.record_event(self.note.get())
            return
        sample = Reading.parse(line)
        if sample:
            first_reading = self.last_data == 0
            previous_status = self.reading.status if self.reading else None
            # INFO,SENSOR_TIMEOUT applies only to the DATA line right after it.
            timeout_detail, self.timeout_detail = self.timeout_detail, ""
            was_on = bool(self.reading and self.reading.on)
            self.last_data = monotonic()
            self.reading = sample
            if sample.status != "TMP117_FAULT":
                self.tmp117_read_error = ""
            if self.off_acknowledged and self.pending in ("off", "reset") and not sample.on and sample.pwm == 0:
                if self.pending == "off" or not sample.estop:
                    self.link_ready = True
                    self.pending = ""
                    self.off_acknowledged = False
                    self.note.set("Arduino confirms output off.")
            if not self.link_ready:
                if first_reading:
                    self.note.set("Dashboard firmware found. Waiting for USB stop confirmation…")
                    self.command("off", "STOP")
                    self.last_handshake = monotonic()
                return
            self.test_plot.add_sample(self.last_data, sample)
            if sample.status in MISSING_STATUSES and (sample.on or sample.fan_target):
                if self.pending == "on":
                    self.pending = ""
                key = MISSING_KEYS.get(sample.status)
                fault = key and sample.sensor_fault(key)
                detail = (f" ({SENSOR_REASONS.get(fault[0], fault[0])}, {fault[1]}/{FAIL_LIMIT})"
                          if fault else "")
                note = (f"{MISSING_STATUSES[sample.status].capitalize()} reading missed{detail}. "
                        f"Output held; it stops at {FAIL_LIMIT} in a row.")
                if previous_status != sample.status:
                    self.record_event(note, sample)
                self.note.set(note)
                return
            if sample.status != "OK":
                heat_interrupted = was_on or self.wants_on or self.pending == "on"
                self.wants_on = False
                self.fan_requested = False
                if self.pending == "on":
                    self.pending = ""
                status = FAULT_MESSAGES.get(sample.status, sample.status.replace("_", " ").title())
                note = f"{status} · {sample.trigger}" if sample.trigger else status
                if sample.status == "TMP117_FAULT" and self.tmp117_read_error:
                    note = f"TMP117 read failed ({self.tmp117_read_error})."
                if sample.status.endswith("_TIMEOUT") and timeout_detail:
                    note = f"{note} Last fault: {timeout_detail}."
                if sample.status == "SHUTDOWN_LATCHED":
                    trigger = sample.trigger or "unknown sensor"
                    note = f"Thermal stop latched · {trigger} · cutoff {sample.cutoff_c:.2f} °C"
                if heat_interrupted or previous_status != sample.status:
                    if heat_interrupted:
                        prefix = "Heat stopped" if was_on else "Start unconfirmed"
                    else:
                        prefix = "Fault observed"
                    self.record_event(f"{prefix} · {note}", sample)
                self.note.set(note)
            elif self.pending == "on" and sample.on:
                self.pending = ""
                note = ("Open-loop step active. Heater duty is fixed."
                        if sample.control_mode == "OPEN_LOOP" else "Arduino accepted Heat on.")
                self.note.set(note)
            elif not self.pending and not sample.on and self.wants_on:
                self.wants_on = False
                note = "The Arduino stopped heating and reported no fault."
                self.record_event(note, sample)
                self.note.set(note)
            elif previous_status not in (None, "OK") and not self.pending:
                self.note.set("Sensors OK. Heat is off." if not sample.on else "Sensors OK. Heat is on.")
            return
        if line in ("ACK,START", "ACK,OPEN", "ACK,HEAT") and self.pending == "on":
            self.start_acknowledged = True
            self.note.set("Arduino accepted the start command. Waiting for heater telemetry.")
        elif line in ("ACK,STOP", "ACK,HEAT_OFF") and self.pending == "off":
            self.off_acknowledged = True
            if self.reading:
                self.reading = replace(self.reading, on=False, pwm=0)
            self.note.set("Off accepted. Waiting for a fresh sensor reading.")
        elif line == "ACK,RESET_ESTOP" and self.pending == "reset":
            self.off_acknowledged = True
            self.note.set("E-Stop clear accepted. Waiting for a fresh sensor reading.")
        elif line == "ACK,ESTOP":
            self.pending = ""
            self.off_acknowledged = False
            self.wants_on = False
            if self.reading:
                fan_off = 0 if self.reading.fan_target is not None else None
                self.reading = replace(self.reading, estop=True, on=False, pwm=0,
                                       fan_target=fan_off, fan_duty=fan_off)
            self.fan_requested = False
            self.note.set("E-Stop latched. Output is off.")
        elif line.startswith("ACK,FAN,"):
            self.fan_requested = line.rsplit(",", 1)[1] != "0"
        elif line in ("ERR,FAN_BLOCKED", "ERR,FAN_INVALID"):
            self.fan_requested = bool(self.reading and self.reading.fan_target)
            self.note.set("Fan command rejected. Check the sensor status and end any Serial Monitor test.")
        elif line.startswith("ERR,"):
            was_heating = self.wants_on or self.pending == "on"
            self.pending = ""
            self.wants_on = False
            _, status, *details = line.split(",", 3)
            if status == "LINK_TIMEOUT":
                self.fan_requested = False
            if status == "START_BLOCKED" and details:
                reason = details[0]
                note = FAULT_MESSAGES.get(reason, reason.replace("_", " ").title())
                if len(details) > 1:
                    note = f"{note} · {details[1]}"
            else:
                note = FAULT_MESSAGES.get(status, status.replace("_", " ").title())
            if was_heating or status == "START_BLOCKED":
                self.record_event("Start blocked · " + note if status == "START_BLOCKED" else note)
                if status == "START_BLOCKED" and details and details[0] == "TMP117_FAULT":
                    note = "Start rejected on a TMP117 read. Check the live probe status above."
            self.note.set(note)
        elif not self.link_ready and line.startswith(
            ("HEATER COMMAND:", "HEAT/FAN COMMAND:", "elapsed_ms,", "DATA,")
        ):
            self.legacy_output = True

    def poll_port(self, now):
        try:
            data = self.port.read(min(self.port.in_waiting, 4096))
        except (OSError, serial.SerialException):
            self.disconnect("USB lost. The Arduino stops after its link timeout.", send_stop=False)
            return
        self.received_bytes = self.received_bytes or bool(data)
        lines = (self.buffer + data).split(b"\n")
        self.buffer = lines.pop()
        if len(self.buffer) > 1024:
            self.buffer = b""
        for line in lines:
            self.receive(line.decode("ascii", errors="replace").strip())
            if not self.port:
                return
        if not self.link_ready:
            if now - self.opened_at < USB_STARTUP_TIMEOUT:
                if self.last_data and not self.off_acknowledged and now - self.last_handshake >= 1:
                    self.command("off", "STOP")
                    self.last_handshake = now
                return
            if self.last_data:
                note = "Arduino sent dashboard data but did not confirm Off. Close other serial apps and reconnect."
            elif self.legacy_output:
                note = "Arduino is sending data from a different sketch. Upload the current IncubatorMultiProbe.ino, then reconnect."
            elif self.received_bytes:
                note = "USB data could not be read. Confirm the dashboard sketch is uploaded at 115200 baud."
            else:
                note = "USB opened, but no serial data arrived. Close Serial Monitor, check the sketch, and reconnect."
            self.disconnect(note, send_stop=False)
            return
        active = self.wants_on or self.fan_requested
        if (self.pending and now >= self.deadline) or (active and not self.current()):
            if self.pending == "on":
                self.record_event(
                    "Arduino accepted Heat on, but running telemetry did not arrive."
                    if self.start_acknowledged else "Arduino did not acknowledge Heat on over USB."
                )
            elif self.wants_on and not self.current():
                self.record_event("Heater telemetry over USB stopped arriving.")
            self.wants_on = False
            self.fan_requested = False
            if self.pending != "off":
                self.command("off", "STOP")
            else:
                self.disconnect("Output off could not be confirmed. USB session closed.", send_stop=False)
        elif active and now - self.last_ping >= .9:
            self.last_ping = now
            self.send("PING")

    def simulate(self):
        sample = self.reading
        pwm = 0
        if sample.on:
            pwm = (round(255 * max(0, min(1, self.target / 100 - sample.air)))
                   if sample.control_mode == "HEAT_TO_TARGET" else sample.pwm if sample.control_mode == "OPEN_LOOP" else
                   round(max(0, min(255, 75 + (self.target / 100 - sample.air) * 40))))
        air = sample.air + .055 * (22.70 + 48 * pwm / 255 - sample.air)
        far = sample.far + .08 * (air - .12 - sample.far)
        plate = sample.plate + .09 * (air + 1.1 * pwm / 255 - sample.plate)
        fan_duty = sample.fan_duty
        if sample.fan_target and monotonic() >= self.simulation_fan_kick_until:
            difference = sample.fan_target - fan_duty
            fan_duty += max(-25, min(25, difference))
        plate_cutoff = OPEN_PLATE_CUTOFF_C if sample.control_mode == "OPEN_LOOP" else self.cutoff / 100
        if sample.on and (max(air, far) >= self.cutoff / 100 or plate >= plate_cutoff):
            self.reading = replace(sample, air=air, far=far, plate=plate, on=False, pwm=0,
                                   status="SHUTDOWN_LATCHED", fan_target=0, fan_duty=0, control_mode="IDLE")
            self.record_event("Simulated thermal shutdown", self.reading)
            self.note.set("Simulated thermal shutdown. Reopen Simulation to reset.")
        elif sample.on and sample.control_mode == "HEAT_TO_TARGET" and air >= self.target / 100:
            self.reading = replace(sample, air=air, far=far, plate=plate, on=False, pwm=0,
                                   fan_duty=fan_duty, control_mode="IDLE")
            self.note.set(f"Target reached. Chamber air {air:.2f} °C. Heat is off.")
        else:
            self.reading = replace(sample, air=air, far=far, plate=plate, pwm=pwm, fan_duty=fan_duty)

    def poll(self):
        now = monotonic()
        if self.port:
            self.poll_port(now)
        elif self.simulation and now - self.last_simulation >= .5:
            self.last_simulation = now
            self.simulate()
            self.test_plot.add_sample(now, replace(self.reading, target_c=self.target / 100,
                                                  cutoff_c=self.cutoff / 100))
        self.refresh()
        self.root.after(100, self.poll)

    def settings(self):
        if self.settings_dialog is not None and self.settings_dialog.winfo_exists():
            self.settings_dialog.lift()
            return
        dialog = tk.Toplevel(self.root)
        self.settings_dialog = dialog
        dialog.title("Temperature settings")
        frame = ttk.Frame(dialog, padding=18)
        frame.pack(fill="both", expand=True)
        fields = []
        parameters = (("Target (°C)", self.target), ("Warning (°C)", self.warning),
                      ("Shutdown (°C)", self.cutoff))
        for row, (label, value) in enumerate(parameters):
            ttk.Label(frame, text=label).grid(row=row, column=0, sticky="w", pady=4)
            field = ttk.Entry(frame, width=9)
            field.insert(0, f"{value / 100:.2f}")
            field.grid(row=row, column=1, sticky="e", padx=(12, 0))
            fields.append(field)
        ttk.Label(frame, textvariable=self.output_detail, style="Muted.TLabel").grid(
            row=3, columnspan=2, sticky="w", pady=(14, 4))
        ttk.Label(frame, text="Warning is visual. Shutdown is capped at 37.5 °C.\n"
                  "E-Stop sends PWM to zero. Unplug 12 V to cut power.",
                  style="Muted.TLabel").grid(row=4, columnspan=2, sticky="w", pady=(0, 12))

        def save():
            if self.pending or (self.reading and self.reading.on):
                feedback.configure(text="Turn off the output before changing settings.")
                return
            limits = validate_limits([field.get() for field in fields])
            if limits is None:
                feedback.configure(text="Use a shutdown at least 0.25 °C above the target\n"
                                        "and a warning between them.")
                return
            self.target, self.warning, self.cutoff = limits
            self.note.set("Settings saved for the next On command.")
            dialog.destroy()

        feedback = ttk.Label(frame, style="Muted.TLabel")
        feedback.grid(row=5, columnspan=2, sticky="w")
        ttk.Button(frame, text="Save", command=save).grid(row=6, column=1, sticky="e")
        dialog.transient(self.root)

    def close(self):
        if self.port:
            self.disconnect()
        else:
            self.test_plot.stop_recording("")
        self.root.destroy()


def main():
    root = tk.Tk()
    Dashboard(root)
    root.mainloop()


if __name__ == "__main__":
    main()
