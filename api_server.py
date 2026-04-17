"""
=============================================================================
api_server.py  –  Motor Condition Monitoring  ·  FastAPI + SSE Backend
=============================================================================
Run:
    python api_server.py
    # or
    uvicorn api_server:app --host 0.0.0.0 --port 8080

Supports multiple motors:
  - Motor 1: Real sensor data  (EM2M, TM-702 Tachometer, RDL850)
  - Motors 2–5: Mock/simulated data  (clearly labelled throughout)

All data is stored in SQL database.  The engine is selected automatically:
  • If DATABASE_URL is set  → PostgreSQL  (Cloud SQL / production)
  • Otherwise               → SQLite      (local development)
Mock motors are pre-seeded with 2 months of historical data on first boot.

Endpoints:
    GET /               → serves static/index.html
    GET /api/motors     → list of all motors with metadata
    GET /stream         → SSE stream  (live sensor data; ?motor_id=N)
    GET /api/latest     → JSON snapshot  (?motor_id=N)
    GET /api/history    → in-memory buffer history  (?motor_id=N)
    GET /api/history-range → DB historical query with aggregation
    GET /api/export     → CSV download  (?motor_id=N)
    GET /api/db-stats   → row counts per table
    GET /api/db-query   → raw DB query
    GET /api/db-export  → full table CSV download

=============================================================================
DATABASE
---------------------------------------------------------------------------
Dual-mode:  set DATABASE_URL for PostgreSQL, leave unset for SQLite.
    postgresql://user:pass@host:5432/db
    postgresql://postgres:PASS@/motordb?host=/cloudsql/PROJECT:REGION:INSTANCE
=============================================================================
"""

# ── Standard library ─────────────────────────────────────────────────────────
import asyncio
import json
import logging
import logging.handlers
import math
import os
import random
import shutil
import sqlite3
import sys
import threading
import time
import urllib.error
import urllib.request
from collections import deque
from contextlib import asynccontextmanager
from datetime import datetime
from io import StringIO
from pathlib import Path
from typing import Any, Dict, Optional, Deque, List

# ── Third-party ───────────────────────────────────────────────────────────────
import pandas as pd
import uvicorn
import yaml
from fastapi import FastAPI, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles

# ── Optional: psycopg2 for PostgreSQL (only needed when DATABASE_URL is set) ──
try:
    import psycopg2
    import psycopg2.pool
    from psycopg2.extras import execute_values, RealDictCursor
    _HAS_PSYCOPG2 = True
except ImportError:
    _HAS_PSYCOPG2 = False

# ── Local sensor modules (Motor 1 only) ──────────────────────────────────────
import em2m_rs485_reader as em2m
import htc_tm702_usb_reader as htc
import rdl_vibration_url_fetcher as rdl

# =============================================================================
# 1.  MOTOR DEFINITIONS
# =============================================================================

MOTORS: Dict[int, Dict[str, str]] = {
    1: {
        "name": "Main Drive Motor",
        "type": "live",
        "location": "Production Line A",
        "description": "EM2M · TM-702 · RDL850",
    },
    2: {
        "name": "Cooling Fan Motor",
        "type": "simulated",
        "location": "HVAC Unit B2",
        "description": "4-pole, 3-ph 415 V (L-L), 5.5 kW",
    },
    3: {
        "name": "Compressor Motor",
        "type": "simulated",
        "location": "Refrigeration Bay C",
        "description": "2-pole, 3-ph 415 V (L-L), 15 kW",
    },
    4: {
        "name": "Conveyor Belt Motor",
        "type": "simulated",
        "location": "Assembly Line D",
        "description": "6-pole, 1-ph 230 V, 3.2 kW",
    },
    5: {
        "name": "Pump Motor",
        "type": "simulated",
        "location": "Water Treatment E",
        "description": "4-pole, 3-ph 415 V (L-L), 7.5 kW",
    },
}

# Per-motor operating characteristics
# rpm_base: typical running speed (slip from synchronous)
# rpm_max:  gauge maximum  (1.2x synchronous)
# rpm_warning: amber threshold
#
# NOTE — voltage_ln  (line-to-neutral):
#   India grid supply = 230 V single-phase (L-N).
#   Three-phase motors (415 V L-L) still see ~230 V L-N  (415/√3 ≈ 240 V).
#   We use 230 V ± small variance for all simulated motors.
MOCK_PROFILES: Dict[int, Dict[str, float]] = {
    # Motor 2 — Cooling Fan, 4-pole 50 Hz  (sync=1500 rpm)
    2: {
        "rpm_base": 1440, "rpm_var": 25, "rpm_max": 1800, "rpm_warning": 1550,
        "v_base": 230, "v_var": 3,
        "i_base": 8.5, "i_var": 0.5,
        "p_base": 5.5, "p_var": 0.3,
        "vib_base": 1.2, "vib_var": 0.4,
        "kwh": 45230.5, "pf": 0.88,
    },
    # Motor 3 — Compressor, 2-pole 50 Hz  (sync=3000 rpm)
    3: {
        "rpm_base": 2920, "rpm_var": 40, "rpm_max": 3600, "rpm_warning": 3100,
        "v_base": 230, "v_var": 4,
        "i_base": 22.0, "i_var": 1.5,
        "p_base": 15.0, "p_var": 1.0,
        "vib_base": 2.8, "vib_var": 0.8,
        "kwh": 128750.0, "pf": 0.92,
    },
    # Motor 4 — Conveyor Belt, 6-pole 50 Hz  (sync=1000 rpm)
    4: {
        "rpm_base": 960, "rpm_var": 15, "rpm_max": 1200, "rpm_warning": 1020,
        "v_base": 230, "v_var": 3,
        "i_base": 6.0, "i_var": 0.3,
        "p_base": 3.2, "p_var": 0.2,
        "vib_base": 0.8, "vib_var": 0.3,
        "kwh": 18920.0, "pf": 0.85,
    },
    # Motor 5 — Pump, 4-pole 50 Hz  (sync=1500 rpm)
    5: {
        "rpm_base": 1460, "rpm_var": 30, "rpm_max": 1800, "rpm_warning": 1560,
        "v_base": 230, "v_var": 3,
        "i_base": 12.0, "i_var": 0.8,
        "p_base": 7.5, "p_var": 0.5,
        "vib_base": 1.5, "vib_var": 0.5,
        "kwh": 67830.0, "pf": 0.90,
    },
}

# =============================================================================
# 1b. VIBRATION SENSOR ZERO-OFFSET CALIBRATION  (Motor 1 — RDL850)
# =============================================================================
# These are fixed hardware offsets measured at rest (sensor powered, no vibration).
# Subtract them from every live reading so the dashboard shows true 0 at idle.
# Re-measure and update if you remount the sensor.

VIB_OFFSET: Dict[str, float] = {
    "rms_mms":         4.14,
    "velocity_mms":    5.860,
    "acceleration_g":  0.0002,
    "displacement_um": 19.95,
    # dominant_freq_hz is intentionally not offset — noise floor freq is meaningless at rest
}


def _apply_vib_offset(data: dict) -> dict:
    """Subtract fixed zero-offsets from a live vibration reading and clamp to 0."""
    corrected = data.copy()
    for key, offset in VIB_OFFSET.items():
        if key in corrected and corrected[key] is not None:
            corrected[key] = round(max(corrected[key] - offset, 0.0), 4)
    return corrected


# =============================================================================
# 2.  CONFIGURATION
# =============================================================================

DEFAULT_CONFIG: Dict[str, Any] = {
    "energy_meter": {
        "port": "COM3", "baudrate": 9600, "parity": "N",
        "stopbits": 1, "bytesize": 8, "slave_id": 1, "timeout_sec": 2,
    },
    "tachometer": {
        "url": None, "port": "COM7",
        "baudrate": 9600, "parity": "N",
        "stopbits": 1, "bytesize": 8, "timeout_sec": 2,
    },
    "vibration": {
        "url": "http://127.0.0.1:5000/api/latest",
        "timeout_sec": 10,
    },
    "dashboard": {
        "update_interval_sec": 2,
        "history_minutes": 60,
        "max_chart_points": 300,
        "stale_threshold_sec": 60,
        "host": "0.0.0.0",
        "port": 8000,
    },
    "thresholds": {
        "vibration_rms_warning_mm_s": 4.5,
        "vibration_rms_critical_mm_s": 7.0,
        "voltage_min_v": 200.0, "voltage_max_v": 260.0,
        "current_max_a": 50.0, "power_max_kw": 100.0,
        "rpm_max": 3600, "rpm_warning": 3200,
    },
    "logging": {
        "level": "INFO", "file": "logs/api_server.log",
        "max_bytes": 5_242_880, "backup_count": 3,
    },
}


def _deep_merge(base: dict, override: dict) -> dict:
    result = base.copy()
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(result.get(k), dict):
            result[k] = _deep_merge(result[k], v)
        else:
            result[k] = v
    return result


def load_config(path: str = "config.yaml") -> Dict[str, Any]:
    if Path(path).exists():
        with open(path, "r", encoding="utf-8") as f:
            user = yaml.safe_load(f) or {}
        return _deep_merge(DEFAULT_CONFIG, user)
    return DEFAULT_CONFIG.copy()


CFG = load_config()

# ── Auto-build sensor URLs from pi_host (env var or config.yaml) ─────────────
_pi_host = os.environ.get("PI_HOST") or CFG.get("pi_host")
if _pi_host:
    CFG["tachometer"]["url"] = f"http://{_pi_host}:5001/api/latest"
    CFG["energy_meter"]["url"] = f"http://{_pi_host}:5002/api/latest"

# =============================================================================
# 3.  LOGGING
# =============================================================================

def _setup_logging(cfg: dict) -> None:
    lc = cfg["logging"]
    Path(lc["file"]).parent.mkdir(parents=True, exist_ok=True)
    level = getattr(logging, lc["level"].upper(), logging.INFO)
    fmt = "%(asctime)s [%(levelname)s] %(name)s: %(message)s"
    root = logging.getLogger()
    root.setLevel(level)
    root.handlers.clear()
    ch = logging.StreamHandler(sys.stdout)
    ch.setFormatter(logging.Formatter(fmt))
    root.addHandler(ch)
    fh = logging.handlers.RotatingFileHandler(
        lc["file"], maxBytes=lc["max_bytes"],
        backupCount=lc["backup_count"], encoding="utf-8")
    fh.setFormatter(logging.Formatter(fmt))
    root.addHandler(fh)

_setup_logging(CFG)
logger = logging.getLogger("api_server")

# =============================================================================
# 4.  DATABASE  — dual-mode: PostgreSQL (cloud) or SQLite (local)
# =============================================================================
# If DATABASE_URL is set → PostgreSQL via psycopg2 pool
# Otherwise             → SQLite file (zero-config local dev)
# All callers use _db_conn() / _db_release() / _ph() / _date_trunc().

DATABASE_URL = os.environ.get("DATABASE_URL")
_USE_PG = bool(DATABASE_URL) and _HAS_PSYCOPG2

# ── Placeholder helper: %s for PostgreSQL, ? for SQLite ──────────────────────
def _ph():
    """Return the parameter placeholder string for the active DB engine."""
    return "%s" if _USE_PG else "?"


def _date_trunc(resolution: str) -> str:
    """Return a SQL expression that groups dt by the given resolution.

    Returns an expression alias-able as 'period'.
    PostgreSQL uses to_char(); SQLite uses strftime().
    """
    if _USE_PG:
        if resolution == "daily":
            return "to_char(dt::timestamp, 'YYYY-MM-DD')"
        elif resolution == "hourly":
            return "to_char(dt::timestamp, 'YYYY-MM-DD HH24:00')"
        else:
            return "to_char(dt::timestamp, 'YYYY-MM-DD HH24:MI')"
    else:
        if resolution == "daily":
            return "strftime('%Y-%m-%d', dt)"
        elif resolution == "hourly":
            return "strftime('%Y-%m-%d %H:00', dt)"
        else:
            return "strftime('%Y-%m-%d %H:%M', dt)"


# ── SQLite backend ───────────────────────────────────────────────────────────

DB_PATH = Path("motor_monitoring.db")
OLD_DB_PATH = Path("tvsnext_data.db")
_db_lock = threading.Lock()


# ── PostgreSQL backend ───────────────────────────────────────────────────────

_pg_pool = None
_pg_pool_lock = threading.Lock()


def _get_pool():
    """Return (or lazily create) a threaded connection pool for PostgreSQL."""
    global _pg_pool
    if _pg_pool is None:
        with _pg_pool_lock:
            if _pg_pool is None:
                _pg_pool = psycopg2.pool.ThreadedConnectionPool(
                    minconn=2, maxconn=10, dsn=DATABASE_URL
                )
    return _pg_pool


# ── Unified connection API ───────────────────────────────────────────────────

class _SQLiteConnWrapper:
    """Thin wrapper around sqlite3.Connection to provide a cursor() context
    manager interface compatible with the psycopg2 pattern."""

    def __init__(self, conn):
        self._conn = conn

    def cursor(self, cursor_factory=None):
        """Return the underlying sqlite3 cursor (wrapped as context manager)."""
        return _SQLiteCursorCtx(self._conn, cursor_factory)

    def commit(self):
        self._conn.commit()

    def rollback(self):
        self._conn.rollback()


class _SQLiteCursorCtx:
    """Context-manager wrapper around sqlite3 cursor for `with conn.cursor() as cur:` syntax."""

    def __init__(self, conn, cursor_factory=None):
        self._conn = conn
        self._use_row = cursor_factory is not None  # treat any factory as "dict mode"

    def __enter__(self):
        if self._use_row:
            self._conn.row_factory = sqlite3.Row
        self._cur = self._conn.cursor()
        return self._cur

    def __exit__(self, *exc):
        self._cur.close()
        if self._use_row:
            self._conn.row_factory = None
        return False


def _db_conn():
    """Borrow / open a database connection."""
    if _USE_PG:
        return _get_pool().getconn()
    else:
        _db_lock.acquire()
        conn = sqlite3.connect(DB_PATH)
        return _SQLiteConnWrapper(conn)


def _db_release(conn):
    """Return / close a database connection."""
    if _USE_PG:
        try:
            _get_pool().putconn(conn)
        except Exception:
            pass
    else:
        try:
            conn._conn.close()
        except Exception:
            pass
        try:
            _db_lock.release()
        except RuntimeError:
            pass


def _db_init():
    """Create/migrate tables.  Adapts DDL to the active engine."""
    if not _USE_PG:
        # ── SQLite — migrate old DB file if present ──────────────────────
        if OLD_DB_PATH.exists() and not DB_PATH.exists():
            shutil.copy2(OLD_DB_PATH, DB_PATH)
            logger.info("Migrated database %s -> %s", OLD_DB_PATH, DB_PATH)

    if _USE_PG:
        _pk = "SERIAL PRIMARY KEY"
    else:
        _pk = "INTEGER PRIMARY KEY AUTOINCREMENT"

    conn = _db_conn()
    try:
        with conn.cursor() as cur:
            cur.execute(f"""
                CREATE TABLE IF NOT EXISTS energy (
                    id                          {_pk},
                    motor_id                    INTEGER DEFAULT 1,
                    ts                          REAL NOT NULL,
                    dt                          TEXT NOT NULL,
                    voltage_ln                  REAL,
                    current_a                   REAL,
                    active_power_kw             REAL,
                    reactive_power_kvar         REAL,
                    apparent_power_kva          REAL,
                    power_factor                REAL,
                    frequency_hz                REAL,
                    total_active_energy_kwh     REAL,
                    import_active_energy_kwh    REAL,
                    export_active_energy_kwh    REAL,
                    total_reactive_energy_kvarh REAL,
                    max_demand_active_kw        REAL,
                    max_demand_reactive_kvar    REAL,
                    max_demand_apparent_kva     REAL
                )
            """)
            cur.execute(f"""
                CREATE TABLE IF NOT EXISTS tachometer (
                    id       {_pk},
                    motor_id INTEGER DEFAULT 1,
                    ts       REAL NOT NULL,
                    dt       TEXT NOT NULL,
                    rpm      REAL
                )
            """)
            cur.execute(f"""
                CREATE TABLE IF NOT EXISTS vibration (
                    id               {_pk},
                    motor_id         INTEGER DEFAULT 1,
                    ts               REAL NOT NULL,
                    dt               TEXT NOT NULL,
                    rms_mms          REAL,
                    velocity_mms     REAL,
                    acceleration_g   REAL,
                    displacement_um  REAL,
                    dominant_freq_hz REAL,
                    x_mms            REAL,
                    y_mms            REAL,
                    z_mms            REAL
                )
            """)
            cur.execute("CREATE INDEX IF NOT EXISTS idx_energy_mid_ts ON energy(motor_id, ts)")
            cur.execute("CREATE INDEX IF NOT EXISTS idx_tacho_mid_ts  ON tachometer(motor_id, ts)")
            cur.execute("CREATE INDEX IF NOT EXISTS idx_vib_mid_ts    ON vibration(motor_id, ts)")
        conn.commit()

        if not _USE_PG:
            # ── SQLite only: add motor_id if upgrading from old schema ───
            with conn.cursor() as cur:
                for table in ("energy", "tachometer", "vibration"):
                    cur.execute(f"PRAGMA table_info({table})")
                    cols = [r[1] for r in cur.fetchall()]
                    if "motor_id" not in cols:
                        cur.execute(f"ALTER TABLE {table} ADD COLUMN motor_id INTEGER DEFAULT 1")
                        logger.info("Migrated: added motor_id to %s", table)
            conn.commit()

        engine_name = "PostgreSQL" if _USE_PG else f"SQLite ({DB_PATH.resolve()})"
        logger.info("Database ready — engine: %s", engine_name)
    finally:
        _db_release(conn)


# ── Known columns per table (guards against extra fields from sensor parsers) ──
_TABLE_COLS: Dict[str, list] = {
    "energy": [
        "voltage_ln", "current_a", "active_power_kw", "reactive_power_kvar",
        "apparent_power_kva", "power_factor", "frequency_hz",
        "total_active_energy_kwh", "import_active_energy_kwh",
        "export_active_energy_kwh", "total_reactive_energy_kvarh",
        "max_demand_active_kw", "max_demand_reactive_kvar", "max_demand_apparent_kva",
    ],
    "tachometer": ["rpm"],
    "vibration": [
        "rms_mms", "velocity_mms", "acceleration_g", "displacement_um",
        "dominant_freq_hz", "x_mms", "y_mms", "z_mms",
    ],
}


def _db_insert(table: str, row: dict, motor_id: int = 1):
    """Insert one reading into the given table, filtering to known columns only."""
    ts  = row.get("timestamp", time.time())
    dt  = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts))
    allowed = _TABLE_COLS.get(table, [])
    cols = [c for c in allowed if c in row]
    if not cols:
        return  # nothing known to insert
    p = _ph()
    col_names    = ", ".join(["motor_id", "ts", "dt"] + cols)
    placeholders = ", ".join([p] * (len(cols) + 3))
    values       = [motor_id, ts, dt] + [row.get(c) for c in cols]
    sql = f"INSERT INTO {table} ({col_names}) VALUES ({placeholders})"
    conn = _db_conn()
    try:
        with conn.cursor() as cur:
            cur.execute(sql, values)
        conn.commit()
    except Exception as exc:
        conn.rollback()
        logger.warning("DB insert error (%s): %s", table, exc)
    finally:
        _db_release(conn)


def _bulk_insert(conn, table: str, columns: str, rows: List[tuple]):
    """Bulk-insert rows.  Uses execute_values on PG, executemany on SQLite."""
    if not rows:
        return
    p = _ph()
    if _USE_PG:
        with conn.cursor() as cur:
            execute_values(
                cur,
                f"INSERT INTO {table} ({columns}) VALUES %s",
                rows,
                page_size=500,
            )
    else:
        placeholders = ", ".join([p] * len(rows[0]))
        sql = f"INSERT INTO {table} ({columns}) VALUES ({placeholders})"
        with conn.cursor() as cur:
            for row in rows:
                cur.execute(sql, row)


# =============================================================================
# 5.  MOCK DATA GENERATORS
# =============================================================================

def _time_factor(ts: float) -> float:
    """Return a load factor (0.2–1.0) based on time-of-day and day-of-week.

    Produces realistic daily and weekly usage patterns:
      • Weekdays 07–19h : 70–100% load
      • Weekdays night  : 30–50% load
      • Weekends        : 20–40% load
    """
    dt = datetime.fromtimestamp(ts)
    h = dt.hour + dt.minute / 60.0
    wd = dt.weekday()  # 0=Monday … 6=Sunday
    if wd >= 5:                      # weekend
        return 0.2 + 0.2 * math.sin(h * math.pi / 12)
    if 7 <= h <= 19:                 # work hours
        return 0.7 + 0.3 * math.sin((h - 7) * math.pi / 12)
    return 0.3 + 0.2 * math.sin(h * math.pi / 12)  # night


def _gen_energy(profile: dict, ts: float) -> dict:
    """Generate one mock energy meter reading."""
    tf = _time_factor(ts)
    drift = math.sin(ts / 3600) * 0.05

    v = profile["v_base"] + random.gauss(0, profile["v_var"]) * tf
    i = profile["i_base"] * tf + random.gauss(0, profile["i_var"])
    i = max(0.1, i)
    p = profile["p_base"] * tf + random.gauss(0, profile["p_var"]) + drift
    p = max(0.01, p)
    pf = max(0.75, min(1.0, profile["pf"] + random.gauss(0, 0.015)))
    freq = 50.0 + random.gauss(0, 0.03)
    kwh_inc = p * (5 / 60)  # energy over a 5-min interval

    return {
        "voltage_ln":                  round(v, 1),
        "current_a":                   round(i, 2),
        "active_power_kw":             round(p, 3),
        "reactive_power_kvar":         round(p * 0.15 + random.gauss(0, 0.01), 3),
        "apparent_power_kva":          round(p / max(pf, 0.1), 3),
        "power_factor":                round(pf, 3),
        "frequency_hz":                round(freq, 2),
        "total_active_energy_kwh":     round(kwh_inc, 3),  # accumulated later
        "import_active_energy_kwh":    round(kwh_inc * 0.98, 3),
        "export_active_energy_kwh":    round(kwh_inc * 0.02, 3),
        "total_reactive_energy_kvarh": round(kwh_inc * 0.12, 3),
        "max_demand_active_kw":        round(p * (1 + random.uniform(0, 0.15)), 3),
        "max_demand_reactive_kvar":    round(p * 0.18, 3),
        "max_demand_apparent_kva":     round(p / max(pf, 0.1) * 1.05, 3),
        "timestamp":                   ts,
    }


def _gen_tacho(profile: dict, ts: float) -> dict:
    """Generate one mock tachometer reading."""
    tf = _time_factor(ts)
    rpm = profile["rpm_base"] * tf + random.gauss(0, profile["rpm_var"])
    return {"rpm": round(max(0, rpm), 1), "timestamp": ts}


def _gen_vib(profile: dict, ts: float) -> dict:
    """Generate one mock vibration reading."""
    tf = _time_factor(ts)
    rms = profile["vib_base"] * (0.5 + 0.5 * tf) + random.gauss(0, profile["vib_var"] * 0.3)
    rms = max(0.01, rms)
    # Occasional spikes (~5 % of readings)
    if random.random() < 0.05:
        rms *= random.uniform(1.5, 2.5)

    x = rms * random.uniform(0.9, 1.3)
    y = rms * random.uniform(0.5, 0.9)
    z = rms * random.uniform(0.3, 0.7)

    return {
        "rms_mms":          round(rms, 3),
        "velocity_mms":     round(rms * random.uniform(1.1, 1.5), 3),
        "acceleration_g":   round(rms * random.uniform(0.08, 0.15), 4),
        "displacement_um":  round(rms * random.uniform(5, 15), 2),
        "dominant_freq_hz": round(random.uniform(20, 200), 2),
        "x_mms":            round(x, 3),
        "y_mms":            round(y, 3),
        "z_mms":            round(z, 3),
        "timestamp":        ts,
    }


# =============================================================================
# 6.  HISTORICAL DATA SEEDING  (2 months for mock motors, background thread)
# =============================================================================

def _seed_historical_data():
    """Populate DB with 2 months of 5-minute-interval mock data for motors 2–5.

    Only runs once per motor — skipped if data already exists.
    Called from a background thread so the server starts immediately.
    """
    now = time.time()
    two_months_ago = now - (60 * 24 * 3600)   # 60 days
    interval = 300                              # 5 minutes

    for motor_id in (2, 3, 4, 5):
        # ── Check if already seeded ──────────────────────────────────────
        try:
            conn = _db_conn()
            try:
                with conn.cursor() as cur:
                    cur.execute(
                        f"SELECT COUNT(*) FROM energy WHERE motor_id={_ph()}",
                        (motor_id,),
                    )
                    count = cur.fetchone()[0]
                if count > 100:
                    logger.info("Motor %d: %d rows exist — skip seeding", motor_id, count)
                    continue
            finally:
                _db_release(conn)
        except Exception:
            pass

        profile = MOCK_PROFILES[motor_id]
        motor_name = MOTORS[motor_id]["name"]
        logger.info("Seeding 2-month history for Motor %d (%s) …", motor_id, motor_name)

        e_rows: List[tuple] = []
        t_rows: List[tuple] = []
        v_rows: List[tuple] = []
        kwh_running = profile["kwh"]
        ts = two_months_ago

        while ts < now:
            local_dt = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts))

            # Energy
            ed = _gen_energy(profile, ts)
            kwh_running += ed["total_active_energy_kwh"]
            e_rows.append((
                motor_id, ts, local_dt,
                ed["voltage_ln"], ed["current_a"],
                ed["active_power_kw"], ed["reactive_power_kvar"],
                ed["apparent_power_kva"], ed["power_factor"],
                ed["frequency_hz"],
                round(kwh_running, 2),
                round(kwh_running * 0.98, 2),
                round(kwh_running * 0.02, 2),
                round(kwh_running * 0.12, 2),
                ed["max_demand_active_kw"],
                ed["max_demand_reactive_kvar"],
                ed["max_demand_apparent_kva"],
            ))

            # Tachometer
            td = _gen_tacho(profile, ts)
            t_rows.append((motor_id, ts, local_dt, td["rpm"]))

            # Vibration
            vd = _gen_vib(profile, ts)
            v_rows.append((
                motor_id, ts, local_dt,
                vd["rms_mms"], vd["velocity_mms"],
                vd["acceleration_g"], vd["displacement_um"],
                vd["dominant_freq_hz"],
                vd["x_mms"], vd["y_mms"], vd["z_mms"],
            ))

            ts += interval

        # ── Bulk insert ──────────────────────────────────────────────────
        conn = _db_conn()
        try:
            _bulk_insert(
                conn, "energy",
                "motor_id,ts,dt,voltage_ln,current_a,"
                "active_power_kw,reactive_power_kvar,apparent_power_kva,"
                "power_factor,frequency_hz,total_active_energy_kwh,"
                "import_active_energy_kwh,export_active_energy_kwh,"
                "total_reactive_energy_kvarh,max_demand_active_kw,"
                "max_demand_reactive_kvar,max_demand_apparent_kva",
                e_rows,
            )
            _bulk_insert(conn, "tachometer", "motor_id,ts,dt,rpm", t_rows)
            _bulk_insert(
                conn, "vibration",
                "motor_id,ts,dt,rms_mms,velocity_mms,"
                "acceleration_g,displacement_um,dominant_freq_hz,"
                "x_mms,y_mms,z_mms",
                v_rows,
            )
            conn.commit()
        except Exception as exc:
            conn.rollback()
            logger.error("Seed insert error for Motor %d: %s", motor_id, exc)
        finally:
            _db_release(conn)

        logger.info(
            "Motor %d seeded: %d energy, %d tacho, %d vib rows",
            motor_id, len(e_rows), len(t_rows), len(v_rows),
        )

    logger.info("Historical data seeding complete")


# =============================================================================
# 7.  DATA STORES  (per-motor, thread-safe ring buffers)
# =============================================================================

_MAX_PTS = CFG["dashboard"]["max_chart_points"]
_STALE = CFG["dashboard"]["stale_threshold_sec"]


class SensorStore:
    def __init__(self, name: str, maxlen: int = _MAX_PTS):
        self.name = name
        self._lock = threading.Lock()
        self._buf: Deque[Dict[str, Any]] = deque(maxlen=maxlen)
        self._latest: Optional[Dict[str, Any]] = None
        self._error: Optional[str] = None
        self._last_ok_ts: float = 0.0
        self._status: str = "initialising"

    def push(self, reading: Dict[str, Any]) -> None:
        with self._lock:
            reading.setdefault("timestamp", time.time())
            self._buf.append(reading)
            self._latest = reading
            self._last_ok_ts = reading["timestamp"]
            self._error = None
            self._status = "ok"

    def set_error(self, msg: str) -> None:
        with self._lock:
            self._error = msg
            age = time.time() - self._last_ok_ts if self._last_ok_ts else float("inf")
            self._status = "stale" if age < _STALE else "error"

    def snapshot(self):
        with self._lock:
            lat = self._latest.copy() if self._latest else None
            err = self._error
            st = self._status
            if st == "ok" and time.time() - self._last_ok_ts > _STALE:
                st = "stale"
            age_ = time.time() - self._last_ok_ts if self._last_ok_ts else None
        return lat, err, st, (round(age_, 1) if age_ is not None else None)

    def history(self, cols: list) -> Dict[str, list]:
        with self._lock:
            rows = list(self._buf)
        if not rows:
            return {"times": []}
        out: Dict[str, list] = {
            "times": [
                time.strftime("%H:%M:%S", time.localtime(r.get("timestamp", 0)))
                for r in rows
            ]
        }
        for col in cols:
            out[col] = [r.get(col) for r in rows]
        return out


# ── Per-motor store registry ─────────────────────────────────────────────────
# Motor 1 stores  (written to by real sensor threads)
energy_store = SensorStore("energy_1")
tacho_store = SensorStore("tacho_1")
vib_store = SensorStore("vib_1")

_motor_stores: Dict[int, Dict[str, SensorStore]] = {
    1: {"energy": energy_store, "tacho": tacho_store, "vib": vib_store},
}


def _get_stores(motor_id: int) -> Dict[str, SensorStore]:
    """Return (or create) the stores dict for a given motor."""
    if motor_id not in _motor_stores:
        _motor_stores[motor_id] = {
            "energy": SensorStore(f"energy_{motor_id}"),
            "tacho": SensorStore(f"tacho_{motor_id}"),
            "vib": SensorStore(f"vib_{motor_id}"),
        }
    return _motor_stores[motor_id]


# Pre-create stores for all mock motors so threads can write immediately
for _mid in (2, 3, 4, 5):
    _get_stores(_mid)


# =============================================================================
# 8.  BACKGROUND THREADS  — Motor 1 (real sensors)
# =============================================================================

_STOP = threading.Event()


def _energy_thread():
    """Poll em2m_flask_server.py on the Pi via HTTP."""
    cfg = CFG["energy_meter"]
    _pi = _pi_host
    url = cfg.get("url") or (
        f"http://{_pi}:5002/api/latest" if _pi else "http://127.0.0.1:5002/api/latest"
    )
    em2m.configure(url=url, timeout_sec=cfg.get("timeout_sec", 2))
    iv = CFG["dashboard"]["update_interval_sec"]
    cnt = 0
    logger.info("Energy thread (Motor 1) — polling %s every %ss", url, iv)
    while not _STOP.is_set():
        try:
            data = em2m.get_latest_data()
            if cnt > 0:
                logger.info("EM2M server reconnected!")
            cnt = 0
            energy_store.push(data)
            _db_insert("energy", data, motor_id=1)
        except Exception as e:
            short = str(e)
            if any(k in short for k in ("Connection refused", "NewConnectionError", "Max retries")):
                short = f"EM2M server not reachable at {url}"
            if "mock" in short.lower():
                short = "Energy meter initialising…"
            energy_store.set_error(short)
            if cnt == 0:
                logger.warning("EM2M: %s", short)
            cnt += 1
        _STOP.wait(iv)


def _tacho_thread():
    """Tachometer — HTTP (Pi) or local USB serial."""
    cfg = CFG["tachometer"]
    iv = CFG["dashboard"]["update_interval_sec"]
    url = cfg.get("url")

    if url:
        cnt = 0
        logger.info("Tacho HTTP (Motor 1) — polling %s every %ss", url, iv)
        while not _STOP.is_set():
            try:
                with urllib.request.urlopen(url, timeout=cfg.get("timeout_sec", 5)) as r:
                    data = json.loads(r.read().decode())
                if cnt > 0:
                    logger.info("Tacho server reconnected!")
                cnt = 0
                row = {"rpm": float(data.get("rpm", 0.0)), "timestamp": time.time()}
                tacho_store.push(row)
                _db_insert("tachometer", row, motor_id=1)
            except Exception as e:
                short = str(e)
                if "refused" in short.lower():
                    short = f"Tacho server not reachable at {url}"
                tacho_store.set_error(short)
                if cnt == 0:
                    logger.warning("Tacho HTTP: %s", short)
                cnt += 1
            _STOP.wait(iv)
    else:
        htc.configure(
            port=cfg.get("port", "COM7"), baudrate=cfg.get("baudrate", 9600),
            parity=cfg.get("parity", "N"), stopbits=cfg.get("stopbits", 1),
            bytesize=cfg.get("bytesize", 8), timeout=cfg.get("timeout_sec", 2),
            vid=cfg.get("vid"), pid=cfg.get("pid"),
            description_contains=cfg.get("description_contains"),
        )
        logger.info("Tacho serial (Motor 1) — port %s", cfg.get("port", "COM7"))
        while not _STOP.is_set():
            try:
                row = htc.read_tachometer()
                tacho_store.push(row)
                _db_insert("tachometer", row, motor_id=1)
            except ConnectionError as e:
                htc._serial_conn = None
                tacho_store.set_error(str(e))
                logger.warning("Tacho lost: %s", e)
            except Exception as e:
                tacho_store.set_error(str(e))
                logger.warning("Tacho err: %s", e)
            _STOP.wait(iv)


def _vib_thread():
    """Polls vibration_flask_server /api/latest."""
    cfg = CFG["vibration"]
    url = cfg["url"]
    iv = CFG["dashboard"]["update_interval_sec"]
    cnt = 0
    logger.info("Vib HTTP (Motor 1) — polling %s every %ss", url, iv)
    while not _STOP.is_set():
        try:
            with urllib.request.urlopen(url, timeout=cfg.get("timeout_sec", 5)) as r:
                raw = json.loads(r.read().decode())
            if cnt > 0:
                logger.info("Flask server reconnected!")
            cnt = 0
            from rdl_vibration_url_fetcher import _parse_rdl_response
            vib_data = _parse_rdl_response(raw)
            vib_data = _apply_vib_offset(vib_data)   # ← zero-offset correction
            vib_store.push(vib_data)
            _db_insert("vibration", vib_data, motor_id=1)
        except Exception as e:
            short = str(e)
            if any(k in short for k in ("Connection refused", "NewConnectionError")):
                short = f"Flask server not reachable at {url}"
            vib_store.set_error(short)
            if cnt == 0:
                logger.warning("Vib: %s", short)
            cnt += 1
        _STOP.wait(iv)


# =============================================================================
# 9.  BACKGROUND THREADS  — Motors 2–5 (mock data)
# =============================================================================

def _mock_motor_thread(motor_id: int):
    """Generate live mock data for a non-real motor."""
    profile = MOCK_PROFILES[motor_id]
    iv = CFG["dashboard"]["update_interval_sec"]
    stores = _get_stores(motor_id)
    kwh_running = profile["kwh"]
    name = MOTORS[motor_id]["name"]
    logger.info("Mock thread started: Motor %d (%s)", motor_id, name)

    while not _STOP.is_set():
        ts = time.time()

        # Energy
        ed = _gen_energy(profile, ts)
        kwh_running += ed["total_active_energy_kwh"]
        ed["total_active_energy_kwh"] = round(kwh_running, 2)
        ed["import_active_energy_kwh"] = round(kwh_running * 0.98, 2)
        ed["export_active_energy_kwh"] = round(kwh_running * 0.02, 2)
        ed["total_reactive_energy_kvarh"] = round(kwh_running * 0.12, 2)
        stores["energy"].push(ed)
        _db_insert("energy", ed, motor_id)

        # Tachometer
        td = _gen_tacho(profile, ts)
        stores["tacho"].push(td)
        _db_insert("tachometer", td, motor_id)

        # Vibration
        vd = _gen_vib(profile, ts)
        stores["vib"].push(vd)
        _db_insert("vibration", vd, motor_id)

        _STOP.wait(iv)


# =============================================================================
# 10.  THREAD STARTUP
# =============================================================================

_THREADS_STARTED = False


def _start_threads():
    global _THREADS_STARTED
    if _THREADS_STARTED:
        return
    _db_init()

    # ── Motor 1: real sensor threads ─────────────────────────────────────
    url = CFG["vibration"]["url"]
    try:
        with urllib.request.urlopen(url, timeout=3) as r:
            logger.info("Vib server OK at %s — HTTP %d", url, r.status)
    except Exception as e:
        logger.error("Vib server NOT reachable: %s", e)

    for fn, name in [
        (_energy_thread, "t-energy"),
        (_tacho_thread, "t-tacho"),
        (_vib_thread, "t-vib"),
    ]:
        t = threading.Thread(target=fn, name=name, daemon=True)
        t.start()
        logger.info("Started %s (Motor 1 — real sensors)", name)

    # ── Motors 2–5: mock data threads ────────────────────────────────────
    for mid in (2, 3, 4, 5):
        t = threading.Thread(
            target=_mock_motor_thread, args=(mid,),
            name=f"t-mock-{mid}", daemon=True,
        )
        t.start()
        logger.info("Started t-mock-%d (%s — MOCK)", mid, MOTORS[mid]["name"])

    # ── Seed historical data in background ───────────────────────────────
    seed_t = threading.Thread(target=_seed_historical_data, name="t-seed", daemon=True)
    seed_t.start()
    logger.info("Started background historical data seeder")

    _THREADS_STARTED = True


# =============================================================================
# 11.  PAYLOAD  /  HISTORY  BUILDERS
# =============================================================================

def _fmt(val, decimals=2):
    if val is None or (isinstance(val, float) and math.isnan(val)):
        return None
    return round(float(val), decimals)


def _build_payload(motor_id: int = 1) -> dict:
    """Build the JSON payload for a given motor."""
    stores = _get_stores(motor_id)
    en, e_err, e_st, e_age = stores["energy"].snapshot()
    ta, t_err, t_st, t_age = stores["tacho"].snapshot()
    vi, v_err, v_st, v_age = stores["vib"].snapshot()
    THR = dict(CFG["thresholds"])

    # Per-motor RPM scale — simulated motors have their own limits
    profile = MOCK_PROFILES.get(motor_id)
    if profile:
        THR["rpm_max"]     = profile.get("rpm_max",     THR.get("rpm_max", 3600))
        THR["rpm_warning"] = profile.get("rpm_warning", THR.get("rpm_warning", 3200))

    def _e(key, dec=2):
        return _fmt((en or {}).get(key), dec)

    def _t(key, dec=2):
        return _fmt((ta or {}).get(key), dec)

    def _v(key, dec=3):
        return _fmt((vi or {}).get(key), dec)

    return {
        "ts": time.time(),
        "motor": {**MOTORS.get(motor_id, MOTORS[1]), "id": motor_id},
        "thresholds": THR,
        "energy": {
            "status": e_st, "error": e_err, "age": e_age,
            "voltage_ln": _e("voltage_ln", 1),
            "current_a": _e("current_a", 2),
            "active_power_kw": _e("active_power_kw", 3),
            "reactive_power_kvar": _e("reactive_power_kvar", 3),
            "apparent_power_kva": _e("apparent_power_kva", 3),
            "power_factor": _e("power_factor", 3),
            "frequency_hz": _e("frequency_hz", 2),
            "total_active_energy_kwh": _e("total_active_energy_kwh", 1),
            "import_active_energy_kwh": _e("import_active_energy_kwh", 1),
            "export_active_energy_kwh": _e("export_active_energy_kwh", 1),
            "total_reactive_energy_kvarh": _e("total_reactive_energy_kvarh", 1),
            "max_demand_active_kw": _e("max_demand_active_kw", 3),
            "max_demand_reactive_kvar": _e("max_demand_reactive_kvar", 3),
            "max_demand_apparent_kva": _e("max_demand_apparent_kva", 3),
        },
        "tacho": {
            "status": t_st, "error": t_err, "age": t_age,
            "rpm": _t("rpm", 1),
        },
        "vib": {
            "status": v_st, "error": v_err, "age": v_age,
            "rms_mms": _v("rms_mms"),
            "velocity_mms": _v("velocity_mms"),
            "acceleration_g": _v("acceleration_g", 4),
            "displacement_um": _v("displacement_um"),
            "dominant_freq_hz": _v("dominant_freq_hz"),
            "x_mms": _v("x_mms"),
            "y_mms": _v("y_mms"),
            "z_mms": _v("z_mms"),
        },
    }


def _build_history(motor_id: int = 1) -> dict:
    """Return in-memory buffer history for charts."""
    stores = _get_stores(motor_id)
    e_cols = [
        "active_power_kw", "voltage_ln", "current_a",
        "reactive_power_kvar", "apparent_power_kva",
        "power_factor", "frequency_hz", "total_active_energy_kwh",
    ]
    t_cols = ["rpm"]
    v_cols = ["rms_mms", "x_mms", "y_mms", "z_mms"]
    return {
        "energy": stores["energy"].history(e_cols),
        "tacho": stores["tacho"].history(t_cols),
        "vib": stores["vib"].history(v_cols),
    }


def _build_csv(motor_id: int = 1) -> str:
    """Merge in-memory data into a single CSV."""
    stores = _get_stores(motor_id)
    frames = []
    for key, prefix in [("energy", "em_"), ("tacho", "tacho_"), ("vib", "vib_")]:
        store = stores[key]
        with store._lock:
            rows = list(store._buf)
        if not rows:
            continue
        df = pd.DataFrame(rows)
        df["_dt"] = pd.to_datetime(df["timestamp"], unit="s", utc=True).dt.tz_convert(
            "Asia/Kolkata"
        )
        df = df.drop_duplicates("timestamp").set_index("_dt").sort_index()
        df.columns = [prefix + c for c in df.columns]
        frames.append(df)
    if not frames:
        return "No data yet."
    buf = StringIO()
    pd.concat(frames, axis=1, join="outer").sort_index().to_csv(buf)
    return buf.getvalue()


# =============================================================================
# 12.  FASTAPI APP  +  ENDPOINTS
# =============================================================================

@asynccontextmanager
async def lifespan(app_: FastAPI):
    _start_threads()
    logger.info("Motor Condition Monitoring API started — all threads running")
    yield
    _STOP.set()


app = FastAPI(title="Motor Condition Monitoring", version="3.0", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"]
)

static_dir = Path("static")
static_dir.mkdir(exist_ok=True)
app.mount("/static", StaticFiles(directory=str(static_dir)), name="static")


# ── HTML entry ───────────────────────────────────────────────────────────────

@app.get("/", response_class=HTMLResponse)
async def index():
    return HTMLResponse((static_dir / "index.html").read_text(encoding="utf-8"))


# ── Motor list ───────────────────────────────────────────────────────────────

@app.get("/api/motors")
async def api_motors():
    """Return all motor definitions with metadata."""
    return {
        "motors": {
            str(mid): {**info, "id": mid}
            for mid, info in MOTORS.items()
        }
    }


# ── SSE  stream  (per-motor) ─────────────────────────────────────────────────

@app.get("/stream")
async def stream(motor_id: int = Query(1)):
    """SSE endpoint — pushes live JSON for the requested motor."""
    if motor_id not in MOTORS:
        motor_id = 1
    interval = CFG["dashboard"]["update_interval_sec"]

    async def generator():
        try:
            while True:
                yield f"data: {json.dumps(_build_payload(motor_id))}\n\n"
                await asyncio.sleep(interval)
        except asyncio.CancelledError:
            pass

    return StreamingResponse(
        generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-transform",
            "X-Accel-Buffering": "no",
            "Connection": "keep-alive",
        },
    )


# ── Latest snapshot ──────────────────────────────────────────────────────────

@app.get("/api/latest")
async def api_latest(motor_id: int = Query(1)):
    if motor_id not in MOTORS:
        motor_id = 1
    return _build_payload(motor_id)


# ── In-memory chart history ─────────────────────────────────────────────────

@app.get("/api/history")
async def api_history(motor_id: int = Query(1)):
    if motor_id not in MOTORS:
        motor_id = 1
    return _build_history(motor_id)


# ── Historical range query  (DB, with aggregation) ──────────────────────────

@app.get("/api/history-range")
async def api_history_range(
    motor_id: int = Query(1),
    start: str = Query(None),
    end: str = Query(None),
    resolution: str = Query("hourly"),
):
    """Query DB historical data with optional aggregation.

    Parameters:
        motor_id    — 1–5
        start / end — YYYY-MM-DD  (defaults: last 7 days)
        resolution  — 'raw' | 'hourly' | 'daily'
    """
    if motor_id not in MOTORS:
        return {"error": "Invalid motor_id"}

    # Defaults: last 7 days
    if not start:
        start = time.strftime("%Y-%m-%d", time.localtime(time.time() - 7 * 86400))
    if not end:
        end = time.strftime("%Y-%m-%d", time.localtime())

    end_dt = end + " 23:59:59"
    result: Dict[str, Any] = {
        "motor_id": motor_id,
        "start": start,
        "end": end,
        "resolution": resolution,
    }

    p = _ph()
    dt_expr = _date_trunc(resolution)

    conn = _db_conn()
    try:
        with conn.cursor() as cur:
            # Energy
            sql_e = f"""
                SELECT {dt_expr} AS period,
                       AVG(active_power_kw),  AVG(voltage_ln),
                       AVG(current_a),        AVG(power_factor),
                       AVG(frequency_hz)
                FROM energy
                WHERE motor_id={p} AND dt>={p} AND dt<={p}
                GROUP BY period ORDER BY period
            """
            cur.execute(sql_e, (motor_id, start, end_dt))
            rows = cur.fetchall()
            result["energy"] = {
                "times":   [r[0] for r in rows],
                "power":   [round(r[1], 3) if r[1] else None for r in rows],
                "voltage": [round(r[2], 1) if r[2] else None for r in rows],
                "current": [round(r[3], 2) if r[3] else None for r in rows],
                "pf":      [round(r[4], 3) if r[4] else None for r in rows],
                "freq":    [round(r[5], 2) if r[5] else None for r in rows],
            }

            # Tachometer
            sql_t = f"""
                SELECT {dt_expr} AS period, AVG(rpm)
                FROM tachometer
                WHERE motor_id={p} AND dt>={p} AND dt<={p}
                GROUP BY period ORDER BY period
            """
            cur.execute(sql_t, (motor_id, start, end_dt))
            rows = cur.fetchall()
            result["tacho"] = {
                "times": [r[0] for r in rows],
                "rpm":   [round(r[1], 1) if r[1] else None for r in rows],
            }

            # Vibration
            sql_v = f"""
                SELECT {dt_expr} AS period,
                       AVG(rms_mms), AVG(x_mms), AVG(y_mms), AVG(z_mms)
                FROM vibration
                WHERE motor_id={p} AND dt>={p} AND dt<={p}
                GROUP BY period ORDER BY period
            """
            cur.execute(sql_v, (motor_id, start, end_dt))
            rows = cur.fetchall()
            result["vib"] = {
                "times":   [r[0] for r in rows],
                "rms":     [round(r[1], 3) if r[1] else None for r in rows],
                "x":       [round(r[2], 3) if r[2] else None for r in rows],
                "y":       [round(r[3], 3) if r[3] else None for r in rows],
                "z":       [round(r[4], 3) if r[4] else None for r in rows],
            }
    except Exception as e:
        logger.error("history-range error: %s", e)
        return {"error": str(e)}
    finally:
        _db_release(conn)

    return result


# ── CSV export (in-memory) ───────────────────────────────────────────────────

@app.get("/api/export")
async def api_export(motor_id: int = Query(1)):
    if motor_id not in MOTORS:
        motor_id = 1
    csv_data = _build_csv(motor_id)
    ts = time.strftime("%Y%m%d_%H%M%S")
    return Response(
        content=csv_data,
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="motor{motor_id}_{ts}.csv"'},
    )


# ── Config ───────────────────────────────────────────────────────────────────

@app.get("/api/config")
async def api_config():
    return {"thresholds": CFG["thresholds"], "dashboard": CFG["dashboard"]}


# ── DB stats ─────────────────────────────────────────────────────────────────

@app.get("/api/db-stats")
async def db_stats(motor_id: int = Query(None)):
    """Row counts and date ranges, optionally filtered by motor_id."""
    result = {}
    tables = ["energy", "tachometer", "vibration"]
    p = _ph()
    conn = _db_conn()
    try:
        with conn.cursor() as cur:
            for t in tables:
                if motor_id is not None:
                    cur.execute(
                        f"SELECT COUNT(*), MIN(dt), MAX(dt) FROM {t} WHERE motor_id={p}",
                        (motor_id,),
                    )
                else:
                    cur.execute(
                        f"SELECT COUNT(*), MIN(dt), MAX(dt) FROM {t}"
                    )
                row = cur.fetchone()
                result[t] = {"rows": row[0], "oldest": row[1], "newest": row[2]}
    except Exception as e:
        return {"error": str(e)}
    finally:
        _db_release(conn)
    return result


# ── DB query ─────────────────────────────────────────────────────────────────

@app.get("/api/db-query")
async def db_query(
    table: str = "energy",
    motor_id: int = Query(1),
    start: str = None,
    end: str = None,
    limit: int = 1000,
):
    if table not in ("energy", "tachometer", "vibration"):
        return {"error": "Invalid table name"}
    limit = min(int(limit), 10000)
    p = _ph()
    conditions, params = [f"motor_id={p}"], [motor_id]
    if start:
        conditions.append(f"dt >= {p}")
        params.append(start)
    if end:
        conditions.append(f"dt <= {p}")
        params.append(end)
    where = "WHERE " + " AND ".join(conditions)
    sql = f"SELECT * FROM {table} {where} ORDER BY ts DESC LIMIT {p}"
    params.append(limit)
    conn = _db_conn()
    try:
        if _USE_PG:
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute(sql, params)
                rows = cur.fetchall()
            return {"table": table, "motor_id": motor_id, "rows": [dict(r) for r in rows]}
        else:
            with conn.cursor(cursor_factory=True) as cur:
                cur.execute(sql, params)
                rows = cur.fetchall()
            return {"table": table, "motor_id": motor_id, "rows": [dict(r) for r in rows]}
    except Exception as e:
        return {"error": str(e)}
    finally:
        _db_release(conn)


# ── DB CSV export ────────────────────────────────────────────────────────────

@app.get("/api/db-export")
async def db_export(
    table: str = "energy",
    motor_id: int = Query(1),
    start: str = None,
    end: str = None,
):
    if table not in ("energy", "tachometer", "vibration"):
        return Response("Invalid table", status_code=400)
    p = _ph()
    conditions, params = [f"motor_id={p}"], [motor_id]
    if start:
        conditions.append(f"dt >= {p}")
        params.append(start)
    if end:
        conditions.append(f"dt <= {p}")
        params.append(end)
    where = "WHERE " + " AND ".join(conditions)
    sql = f"SELECT * FROM {table} {where} ORDER BY ts ASC"
    conn = _db_conn()
    try:
        if _USE_PG:
            df = pd.read_sql_query(sql, conn, params=params)
        else:
            df = pd.read_sql_query(sql, conn._conn, params=params)
        buf = StringIO()
        df.to_csv(buf, index=False)
        ts = time.strftime("%Y%m%d_%H%M%S")
        return Response(
            content=buf.getvalue(),
            media_type="text/csv",
            headers={
                "Content-Disposition": f'attachment; filename="motor{motor_id}_{table}_{ts}.csv"'
            },
        )
    except Exception as e:
        return Response(str(e), status_code=500)
    finally:
        _db_release(conn)


# =============================================================================
# 13.  ENTRY POINT
# =============================================================================

if __name__ == "__main__":
    host = os.environ.get("HOST", CFG["dashboard"].get("host", "0.0.0.0"))
    port = int(os.environ.get("PORT", CFG["dashboard"].get("port", 8000)))
    logger.info("Starting Motor Condition Monitoring API on http://%s:%d", host, port)
    uvicorn.run(app, host=host, port=port, log_level="warning")