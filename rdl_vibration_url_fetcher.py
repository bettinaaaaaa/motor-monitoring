"""
=============================================================================
rdl_vibration_url_fetcher.py – RDL850 Vibration Sensor HTTP fetcher
=============================================================================
The RDL850 sensor POSTs JSON to a Flask receiver (vibration_flask_server.py)
running on your laptop.  The sensor sends data to your laptop's IP:5000.
This module polls the local /api/latest endpoint of that receiver so the
unified dashboard can read it in real-time.

Flask server POST endpoint (sensor → laptop):
    POST http://<your-laptop-ip>:5000/api/vibration-data
    Body:  { "xRaw": 1921, "yRaw": 1925, "zRaw": 2294 }
       OR  { "x": 2.5, "y": 3.1, "z": 1.8 }

Dashboard polls (dashboard → Flask):
    GET  http://127.0.0.1:5000/api/latest

Provides callables:
    configure()           – set URL / timeout before use
    calibrate_baseline()  – zero-offset calibration at rest
    fetch_latest()        – returns normalised vibration dict
=============================================================================
"""

import math
import time
import logging
from typing import Dict, Any, List, Optional

logger = logging.getLogger(__name__)

# ── Config  (overridden by dashboard.py via configure() at startup) ───────────
_CONFIG: Dict[str, Any] = {
    # URL of the LOCAL vibration receiver's /api/latest endpoint
    "url":       "http://127.0.0.1:5000/api/latest",
    "timeout":   5,

    # Zero-offset baseline (mm/s) captured while sensor is at rest.
    # Eliminates the ~4 mm/s gravity-component reading on a still sensor.
    "baseline":  {"x": 0.0, "y": 0.0, "z": 0.0},
    "calibrated": False,
}


# ── Public configuration API ──────────────────────────────────────────────────

def configure(
    url:     str = "http://127.0.0.1:5000/api/latest",
    timeout: int = 5,
    **kwargs,
) -> None:
    """
    Call this once from dashboard.py before fetching.

    Parameters
    ----------
    url     : Full URL of the Flask /api/latest endpoint.
    timeout : Request timeout in seconds.
    """
    _CONFIG["url"]     = url
    _CONFIG["timeout"] = timeout
    logger.info("RDL fetcher configured → %s (timeout=%ds)", url, timeout)


def calibrate_baseline(num_samples: int = 10, delay: float = 0.3) -> Dict[str, float]:
    """
    Capture N readings while the sensor/machine is at rest and store the
    mean x/y/z as the zero-offset baseline.

    This corrects the ~4 mm/s idle reading caused by gravity being picked up
    on one axis (typically z) when the sensor reports pre-scaled mm/s values.

    Parameters
    ----------
    num_samples : Number of readings to average (default 10).
    delay       : Seconds between each sample (default 0.3 s).

    Returns
    -------
    dict  {"x": float, "y": float, "z": float}  – the stored baseline.

    Usage (call BEFORE starting the dashboard loop, machine must be OFF):
        from rdl_vibration_url_fetcher import calibrate_baseline
        calibrate_baseline(num_samples=20)
    """
    logger.info("Calibrating baseline – keep machine OFF. Collecting %d samples…", num_samples)
    readings: List[Dict[str, Any]] = []

    for i in range(num_samples):
        try:
            reading = fetch_latest(_apply_baseline=False)   # raw, no offset
            readings.append(reading)
            logger.debug("  sample %02d → x=%.3f  y=%.3f  z=%.3f",
                         i + 1, reading["x_mms"], reading["y_mms"], reading["z_mms"])
        except Exception as exc:
            logger.warning("  sample %02d failed: %s", i + 1, exc)
        if i < num_samples - 1:
            time.sleep(delay)

    if not readings:
        logger.error("Calibration failed – no successful samples.")
        return _CONFIG["baseline"]

    _CONFIG["baseline"]["x"] = sum(r["x_mms"] for r in readings) / len(readings)
    _CONFIG["baseline"]["y"] = sum(r["y_mms"] for r in readings) / len(readings)
    _CONFIG["baseline"]["z"] = sum(r["z_mms"] for r in readings) / len(readings)
    _CONFIG["calibrated"] = True

    logger.info(
        "Baseline calibrated from %d samples → x=%.3f  y=%.3f  z=%.3f mm/s",
        len(readings),
        _CONFIG["baseline"]["x"],
        _CONFIG["baseline"]["y"],
        _CONFIG["baseline"]["z"],
    )
    return dict(_CONFIG["baseline"])


def set_baseline(x: float = 0.0, y: float = 0.0, z: float = 0.0) -> None:
    """
    Manually set a known baseline (mm/s) instead of auto-calibrating.
    Useful when you already know the gravity offset for a fixed mounting.

    Example – z-axis vertical, at rest z ≈ 4.0 mm/s:
        set_baseline(x=0.0, y=0.0, z=4.0)
    """
    _CONFIG["baseline"]["x"] = float(x)
    _CONFIG["baseline"]["y"] = float(y)
    _CONFIG["baseline"]["z"] = float(z)
    _CONFIG["calibrated"] = True
    logger.info("Baseline set manually → x=%.3f  y=%.3f  z=%.3f mm/s", x, y, z)


def reset_baseline() -> None:
    """Clear the baseline so raw values are used (no offset correction)."""
    _CONFIG["baseline"] = {"x": 0.0, "y": 0.0, "z": 0.0}
    _CONFIG["calibrated"] = False
    logger.info("Baseline reset to zero (no offset correction).")


# ── Internal helpers ──────────────────────────────────────────────────────────

def _safe_float(value: Any, default: float = 0.0) -> float:
    """Convert value to float, returning default on failure."""
    try:
        return float(value) if value is not None else default
    except (TypeError, ValueError):
        return default


def _apply_offset(x: float, y: float, z: float) -> tuple:
    """
    Subtract the resting baseline from each axis.

    If not yet calibrated, values are returned unchanged so the module is
    safe to use out-of-the-box – it will just show the raw (possibly
    gravity-biased) reading until calibrate_baseline() is called.
    """
    if not _CONFIG["calibrated"]:
        return x, y, z
    bx = _CONFIG["baseline"]["x"]
    by = _CONFIG["baseline"]["y"]
    bz = _CONFIG["baseline"]["z"]
    return x - bx, y - by, z - bz


# ── Response parser ───────────────────────────────────────────────────────────

def _parse_rdl_response(raw: dict, apply_baseline: bool = True) -> Dict[str, Any]:
    """
    Normalise the Flask vibration_flask_server.py /api/latest JSON payload
    into a flat dict that the dashboard understands.

    Supports two payload formats:

    ── Format A  (vibration_flask_server.py  /api/latest) ───────────────────
    {
        "latest": {
            "x": 2.5,          # mm/s (already scaled)
            "y": 3.1,
            "z": 1.8,
            "timestamp": "2026-03-12T09:00:00.123",
            "sensor_status": "ACTIVE"
        },
        "stats": {
            "total_readings": 1234,
            "peak_x": 5.2,
            "peak_y": 4.1,
            "peak_z": 3.0,
            "avg_velocity_mms": 3.2,
            "dominant_freq_hz": 25.0,
            "health_status": "NORMAL"
        },
        "alarm": false
    }

    ── Format B  (legacy RDL850 POST envelope / old app.py) ─────────────────
    {
        "vibration": {
            "RDL850": "F",
            "Freq": "2.70",
            "Vel":  "5.83",
            "vAvg": "11.68",
            "xRaw": 1921, "yRaw": 1925, "zRaw": 2294,
            "timestamp": "2026-03-10T12:00:00.000"
        }
    }
    """

    # ── Format A: vibration_flask_server.py /api/latest ──────────────────────
    if "latest" in raw:
        latest = raw["latest"]
        stats  = raw.get("stats", {})

        x_mms = _safe_float(latest.get("x"))
        y_mms = _safe_float(latest.get("y"))
        z_mms = _safe_float(latest.get("z"))

        # ── Apply gravity / zero-offset correction ────────────────────────────
        if apply_baseline:
            x_mms, y_mms, z_mms = _apply_offset(x_mms, y_mms, z_mms)

        # Vector magnitude (peak resultant velocity)
        velocity = math.sqrt(x_mms**2 + y_mms**2 + z_mms**2)

        # RMS ≈ peak / √2  (sinusoidal approximation)
        rms = velocity / math.sqrt(2) if velocity > 0 else 0.0

        # Dominant frequency (if provided by stats)
        frequency = _safe_float(stats.get("dominant_freq_hz"), 0.0)

        # Derived kinematic quantities (require frequency)
        accel_g = (
            2 * math.pi * frequency * velocity / 1000.0 / 9810.0
            if frequency > 0 else 0.0
        )
        disp_um = (
            velocity / (2 * math.pi * frequency) * 1000.0
            if frequency > 0 else 0.0
        )

        health    = stats.get("health_status", "UNKNOWN")
        sensor_ts = latest.get("timestamp")

        return {
            "velocity_mms":     round(velocity, 3),
            "avg_velocity_mms": round(_safe_float(stats.get("avg_velocity_mms"), velocity), 3),
            "rms_mms":          round(rms, 3),
            "acceleration_g":   round(accel_g, 4),
            "displacement_um":  round(disp_um, 2),
            "dominant_freq_hz": round(frequency, 2),
            # Per-axis (corrected mm/s)
            "x_mms":  round(x_mms, 3),
            "y_mms":  round(y_mms, 3),
            "z_mms":  round(z_mms, 3),
            "x_raw":  0,
            "y_raw":  0,
            "z_raw":  0,
            # Peaks / health from stats
            "peak_x":         round(_safe_float(stats.get("peak_x")), 3),
            "peak_y":         round(_safe_float(stats.get("peak_y")), 3),
            "peak_z":         round(_safe_float(stats.get("peak_z")), 3),
            "health_status":  health,
            "alarm_active":   bool(raw.get("alarm", False)),
            "total_readings": int(stats.get("total_readings", 0)),
            # Metadata
            "sensor_id": "RDL850",
            "sensor_ts": sensor_ts,
            "timestamp": time.time(),
            # Calibration state
            "baseline_applied": apply_baseline and _CONFIG["calibrated"],
            "baseline": dict(_CONFIG["baseline"]) if _CONFIG["calibrated"] else None,
        }

    # ── Format B: Legacy RDL850 POST envelope (Freq / Vel / vAvg / xRaw …) ───
    if "vibration" in raw:
        vib = raw["vibration"]
    else:
        vib = raw   # plain flat dict – best-effort

    def _fv(key: str, default: float = 0.0) -> float:
        return _safe_float(vib.get(key), default)

    x_raw = _fv("xRaw", 2048)
    y_raw = _fv("yRaw", 2048)
    z_raw = _fv("zRaw", 2048)

    # ADC → mm/s: midpoint 2048, scale factor 0.01 mm/s per ADC count
    x_mms = (x_raw - 2048) * 0.01
    y_mms = (y_raw - 2048) * 0.01
    z_mms = (z_raw - 2048) * 0.01

    # ── Apply gravity / zero-offset correction ────────────────────────────────
    if apply_baseline:
        x_mms, y_mms, z_mms = _apply_offset(x_mms, y_mms, z_mms)

    velocity  = _fv("Vel",  0.0)
    avg_vel   = _fv("vAvg", 0.0)
    frequency = _fv("Freq", 0.0)

    # If Vel is 0 (not in payload), derive from axes
    if velocity == 0.0:
        velocity = math.sqrt(x_mms**2 + y_mms**2 + z_mms**2)

    rms    = velocity / math.sqrt(2) if velocity > 0 else 0.0
    g      = 9810.0
    accel_g = (
        2 * math.pi * frequency * velocity / 1000.0 / g
        if frequency > 0 else 0.0
    )
    disp_um = (
        velocity / (2 * math.pi * frequency) * 1000.0
        if frequency > 0 else 0.0
    )

    return {
        "velocity_mms":     round(velocity, 3),
        "avg_velocity_mms": round(avg_vel, 3),
        "rms_mms":          round(rms, 3),
        "acceleration_g":   round(accel_g, 4),
        "displacement_um":  round(disp_um, 2),
        "dominant_freq_hz": round(frequency, 2),
        "x_mms":  round(x_mms, 3),
        "y_mms":  round(y_mms, 3),
        "z_mms":  round(z_mms, 3),
        "x_raw":  int(x_raw),
        "y_raw":  int(y_raw),
        "z_raw":  int(z_raw),
        "peak_x": 0.0,
        "peak_y": 0.0,
        "peak_z": 0.0,
        "health_status":  "UNKNOWN",
        "alarm_active":   False,
        "total_readings": 0,
        "sensor_id": str(vib.get("RDL850", "RDL850")),
        "sensor_ts": vib.get("timestamp"),
        "timestamp": time.time(),
        # Calibration state
        "baseline_applied": apply_baseline and _CONFIG["calibrated"],
        "baseline": dict(_CONFIG["baseline"]) if _CONFIG["calibrated"] else None,
    }


# ── Public fetch API ──────────────────────────────────────────────────────────

def fetch_latest(_apply_baseline: bool = True) -> Dict[str, Any]:
    """
    Fetch the latest vibration reading from the Flask receiver.

    Parameters
    ----------
    _apply_baseline : Internal flag used by calibrate_baseline() to fetch
                      raw (uncorrected) values. End users should not set this.

    Returns
    -------
    dict with keys:
        velocity_mms, avg_velocity_mms, rms_mms,
        acceleration_g, displacement_um, dominant_freq_hz,
        x_mms, y_mms, z_mms,
        x_raw, y_raw, z_raw,
        peak_x, peak_y, peak_z,
        health_status, alarm_active, total_readings,
        sensor_id, sensor_ts, timestamp,
        baseline_applied, baseline

    Raises
    ------
    ImportError                           if 'requests' is not installed.
    requests.exceptions.RequestException  on network / HTTP error.
    ValueError                            if response cannot be parsed.
    """
    try:
        import requests
    except ImportError:
        raise ImportError("'requests' not installed. Run:  pip install requests")

    url  = _CONFIG["url"]
    resp = requests.get(url, timeout=_CONFIG["timeout"])
    resp.raise_for_status()

    raw = resp.json()
    if not isinstance(raw, dict):
        raise ValueError(f"Unexpected response type from {url}: {type(raw)}")

    return _parse_rdl_response(raw, apply_baseline=_apply_baseline)