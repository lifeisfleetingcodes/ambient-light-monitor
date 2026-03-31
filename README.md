# 💡 Ambient Light Monitor — Wiz Blink Detector

Real-time ambient light sensor monitoring for macOS with automatic detection of Philips Wiz smart light blink-and-relight events.

![Python](https://img.shields.io/badge/python-3.9%2B-blue)
![Platform](https://img.shields.io/badge/platform-macOS-lightgrey)
![License](https://img.shields.io/badge/license-MIT-green)

---

## What It Does

Monitors your MacBook's built-in ambient light sensor (ALS) at 1-second resolution and detects when your Philips Wiz smart lights unexpectedly blink off and relight — a common issue with Wiz bulbs on unstable networks or during firmware glitches.

**Key features:**

- **Hardware ALS reading** via `ioreg` — probes multiple known sensor keys across macOS / Apple Silicon versions
- **Simulation fallback** with realistic light patterns and injected blink events for testing
- **Blink detection engine** that distinguishes real blink-and-relight events from minor flickers
- **Live scrolling chart** with 2-minute visible window
- **Pause & review** — freeze the graph and scroll through history with timestamps
- **CSV export** of full session data + blink event log

## Blink Detection Logic

Not every light fluctuation is a "blink." The detector uses these criteria:

| Parameter | Value | Meaning |
|---|---|---|
| Drop threshold | ≥ 70% below baseline | Must be a significant drop, not gradual dimming |
| Minimum duration | 300 ms | Drops shorter than this are classified as **flickers** and ignored |
| Maximum duration | 2,000 ms | Must recover within 2 seconds — otherwise it's a sustained change |
| Recovery threshold | ≥ 50% of pre-drop baseline | Light must actually come back on |
| Baseline window | 10 seconds rolling | Adapts to gradual ambient changes (sunset, clouds, etc.) |

## Installation

### Requirements

- **macOS** (tested on macOS 14+ / Apple Silicon)
- **Python 3.9+**

### Setup

```bash
git clone https://github.com/lifeisfleetingcodes/ambient-light-monitor.git
cd ambient-light-monitor

pip install -r requirements.txt

python ambient_light_monitor.py
```

## Usage

### Controls

| Input | Action |
|---|---|
| `Space` | Pause / Resume monitoring |
| `←` `→` | Scroll history ±15 seconds (when paused) |
| `S` | Export session to timestamped CSV |
| GUI buttons | Same as keyboard shortcuts |

### Modes

**Live sensor mode** — The app auto-detects your MacBook's ALS hardware on launch. If a valid sensor reading is found, it streams real ambient light data.

**Simulation mode** — If no sensor is accessible (or on non-Mac systems), the app generates realistic ambient light patterns with periodic blink events injected so you can see the detection engine in action.

### Sensor Access on macOS

The app probes several known `ioreg` keys:

- `CurrentReading` via `AppleARMBacklightSensor`
- `ALSSensorReading`
- `AppleRawCurrentBrightness`
- `RawLevel` via `ALS0`

If the app starts in simulation mode unexpectedly:

1. Go to **System Settings → Privacy & Security → Full Disk Access**
2. Add your **Terminal** app (or iTerm2, Warp, etc.)
3. Restart the terminal and re-run

You can verify sensor access manually:

```bash
ioreg -r -n AppleARMBacklightSensor | grep CurrentReading
```

### CSV Export

Pressing `S` saves a file like `als_log_20260331_143022.csv`:

```
timestamp,datetime,lux,blink
1711882222.000,2026-03-31 14:30:22.000,342.1,0
1711882223.000,2026-03-31 14:30:23.000,338.7,0
1711882224.000,2026-03-31 14:30:24.000,12.3,1

# BLINK EVENTS
# 14:30:24.000,1200ms,340→12→345 lux
```

## Configuration

Tune detection parameters at the top of `ambient_light_monitor.py`:

```python
POLL_INTERVAL_MS     = 1000    # Sampling rate (ms)
VISIBLE_WINDOW       = 120     # Seconds shown on graph
MAX_HISTORY          = 14400   # Max readings in memory (4 hours)
BLINK_DROP_RATIO     = 0.70    # 70% drop = blink candidate
BLINK_RECOVERY_MS    = 2000    # Must recover within 2s
FLICKER_MIN_MS       = 300     # Ignore drops shorter than this
BASELINE_WINDOW      = 10      # Rolling baseline window (seconds)
```

## Architecture

```
MacBook ALS (ioreg)          Simulation Engine
        │                            │
        └──────────┬─────────────────┘
                   ▼
          Collector Thread (1s poll)
                   │
                   ▼
          ┌─────────────────┐
          │  Blink Detector  │
          │                  │
          │  rolling baseline│
          │  drop detection  │
          │  duration filter │
          │  recovery check  │
          └────────┬─────────┘
                   │
                   ▼
            Thread-safe Store
                   │
                   ▼
         Matplotlib GUI (FuncAnimation)
         ├── live chart
         ├── stats dashboard
         ├── blink event log
         └── pause / scroll / export
```

## Why This Exists

Philips Wiz smart bulbs occasionally blink off and relight with no obvious trigger — possibly due to Wi-Fi reconnection, firmware issues, or local power micro-fluctuations. It's annoying but hard to quantify. This tool logs every event with precise timestamps so you can:

- **Correlate blinks** with Wi-Fi logs, power events, or time of day
- **Count frequency** over hours/days to see if a firmware update helped
- **Build evidence** for a warranty claim or troubleshooting ticket

## License

MIT — see [LICENSE](LICENSE).
