"""Live temperature plots and timestamped test recordings for the Tk dashboard."""

import csv
import math
import tkinter as tk
from collections import deque
from datetime import datetime
from pathlib import Path
from time import monotonic
from tkinter import filedialog, ttk

RUN_TYPES = ("Calibration", "Open-loop step", "Closed-loop step", "Disturbance", "Safety check")
WINDOWS = {"1 minute": 60, "5 minutes": 300, "15 minutes": 900, "60 minutes": 3600}
PROBE_KEYS = ("air", "far", "plate")
BAND = (36.5, 37.0)
COLORS = {
    "light": ("#1557bd", "#753ab8", "#176b52", "#995019", "#00758a", "#d9e8fb"),
    "dark": ("#92baff", "#d7afff", "#83dcc0", "#f9bc80", "#76d9ec", "#283b59"),
}
CSV_COLUMNS = (
    "elapsed_s", "source", "test_type", "event", "tmp117_c", "ds18b20_1_c", "ds18b20_2_c",
    "pwm_command", "duty_percent", "control_enabled", "status", "shutdown_trigger", "estop",
    "target_c", "cutoff_c", "fan_target_percent", "fan_duty_percent", "control_mode",
    "tmp117_label", "ds18b20_1_label", "ds18b20_2_label",
    "heater_phase", "pid_base_pwm", "arduino_ms",
    "measured_pad", "measured_adapter_v", "measured_pad_v", "adapter_minus_pad_v_at_full_pwm",
    "tmp117_reason", "ds18b20_1_reason", "ds18b20_2_reason",
    "tmp117_failures", "ds18b20_1_failures", "ds18b20_2_failures",
)


class TestPlot:
    def __init__(self, dashboard):
        self.dashboard = dashboard
        self.samples = deque(maxlen=7400)
        self.markers = deque(maxlen=400)
        self.voltage_points = deque(maxlen=4000)
        self.origin = monotonic()
        self.source = "Simulation"
        self.file = self.writer = self.path = None
        self.recorded_type = ""
        self.recorded_labels = ()
        self.window = None
        self.voltage_dialog = None

    def build(self, parent):
        self.window = self.dashboard.root
        panel = ttk.Frame(parent, padding=(0, 14, 0, 0))
        panel.pack(fill="x")

        controls = ttk.Frame(panel)
        controls.pack(fill="x", pady=(0, 8))
        ttk.Label(controls, text="Recording and graphs", style="Section.TLabel").pack(side="left")
        self.power = ttk.Button(controls, command=self.toggle_heat)
        self.power.pack(side="left", padx=(12, 8))
        self.span = tk.StringVar(self.window, "5 minutes")
        span = ttk.Combobox(controls, textvariable=self.span, values=list(WINDOWS),
                            state="readonly", width=12)
        span.pack(side="right")
        span.bind("<<ComboboxSelected>>", self.draw)

        self.fixed_power = ttk.Frame(panel)
        ttk.Label(self.fixed_power, text="Fixed heater duty (%)").pack(side="left", padx=(0, 8))
        self.duty = ttk.Spinbox(self.fixed_power, from_=1, to=100, width=5)
        self.duty.set("50")
        self.duty.pack(side="left")
        self.fixed_status = ttk.Label(self.fixed_power, style="Muted.TLabel")
        self.fixed_status.pack(side="left", padx=(8, 0))

        self.legend = ttk.Frame(panel)
        self.legend.pack(fill="x", pady=(0, 4))
        self.legend_labels = {key: ttk.Label(self.legend) for key in PROBE_KEYS}
        self.legend_order = ()
        ttk.Label(self.legend, text="·  36.5–37.0 °C band", style="Muted.TLabel").grid(
            row=1, column=0, columnspan=3, sticky="w")

        self.canvas = tk.Canvas(panel, highlightthickness=0, height=270)
        self.canvas.bind("<Configure>", self.draw)

        recorder = ttk.Frame(panel)
        recorder.pack(fill="x", pady=(10, 7))
        ttk.Label(recorder, text="Run type").pack(side="left", padx=(0, 6))
        self.kind = ttk.Combobox(recorder, values=RUN_TYPES, state="readonly", width=17)
        self.kind.set("Open-loop step")
        self.kind.bind("<<ComboboxSelected>>", lambda _event: self.sync_controls())
        self.kind.pack(side="left", padx=(0, 8))
        self.record = ttk.Button(recorder, text="Record CSV…", command=self.toggle_recording)
        self.record.pack(side="left")
        self.message = ttk.Label(recorder, style="Muted.TLabel")
        self.message.pack(side="left", padx=(8, 0))

        events = ttk.Frame(panel)
        events.pack(fill="x")
        self.marker = ttk.Button(events, text="Mark event", command=self.mark_event)
        self.marker.pack(side="right", padx=(8, 0))
        self.voltage_button = ttk.Button(events, text="Log voltage…", command=self.show_voltage_dialog)
        self.voltage_button.pack(side="right", padx=(8, 0))
        self.event_entry = ttk.Entry(events)
        self.event_entry.pack(side="left", fill="x", expand=True)
        self.event_entry.bind("<Return>", self.mark_event)
        self.message.configure(text="Record before turning heat on.")
        self.legend.pack_forget()
        self.legend.pack(fill="x", pady=(10, 4))
        self.canvas.pack(fill="x")
        self.voltage_canvases = {}
        self.voltage_summary = {}
        for key, title in (("supply", "Adapter output voltage"), ("pads", "Heater-pad voltage")):
            ttk.Label(panel, text=title, style="Section.TLabel").pack(anchor="w", pady=(16, 3))
            summary = ttk.Label(panel, style="Muted.TLabel")
            summary.pack(anchor="w")
            self.voltage_summary[key] = summary
            graph = tk.Canvas(panel, highlightthickness=0, height=180)
            graph.pack(fill="x")
            graph.bind("<Configure>", self.draw)
            self.voltage_canvases[key] = graph
        self.update_recording_controls()

    def sync_controls(self):
        if self.window is None:
            return
        main = self.dashboard
        sample = main.current()
        running = bool(sample and sample.on)
        open_step = self.kind.get() == "Open-loop step"
        fixed_running = running and sample.control_mode == "OPEN_LOOP"
        if open_step or fixed_running:
            if not self.fixed_power.winfo_manager():
                self.fixed_power.pack(fill="x", pady=(0, 8), before=self.legend)
        else:
            self.fixed_power.pack_forget()
        ready = sample is not None and sample.control_mode is not None
        self.duty.configure(state="disabled" if running or main.pending else "normal")
        if fixed_running:
            note = f"All four heaters at {sample.pwm * 100 / 255:.0f}% duty"
        elif open_step and sample is not None and not ready:
            note = "Upload the current Arduino sketch to enable fixed power."
        else:
            note = "All four heaters. The thermal cutoff stays active."
        self.fixed_status.configure(text=note)
        self.power.configure(text="Heat off" if running else "Start fixed power" if open_step else "Start PID")
        enabled = main.can_switch_heat and (not open_step or running or ready)
        self.power.state(["!disabled"] if enabled else ["disabled"])
        meter_sample = self.voltage_sample()
        self.voltage_button.state(["!disabled"] if meter_sample else ["disabled"])
        if self.voltage_dialog is not None and self.voltage_dialog.winfo_exists():
            text = (f"Confirmed heater PWM {meter_sample.pwm}/255 · {meter_sample.status}"
                    if meter_sample else "Start recording and wait for fresh Arduino data.")
            self.meter_context.configure(text=text)
            self.meter_save.state(["!disabled"] if meter_sample else ["disabled"])

    def toggle_heat(self):
        reading = self.dashboard.current()
        if not reading:
            return
        if reading.on or self.kind.get() != "Open-loop step":
            self.dashboard.toggle_power()
            return
        try:
            duty = int(self.duty.get())
        except ValueError:
            duty = 0
        if 1 <= duty <= 100:
            self.dashboard.toggle_power(open_duty=duty)
        else:
            self.message.configure(text="Enter a whole-number duty from 1% to 100%.")

    def set_source(self, source):
        if self.writer:
            self.stop_recording("Source changed. CSV saved")
        self.source = source
        self.clear_history()
        self.sync_controls()
        self.draw()

    def clear_history(self):
        self.origin = monotonic()
        self.samples.clear()
        self.markers.clear()
        self.voltage_points.clear()

    def begin_run(self):
        # Preserve the baseline recorded before the first start. Split later runs.
        if self.writer and self.recording_has_run:
            path = self.path.with_name(f"incubator-{datetime.now():%Y%m%d-%H%M%S-%f}.csv")
            self.stop_recording("CSV saved")
            self.start_recording(path, exclusive=True)
        if self.writer:
            self.recording_has_run = True
            self.event_entry.delete(0, tk.END)
        self.clear_history()
        self.draw()

    def add_sample(self, now, reading):
        self.samples.append((now, reading))
        if self.writer:
            self.write_row(now, reading=reading)
        self.draw()

    def update_recording_controls(self):
        self.record.configure(text="Stop recording" if self.writer else "Record CSV…")
        self.kind.configure(state="disabled" if self.writer else "readonly")
        for widget in (self.event_entry, self.marker):
            widget.state(["!disabled"] if self.writer else ["disabled"])

    def toggle_recording(self):
        if self.writer:
            self.stop_recording("CSV saved")
            return
        if self.dashboard.current() is None:
            self.message.configure(text="Connect the Arduino or open Simulation before recording.")
            return
        name = filedialog.asksaveasfilename(
            parent=self.window, defaultextension=".csv", filetypes=[("CSV files", "*.csv")],
            initialfile=f"incubator-{datetime.now():%Y%m%d-%H%M%S}.csv",
        )
        if name and self.dashboard.current() is not None:
            self.start_recording(Path(name))

    def start_recording(self, path, *, exclusive=False):
        try:
            self.file = path.open("x" if exclusive else "w", encoding="utf-8", newline="")
            self.writer = csv.writer(self.file)
            self.writer.writerow(CSV_COLUMNS)
            self.file.flush()
        except OSError as error:
            self.stop_recording("", error)
            return
        self.path = path
        self.recorded_type = self.kind.get()
        self.recorded_labels = tuple(self.dashboard.probe_names[key].get() for key in PROBE_KEYS)
        self.clear_history()
        self.recording_origin = self.origin
        self.recording_has_run = bool(getattr(self.dashboard.current(), "on", False))
        self.event_entry.configure(state="normal")
        self.event_entry.delete(0, tk.END)
        self.update_recording_controls()
        self.message.configure(text=f"Recording {self.source} · {path.name}")
        self.draw()

    def stop_recording(self, message, error=None):
        file, self.file = self.file, None
        self.writer = None
        if file:
            try:
                file.close()
            except OSError as close_error:
                error = error or close_error
        if self.window:
            self.update_recording_controls()
            if error:
                detail = error.strerror or str(error)
                self.message.configure(text=f"Recording stopped · {detail}")
            elif self.path and message:
                self.message.configure(text=f"{message} · {self.path.name}")

    def log_event(self, event):
        if self.writer:
            self.write_row(monotonic(), event=event)

    def voltage_sample(self):
        if not self.writer or self.source != "Arduino USB" or self.dashboard.pending or not self.samples:
            return None
        reading = self.dashboard.current()
        return reading if reading is self.samples[-1][1] else None

    def show_voltage_dialog(self):
        if self.voltage_dialog is not None and self.voltage_dialog.winfo_exists():
            self.voltage_dialog.lift()
            return
        dialog = self.voltage_dialog = tk.Toplevel(self.window)
        dialog.title("Log multimeter reading")
        dialog.transient(self.window)
        panel = ttk.Frame(dialog, padding=16)
        panel.pack(fill="both", expand=True)
        self.meter_context = ttk.Label(panel)
        self.meter_context.grid(row=0, columnspan=2, sticky="w", pady=(0, 7))
        ttk.Label(panel, text="Pad").grid(row=1, column=0, sticky="w", pady=4)
        self.meter_pad = ttk.Combobox(panel, values=("Q1", "Q2", "Q3", "Q4"),
                                      state="readonly", width=9)
        self.meter_pad.set("Q1")
        self.meter_pad.grid(row=1, column=1, sticky="w")
        for row, label in enumerate(("Adapter DC output (V)", "Across selected pad (V)"), start=2):
            ttk.Label(panel, text=label).grid(row=row, column=0, sticky="w", padx=(0, 12), pady=4)
        self.meter_adapter = ttk.Entry(panel, width=11)
        self.meter_adapter.grid(row=2, column=1)
        self.meter_load = ttk.Entry(panel, width=11)
        self.meter_load.grid(row=3, column=1)
        self.meter_feedback = ttk.Label(panel, text="Enter one or both readings.", style="Muted.TLabel")
        self.meter_feedback.grid(row=4, columnspan=2, pady=(6, 8), sticky="w")
        self.meter_save = ttk.Button(panel, text="Save reading", command=self.save_voltage_reading)
        self.meter_save.grid(row=5, column=1, sticky="e")
        self.sync_controls()

    def save_voltage_reading(self):
        reading = self.voltage_sample()
        if reading is None:
            return
        raw = (self.meter_adapter.get().strip(), self.meter_load.get().strip())
        try:
            adapter_v, load_v = (float(value) if value else None for value in raw)
        except ValueError:
            self.meter_feedback.configure(text="Enter voltages as numbers.")
            return
        volts = (adapter_v, load_v)
        if all(value is None for value in volts) or any(
            value is not None and not math.isfinite(value) for value in volts
        ):
            self.meter_feedback.configure(text="Enter one or two finite voltage readings.")
            return
        drop = ""
        if reading.pwm == 255 and all(value is not None and value >= 0 for value in volts):
            drop = f"{adapter_v - load_v:.3f}"
        measurement = (self.meter_pad.get() if load_v is not None else "",
                       *(f"{value:.3f}" if value is not None else "" for value in volts), drop)
        now = monotonic()
        if self.write_row(now, reading=reading, event="Multimeter reading", measurement=measurement):
            self.voltage_points.append((now, self.meter_pad.get(), adapter_v, load_v))
            self.voltage_dialog.destroy()
            self.draw()
            self.message.configure(text=f"Multimeter reading saved at PWM {reading.pwm}/255.")

    def write_row(self, now, reading=None, event="", measurement=("", "", "", "")):
        values = [""] * 14
        debug = ("", "", "")
        faults = ("",) * 6
        if reading is not None:
            temperatures = [getattr(reading, key) for key in PROBE_KEYS]
            values = [
                *(f"{value:.2f}" if math.isfinite(value) else "" for value in temperatures),
                reading.pwm, f"{reading.pwm * 100 / 255:.1f}", int(reading.on), reading.status,
                reading.trigger, int(reading.estop), f"{reading.target_c:.2f}", f"{reading.cutoff_c:.2f}",
                reading.fan_target, reading.fan_duty, reading.control_mode,
            ]
            debug = (reading.heater_phase, reading.pid_base_pwm, reading.arduino_ms)
            if reading.reasons is not None:
                faults = (*reading.reasons, *reading.failures)
        try:
            self.writer.writerow([
                f"{now - self.recording_origin:.3f}", self.source, self.recorded_type, event,
                *values, *self.recorded_labels, *debug, *measurement, *faults,
            ])
            self.file.flush()
        except OSError as error:
            self.stop_recording("", error)
            return False
        return True

    def mark_event(self, _event=None):
        event = self.event_entry.get().strip()
        if not self.writer or not event:
            return
        now = monotonic()
        self.write_row(now, event=event)
        self.markers.append((now, event))
        self.event_entry.delete(0, tk.END)
        self.draw()

    def draw(self, _event=None):
        if self.window is None:
            return
        canvas = self.canvas
        width, height = canvas.winfo_width(), canvas.winfo_height()
        if width < 200 or height < 120:
            return
        theme = self.dashboard.theme
        background, _, grid, _, muted, _, _ = self.dashboard.theme_colors
        *colors, heater_color, fan_color, band_color = COLORS[theme]
        canvas.configure(background=background)
        canvas.delete("all")
        self.draw_legend(dict(zip(PROBE_KEYS, colors)))

        end = max(monotonic(), self.origin + 15)
        start = max(self.origin, end - WINDOWS[self.span.get()])
        self.draw_voltages(start, end)
        left, right = 55, width - 18
        top, temp_bottom = 22, height - 115
        pwm_top, bottom = height - 71, height - 43
        visible = [(when, reading) for when, reading in self.samples if start <= when <= end]

        def x(when):
            return left + (when - start) / (end - start) * (right - left)

        values = [*BAND]
        for _, sample in visible:
            values.extend(value for key in PROBE_KEYS
                          if math.isfinite(value := getattr(sample, key)))
        low, high = min(values) - .2, max(values) + .2
        tick_space = next(step for step in (.25, .5, 1, 2, 5, 10, 20, 50)
                          if (high - low) / step <= 6)
        low, high = math.floor(low / tick_space) * tick_space, math.ceil(high / tick_space) * tick_space

        def temp_y(value):
            return temp_bottom - (value - low) / (high - low) * (temp_bottom - top)

        canvas.create_rectangle(left, temp_y(BAND[1]), right, temp_y(BAND[0]),
                                fill=band_color, outline="")
        for tick in range(round((high - low) / tick_space) + 1):
            value = low + tick * tick_space
            y = temp_y(value)
            canvas.create_line(left, y, right, y, fill=grid)
            canvas.create_text(left - 8, y, text=f"{value:g}", anchor="e", fill=muted)
        canvas.create_text(left, 4, text="Temperature (°C)", anchor="nw", fill=muted)
        canvas.create_text(left, pwm_top - 6, text="PWM command (%)", anchor="sw", fill=muted)
        canvas.create_text(right - 102, pwm_top - 6, text="— Heater", anchor="se", fill=heater_color)
        canvas.create_text(right, pwm_top - 6, text="┄ Fans · Q5", anchor="se", fill=fan_color)
        for tick in (0, 100):
            y = bottom - tick / 100 * (bottom - pwm_top)
            canvas.create_line(left, y, right, y, fill=grid)
            canvas.create_text(left - 8, y, text=str(tick), anchor="e", fill=muted)
        for index in range(5):
            when = start + index * (end - start) / 4
            canvas.create_text(x(when), bottom + 8, text=f"{when - self.origin:.0f} s",
                               anchor=("nw" if index == 0 else "ne" if index == 4 else "n"), fill=muted)

        canvas.create_text((left + right) / 2, height - 3, text="Elapsed time (s)", anchor="s", fill=muted)
        for key, color in zip(PROBE_KEYS, colors):
            self.draw_series(visible, x, temp_y, lambda item: getattr(item, key), color)
        def duty_y(percent):
            return bottom - percent / 100 * (bottom - pwm_top)

        self.draw_series(visible, x, duty_y, lambda item: item.pwm * 100 / 255,
                         heater_color, step=True)
        self.draw_series(visible, x, duty_y,
                         lambda item: math.nan if item.fan_duty is None else item.fan_duty,
                         fan_color, step=True, dash=(5, 3))
        for when, event in self.markers:
            if start <= when <= end:
                position = x(when)
                canvas.create_line(position, top, position, bottom, fill=muted, dash=(4, 4))
                anchor = "nw" if position < (left + right) / 2 else "ne"
                canvas.create_text(position, top, text=event[:32], anchor=anchor, fill=muted)
        if not visible:
            canvas.create_text((left + right) / 2, (top + temp_bottom) / 2,
                               text="Waiting for readings", fill=muted)

    def draw_voltages(self, start, end):
        background, _, grid, _, muted, _, _ = self.dashboard.theme_colors
        palette = COLORS[self.dashboard.theme][:4]
        pad_colors = dict(zip(("Q1", "Q2", "Q3", "Q4"), palette))
        for key, canvas in self.voltage_canvases.items():
            canvas.configure(background=background)
            canvas.delete("all")
            left, right = 55, canvas.winfo_width() - 18
            top, bottom = 23, canvas.winfo_height() - 39
            if right <= left or bottom <= top:
                continue
            points = []
            latest = {}
            for when, pad, adapter_v, load_v in self.voltage_points:
                label, volts = ("Adapter", adapter_v) if key == "supply" else (pad, load_v)
                if volts is not None:
                    latest[label] = volts
                    if start <= when <= end:
                        points.append((when, label, volts))
            summary = "   ·   ".join(f"{label} {latest[label]:g} V" for label in sorted(latest))
            self.voltage_summary[key].configure(text=summary or "No multimeter readings logged")

            values = [value for _, _, value in points]
            low, high = min([0, *values]), max([12, *values])
            canvas.create_text(left, 4, text="Voltage (V DC)", anchor="nw", fill=muted)
            for index in range(5):
                value = low + (high - low) * index / 4
                y = bottom - (bottom - top) * index / 4
                canvas.create_line(left, y, right, y, fill=grid)
                canvas.create_text(left - 8, y, text=f"{value:.2f}".rstrip("0").rstrip("."),
                                   anchor="e", fill=muted)
                x = left + (right - left) * index / 4
                elapsed = start - self.origin + (end - start) * index / 4
                anchor = "nw" if index == 0 else "ne" if index == 4 else "n"
                canvas.create_text(x, bottom + 3, text=f"{elapsed:.0f}", anchor=anchor, fill=muted)
            canvas.create_text((left + right) / 2, bottom + 21, text="Elapsed time (s)",
                               anchor="n", fill=muted)
            for when, label, volts in points:
                x = left + (when - start) / (end - start) * (right - left)
                y = bottom - (volts - low) / (high - low) * (bottom - top)
                color = pad_colors.get(label, palette[0])
                canvas.create_oval(x - 3, y - 3, x + 3, y + 3, fill=color, outline="")
                if key == "pads":
                    canvas.create_text(x + 5, y - 4, text=label, fill=color, anchor="w")

    def draw_legend(self, colors):
        order = self.dashboard.probe_order
        if self.legend_order != order:
            for index, key in enumerate(order):
                self.legend.columnconfigure(index, weight=1, uniform="probes")
                self.legend_labels[key].grid(row=0, column=index, sticky="w", padx=(0, 8))
            self.legend_order = order.copy()
        for key, label in self.legend_labels.items():
            label.configure(text=f"●  {self.dashboard.probe_names[key].get()}", foreground=colors[key])

    def draw_series(self, samples, x, y, value_for, color, step=False, dash=()):
        points = []
        previous = None
        for when, sample in samples:
            value = value_for(sample)
            if not math.isfinite(value) or (previous is not None and when - previous > 3):
                self.draw_segment(points, color, dash)
                points.clear()
            if math.isfinite(value):
                position = x(when)
                if step and points:
                    points.extend((position, points[-1]))
                points.extend((position, y(value)))
            previous = when
        self.draw_segment(points, color, dash)

    def draw_segment(self, points, color, dash):
        if len(points) == 2:
            x, y = points
            self.canvas.create_oval(x - 2, y - 2, x + 2, y + 2, fill=color, outline="")
        elif points:
            self.canvas.create_line(*points, fill=color, width=2, dash=dash)
