#!/usr/bin/env python3
"""
Ambient Light Sensor Monitor
=============================
Real-time lux monitoring with blink detection for Philips Wiz lights.

- Reads MacBook ALS via ioreg (falls back to simulation if unavailable)
- 1-second resolution, scrollable history
- Detects full blink-and-relight events (ignores sub-300ms flickers)
- Pause / resume / scroll to review with timestamps

Requirements:
    pip install matplotlib numpy

Usage:
    python ambient_light_monitor.py
"""

import subprocess
import re
import time
import threading
import collections
from datetime import datetime, timedelta

import numpy as np
import matplotlib

matplotlib.use("TkAgg")
import matplotlib.pyplot as plt
import matplotlib.dates as mdates
import matplotlib.patches as mpatches
from matplotlib.widgets import Button, Slider
from matplotlib.animation import FuncAnimation


# ─── Configuration ───────────────────────────────────────────────────────────

POLL_INTERVAL_MS = 1000          # 1 second
VISIBLE_WINDOW   = 120           # seconds visible on graph
MAX_HISTORY      = 3600 * 4      # 4 hours of data kept in memory

# Blink detection
BLINK_DROP_RATIO     = 0.70      # ≥70% drop from baseline = blink candidate
BLINK_RECOVERY_MS    = 2000      # must recover within 2 seconds
FLICKER_MIN_MS       = 300       # ignore drops shorter than this
BASELINE_WINDOW      = 10        # seconds of stable readings for rolling baseline


# ─── ALS Reader ──────────────────────────────────────────────────────────────

class ALSReader:
    """Attempt to read the real ambient light sensor via ioreg."""

    # Common ioreg keys across macOS / Apple Silicon versions
    _PATTERNS = [
        (r'"CurrentReading"\s*=\s*(\d+)',         None),
        (r'"ALSSensorReading"\s*=\s*(\d+)',       None),
        (r'"AppleRawCurrentBrightness"\s*=\s*(\d+)', None),
        (r'"RawLevel"\s*=\s*(\d+)',               None),
    ]

    _COMMANDS = [
        ["ioreg", "-r", "-n", "AppleARMBacklightSensor"],
        ["ioreg", "-r", "-c", "AppleHIDKeyboardEventDriverV2"],
        ["ioreg", "-r", "-n", "ALS0"],
        ["ioreg", "-r", "-c", "AppleARMBacklight"],
    ]

    def __init__(self):
        self.working_cmd = None
        self.working_pattern = None
        self._probe()

    def _probe(self):
        """Find a command + pattern combo that returns a reading."""
        for cmd in self._COMMANDS:
            try:
                out = subprocess.run(cmd, capture_output=True, text=True, timeout=3).stdout
                for pat, _ in self._PATTERNS:
                    m = re.search(pat, out)
                    if m and int(m.group(1)) > 0:
                        self.working_cmd = cmd
                        self.working_pattern = pat
                        print(f"[ALS] Found sensor: cmd={' '.join(cmd)}, key matched={pat[:30]}…")
                        return
            except Exception:
                continue
        print("[ALS] No hardware sensor found — using simulation mode.")

    @property
    def is_real(self):
        return self.working_cmd is not None

    def read(self):
        """Return lux value (float) or None on failure."""
        if not self.working_cmd:
            return None
        try:
            out = subprocess.run(
                self.working_cmd, capture_output=True, text=True, timeout=2
            ).stdout
            m = re.search(self.working_pattern, out)
            if m:
                return float(m.group(1))
        except Exception:
            pass
        return None


# ─── Simulator (fallback) ────────────────────────────────────────────────────

class ALSSimulator:
    """Generates realistic ambient light data with occasional blink events."""

    def __init__(self):
        self.base_lux = 300 + np.random.rand() * 100
        self.trend = 0.0
        self.tick = 0
        self.blink_state = None          # None | dict
        self.next_blink_in = int(18 + np.random.rand() * 50)

    def read(self):
        self.tick += 1
        # Slow drift
        self.trend += (np.random.rand() - 0.5) * 0.3
        self.trend = np.clip(self.trend, -2, 2)
        self.base_lux += self.trend
        self.base_lux = np.clip(self.base_lux, 40, 900)

        lux = self.base_lux + (np.random.rand() - 0.5) * 14  # noise

        self.next_blink_in -= 1

        if self.blink_state:
            elapsed = self.tick - self.blink_state["start_tick"]
            if elapsed <= 1:
                lux = self.blink_state["drop_lux"]
            else:
                lux = self.base_lux * (1 + np.random.rand() * 0.04)
                self.blink_state = None
                self.next_blink_in = int(20 + np.random.rand() * 55)
        elif self.next_blink_in <= 0:
            drop_to = self.base_lux * (0.01 + np.random.rand() * 0.07)
            self.blink_state = {"start_tick": self.tick, "drop_lux": drop_to}
            lux = drop_to

        # Occasional minor flicker (should be ignored by detector)
        if self.blink_state is None and np.random.rand() < 0.025:
            lux *= (0.55 + np.random.rand() * 0.15)

        return round(max(0, lux), 1)


# ─── Blink Detector ─────────────────────────────────────────────────────────

class BlinkDetector:
    """
    Detects Philips Wiz blink-and-relight events.

    A "blink" is defined as:
      1. Lux drops ≥70% below the rolling baseline
      2. Drop lasts ≥ 300ms (not a flicker)
      3. Lux recovers to ≥50% of pre-drop baseline within 2 seconds

    Everything else (gradual dimming, brief flickers, sustained drops) is ignored.
    """

    def __init__(self):
        self.baseline = None
        self.recent = collections.deque(maxlen=BASELINE_WINDOW)
        self.drop_event = None  # None | { start_time, pre_lux, lowest_lux }

    def feed(self, timestamp_ms, lux):
        """Feed a reading. Returns a blink event dict or None."""
        # Update rolling baseline from stable readings
        self.recent.append(lux)
        stable = [l for l in self.recent
                  if self.baseline is None or l > self.baseline * 0.5]
        if stable:
            self.baseline = sum(stable) / len(stable)
        if self.baseline is None:
            self.baseline = lux

        drop_ratio = 1.0 - (lux / self.baseline) if self.baseline > 0 else 0

        # Start tracking a drop
        if self.drop_event is None and drop_ratio >= BLINK_DROP_RATIO:
            self.drop_event = {
                "start_time": timestamp_ms,
                "pre_lux": round(self.baseline, 1),
                "lowest_lux": lux,
            }
            return None

        # Ongoing drop
        if self.drop_event:
            if lux < self.drop_event["lowest_lux"]:
                self.drop_event["lowest_lux"] = lux

            elapsed = timestamp_ms - self.drop_event["start_time"]
            recovered = lux > self.drop_event["pre_lux"] * 0.5

            if recovered:
                if FLICKER_MIN_MS <= elapsed <= BLINK_RECOVERY_MS:
                    evt = {
                        "time": self.drop_event["start_time"],
                        "end_time": timestamp_ms,
                        "duration_ms": elapsed,
                        "from_lux": self.drop_event["pre_lux"],
                        "to_lux": round(self.drop_event["lowest_lux"], 1),
                        "recovered_lux": round(lux, 1),
                    }
                    self.drop_event = None
                    return evt
                # Flicker or too slow — discard
                self.drop_event = None
                return None

            if elapsed > BLINK_RECOVERY_MS:
                self.drop_event = None
                return None

        return None


# ─── Data Store (thread-safe) ────────────────────────────────────────────────

class DataStore:
    def __init__(self):
        self.lock = threading.Lock()
        self.timestamps = collections.deque(maxlen=MAX_HISTORY)
        self.lux_values = collections.deque(maxlen=MAX_HISTORY)
        self.blink_flags = collections.deque(maxlen=MAX_HISTORY)
        self.blink_events = []

    def append(self, ts, lux, is_blink=False, blink_evt=None):
        with self.lock:
            self.timestamps.append(ts)
            self.lux_values.append(lux)
            self.blink_flags.append(is_blink)
            if blink_evt:
                self.blink_events.append(blink_evt)

    def snapshot(self):
        with self.lock:
            return (
                list(self.timestamps),
                list(self.lux_values),
                list(self.blink_flags),
                list(self.blink_events),
            )


# ─── Collection Thread ───────────────────────────────────────────────────────

class Collector(threading.Thread):
    def __init__(self, store, als_reader, simulator):
        super().__init__(daemon=True)
        self.store = store
        self.als = als_reader
        self.sim = simulator
        self.detector = BlinkDetector()
        self.running = threading.Event()
        self.running.set()
        self._stop_flag = False

    def pause(self):
        self.running.clear()

    def resume(self):
        self.running.set()

    def stop(self):
        self._stop_flag = True
        self.running.set()  # unblock if paused

    def run(self):
        while not self._stop_flag:
            self.running.wait()
            if self._stop_flag:
                break

            # Read sensor
            lux = self.als.read()
            if lux is None:
                lux = self.sim.read()

            now = time.time()
            now_ms = int(now * 1000)
            blink_evt = self.detector.feed(now_ms, lux)
            is_blink = blink_evt is not None

            self.store.append(now, lux, is_blink, blink_evt)

            # Sleep until next tick
            sleep_until = now + POLL_INTERVAL_MS / 1000
            while time.time() < sleep_until and not self._stop_flag:
                time.sleep(0.05)


# ─── GUI ─────────────────────────────────────────────────────────────────────

def build_gui(store, collector, is_real_sensor):

    # ── Style ────────────────────────────────────────────────────────────
    BG       = "#0b0b12"
    CARD_BG  = "#12121e"
    ACCENT   = "#00ff88"
    DANGER   = "#ff4466"
    MUTED    = "#3e4558"
    TEXT     = "#c8d0de"
    TEXT_DIM = "#6b7a90"
    GRID     = "#1a1a2e"

    plt.rcParams.update({
        "figure.facecolor": BG,
        "axes.facecolor":   CARD_BG,
        "axes.edgecolor":   MUTED,
        "axes.labelcolor":  TEXT_DIM,
        "xtick.color":      TEXT_DIM,
        "ytick.color":      TEXT_DIM,
        "text.color":       TEXT,
        "font.family":      "monospace",
        "font.size":        9,
        "grid.color":       GRID,
        "grid.alpha":       0.5,
    })

    fig = plt.figure(figsize=(14, 7.5))
    fig.canvas.manager.set_window_title("Ambient Light Monitor — Wiz Blink Detector")

    # Layout: main chart top, stats + blink log bottom
    gs = fig.add_gridspec(
        3, 4,
        hspace=0.45, wspace=0.35,
        left=0.06, right=0.97, top=0.92, bottom=0.13,
        height_ratios=[5, 1.2, 0.6],
    )

    ax_chart = fig.add_subplot(gs[0, :])
    ax_stat1 = fig.add_subplot(gs[1, 0])
    ax_stat2 = fig.add_subplot(gs[1, 1])
    ax_stat3 = fig.add_subplot(gs[1, 2])
    ax_stat4 = fig.add_subplot(gs[1, 3])

    for ax in [ax_stat1, ax_stat2, ax_stat3, ax_stat4]:
        ax.set_xticks([])
        ax.set_yticks([])
        for spine in ax.spines.values():
            spine.set_visible(False)
        ax.set_facecolor(CARD_BG)

    # Title
    mode_label = "LIVE SENSOR" if is_real_sensor else "SIMULATION"
    fig.suptitle(
        f"AMBIENT LIGHT MONITOR   ·   {mode_label}",
        fontsize=12, fontweight="bold", color=ACCENT, y=0.97,
        fontfamily="monospace",
    )

    # State
    state = {
        "paused": False,
        "scroll_offset": 0,  # 0 = latest, positive = scrolled back
    }

    # ── Chart setup ──────────────────────────────────────────────────────
    (line_lux,) = ax_chart.plot([], [], color=ACCENT, linewidth=1.2, alpha=0.9)
    fill_lux = None
    blink_markers = ax_chart.scatter([], [], color=DANGER, s=80, zorder=5,
                                      marker="v", edgecolors="white", linewidths=0.5)
    ax_chart.set_ylabel("Lux", fontsize=10)
    ax_chart.grid(True, alpha=0.3)
    ax_chart.xaxis.set_major_formatter(mdates.DateFormatter("%H:%M:%S"))

    # Stat text handles
    stat_texts = {}
    for ax, key, label in [
        (ax_stat1, "current", "CURRENT"),
        (ax_stat2, "avg",     "AVERAGE"),
        (ax_stat3, "blinks",  "BLINKS"),
        (ax_stat4, "elapsed", "ELAPSED"),
    ]:
        ax.text(0.5, 0.82, label, transform=ax.transAxes,
                ha="center", va="center", fontsize=8, color=TEXT_DIM)
        t = ax.text(0.5, 0.32, "—", transform=ax.transAxes,
                    ha="center", va="center", fontsize=18, fontweight="bold",
                    color=ACCENT if key != "blinks" else DANGER)
        stat_texts[key] = t

    # ── Buttons ──────────────────────────────────────────────────────────
    ax_pause  = fig.add_axes([0.06, 0.02, 0.10, 0.045])
    ax_left   = fig.add_axes([0.18, 0.02, 0.06, 0.045])
    ax_right  = fig.add_axes([0.25, 0.02, 0.06, 0.045])
    ax_export = fig.add_axes([0.86, 0.02, 0.10, 0.045])

    for ax_btn in [ax_pause, ax_left, ax_right, ax_export]:
        ax_btn.set_facecolor(CARD_BG)

    btn_pause  = Button(ax_pause,  "⏸  PAUSE", color=CARD_BG, hovercolor="#1e1e30")
    btn_left   = Button(ax_left,   "◀ -15s",   color=CARD_BG, hovercolor="#1e1e30")
    btn_right  = Button(ax_right,  "+15s ▶",   color=CARD_BG, hovercolor="#1e1e30")
    btn_export = Button(ax_export, "💾 EXPORT", color=CARD_BG, hovercolor="#1e1e30")

    for btn in [btn_pause, btn_left, btn_right, btn_export]:
        btn.label.set_color(TEXT)
        btn.label.set_fontfamily("monospace")
        btn.label.set_fontsize(9)

    # Status text (paused indicator + scroll position)
    status_text = fig.text(0.50, 0.035, "", ha="center", fontsize=9,
                           color=DANGER, fontweight="bold", fontfamily="monospace")

    # Blink log text
    blink_log_text = fig.text(0.34, 0.02, "", fontsize=8, color=TEXT_DIM,
                              fontfamily="monospace", va="bottom")

    def on_pause(event):
        if state["paused"]:
            state["paused"] = False
            state["scroll_offset"] = 0
            collector.resume()
            btn_pause.label.set_text("⏸  PAUSE")
            status_text.set_text("")
        else:
            state["paused"] = True
            collector.pause()
            btn_pause.label.set_text("▶  RESUME")

    def on_left(event):
        if state["paused"]:
            state["scroll_offset"] += 15

    def on_right(event):
        if state["paused"]:
            state["scroll_offset"] = max(0, state["scroll_offset"] - 15)

    def on_export(event):
        ts_all, lux_all, flags, events = store.snapshot()
        if not ts_all:
            return
        fname = f"als_log_{datetime.now().strftime('%Y%m%d_%H%M%S')}.csv"
        with open(fname, "w") as f:
            f.write("timestamp,datetime,lux,blink\n")
            for t, l, b in zip(ts_all, lux_all, flags):
                dt = datetime.fromtimestamp(t).strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]
                f.write(f"{t:.3f},{dt},{l:.1f},{int(b)}\n")

            if events:
                f.write("\n# BLINK EVENTS\n")
                f.write("# time,end_time,duration_ms,from_lux,to_lux,recovered_lux\n")
                for e in events:
                    t_str = datetime.fromtimestamp(e["time"] / 1000).strftime("%H:%M:%S.%f")[:-3]
                    f.write(f"# {t_str},{e['duration_ms']}ms,"
                            f"{e['from_lux']}→{e['to_lux']}→{e['recovered_lux']} lux\n")

        print(f"[Export] Saved {len(ts_all)} readings + {len(events)} blink events → {fname}")

    btn_pause.on_clicked(on_pause)
    btn_left.on_clicked(on_left)
    btn_right.on_clicked(on_right)
    btn_export.on_clicked(on_export)

    # ── Animation ────────────────────────────────────────────────────────
    def update(frame):
        nonlocal fill_lux

        ts_all, lux_all, flags, events = store.snapshot()
        n = len(ts_all)
        if n < 2:
            return

        # Window calculation
        offset = state["scroll_offset"] if state["paused"] else 0
        end_idx = max(VISIBLE_WINDOW, n - offset)
        end_idx = min(end_idx, n)
        start_idx = max(0, end_idx - VISIBLE_WINDOW)

        ts_win  = ts_all[start_idx:end_idx]
        lux_win = lux_all[start_idx:end_idx]
        flg_win = flags[start_idx:end_idx]

        # Convert to datetime for matplotlib
        dates = [datetime.fromtimestamp(t) for t in ts_win]

        # Update line
        line_lux.set_data(dates, lux_win)

        # Fill under curve
        if fill_lux:
            fill_lux.remove()
        fill_lux = ax_chart.fill_between(
            dates, 0, lux_win, alpha=0.08, color=ACCENT
        )

        # Blink markers
        blink_dates = [d for d, f in zip(dates, flg_win) if f]
        blink_lux   = [l for l, f in zip(lux_win, flg_win) if f]
        if blink_dates:
            offsets = list(zip(mdates.date2num(blink_dates), blink_lux))
            blink_markers.set_offsets(offsets)
        else:
            blink_markers.set_offsets(np.empty((0, 2)))

        # Axes limits
        if dates:
            ax_chart.set_xlim(dates[0], dates[-1])
        lux_min = max(0, min(lux_win) - 30)
        lux_max = max(lux_win) + 40
        ax_chart.set_ylim(lux_min, lux_max)

        # Stats
        current = lux_all[-1] if not state["paused"] else lux_win[-1] if lux_win else 0
        avg = sum(lux_all) / len(lux_all)
        elapsed_s = ts_all[-1] - ts_all[0] if len(ts_all) > 1 else 0
        h, rem = divmod(int(elapsed_s), 3600)
        m, s = divmod(rem, 60)

        stat_texts["current"].set_text(f"{current:.0f}")
        stat_texts["avg"].set_text(f"{avg:.0f}")
        stat_texts["blinks"].set_text(f"{len(events)}")
        stat_texts["elapsed"].set_text(f"{h:02d}:{m:02d}:{s:02d}")

        # Paused status
        if state["paused"]:
            if dates:
                t0 = dates[0].strftime("%H:%M:%S")
                t1 = dates[-1].strftime("%H:%M:%S")
                status_text.set_text(f"⏸ PAUSED  ·  Viewing {t0} — {t1}  (offset -{offset}s)")
            else:
                status_text.set_text("⏸ PAUSED")
        else:
            status_text.set_text("")

        # Recent blink log (last 3)
        if events:
            lines = []
            for e in events[-3:]:
                t_str = datetime.fromtimestamp(e["time"] / 1000).strftime("%H:%M:%S")
                lines.append(
                    f"⚡ {t_str}  {e['from_lux']}→{e['to_lux']} lux  "
                    f"({e['duration_ms']}ms)"
                )
            blink_log_text.set_text("Recent blinks:  " + "   |   ".join(lines))
        else:
            blink_log_text.set_text("No blink events detected yet…")

        return line_lux, blink_markers

    anim = FuncAnimation(fig, update, interval=POLL_INTERVAL_MS, blit=False, cache_frame_data=False)

    # Keyboard shortcuts
    def on_key(event):
        if event.key == " ":
            on_pause(event)
        elif event.key == "left":
            on_left(event)
        elif event.key == "right":
            on_right(event)
        elif event.key == "s":
            on_export(event)

    fig.canvas.mpl_connect("key_press_event", on_key)

    plt.show()


# ─── Main ────────────────────────────────────────────────────────────────────

def main():
    print("=" * 60)
    print("  AMBIENT LIGHT MONITOR — Wiz Blink Detector")
    print("=" * 60)

    als = ALSReader()
    sim = ALSSimulator()
    store = DataStore()
    collector = Collector(store, als, sim)

    if als.is_real:
        print("[Mode] Reading from MacBook ambient light sensor")
    else:
        print("[Mode] Simulation mode (sensor not accessible)")
        print("       Blink events will be injected for demo purposes")

    print()
    print("  Controls:")
    print("    SPACE     Pause / Resume")
    print("    ← →       Scroll history (when paused)")
    print("    S          Export CSV log")
    print()

    collector.start()

    try:
        build_gui(store, collector, als.is_real)
    finally:
        collector.stop()
        print("\n[Exit] Monitor stopped.")


if __name__ == "__main__":
    main()
