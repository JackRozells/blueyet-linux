"""
Blue Yeti Control Panel — GTK-style tkinter GUI for Linux Mint.
"""

from __future__ import annotations

import tkinter as tk
from tkinter import ttk
import logging
import json
import math
from pathlib import Path
from typing import Optional

from blueyeti.device import PRESETS, BlueYetiDevice, BlueYetiError, PolarPattern

logger = logging.getLogger(__name__)

CONFIG_DIR = Path.home() / ".config" / "blueyeti"
CONFIG_FILE = CONFIG_DIR / "settings.json"
# Files without this version hold the old 0-255 values. They're ignored, not
# misread as dB.
CONFIG_VERSION = 2

WRITE_DELAY_MS = 150   # a slider is written once it has been still this long
REFRESH_MS = 2000      # re-read the mic this often
RECONNECT_MS = 3000

# Sidetone quick buttons, as % of the sidetone level range
SIDETONE_QUICK = (("Low", 25), ("Mid", 50), ("High", 75))

# ---------------------------------------------------------------------------
# Color palette — dark audio-engineering theme
# ---------------------------------------------------------------------------
COLORS = {
    "bg":           "#1a1a2e",
    "bg_panel":     "#16213e",
    "bg_card":      "#0f3460",
    "accent":       "#e94560",
    "accent_hover": "#ff6b81",
    "text":         "#eaeaea",
    "text_dim":     "#8899aa",
    "green":        "#00e676",
    "yellow":       "#ffd740",
    "slider_bg":    "#2a2a4a",
    "slider_fg":    "#e94560",
    "border":       "#2a3a5e",
    "mute_on":      "#e94560",
    "mute_off":     "#00e676",
}

FONT_FAMILY = "Ubuntu"
FONT_FALLBACK = "DejaVu Sans"


def _font(size=11, weight="normal"):
    return (FONT_FAMILY, size, weight)


def _fmt_db(db: float) -> str:
    return f"{db:+.1f} dB"


def _enable(widget, enabled: bool):
    widget.state(["!disabled"] if enabled else ["disabled"])


def _as_level(value) -> Optional[float]:
    """A saved dB level as a float, or None if it isn't a finite number."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        level = float(value)
    except OverflowError:  # an integer too big for a float
        return None
    return level if math.isfinite(level) else None


def _restorable(saved: dict) -> dict:
    """The settings in a saved file that can be restored, shaped for
    BlueYetiDevice.apply_settings(). Mute is never restored, and values of
    the wrong type (a hand-edited file, say) are dropped."""
    settings = {}
    for key in ("gain_db", "sidetone_db", "headphones_db"):
        level = _as_level(saved.get(key))
        if level is not None:
            settings[key] = level
    if isinstance(saved.get("sidetone"), bool):
        settings["sidetone"] = saved["sidetone"]
    pattern = saved.get("pattern")
    if isinstance(pattern, int) and not isinstance(pattern, bool):
        try:
            settings["pattern"] = PolarPattern(pattern)
        except ValueError:
            pass
    dropped = [key for key in ("gain_db", "sidetone_db", "sidetone", "headphones_db", "pattern")
               if key in saved and key not in settings]
    if dropped:
        logger.warning("Not restoring %s from %s: unexpected values",
                       ", ".join(dropped), CONFIG_FILE)
    return settings


# ---------------------------------------------------------------------------
# Main Application
# ---------------------------------------------------------------------------
class BlueYetiControlPanel(tk.Tk):
    def __init__(self, device: Optional[BlueYetiDevice] = None):
        super().__init__()
        self.title("Blue Yeti Control Panel")
        self.geometry("680x780")
        self.minsize(600, 720)
        self.configure(bg=COLORS["bg"])
        self.resizable(True, True)

        # Try to set the icon
        try:
            icon_path = Path(__file__).parent.parent / "assets" / "icon.png"
            if icon_path.exists():
                self.iconphoto(True, tk.PhotoImage(file=str(icon_path)))
        except Exception:
            pass

        # Device
        self.device = device if device is not None else BlueYetiDevice()
        self._connected = False
        # True while the widgets are being set from the mic's state, so their
        # callbacks don't write that state straight back.
        self._syncing = False
        self._pending: dict[str, str] = {}  # control -> after() id of its delayed write
        # after() ids of the next connect attempt and the next refresh, so
        # destroy() can cancel them
        self._connect_job: Optional[str] = None
        self._refresh_job: Optional[str] = None

        # Saved config
        self._load_config()

        # Build UI
        self._build_styles()
        self._build_ui()
        self._disable_controls()  # until a mic is connected

        # Try to connect
        self._schedule_connect(200)

        # Periodic refresh
        self._start_refresh_loop()

    def destroy(self):
        """Cancel scheduled callbacks first, so none runs against a destroyed
        window."""
        self._cancel_connect()
        if self._refresh_job is not None:
            self.after_cancel(self._refresh_job)
            self._refresh_job = None
        self._cancel_pending()
        super().destroy()

    # ---- Styles -----------------------------------------------------------
    def _build_styles(self):
        self.style = ttk.Style(self)
        self.style.theme_use("clam")

        self.style.configure("Dark.TFrame", background=COLORS["bg"])
        self.style.configure("Card.TFrame", background=COLORS["bg_card"],
                             relief="flat")
        self.style.configure("Panel.TFrame", background=COLORS["bg_panel"])

        self.style.configure("Title.TLabel",
                             background=COLORS["bg"],
                             foreground=COLORS["text"],
                             font=_font(18, "bold"))
        self.style.configure("Subtitle.TLabel",
                             background=COLORS["bg"],
                             foreground=COLORS["text_dim"],
                             font=_font(10))
        self.style.configure("Card.TLabel",
                             background=COLORS["bg_card"],
                             foreground=COLORS["text"],
                             font=_font(11))
        self.style.configure("CardTitle.TLabel",
                             background=COLORS["bg_card"],
                             foreground=COLORS["accent"],
                             font=_font(12, "bold"))
        self.style.configure("Status.TLabel",
                             background=COLORS["bg"],
                             foreground=COLORS["green"],
                             font=_font(10))
        self.style.configure("StatusBad.TLabel",
                             background=COLORS["bg"],
                             foreground=COLORS["accent"],
                             font=_font(10))
        self.style.configure("Value.TLabel",
                             background=COLORS["bg_card"],
                             foreground=COLORS["yellow"],
                             font=_font(13, "bold"))

        # Buttons
        self.style.configure("Accent.TButton",
                             background=COLORS["accent"],
                             foreground=COLORS["text"],
                             font=_font(11, "bold"),
                             padding=(16, 8))
        self.style.map("Accent.TButton",
                       background=[("active", COLORS["accent_hover"])])

        self.style.configure("Preset.TButton",
                             background=COLORS["bg_panel"],
                             foreground=COLORS["text"],
                             font=_font(10),
                             padding=(12, 6))
        self.style.map("Preset.TButton",
                       background=[("active", COLORS["bg_card"])])

        # Scales
        self.style.configure("Accent.Horizontal.TScale",
                             background=COLORS["bg_card"],
                             troughcolor=COLORS["slider_bg"],
                             sliderthickness=18)

        # Radio buttons
        self.style.configure("Pattern.TRadiobutton",
                             background=COLORS["bg_card"],
                             foreground=COLORS["text"],
                             font=_font(11),
                             padding=6)
        self.style.map("Pattern.TRadiobutton",
                       background=[("active", COLORS["bg_panel"])],
                       foreground=[("selected", COLORS["accent"])])

        # Check buttons
        self.style.configure("Card.TCheckbutton",
                             background=COLORS["bg_card"],
                             foreground=COLORS["text"],
                             font=_font(11))
        self.style.map("Card.TCheckbutton",
                       background=[("active", COLORS["bg_panel"])])

    # ---- Build UI ---------------------------------------------------------
    def _build_ui(self):
        # Header
        header = ttk.Frame(self, style="Dark.TFrame")
        header.pack(fill="x", padx=20, pady=(16, 4))

        ttk.Label(header, text="🎙  Blue Yeti Control",
                  style="Title.TLabel").pack(side="left")

        self._status_label = ttk.Label(header, text="Searching…",
                                        style="StatusBad.TLabel")
        self._status_label.pack(side="right")

        self._device_label = ttk.Label(self, text="",
                                        style="Subtitle.TLabel")
        self._device_label.pack(anchor="w", padx=22)

        # Errors and notes, e.g. a preset's pattern for the knob
        self._message_label = ttk.Label(self, text="", style="Subtitle.TLabel",
                                        wraplength=620)
        self._message_label.pack(anchor="w", padx=22)

        # Scrollable content
        container = ttk.Frame(self, style="Dark.TFrame")
        container.pack(fill="both", expand=True, padx=16, pady=8)

        # --- Sidetone Card (featured prominently) ---
        self._sidetone_card = self._make_card(container,
            "⚡  Sidetone / Audio Feedback",
            "Plays your voice back in the headphones. "
            "Switch it off to stop hearing yourself.")
        self._sidetone_card.pack(fill="x", pady=6)

        sf = ttk.Frame(self._sidetone_card, style="Card.TFrame")
        sf.pack(fill="x", padx=16, pady=(0, 12))

        self._sidetone_on = tk.BooleanVar(value=False)
        self._sidetone_check = ttk.Checkbutton(
            sf, text="Sidetone on", variable=self._sidetone_on,
            style="Card.TCheckbutton", command=self._on_sidetone_toggle)
        self._sidetone_check.pack(side="left")
        self._sidetone_val = ttk.Label(sf, text="n/a", style="Value.TLabel")
        self._sidetone_val.pack(side="right", padx=(8, 0))
        ttk.Label(sf, text="Level:", style="Card.TLabel").pack(side="right")

        self._sidetone_scale = ttk.Scale(
            self._sidetone_card, from_=0, to=1,
            orient="horizontal", style="Accent.Horizontal.TScale",
            command=self._on_sidetone_level_change)
        self._sidetone_scale.pack(fill="x", padx=16, pady=(0, 4))

        btn_row = ttk.Frame(self._sidetone_card, style="Card.TFrame")
        btn_row.pack(fill="x", padx=16, pady=(0, 12))
        self._sidetone_buttons = [
            ttk.Button(btn_row, text="Off", style="Preset.TButton",
                       command=lambda: self._set_sidetone_quick(None))]
        for label, percent in SIDETONE_QUICK:
            self._sidetone_buttons.append(
                ttk.Button(btn_row, text=label, style="Preset.TButton",
                           command=lambda p=percent: self._set_sidetone_quick(p)))
        for button in self._sidetone_buttons:
            button.pack(side="left", padx=2)

        # --- Gain Card ---
        gain_card = self._make_card(container, "🔊  Microphone Gain")
        gain_card.pack(fill="x", pady=6)

        gf = ttk.Frame(gain_card, style="Card.TFrame")
        gf.pack(fill="x", padx=16, pady=(0, 12))
        self._gain_val = ttk.Label(gf, text="n/a", style="Value.TLabel")
        self._gain_val.pack(side="right", padx=(8, 0))
        ttk.Label(gf, text="Gain:", style="Card.TLabel").pack(side="left")

        self._gain_scale = ttk.Scale(
            gain_card, from_=0, to=1,
            orient="horizontal", style="Accent.Horizontal.TScale",
            command=self._on_gain_change)
        self._gain_scale.pack(fill="x", padx=16, pady=(0, 12))

        # --- Headphone Volume Card ---
        hp_card = self._make_card(container, "🎧  Headphone Volume")
        hp_card.pack(fill="x", pady=6)

        hf = ttk.Frame(hp_card, style="Card.TFrame")
        hf.pack(fill="x", padx=16, pady=(0, 12))
        self._hp_val = ttk.Label(hf, text="n/a", style="Value.TLabel")
        self._hp_val.pack(side="right", padx=(8, 0))
        ttk.Label(hf, text="Volume:", style="Card.TLabel").pack(side="left")

        self._hp_scale = ttk.Scale(
            hp_card, from_=0, to=1,
            orient="horizontal", style="Accent.Horizontal.TScale",
            command=self._on_hp_change)
        self._hp_scale.pack(fill="x", padx=16, pady=(0, 12))

        # --- Polar Pattern Card ---
        pat_card = self._make_card(container, "📡  Polar Pattern")
        pat_card.pack(fill="x", pady=6)

        # -1 selects no button: the pattern is unknown until the mic reports it
        self._pattern_var = tk.IntVar(value=-1)
        pf = ttk.Frame(pat_card, style="Card.TFrame")
        pf.pack(fill="x", padx=16, pady=(0, 4))
        self._pattern_buttons = []
        for pat in PolarPattern:
            button = ttk.Radiobutton(
                pf, text=PolarPattern.labels()[pat],
                variable=self._pattern_var, value=int(pat),
                style="Pattern.TRadiobutton",
                command=self._on_pattern_change)
            button.pack(side="left", padx=8)
            self._pattern_buttons.append(button)
        self._pattern_note = ttk.Label(pat_card, text="", style="Card.TLabel",
                                       wraplength=580)
        self._pattern_note.pack(anchor="w", padx=20, pady=(0, 8))

        # --- Mute Button ---
        mute_frame = ttk.Frame(container, style="Dark.TFrame")
        mute_frame.pack(fill="x", pady=10)

        self._mute_btn = tk.Button(
            mute_frame, text="🔇  MUTE", font=_font(14, "bold"),
            bg=COLORS["mute_off"], fg=COLORS["bg"],
            activebackground=COLORS["accent_hover"],
            relief="flat", padx=24, pady=10, cursor="hand2",
            command=self._on_mute_toggle)
        self._mute_btn.pack(fill="x", padx=16)

        # --- Presets ---
        preset_card = self._make_card(container, "💾  Presets")
        preset_card.pack(fill="x", pady=6)

        prf = ttk.Frame(preset_card, style="Card.TFrame")
        prf.pack(fill="x", padx=16, pady=(0, 12))
        self._preset_buttons = []
        for name in BlueYetiDevice.preset_names():
            button = ttk.Button(prf, text=name.replace("_", " ").title(),
                                style="Preset.TButton",
                                command=lambda n=name: self._apply_preset(n))
            button.pack(side="left", padx=3)
            self._preset_buttons.append(button)

        # --- Diagnostics link ---
        diag_btn = ttk.Button(container, text="Show Diagnostics",
                              style="Preset.TButton",
                              command=self._show_diagnostics)
        diag_btn.pack(anchor="e", pady=(8, 4), padx=16)

    # ---- Card widget builder -----------------------------------------------
    def _make_card(self, parent, title, subtitle=None):
        card = ttk.Frame(parent, style="Card.TFrame", padding=12)
        ttk.Label(card, text=title, style="CardTitle.TLabel").pack(
            anchor="w", padx=4)
        if subtitle:
            ttk.Label(card, text=subtitle, style="Card.TLabel",
                      wraplength=580).pack(anchor="w", padx=4, pady=(2, 8))
        return card

    def _show_message(self, text: str, error: bool = False):
        self._message_label.config(text=f"⚠  {text}" if error and text else text,
                                   style="StatusBad.TLabel" if error else "Subtitle.TLabel")

    # ---- Writing to the mic -------------------------------------------------
    def _write(self, action) -> bool:
        """Run a device write now and remember the result. Returns success."""
        try:
            action()
        except BlueYetiError as e:
            self._show_message(str(e), error=True)
            return False
        self._show_message("")
        self._save_config()
        return True

    def _write_later(self, control: str, action):
        """Write once `control` has been still for WRITE_DELAY_MS, so a drag
        sends one value instead of one per pixel."""
        self._cancel_pending(control)
        self._pending[control] = self.after(WRITE_DELAY_MS, self._flush, control, action)

    def _flush(self, control: str, action):
        self._pending.pop(control, None)
        if self._connected:
            self._write(action)

    def _cancel_pending(self, *controls: str):
        for control in controls or list(self._pending):
            job = self._pending.pop(control, None)
            if job is not None:
                self.after_cancel(job)

    # ---- Callbacks --------------------------------------------------------
    def _on_level_change(self, control: str, label, setter, val):
        db = float(val)
        if self._connected and self.device.supports(control):
            db = self.device.nearest_db(control, db)
        label.config(text=_fmt_db(db))
        if self._syncing or not self._connected:
            return
        self._write_later(control, lambda: setter(db))

    def _on_sidetone_level_change(self, val):
        self._on_level_change("sidetone_level", self._sidetone_val,
                              self.device.set_sidetone_level, val)

    def _on_gain_change(self, val):
        self._on_level_change("gain", self._gain_val, self.device.set_gain, val)

    def _on_hp_change(self, val):
        self._on_level_change("headphones", self._hp_val,
                              self.device.set_headphone_volume, val)

    def _on_sidetone_toggle(self):
        if not self._connected:
            return
        self._write(lambda: self.device.set_sidetone(self._sidetone_on.get()))
        self._sync_ui_from_device()

    def _set_sidetone_quick(self, percent: Optional[float]):
        """Off, or on at a % of the level range."""
        if not self._connected:
            return
        self._cancel_pending("sidetone_level")
        if percent is None:
            self._write(lambda: self.device.set_sidetone(False))
        else:
            self._write(lambda: self._sidetone_on_at(
                self.device.percent_to_db("sidetone_level", percent)))
        self._sync_ui_from_device()

    def _sidetone_on_at(self, db: float):
        self.device.set_sidetone_level(db)  # level first: no burst at the old level
        self.device.set_sidetone(True)

    def _on_pattern_change(self):
        if not self._connected:
            return
        pattern = PolarPattern(self._pattern_var.get())
        self._write(lambda: self.device.set_pattern(pattern))
        self._sync_ui_from_device()

    def _on_mute_toggle(self):
        if self._connected:
            self._write(self.device.toggle_mute)
            self._update_mute_button()

    def _update_mute_button(self):
        muted = self.device.state.muted
        if muted is None:
            self._mute_btn.config(text="🔇  MUTE", bg=COLORS["bg_panel"],
                                   fg=COLORS["text_dim"])
        elif muted:
            self._mute_btn.config(text="🔇  MUTED", bg=COLORS["mute_on"],
                                   fg=COLORS["text"])
        else:
            self._mute_btn.config(text="🔊  UNMUTED", bg=COLORS["mute_off"],
                                   fg=COLORS["bg"])

    def _apply_preset(self, name):
        if not self._connected:
            return
        self._cancel_pending()
        try:
            skipped = self.device.apply_preset(name)
        except BlueYetiError as e:
            self._show_message(str(e), error=True)
        else:
            self._save_config()
            note = ""
            if "pattern" in skipped:
                label = PolarPattern.labels()[PRESETS[name]["pattern"]]
                note = f"Set the pattern knob on the mic to {label}."
            self._show_message(note)
        self._sync_ui_from_device()

    # ---- Device connection -------------------------------------------------
    def _schedule_connect(self, delay_ms: int):
        self._cancel_connect()
        self._connect_job = self.after(delay_ms, self._try_connect)

    def _cancel_connect(self):
        if self._connect_job is not None:
            self.after_cancel(self._connect_job)
            self._connect_job = None

    def _try_connect(self):
        self._cancel_connect()  # if called directly, drop the scheduled attempt
        if self._connected:
            return
        try:
            found = self.device.detect()  # reads the mic's state too
        except BlueYetiError as e:
            logger.warning("Connect failed: %s", e)
            self._show_message(str(e), error=True)
            found = False
        if not found:
            self._show_disconnected()
            self._schedule_connect(RECONNECT_MS)
            return

        self._connected = True
        name = self.device.state.device_name or "Blue Yeti"
        self._status_label.config(text="● Connected", style="Status.TLabel")
        info_parts = [name]
        if self.device.state.vid:
            info_parts.append(
                f"[{self.device.state.vid:04X}:{self.device.state.pid:04X}]")
        if self.device.state.alsa_card:
            info_parts.append(f"ALSA hw:{self.device.state.alsa_card}")
        self._device_label.config(text="  ".join(info_parts))
        self._show_message("")
        self._configure_controls()
        self._sync_ui_from_device()
        # Apply saved config if exists
        self._apply_saved_config()

    def _connection_lost(self, reason):
        logger.info("Lost the mic: %s", reason)
        self._connected = False
        self._cancel_pending()
        self._show_disconnected()
        self._disable_controls()
        self._schedule_connect(RECONNECT_MS)

    def _show_disconnected(self):
        self._status_label.config(text="● Disconnected — plug in your Yeti",
                                  style="StatusBad.TLabel")
        self._device_label.config(text="No Blue Yeti detected. "
                                  "Make sure udev rules are installed (see README).")

    def _disable_controls(self):
        """Grey out everything that writes to the mic, while there is none."""
        for widget in (self._sidetone_scale, self._gain_scale, self._hp_scale,
                       self._sidetone_check, *self._sidetone_buttons,
                       *self._pattern_buttons, *self._preset_buttons):
            _enable(widget, False)
        self._mute_btn.config(state="disabled")

    def _configure_controls(self):
        """Fit the sliders to the mic's dB ranges and disable what it lacks."""
        dev = self.device
        self._syncing = True
        try:
            for control, scale in (("sidetone_level", self._sidetone_scale),
                                   ("gain", self._gain_scale),
                                   ("headphones", self._hp_scale)):
                db_range = dev.db_range(control)
                if db_range is not None:
                    scale.configure(from_=db_range[0], to=db_range[1])
                _enable(scale, db_range is not None)
        finally:
            self._syncing = False

        has_switch = dev.supports("sidetone")
        _enable(self._sidetone_check, has_switch)
        _enable(self._sidetone_buttons[0], has_switch)
        for button in self._sidetone_buttons[1:]:
            _enable(button, has_switch and dev.supports("sidetone_level"))
        for button in self._pattern_buttons:
            _enable(button, dev.supports("pattern"))
        # Every preset sets some of these; with none of them, presets do nothing.
        can_preset = any(dev.supports(control) for control in
                         ("sidetone", "sidetone_level", "gain", "headphones", "pattern"))
        for button in self._preset_buttons:
            _enable(button, can_preset)
        self._pattern_note.config(
            text="" if dev.supports("pattern") else
            "Set with the knob on the mic: this model's pattern can't be changed over USB yet.")
        self._mute_btn.config(state="normal" if dev.supports("mute") else "disabled")

    def _sync_ui_from_device(self):
        """Show the mic's state in the widgets. Never writes to the mic."""
        s = self.device.state
        self._syncing = True
        try:
            # Unknown values clear the widget, so a mic without the control
            # doesn't show the last mic's state.
            self._sidetone_on.set(bool(s.sidetone))
            for control, scale, label, db in (
                    ("sidetone_level", self._sidetone_scale, self._sidetone_val, s.sidetone_db),
                    ("gain", self._gain_scale, self._gain_val, s.gain_db),
                    ("headphones", self._hp_scale, self._hp_val, s.headphones_db)):
                if control in self._pending:
                    continue  # keep the user's value; it's about to be written
                if db is None:
                    label.config(text="n/a")
                else:
                    scale.set(db)
                    label.config(text=_fmt_db(db))
            self._pattern_var.set(-1 if s.pattern is None else int(s.pattern))
        finally:
            self._syncing = False
        self._update_mute_button()

    def _start_refresh_loop(self):
        """Re-read the mic every REFRESH_MS, to show changes made elsewhere
        (alsamixer, another app)."""
        try:
            self._refresh_once()
        finally:
            self._refresh_job = self.after(REFRESH_MS, self._start_refresh_loop)

    def _refresh_once(self):
        """Re-read the mic and show its state. Reads only."""
        if not self._connected:
            return
        try:
            self.device.refresh()
        except BlueYetiError as e:
            self._connection_lost(e)
        else:
            self._sync_ui_from_device()

    # ---- Config persistence -----------------------------------------------
    def _save_config(self):
        """Remember the levels so they're restored on the next connect.

        Mute isn't saved: a mic that comes up muted looks broken.
        """
        s = self.device.state
        data = {"version": CONFIG_VERSION}
        for key, value in (("sidetone", s.sidetone), ("sidetone_db", s.sidetone_db),
                           ("gain_db", s.gain_db), ("headphones_db", s.headphones_db)):
            if value is not None:
                data[key] = value
        if self.device.supports("pattern") and s.pattern is not None:
            data["pattern"] = int(s.pattern)
        self._saved_config = data
        try:
            CONFIG_DIR.mkdir(parents=True, exist_ok=True)
            CONFIG_FILE.write_text(json.dumps(data, indent=2))
        except OSError as e:
            logger.warning("Config save failed: %s", e)

    def _load_config(self):
        self._saved_config = None
        try:
            if CONFIG_FILE.exists():
                data = json.loads(CONFIG_FILE.read_text())
                if isinstance(data, dict) and data.get("version") == CONFIG_VERSION:
                    self._saved_config = data
                else:
                    logger.info("Not restoring %s: it holds 0-255 values from an "
                                "older version", CONFIG_FILE)
        except (OSError, ValueError) as e:
            logger.warning("Config load failed: %s", e)

    def _apply_saved_config(self):
        if not self._saved_config or not self._connected:
            return
        try:
            self.device.apply_settings(_restorable(self._saved_config))
        except BlueYetiError as e:
            logger.warning("Config apply failed: %s", e)
            self._show_message(f"Couldn't restore saved settings: {e}", error=True)
        self._sync_ui_from_device()

    # ---- Diagnostics dialog ------------------------------------------------
    def _show_diagnostics(self):
        diag = self.device.diagnostics() if self._connected else {"status": "disconnected"}
        text = json.dumps(diag, indent=2, default=str)
        win = tk.Toplevel(self)
        win.title("Diagnostics")
        win.geometry("500x400")
        win.configure(bg=COLORS["bg"])
        txt = tk.Text(win, bg=COLORS["bg_panel"], fg=COLORS["text"],
                      font=("Monospace", 10), relief="flat", padx=12, pady=12)
        txt.insert("1.0", text)
        txt.config(state="disabled")
        txt.pack(fill="both", expand=True, padx=8, pady=8)


def main():
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    app = BlueYetiControlPanel()
    app.mainloop()


if __name__ == "__main__":
    main()
