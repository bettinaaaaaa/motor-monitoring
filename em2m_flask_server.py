"""
=============================================================================
em2m_flask_server.py  –  Selec EM2M-1P-C-100A  HTTP Bridge
=============================================================================
Run this ON THE RASPBERRY PI where the RS485 adapter is connected.

    python3 em2m_flask_server.py

Windows dashboard then polls:
    GET  http://<PI_IP>:5002/api/latest

HOW TO FIND YOUR PI IP:
    Run on the Pi:  hostname -I

START ON BOOT (optional):
    Add to /etc/rc.local before exit 0:
        /usr/bin/python3 /home/pi/Motor/em2m_flask_server.py &

Register map (Float Swapped, FC=04 input registers):
  Address = Selec register - 30000

  30000 → 0   Total Active Energy     kWh
  30002 → 2   Import Active Energy    kWh
  30004 → 4   Export Active Energy    kWh
  30006 → 6   Total Reactive Energy   kVArh
  30014 → 14  Active Power            kW
  30016 → 16  Reactive Power          kVAr
  30018 → 18  Apparent Power          kVA
  30020 → 20  Voltage L-N             V
  30022 → 22  Current                 A
  30024 → 24  Power Factor
  30026 → 26  Frequency               Hz
  30028 → 28  Max Demand Active       kW
  30030 → 30  Max Demand Reactive     kVAr
  30032 → 32  Max Demand Apparent     kVA
=============================================================================
"""

import logging
import struct
import threading
import time
from datetime import datetime

from flask import Flask, jsonify

# =============================================================================
# CONFIGURATION
# =============================================================================
SERIAL_PORT      = "/dev/ttyUSB1"   # change to /dev/ttyUSB0 if tacho is on USB1
BAUDRATE         = 9600
PARITY           = "N"
STOPBITS         = 1
BYTESIZE         = 8
SLAVE_ID         = 1
TIMEOUT_SEC      = 2
READ_INTERVAL_SEC = 1.0             # how often to poll the meter

HOST             = "0.0.0.0"
PORT             = 5002             # tacho=5001, vibration=5000, energy=5002

# =============================================================================
# LOGGING
# =============================================================================
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
)
logger = logging.getLogger("em2m_server")

# =============================================================================
# REGISTER MAP
# =============================================================================
_REGISTERS = {
    "total_active_energy_kwh":     0,
    "import_active_energy_kwh":    2,
    "export_active_energy_kwh":    4,
    "total_reactive_energy_kvarh": 6,
    "active_power_kw":             14,
    "reactive_power_kvar":         16,
    "apparent_power_kva":          18,
    "voltage_ln":                  20,
    "current_a":                   22,
    "power_factor":                24,
    "frequency_hz":                26,
    "max_demand_active_kw":        28,
    "max_demand_reactive_kvar":    30,
    "max_demand_apparent_kva":     32,
}

# =============================================================================
# THREAD-SAFE STATE
# =============================================================================
_lock = threading.Lock()
_latest = {
    "status":    "WAITING",
    "error":     None,
    "timestamp": None,
    **{k: None for k in _REGISTERS},
}
_stats = {
    "total_readings": 0,
    "start_time":     datetime.now().isoformat(),
}


def _update(data: dict) -> None:
    with _lock:
        _latest.update(data)
        _latest["status"]    = "ACTIVE"
        _latest["error"]     = None
        _latest["timestamp"] = datetime.now().isoformat()
        _stats["total_readings"] += 1


def _set_error(msg: str) -> None:
    with _lock:
        _latest["status"] = "ERROR"
        _latest["error"]  = msg


def _snapshot():
    with _lock:
        return _latest.copy(), _stats.copy()


# =============================================================================
# MODBUS HELPERS
# =============================================================================

def _decode_float_swapped(registers) -> float | None:
    """
    Selec EM2M Float (Swapped):
      registers[0] = LOW word, registers[1] = HIGH word
    """
    if registers is None or len(registers) < 2:
        return None
    try:
        raw = struct.pack(">HH", registers[1], registers[0])
        v = struct.unpack(">f", raw)[0]
        if v != v or abs(v) > 1_000_000:   # NaN or implausible
            return None
        return round(float(v), 4)
    except Exception:
        return None


def _read_all(client) -> dict:
    """Read all registers and return a dict of values."""
    data = {}
    for key, addr in _REGISTERS.items():
        try:
            result = client.read_input_registers(
                address=addr, count=2, slave=SLAVE_ID
            )
            if hasattr(result, "isError") and result.isError():
                data[key] = None
            else:
                data[key] = _decode_float_swapped(result.registers)
        except Exception as exc:
            logger.debug("Register read error [%s addr=%d]: %s", key, addr, exc)
            data[key] = None
    return data


# =============================================================================
# SERIAL READER THREAD
# =============================================================================

def _reader_thread():
    try:
        from pymodbus.client import ModbusSerialClient
    except ImportError:
        logger.error("pymodbus not installed. Run: pip3 install pymodbus")
        _set_error("pymodbus not installed")
        return

    client = None

    while True:
        # ── Connect / reconnect ───────────────────────────────────────────────
        if client is None or not client.is_socket_open():
            try:
                logger.info("Connecting to EM2M on %s @ %d baud…", SERIAL_PORT, BAUDRATE)
                client = ModbusSerialClient(
                    port=SERIAL_PORT, baudrate=BAUDRATE,
                    parity=PARITY, stopbits=STOPBITS,
                    bytesize=BYTESIZE, timeout=TIMEOUT_SEC,
                )
                if not client.connect():
                    raise ConnectionError(
                        f"Modbus connect failed on {SERIAL_PORT} — "
                        "check wiring, slave ID, and baud rate"
                    )
                logger.info("EM2M connected on %s", SERIAL_PORT)
                _latest["status"] = "ACTIVE"
            except Exception as e:
                _set_error(str(e))
                logger.error("EM2M connect failed: %s — retrying in 5s", e)
                time.sleep(5)
                client = None
                continue

        # ── Read all registers ────────────────────────────────────────────────
        try:
            data = _read_all(client)
            ok = sum(1 for v in data.values() if v is not None)
            if ok == 0:
                raise IOError(
                    "All register reads returned None — "
                    "check slave ID and RS485 wiring"
                )
            _update(data)
            logger.debug(
                "EM2M: V=%.1fV  I=%.2fA  P=%.3fkW  PF=%.3f  f=%.2fHz",
                data.get("voltage_ln") or 0,
                data.get("current_a") or 0,
                data.get("active_power_kw") or 0,
                data.get("power_factor") or 0,
                data.get("frequency_hz") or 0,
            )
        except Exception as e:
            _set_error(str(e))
            logger.warning("EM2M read error: %s — reconnecting", e)
            try:
                client.close()
            except Exception:
                pass
            client = None
            time.sleep(2)
            continue

        time.sleep(READ_INTERVAL_SEC)


# =============================================================================
# FLASK API
# =============================================================================
app = Flask(__name__)


@app.route("/")
def index():
    latest, stats = _snapshot()
    return jsonify({
        "service":  "TVS Next EM2M Energy Meter Bridge",
        "status":   "running",
        "sensor":   latest["status"],
        "readings": stats["total_readings"],
        "endpoints": {
            "GET latest": "/api/latest",
            "GET health": "/health",
        },
    })


@app.route("/api/latest")
def get_latest():
    """
    Dashboard polls this endpoint.

    Returns all EM2M parameters as a flat JSON object:
    {
        "voltage_ln": 231.4,
        "current_a": 12.3,
        "active_power_kw": 2.845,
        ...
        "status": "ACTIVE",
        "timestamp": "2026-03-17T10:00:00.123456"
    }
    """
    latest, stats = _snapshot()
    return jsonify({
        **{k: latest.get(k) for k in _REGISTERS},
        "status":    latest["status"],
        "error":     latest["error"],
        "timestamp": latest["timestamp"],
        "readings":  stats["total_readings"],
    })


@app.route("/health")
def health():
    latest, stats = _snapshot()
    return jsonify({
        "status":         "HEALTHY",
        "sensor_status":  latest["status"],
        "voltage_ln":     latest.get("voltage_ln"),
        "active_power_kw":latest.get("active_power_kw"),
        "total_readings": stats["total_readings"],
        "uptime_since":   stats["start_time"],
    })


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
    print("  TVS Next – Selec EM2M Energy Meter Bridge")
    print("=" * 56)
    print(f"  Serial port   : {SERIAL_PORT}  @ {BAUDRATE} baud  slave={SLAVE_ID}")
    print(f"  Listening on  : http://0.0.0.0:{PORT}")
    print()
    print("  >> Windows dashboard polls:")
    print(f"     http://{local_ip}:{PORT}/api/latest")
    print()
    print("  >> Add to config.yaml on Windows:")
    print(f"     energy_meter:")
    print(f"       url: \"http://{local_ip}:{PORT}/api/latest\"")
    print("=" * 56)
    print("  Waiting for EM2M data…  (CTRL+C to stop)")
    print()


# =============================================================================
# MAIN
# =============================================================================

if __name__ == "__main__":
    _print_banner()

    t = threading.Thread(target=_reader_thread, name="em2m-reader", daemon=True)
    t.start()

    try:
        app.run(host=HOST, port=PORT, debug=False, threaded=True)
    except KeyboardInterrupt:
        print("\n[*] EM2M bridge stopped.")
