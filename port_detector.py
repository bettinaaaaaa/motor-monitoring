"""
=============================================================================
port_detector.py  –  Dynamic USB/Serial port auto-detection utility
=============================================================================
Solves the problem of COM ports changing each time a device is re-plugged
(COM0→COM1→COM3, etc.).

Detection priority (greatest to least reliable):
  1. VID:PID match  (USB Vendor ID + Product ID — unique per chip brand/model)
  2. Description substring match  (e.g. "CH340", "RS485", "USB Serial")
  3. Hardware-ID (hwid) substring match  (fallback for unusual devices)
  4. Exact port name from config  (last resort, original behaviour)

Usage:
    from port_detector import find_port, list_all_ports

    port = find_port(
        vid=0x1A86, pid=0x7523,          # match by VID:PID
        description_contains="CH340",    # OR by description
        fallback_port="COM7",            # use this if nothing matches
        label="HTC TM-702",             # shown in log messages
    )
=============================================================================
"""

import logging
from typing import Optional

logger = logging.getLogger(__name__)


def list_all_ports() -> list:
    """
    Return a list of dicts describing every currently connected serial port.
    Each dict has: port, description, vid, pid, hwid, serial_number
    """
    try:
        import serial.tools.list_ports
    except ImportError:
        raise ImportError("pyserial not installed.  Run: pip install pyserial")

    results = []
    for p in serial.tools.list_ports.comports():
        results.append({
            "port":          p.device,
            "description":   p.description or "",
            "vid":           p.vid,           # int or None
            "pid":           p.pid,           # int or None
            "hwid":          p.hwid or "",
            "serial_number": p.serial_number or "",
            "manufacturer":  p.manufacturer or "",
        })
    return sorted(results, key=lambda x: x["port"])


def print_all_ports() -> None:
    """Pretty-print all detected serial ports to stdout (handy for diagnostics)."""
    ports = list_all_ports()
    if not ports:
        print("  [port_detector] No serial ports found.")
        return

    print(f"\n  {'PORT':<10}  {'VID:PID':<14}  DESCRIPTION")
    print(f"  {'-'*10}  {'-'*14}  {'-'*40}")
    for p in ports:
        vid_pid = (f"{hex(p['vid'])}:{hex(p['pid'])}"
                   if p['vid'] and p['pid'] else "none")
        print(f"  {p['port']:<10}  {vid_pid:<14}  {p['description']}")
        if p['hwid']:
            print(f"  {'':10}  {'hwid:':<14}  {p['hwid']}")
    print()


def find_port(
    vid:                  Optional[int] = None,
    pid:                  Optional[int] = None,
    description_contains: Optional[str] = None,
    hwid_contains:        Optional[str] = None,
    serial_number:        Optional[str] = None,
    fallback_port:        Optional[str] = None,
    label:                str = "device",
    require_match:        bool = False,
) -> str:
    """
    Find the serial port for a device using the best available identifier.

    Parameters
    ----------
    vid : int, optional
        USB Vendor ID (e.g. 0x1A86 for WCH CH340).
    pid : int, optional
        USB Product ID (e.g. 0x7523 for CH340G).
    description_contains : str, optional
        Substring to search for in the port's description (case-insensitive).
    hwid_contains : str, optional
        Substring to search for in the hardware-ID string (case-insensitive).
    serial_number : str, optional
        Exact USB serial number string.
    fallback_port : str, optional
        Port name (e.g. "COM3") to return if no match is found.
    label : str
        Human-readable name used in log messages.
    require_match : bool
        If True and nothing matches, raise RuntimeError instead of falling back.

    Returns
    -------
    str
        The device path, e.g. "COM3" or "/dev/ttyUSB0".

    Raises
    ------
    RuntimeError
        If require_match=True and no port is matched.
    """
    ports = list_all_ports()

    if not ports:
        logger.warning("[%s] No serial ports found on this system.", label)
        if fallback_port:
            logger.warning("[%s] Using fallback: %s", label, fallback_port)
            return fallback_port
        if require_match:
            raise RuntimeError(f"[{label}] No serial ports at all and no fallback set.")
        return ""

    # ── Priority 1: VID + PID (most reliable) ────────────────────────────────
    if vid is not None and pid is not None:
        for p in ports:
            if p["vid"] == vid and p["pid"] == pid:
                logger.info("[%s] Matched by VID:PID %s:%s → %s  (%s)",
                            label, hex(vid), hex(pid), p["port"], p["description"])
                return p["port"]
        logger.debug("[%s] VID:PID %s:%s not found.", label, hex(vid), hex(pid))

    # ── Priority 2: VID only (e.g. FTDI adapter family) ─────────────────────
    elif vid is not None:
        for p in ports:
            if p["vid"] == vid:
                logger.info("[%s] Matched by VID %s → %s  (%s)",
                            label, hex(vid), p["port"], p["description"])
                return p["port"]

    # ── Priority 3: Description substring ────────────────────────────────────
    if description_contains:
        needle = description_contains.lower()
        for p in ports:
            if needle in p["description"].lower():
                logger.info("[%s] Matched by description '%s' → %s  (%s)",
                            label, description_contains, p["port"], p["description"])
                return p["port"]
        logger.debug("[%s] Description '%s' not found.", label, description_contains)

    # ── Priority 4: HWID substring ────────────────────────────────────────────
    if hwid_contains:
        needle = hwid_contains.lower()
        for p in ports:
            if needle in p["hwid"].lower():
                logger.info("[%s] Matched by HWID '%s' → %s",
                            label, hwid_contains, p["port"])
                return p["port"]

    # ── Priority 5: Exact serial number ───────────────────────────────────────
    if serial_number:
        for p in ports:
            if p["serial_number"] == serial_number:
                logger.info("[%s] Matched by serial number → %s", label, p["port"])
                return p["port"]

    # ── Priority 6: Fallback port name ───────────────────────────────────────
    if fallback_port:
        # Check if the fallback port actually exists in the OS list
        exists = any(p["port"] == fallback_port for p in ports)
        if exists:
            logger.warning("[%s] No smart match; using configured port %s.",
                           label, fallback_port)
        else:
            logger.warning("[%s] No smart match and fallback port %s is NOT present. "
                           "Check connections.", label, fallback_port)
        return fallback_port

    if require_match:
        available = [p["port"] for p in ports]
        raise RuntimeError(
            f"[{label}] Could not auto-detect port. "
            f"Available ports: {available}"
        )

    logger.error("[%s] Could not detect port. No fallback configured.", label)
    return ""


# =============================================================================
# Known USB chip identifiers (common in industrial USB-serial adapters)
# =============================================================================

# WCH CH340 / CH341  (used in HTC TM-702 USB-SERIAL module)
VID_WCH_CH340  = 0x1A86
PID_CH340G     = 0x7523
PID_CH340C     = 0x7522
PID_CH341      = 0x5523

# FTDI FT232 / FT485  (common in RS485 USB adapters)
VID_FTDI       = 0x0403
PID_FT232R     = 0x6001
PID_FT232H     = 0x6014

# Prolific PL2303  (another common USB-serial chip)
VID_PROLIFIC   = 0x067B
PID_PL2303     = 0x2303

# Silicon Labs CP210x  (used in many RS485 converters)
VID_SILABS     = 0x10C4
PID_CP2102     = 0xEA60
PID_CP2104     = 0xEA60    # same PID, different silicon

# WCH CH9102 / CH9103
PID_CH9102     = 0x55D4


# =============================================================================
# Convenience functions for the two specific devices in this project
# =============================================================================

def find_em2m_port(fallback: str = "COM3") -> str:
    """
    Auto-detect the RS485-to-USB adapter connected to the Selec EM2M.
    Tries: FTDI → CP210x → Prolific → description keyword → fallback.
    """
    # Try the most common RS485 adapter chips in order
    for vid, pid in [
        (VID_FTDI,     PID_FT232R),
        (VID_FTDI,     PID_FT232H),
        (VID_SILABS,   PID_CP2102),
        (VID_PROLIFIC, PID_PL2303),
        (VID_WCH_CH340, PID_CH340G),   # some cheap RS485 dongles use CH340
        (VID_WCH_CH340, PID_CH340C),
    ]:
        ports = list_all_ports()
        for p in ports:
            if p["vid"] == vid and p["pid"] == pid:
                logger.info("[EM2M] Detected RS485 adapter (%s:%s) → %s",
                            hex(vid), hex(pid), p["port"])
                return p["port"]

    # Fall back to description keyword
    port = find_port(
        description_contains="485",
        hwid_contains="485",
        fallback_port=fallback,
        label="EM2M RS485",
    )
    return port or fallback


def find_tacho_port(fallback: str = "COM7") -> str:
    """
    Auto-detect the HTC TM-702 tachometer (CH340 USB-SERIAL chip).
    """
    # HTC TM-702 uses the CH340G chip
    port = find_port(
        vid=VID_WCH_CH340,
        pid=PID_CH340G,
        description_contains="CH340",
        fallback_port=fallback,
        label="HTC TM-702",
    )
    return port or fallback


# =============================================================================
# CLI diagnostic mode:   python port_detector.py
# =============================================================================
if __name__ == "__main__":
    import sys
    logging.basicConfig(level=logging.DEBUG,
                        format="%(levelname)s  %(message)s")

    print("\n" + "=" * 60)
    print("  TVS Next – Serial Port Detector")
    print("=" * 60)

    print_all_ports()

    print("  Auto-detection results:")
    em_port  = find_em2m_port(fallback="COM3")
    tac_port = find_tacho_port(fallback="COM7")

    print(f"\n  EM2M   (RS485):  {em_port  or 'NOT FOUND'}")
    print(f"  TM-702 (USB):    {tac_port or 'NOT FOUND'}")
    print()

    # If two devices resolve to the same port, warn the user
    if em_port and tac_port and em_port == tac_port:
        print("  ⚠️  WARNING: Both devices resolved to the same port!")
        print("     Connect devices one at a time and note each port,")
        print("     then set description_em2m / description_tacho in config.yaml.")
    else:
        print("  ✅  Ports look distinct – you're good to go.")

    print()
    print("  Paste these values into config.yaml:")
    print(f"    energy_meter → port: \"{em_port}\"")
    print(f"    tachometer  → port: \"{tac_port}\"")
    print()
    input("  Press Enter to exit...")
