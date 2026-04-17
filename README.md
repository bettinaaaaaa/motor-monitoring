# TVS Next – Real-time Equipment Monitoring Dashboard

> **Complete production-ready Streamlit dashboard for Raspberry Pi 4/5**  
> Reads Selec EM2M, HTC TM-702, and RDL850 simultaneously, shows everything in one unified web UI.

---

## ASCII Layout Sketch

```
╔══════════════════════════════════════════════════════════════════════════╗
║  ⚡ TVS Next – Real-time Equipment Monitoring          🟢🟢🟢  12:34:56 ║
║     Selec EM2M · HTC TM-702 Tachometer · RDL850 Vibration Sensor        ║
╚══════════════════════════════════════════════════════════════════════════╝
  [Interval: 3s] [● Auto-refresh]  [🔄 Refresh now]  [📥 Export CSV]

 ┌─────────────────────┐ ┌─────────────────────┐ ┌─────────────────────┐
 │ ⚡ ENERGY METER      │ │ 🔄 TACHOMETER        │ │ 📳 VIBRATION        │
 │  ● Connected        │ │  ● Connected         │ │  ● Connected        │
 │  V L1  V L2  V L3   │ │                      │ │                     │
 │  225V  226V  224V   │ │   ╔══ RPM GAUGE ══╗  │ │  ╔═ RMS GAUGE ═╗   │
 │  I L1  I L2  I L3   │ │   ║   1 2 5 0     ║  │ │  ║   2.34      ║   │
 │  12.1A 11.8A 12.3A  │ │   ╚══════════════╝  │ │  ╚═════════════╝   │
 │                     │ │                      │ │                     │
 │  ╔═ POWER GAUGE ═╗  │ │  ┌ Current RPM ───┐  │ │  Velocity  3.31mm/s │
 │  ║   8.2  kW     ║  │ │  │  1250.0  rpm   │  │ │  Accel     0.0041g  │
 │  ╚═══════════════╝  │ │  └────────────────┘  │ │  Disp      12.6μm   │
 │                     │ │                      │ │  Freq      2.70Hz   │
 │  PF      0.942      │ │  ╔═ RPM SPARKLINE ╗  │ │                     │
 │  Freq    50.00 Hz   │ │  ║  ╱╲  ╱╲   ╱╲  ║  │ │  X ████ 1.8 mm/s   │
 │  Total   4821 kWh   │ │  ╚══════════════╝  │ │  Y █████2.2 mm/s   │
 │                     │ │                      │ │  Z ███  1.1 mm/s   │
 │  ╔═ POWER TREND  ╗  │ │  ─ last 60 min ──    │ │                     │
 │  ║ /\/\ /\  /\   ║  │ │                      │ │  ╔═ RMS TREND ════╗ │
 │  ╚════ last 60m ═╝  │ │                      │ │  ╚════ last 60m ═╝ │
 └─────────────────────┘ └─────────────────────┘ └─────────────────────┘

 ══════════════════════════════════════════════════════════════════════════
  Combined Trend — Power (kW norm.) · RPM (norm.) · Vibration RMS (norm.)
  ─────────────────────────────────────────────────────────────────────────
  1.0 │    ─ ─ ─Power  ─ ─RPM  ─ ─Vib RMS
  0.5 │  ────────/────────────────────────
  0.0 └──────────────────────────────────── time →
```

---

## File Structure

```
E:\TVSnext\Motor\
├── dashboard.py                 ← MAIN – run this with Streamlit
├── em2m_rs485_reader.py         ← Reader: Selec EM2M (RS485 Modbus RTU)
├── htc_tm702_usb_reader.py      ← Reader: HTC TM-702 (USB serial)
├── rdl_vibration_url_fetcher.py ← Reader: RDL850 (HTTP from local receiver)
├── energymeter.py               ← Standalone diagnostic for EM2M
├── config.yaml                  ← All ports, URLs, thresholds
├── requirements.txt             ← pip dependencies
├── START_DASHBOARD.bat          ← Windows launcher (double-click)
├── start_dashboard.sh           ← Raspberry Pi / Linux launcher
└── logs/                        ← Auto-created; dashboard.log rotates at 5 MB
```

---

## Quick Start

### Windows

1. **Install dependencies**
   ```powershell
   pip install -r requirements.txt
   ```

2. **Edit `config.yaml`** — set the correct COM ports and vibration URL  
   (see [Configuration](#configuration) below)

3. **Double-click `START_DASHBOARD.bat`**, or run:
   ```powershell
   streamlit run dashboard.py -- --config config.yaml
   ```

4. Open **http://localhost:8501** in your browser.

---

### Raspberry Pi 4 / 5

```bash
# 1. Install Python deps
pip3 install -r requirements.txt

# 2. Edit config
nano config.yaml      # set port: "/dev/ttyUSB0", "/dev/ttyUSB1"

# 3. Make launcher executable & run
chmod +x start_dashboard.sh
./start_dashboard.sh

# OR start manually:
# Terminal 1 – vibration receiver
python3 _rdl_extracted/DashBoard/vibration_app.py

# Terminal 2 – Streamlit dashboard
streamlit run dashboard.py \
  --server.headless true \
  --server.address 0.0.0.0 \
  --server.port 8501 \
  -- --config config.yaml
```

Open **http://<RPi-IP>:8501** on any browser on the same network.

> **Kiosk mode on RPi** (auto-open Chromium full screen on boot):
> ```bash
> chromium-browser --kiosk http://localhost:8501 &
> ```

---

## Configuration

Edit **`config.yaml`** before first run:

| Key | Default | What to change |
|-----|---------|----------------|
| `energy_meter.port` | `COM3` | Linux: `/dev/ttyUSB0` |
| `tachometer.port` | `COM7` | Linux: `/dev/ttyUSB1` |
| `vibration.url` | `http://127.0.0.1:5000/api/latest` | IP of vibration receiver if not local |
| `dashboard.update_interval_sec` | `3` | 2–10 sec |
| `dashboard.history_minutes` | `60` | 30–120 |
| `thresholds.vibration_rms_warning_mm_s` | `4.5` | Adjust per ISO 10816 |
| `thresholds.vibration_rms_critical_mm_s` | `7.0` | Red+modal alert level |

---

## Architecture

```
┌─────────────────────────────────────────────────────────────────┐
│                        dashboard.py                             │
│                                                                 │
│  ┌──────────────┐  ┌──────────────┐  ┌──────────────────────┐  │
│  │ energy_thread│  │ tacho_thread │  │    vib_thread        │  │
│  │  (daemon)    │  │  (daemon)    │  │    (daemon)          │  │
│  └──────┬───────┘  └──────┬───────┘  └──────────┬───────────┘  │
│         │                 │                     │              │
│         ▼                 ▼                     ▼              │
│  ┌─────────────┐  ┌──────────────┐  ┌────────────────────┐    │
│  │ SensorStore │  │ SensorStore  │  │ SensorStore        │    │
│  │ (deque300)  │  │ (deque300)   │  │ (deque300)         │    │
│  └──────┬──────┘  └──────┬───────┘  └──────────┬─────────┘    │
│         └────────────────┴──────────────────────┘              │
│                      Streamlit rerun loop                       │
│                  Reads stores → renders Plotly                  │
└─────────────────────────────────────────────────────────────────┘

External:
  EM2M ──RS485──► em2m_rs485_reader.py
  TM702 ─USB──► htc_tm702_usb_reader.py
  RDL850 ─WiFi─► vibration_app.py (Flask) ──HTTP──► rdl_vibration_url_fetcher.py
```

- Three **daemon threads** run independently; a crash in one does not stop the others.
- `SensorStore` uses a `threading.Lock` — zero risk of data races.
- Streamlit's `st.rerun()` polls every N seconds (configurable slider).
- Chart point cap (default 300) keeps Plotly rendering fast on RPi.

---

## Sensor Modules

### `em2m_rs485_reader.py` — Selec EM2M
- Call `configure(port, ...)` once, then `get_latest_data()` in a loop.
- Returns: `voltage_l1/l2/l3`, `current_l1/l2/l3`, `active_power_kw`, `power_factor`, `frequency_hz`, `total_energy_kwh`.
- Fixed original bug: voltage/current registers were swapped in `energymeter.py`.

### `htc_tm702_usb_reader.py` — HTC TM-702
- Call `configure(port, ...)` once, then `read_tachometer()`.
- Returns: `rpm`, `timestamp`.
- Protocol: 23-byte binary frame; bytes 4–5 = RPM × 10 (little-endian uint16).

### `rdl_vibration_url_fetcher.py` — RDL850
- Polls `http://127.0.0.1:5000/api/latest` (the vibration receiver).
- Returns: `velocity_mms`, `rms_mms`, `acceleration_g`, `displacement_um`, `dominant_freq_hz`, `x_mms`, `y_mms`, `z_mms`.
- Derives acceleration_g and displacement_um from velocity + frequency.

---

## Alert Logic

| Condition | UI Effect |
|-----------|-----------|
| Vibration RMS < 4.5 mm/s | Normal (green gauge) |
| Vibration RMS ≥ 4.5 mm/s | Orange banner + orange gauge |
| Vibration RMS ≥ 7.0 mm/s | Red pulsing banner + red gauge |
| Sensor > 10 s stale | Yellow status badge |
| Sensor disconnected | Red status badge + error message |

---

## Performance Notes (Raspberry Pi)

- **CPU**: each sensor thread sleeps `update_interval_sec` between reads → minimal CPU when idle.
- **Memory**: `deque(maxlen=300)` per store × 3 stores ≈ < 10 MB total.
- **Render**: Plotly figures use `displayModeBar: False` and no animation to reduce browser GPU load.
- **History**: `history_minutes=60` × 3 sec interval = 1 200 rows max → well under the 300-point chart cap.

---

## Troubleshooting

| Problem | Fix |
|---------|-----|
| `Failed to connect to EM2M on COM3` | Check port in config.yaml; run `python energymeter.py` to test |
| `HTC TM-702: no valid packet` | Check COM port; confirm CH340 driver installed |
| Vibration shows "Error" | Start `vibration_app.py` first; confirm RDL850 POSTing to `:5000/vibration-data` |
| Streamlit hot-reload loop | Add `--server.fileWatcherType none` (already in launchers) |
| Port permission on Linux | `sudo usermod -aG dialout $USER` then log out/in |

---

## Extending

- **Add a new sensor**: create a reader module → add a `SensorStore` → start a new thread in `_start_background_threads()` → add a new column card.
- **Change thresholds at runtime**: use the sidebar (currently collapsed) or edit `config.yaml` and restart.
- **Export**: the **Export CSV** button merges all three stores into one time-indexed CSV file.
