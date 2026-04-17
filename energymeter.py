"""
=============================================================================
energymeter.py  –  Selec EM2M standalone test / diagnostic script
=============================================================================
This is a STANDALONE terminal tool to verify and test the Selec EM2M energy
meter BEFORE running the full dashboard.

• Reads config.yaml for port settings (same file the dashboard uses)
• Uses port_detector.py to auto-find the RS485 adapter (same logic as dashboard)
• Falls back to manual override at the bottom of this file if needed

Usage:
    python energymeter.py
    python energymeter.py --port COM5          (manual port override)
    python energymeter.py --config config.yaml (custom config file)
=============================================================================
"""

import argparse
import struct
import sys
import time
from pathlib import Path

# ── CLI args ─────────────────────────────────────────────────────────────────
parser = argparse.ArgumentParser(description="EM2M diagnostic reader")
parser.add_argument("--port",     default=None,          help="Force a specific COM port")
parser.add_argument("--config",   default="config.yaml", help="Path to config.yaml")
parser.add_argument("--slave",    default=None, type=int, help="Modbus slave ID override")
parser.add_argument("--baudrate", default=None, type=int, help="Baudrate override")
parser.add_argument("--interval", default=2.0,  type=float, help="Seconds between reads")
args = parser.parse_args()

# ── Load config.yaml (same as dashboard) ─────────────────────────────────────
cfg_em2m = {
    "port":                 "COM3",
    "baudrate":             9600,
    "parity":               "N",
    "stopbits":             1,
    "bytesize":             8,
    "slave_id":             1,
    "timeout_sec":          2,
    "vid":                  None,         # set in config.yaml
    "pid":                  None,
    "description_contains": "RS485",
}

cfg_path = Path(args.config)
if cfg_path.exists():
    try:
        import yaml
        with open(cfg_path, encoding="utf-8") as fh:
            full = yaml.safe_load(fh) or {}
        em_cfg = full.get("energy_meter", {})
        cfg_em2m.update({k: v for k, v in em_cfg.items() if v is not None})
        print(f"✅ Loaded config from  {cfg_path}")
    except Exception as e:
        print(f"⚠️  Could not load {cfg_path}: {e}  (using defaults)")
else:
    print(f"⚠️  {cfg_path} not found – using built-in defaults")

# Allow CLI overrides on top of config
if args.port:
    cfg_em2m["port"] = args.port
if args.slave:
    cfg_em2m["slave_id"] = args.slave
if args.baudrate:
    cfg_em2m["baudrate"] = args.baudrate

SLAVE_ID = cfg_em2m["slave_id"]

# ── Auto-detect the RS485 port ────────────────────────────────────────────────
print()
print("🔍 Scanning for RS485 USB adapter…")

try:
    from port_detector import find_port, print_all_ports

    # Show all connected ports for reference
    print_all_ports()

    detected_port = find_port(
        vid=cfg_em2m.get("vid"),
        pid=cfg_em2m.get("pid"),
        description_contains=cfg_em2m.get("description_contains"),
        fallback_port=cfg_em2m["port"],
        label="EM2M RS485",
    )
except Exception as exc:
    print(f"⚠️  port_detector not available ({exc}) – using config port")
    detected_port = cfg_em2m["port"]

PORT = detected_port or cfg_em2m["port"]
print(f"📡 Using port:  {PORT}  (slave ID: {SLAVE_ID}, baud: {cfg_em2m['baudrate']})")

# ── Register map (Input Registers, 32-bit IEEE-754 float, big-endian words) ──
REGISTERS = {
    "Voltage L1   (V)":    19,
    "Voltage L2   (V)":    21,
    "Voltage L3   (V)":    23,
    "Current L1   (A)":    25,
    "Current L2   (A)":    27,
    "Current L3   (A)":    29,
    "Active Power (kW)":   53,
    "Power Factor":        61,
    "Frequency    (Hz)":   65,
    "Total Energy (kWh)":  71,
}

# ── Connect ───────────────────────────────────────────────────────────────────
print()
print(f"⚡ Connecting to Selec EM2M on {PORT}…")

try:
    from pymodbus.client import ModbusSerialClient
except ImportError:
    print("❌ pymodbus not installed.  Run:  pip install pymodbus")
    sys.exit(1)

client = ModbusSerialClient(
    port=PORT,
    baudrate=cfg_em2m["baudrate"],
    parity=cfg_em2m.get("parity", "N"),
    stopbits=cfg_em2m.get("stopbits", 1),
    bytesize=cfg_em2m.get("bytesize", 8),
    timeout=cfg_em2m.get("timeout_sec", 2),
)

if not client.connect():
    print(f"❌ Failed to connect on {PORT}")
    print()
    print("   Troubleshooting:")
    print("   1. Run  python port_detector.py  to see all available ports")
    print("   2. Verify RS485 wiring: A(+) to A(+), B(−) to B(−)")
    print("   3. Confirm EM2M slave ID and baudrate match config.yaml")
    print("   4. Try:  python energymeter.py --port COM5  (substitute correct port)")
    sys.exit(1)

print(f"✅ Connected!  Reading every {args.interval}s  (Ctrl-C to stop)\n")

# ── Decode helpers ────────────────────────────────────────────────────────────

def decode_float(registers) -> float | None:
    """Try both register word orders; return first plausible float."""
    if not registers or len(registers) < 2:
        return None
    r0, r1 = registers[0], registers[1]
    for hi, lo in [(r0, r1), (r1, r0)]:
        try:
            v = struct.unpack(">f", struct.pack(">HH", hi, lo))[0]
            if not (v != v) and 0 <= abs(v) < 1_000_000:
                return round(v, 3)
        except Exception:
            pass
    return None


def read_float(address: int) -> float | None:
    result = client.read_input_registers(
        address=address, count=2, slave=SLAVE_ID
    )
    if hasattr(result, "isError") and result.isError():
        return None
    return decode_float(result.registers)


# ── Main read loop ────────────────────────────────────────────────────────────
try:
    read_count = 0
    while True:
        read_count += 1
        timestamp = time.strftime("%H:%M:%S")
        print(f"  ─── Reading #{read_count}  [{timestamp}] ───────────────")
        all_none = True

        for label, addr in REGISTERS.items():
            val = read_float(addr)
            if val is not None:
                all_none = False
            disp = f"{val:>12.3f}" if val is not None else "       N/A  "
            flag = ""
            # Add visual flags for out-of-range values
            if "Voltage" in label and val is not None:
                if val < 200 or val > 260:
                    flag = " ⚠️"
            if "Frequency" in label and val is not None:
                if abs(val - 50.0) > 1.0:
                    flag = " ⚠️"
            print(f"  {label:<22}  {disp}{flag}")

        if all_none:
            print("  ⚠️  All registers returned None – check wiring / slave ID")

        print()
        time.sleep(args.interval)

except KeyboardInterrupt:
    print("\n🛑 Stopped by user.")
finally:
    client.close()
    print("🔌 Connection closed.")