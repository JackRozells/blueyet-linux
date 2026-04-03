"""
Blue Yeti Control Panel — GTK-style tkinter GUI for Linux Mint.
"""

import tkinter as tk
from tkinter import ttk, messagebox
import logging
import json
import os
from pathlib import Path
from typing import Optional

from blueyeti.device import BlueYetiDevice, PolarPattern, YetiState

logger = logging.getLogger(__name__)

CONFIG_DIR = Path.home() / ".config" / "blueyeti"
CONFIG_FILE = CONFIG_DIR / "settings.json"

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


# ---------------------------------------------------------------------------
# Main Application
# ---------------------------------------------------------------------------
class BlueYetiControlPanel(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("Blue Yeti Control Panel")
        self.geometry("680x740")
        self.minsize(600, 680)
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
        self.device = BlueYetiDevice()
        self._connected = False

        # Saved config
        self._load_config()

        # Build UI
        self._build_styles()
        self._build_ui()

        # Try to connect
        self.after(200, self._try_connect)

        # Periodic refresh
        self._refresh_job = None
        self._start_refresh_loop()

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

        # Scrollable content
        container = ttk.Frame(self, style="Dark.TFrame")
        container.pack(fill="both", expand=True, padx=16, pady=8)

        # --- Sidetone Card (featured prominently) ---
        self._sidetone_card = self._make_card(container,
            "⚡  Sidetone / Audio Feedback",
            "Controls the direct monitoring level in your headphones. "
            "Set to 0 to completely disable audio feedback.")
        self._sidetone_card.pack(fill="x", pady=6)

        sf = ttk.Frame(self._sidetone_card, style="Card.TFrame")
        sf.pack(fill="x", padx=16, pady=(0, 12))

        self._sidetone_val = ttk.Label(sf, text="0", style="Value.TLabel")
        self._sidetone_val.pack(side="right", padx=(8, 0))
        ttk.Label(sf, text="Level:", style="Card.TLabel").pack(side="left")

        self._sidetone_scale = ttk.Scale(
            self._sidetone_card, from_=0, to=255,
            orient="horizontal", style="Accent.Horizontal.TScale",
            command=self._on_sidetone_change)
        self._sidetone_scale.pack(fill="x", padx=16, pady=(0, 4))

        btn_row = ttk.Frame(self._sidetone_card, style="Card.TFrame")
        btn_row.pack(fill="x", padx=16, pady=(0, 12))
        ttk.Button(btn_row, text="Off (0)", style="Preset.TButton",
                   command=lambda: self._set_sidetone_quick(0)).pack(side="left", padx=2)
        ttk.Button(btn_row, text="Low (64)", style="Preset.TButton",
                   command=lambda: self._set_sidetone_quick(64)).pack(side="left", padx=2)
        ttk.Button(btn_row, text="Mid (128)", style="Preset.TButton",
                   command=lambda: self._set_sidetone_quick(128)).pack(side="left", padx=2)
        ttk.Button(btn_row, text="High (200)", style="Preset.TButton",
                   command=lambda: self._set_sidetone_quick(200)).pack(side="left", padx=2)

        # --- Gain Card ---
        gain_card = self._make_card(container, "🔊  Microphone Gain")
        gain_card.pack(fill="x", pady=6)

        gf = ttk.Frame(gain_card, style="Card.TFrame")
        gf.pack(fill="x", padx=16, pady=(0, 12))
        self._gain_val = ttk.Label(gf, text="128", style="Value.TLabel")
        self._gain_val.pack(side="right", padx=(8, 0))
        ttk.Label(gf, text="Gain:", style="Card.TLabel").pack(side="left")

        self._gain_scale = ttk.Scale(
            gain_card, from_=0, to=255,
            orient="horizontal", style="Accent.Horizontal.TScale",
            command=self._on_gain_change)
        self._gain_scale.pack(fill="x", padx=16, pady=(0, 12))

        # --- Headphone Volume Card ---
        hp_card = self._make_card(container, "🎧  Headphone Volume")
        hp_card.pack(fill="x", pady=6)

        hf = ttk.Frame(hp_card, style="Card.TFrame")
        hf.pack(fill="x", padx=16, pady=(0, 12))
        self._hp_val = ttk.Label(hf, text="128", style="Value.TLabel")
        self._hp_val.pack(side="right", padx=(8, 0))
        ttk.Label(hf, text="Volume:", style="Card.TLabel").pack(side="left")

        self._hp_scale = ttk.Scale(
            hp_card, from_=0, to=255,
            orient="horizontal", style="Accent.Horizontal.TScale",
            command=self._on_hp_change)
        self._hp_scale.pack(fill="x", padx=16, pady=(0, 12))

        # --- Polar Pattern Card ---
        pat_card = self._make_card(container, "📡  Polar Pattern")
        pat_card.pack(fill="x", pady=6)

        self._pattern_var = tk.IntVar(value=PolarPattern.CARDIOID)
        pf = ttk.Frame(pat_card, style="Card.TFrame")
        pf.pack(fill="x", padx=16, pady=(0, 12))
        for pat in PolarPattern:
            ttk.Radiobutton(
                pf, text=PolarPattern.labels()[pat],
                variable=self._pattern_var, value=int(pat),
                style="Pattern.TRadiobutton",
                command=self._on_pattern_change
            ).pack(side="left", padx=8)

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
        for name in BlueYetiDevice.preset_names():
            ttk.Button(prf, text=name.replace("_", " ").title(),
                       style="Preset.TButton",
                       command=lambda n=name: self._apply_preset(n)
                       ).pack(side="left", padx=3)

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

    # ---- Callbacks --------------------------------------------------------
    def _on_sidetone_change(self, val):
        v = int(float(val))
        self._sidetone_val.config(text=str(v))
        if self._connected:
            self.device.set_sidetone(v)
            self._save_config()

    def _set_sidetone_quick(self, v):
        self._sidetone_scale.set(v)
        self._on_sidetone_change(v)

    def _on_gain_change(self, val):
        v = int(float(val))
        self._gain_val.config(text=str(v))
        if self._connected:
            self.device.set_gain(v)
            self._save_config()

    def _on_hp_change(self, val):
        v = int(float(val))
        self._hp_val.config(text=str(v))
        if self._connected:
            self.device.set_headphone_volume(v)
            self._save_config()

    def _on_pattern_change(self):
        pat = PolarPattern(self._pattern_var.get())
        if self._connected:
            self.device.set_pattern(pat)
            self._save_config()

    def _on_mute_toggle(self):
        if self._connected:
            self.device.toggle_mute()
            self._update_mute_button()
            self._save_config()

    def _update_mute_button(self):
        if self.device.state.muted:
            self._mute_btn.config(text="🔇  MUTED", bg=COLORS["mute_on"],
                                   fg=COLORS["text"])
        else:
            self._mute_btn.config(text="🔊  UNMUTED", bg=COLORS["mute_off"],
                                   fg=COLORS["bg"])

    def _apply_preset(self, name):
        if not self._connected:
            return
        try:
            self.device.apply_preset(name)
            self._sync_ui_from_device()
            self._save_config()
        except ValueError as e:
            messagebox.showwarning("Preset Error", str(e))

    # ---- Device connection -------------------------------------------------
    def _try_connect(self):
        if self.device.detect():
            self._connected = True
            self.device.refresh()
            self._sync_ui_from_device()
            name = self.device.state.device_name or "Blue Yeti"
            self._status_label.config(text=f"● Connected", style="Status.TLabel")
            info_parts = [name]
            if self.device.state.vid:
                info_parts.append(
                    f"[{self.device.state.vid:04X}:{self.device.state.pid:04X}]")
            if self.device.state.alsa_card:
                info_parts.append(f"ALSA hw:{self.device.state.alsa_card}")
            self._device_label.config(text="  ".join(info_parts))
            # Apply saved config if exists
            self._apply_saved_config()
        else:
            self._connected = False
            self._status_label.config(text="● Disconnected — plug in your Yeti",
                                       style="StatusBad.TLabel")
            self._device_label.config(text="No Blue Yeti detected. "
                "Make sure udev rules are installed (see README).")
            # Retry
            self.after(3000, self._try_connect)

    def _sync_ui_from_device(self):
        s = self.device.state
        self._sidetone_scale.set(s.sidetone)
        self._sidetone_val.config(text=str(s.sidetone))
        self._gain_scale.set(s.gain)
        self._gain_val.config(text=str(s.gain))
        self._hp_scale.set(s.headphone_vol)
        self._hp_val.config(text=str(s.headphone_vol))
        self._pattern_var.set(int(s.pattern))
        self._update_mute_button()

    def _start_refresh_loop(self):
        """Periodically re-read device state (catches physical knob changes)."""
        if self._connected:
            try:
                self.device.refresh()
                self._sync_ui_from_device()
            except Exception as e:
                logger.debug("Refresh error: %s", e)
        self._refresh_job = self.after(2000, self._start_refresh_loop)

    # ---- Config persistence -----------------------------------------------
    def _save_config(self):
        try:
            CONFIG_DIR.mkdir(parents=True, exist_ok=True)
            s = self.device.state
            data = {
                "sidetone": s.sidetone,
                "gain": s.gain,
                "headphone_vol": s.headphone_vol,
                "pattern": int(s.pattern),
                "muted": s.muted,
            }
            CONFIG_FILE.write_text(json.dumps(data, indent=2))
        except Exception as e:
            logger.warning("Config save failed: %s", e)

    def _load_config(self):
        self._saved_config = None
        try:
            if CONFIG_FILE.exists():
                self._saved_config = json.loads(CONFIG_FILE.read_text())
        except Exception as e:
            logger.warning("Config load failed: %s", e)

    def _apply_saved_config(self):
        cfg = self._saved_config
        if not cfg or not self._connected:
            return
        try:
            if "sidetone" in cfg:
                self.device.set_sidetone(cfg["sidetone"])
            if "gain" in cfg:
                self.device.set_gain(cfg["gain"])
            if "headphone_vol" in cfg:
                self.device.set_headphone_volume(cfg["headphone_vol"])
            if "pattern" in cfg:
                self.device.set_pattern(PolarPattern(cfg["pattern"]))
            if "muted" in cfg:
                self.device.set_mute(cfg["muted"])
            self._sync_ui_from_device()
        except Exception as e:
            logger.warning("Config apply failed: %s", e)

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
