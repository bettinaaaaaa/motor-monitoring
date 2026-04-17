"""
=============================================================================
htc_tm702_usb_reader.py  –  HTC TM-702 Tachometer HTTP fetcher
=============================================================================
ARCHITECTURE CHANGE:
    The tachometer is physically connected to a Raspberry Pi (or the same
    machine) running tacho_flask_server.py on port 5001.
    This module polls that Flask server's /api/latest endpoint instead of
    reading the serial port directly.

    This mirrors exactly how rdl_vibration_url_fetcher.py works for the
    vibration sensor.

tacho_flask_server.py  (runs on Pi / local machine):
    Serial /dev/ttyUSB0  →  parses 23-byte packets  →  serves /api/latest

This module (runs inside dashboard.py):
    GET http://<PI_IP>:5001/api/latest  →  returns { rpm, timestamp, ... }

Configure in config.yaml:
    tachometer:
        url: "http://192.168.137.100:5001/api/latest"   # Pi IP
        timeout_sec: 2

Or if tachometer server is on the same machine as the dashboard:
    tachometer:
        url: "http://127.0.0.1:5001/api/latest"
        timeout_sec: 2

Provides a single callable:   read_tachometer()
=============================================================================
"""

import time
import logging
from typing import Dict, Any

logger = logging.getLogger(__name__)

# ── Config (overridden by dashboard.py via configure() at startup) ────────────
_CONFIG = {
    "url":     "http://127.0.0.1:5001/api/latest",
    "timeout": 2,
}


def configure(
    # Serial-based keys – kept for API compatibility, silently ignored
    port: str = "COM7",
    baudrate: int = 9600,
    parity: str = "N",
    stopbits: int = 1,
    bytesize: int = 8,
    timeout: int = 2,
    vid=None,
    pid=None,
    description_contains=None,
    # HTTP keys – these are what actually matter now
    url: str = "http://127.0.0.1:5001/api/latest",
    timeout_sec: int = 2,
    **kwargs,
) -> None:
    """
    Configure the HTTP fetcher.  Called once from dashboard.py at startup.
    Serial-related keys are accepted but ignored so existing config.yaml
    and dashboard.py calls continue to work without changes.
    """
    _CONFIG["url"]     = url
    _CONFIG["timeout"] = int(timeout_sec or timeout)
    logger.info("TM-702 HTTP fetcher configured: url=%s timeout=%ds",
                _CONFIG["url"], _CONFIG["timeout"])


def read_tachometer() -> Dict[str, Any]:
    """
    Fetch the latest RPM reading from tacho_flask_server.py.

    Returns
    -------
    dict:
        {
            "rpm":       float,   # current RPM
            "peak_rpm":  float,   # peak RPM since server start
            "readings":  int,     # total packets received by server
            "status":    str,     # "ACTIVE" | "WAITING" | "ERROR"
            "timestamp": float,   # Unix epoch
        }

    Raises
    ------
    requests.exceptions.RequestException  – network / HTTP error
    ValueError                            – unexpected response format
    ImportError                           – requests not installed
    """
    try:
        import requests
    except ImportError:
        raise ImportError("requests not installed. Run: pip install requests")

    url  = _CONFIG["url"]
    resp = requests.get(url, timeout=_CONFIG["timeout"])
    resp.raise_for_status()

    raw = resp.json()
    if not isinstance(raw, dict):
        raise ValueError(
            f"Unexpected response type from tacho server: {type(raw)}"
        )

    try:
        rpm = float(raw.get("rpm", 0.0) or 0.0)
    except (TypeError, ValueError):
        rpm = 0.0

    if not (0.0 <= rpm <= 99999.0):
        raise ValueError(
            f"TM-702: RPM {rpm} out of range — "
            "check tacho_flask_server.py packet parsing"
        )

    try:
        peak = float(raw.get("peak_rpm", 0.0) or 0.0)
    except (TypeError, ValueError):
        peak = 0.0

    return {
        "rpm":       round(rpm, 1),
        "peak_rpm":  round(peak, 1),
        "readings":  int(raw.get("readings", 0)),
        "status":    raw.get("status", "UNKNOWN"),
        "timestamp": time.time(),
    }
