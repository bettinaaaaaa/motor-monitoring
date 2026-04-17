"""
=============================================================================
tacho_flask_server.py  –  HTC TM-702 Tachometer HTTP Bridge
=============================================================================
Run this ON THE RASPBERRY PI where the tachometer is physically connected.

    python tacho_flask_server.py

The Windows dashboard then polls:
    GET  http://<PI_IP>:5001/api/latest

HOW TO FIND YOUR PI IP:
    Run on the Pi:  hostname -I
    Example:        192.168.137.100

START ON BOOT (optional):
    Add to /etc/rc.local:
        /usr/bin/python3 /home/pi/Motor/tacho_flask_server.py &
=============================================================================
"""

import logging
import struct
import threading
import time
from datetime import datetime

from flask import Flask, jsonify

# =============================================================================
# CONFIGURATION – edit these to match your Pi's serial port
# =============================================================================
SERIAL_PORT  = "/dev/ttyUSB0"   # change to /dev/ttyUSB1 etc. if needed
BAUDRATE     = 9600
TIMEOUT_SEC  = 2
HOST         = "0.0.0.0"
PORT         = 5001              # different from vibration Flask (5000)
READ_INTERVAL_SEC = 0.5          # how often to read from serial (seconds)

# =============================================================================
# LOGGING
# =============================================================================
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
)
logger = logging.getLogger("tacho_server")

# =============================================================================
# THREAD-SAFE STATE
# =============================================================================
_lock = threading.Lock()
_latest = {
    "rpm":        0.0,
    "timestamp":  None,
    "status":     "WAITING",    # WAITING | ACTIVE | ERROR
    "error":      None,
}
_stats = {
    "total_readings": 0,
    "peak_rpm":       0.0,
    "start_time":     datetime.now().isoformat(),
}


def _update(rpm: float) -> None:
    with _lock:
        _latest["rpm"]       = rpm
        _latest["timestamp"] = datetime.now().isoformat()
        _latest["status"]    = "ACTIVE"
        _latest["error"]     = None
        _stats["total_readings"] += 1
        _stats["peak_rpm"] = max(_stats["peak_rpm"], rpm)


def _set_error(msg: str) -> None:
    with _lock:
        _latest["status"] = "ERROR"
        _latest["error"]  = msg


def _snapshot():
    with _lock:
        return _latest.copy(), _stats.copy()


# =============================================================================
# SERIAL READER (background thread)
# =============================================================================

def _parse_packet(raw: bytes):
    """
    HTC TM-702: 23-byte binary frame.
    Bytes 5-6: RPM as 16-bit little-endian unsigned int, divide by 100.
    Confirmed from live data: raw [142, 203] = 52110 / 100 = 521.1 RPM
    """
    if raw is None or len(raw) < 7:
        return None
    try:
        rpm_raw = struct.unpack("<H", raw[5:7])[0]
        rpm = rpm_raw / 100.0
        if 0.0 <= rpm <= 6600.0:
            return rpm
        return None
    except Exception:
        return None


def _serial_reader():
    """Continuously reads from serial port and updates the shared state."""
    import serial  # type: ignore

    conn = None
    while True:
        # ── Connect (or reconnect) ───────────────────────────────────────────
        if conn is None or not conn.is_open:
            try:
                logger.info("Connecting to %s @ %d baud…", SERIAL_PORT, BAUDRATE)
                conn = serial.Serial(
                    port=SERIAL_PORT, baudrate=BAUDRATE,
                    bytesize=8, parity="N", stopbits=1,
                    timeout=TIMEOUT_SEC,
                )
                logger.info("Connected to HTC TM-702 on %s", SERIAL_PORT)
                _latest["status"] = "ACTIVE"
            except Exception as e:
                _set_error(str(e))
                logger.error("Serial connect failed: %s — retrying in 5s", e)
                time.sleep(5)
                continue

        # ── Read a packet ────────────────────────────────────────────────────
        try:
            if conn.in_waiting >= 23:
                raw = conn.read(23)
                rpm = _parse_packet(raw)
                if rpm is not None:
                    _update(rpm)
                    logger.debug("RPM: %.1f", rpm)
            else:
                time.sleep(READ_INTERVAL_SEC)
        except Exception as e:
            _set_error(str(e))
            logger.warning("Serial read error: %s — reconnecting", e)
            try:
                conn.close()
            except Exception:
                pass
            conn = None
            time.sleep(2)


# =============================================================================
# FLASK API
# =============================================================================
app = Flask(__name__)


@app.route("/")
def index():
    latest, stats = _snapshot()
    return jsonify({
        "service":  "TVS Next Tachometer Bridge",
        "status":   "running",
        "sensor":   latest["status"],
        "rpm":      latest["rpm"],
        "readings": stats["total_readings"],
        "endpoints": {
            "GET latest": "/api/latest",
            "GET health": "/health",
        }
    })


@app.route("/api/latest")
def get_latest():
    """
    Dashboard polls this endpoint.

    Returns:
    {
        "rpm":       1450.0,
        "timestamp": "2026-03-12T08:34:22.123456",
        "status":    "ACTIVE",
        "error":     null
    }
    """
    latest, stats = _snapshot()
    return jsonify({
        "rpm":        latest["rpm"],
        "timestamp":  latest["timestamp"],
        "status":     latest["status"],
        "error":      latest["error"],
        "peak_rpm":   stats["peak_rpm"],
        "readings":   stats["total_readings"],
    })


@app.route("/health")
def health():
    latest, stats = _snapshot()
    return jsonify({
        "status":         "HEALTHY",
        "sensor_status":  latest["status"],
        "rpm":            latest["rpm"],
        "peak_rpm":       stats["peak_rpm"],
        "total_readings": stats["total_readings"],
        "uptime_since":   stats["start_time"],
    })


@app.route("/api/reset-peak", methods=["POST"])
def reset_peak():
    with _lock:
        _stats["peak_rpm"] = 0.0
    return jsonify({"status": "OK", "message": "Peak RPM reset"})


# =============================================================================
# STARTUP BANNER
# =============================================================================

def _print_banner():
    import socket
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        local_ip = s.getsockname()[0]
        s.close()
    except Exception:
        local_ip = "<run: hostname -I>"

    print()
    print("=" * 56)
    print("  TVS Next – HTC TM-702 Tachometer Bridge")
    print("=" * 56)
    print(f"  Serial port   : {SERIAL_PORT}  @{BAUDRATE} baud")
    print(f"  Listening on  : http://0.0.0.0:{PORT}")
    print()
    print("  >> Windows dashboard polls:")
    print(f"     http://{local_ip}:{PORT}/api/latest")
    print()
    print("  >> Set this URL in Windows config.yaml:")
    print(f"     tachometer:")
    print(f"       url: \"http://{local_ip}:{PORT}/api/latest\"")
    print("=" * 56)
    print("  Waiting for tachometer data…  (CTRL+C to stop)")
    print()


# =============================================================================
# MAIN
# =============================================================================

if __name__ == "__main__":
    _print_banner()

    # Start serial reader thread
    t = threading.Thread(target=_serial_reader, name="tacho-reader", daemon=True)
    t.start()

    try:
        app.run(host=HOST, port=PORT, debug=False, threaded=True)
    except KeyboardInterrupt:
        print("\n[*] Tachometer bridge stopped.")