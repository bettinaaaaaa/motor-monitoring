"""
em2m_rs485_reader.py  –  EM2M HTTP fetcher
===========================================
RS485 is on the Raspberry Pi running em2m_flask_server.py.
This module polls that server's /api/latest endpoint.

Configure in config.yaml:
    energy_meter:
      url: "http://<PI_IP>:5002/api/latest"
      timeout_sec: 2
"""
import time
import logging
from typing import Dict, Any

logger = logging.getLogger(__name__)

_CONFIG = {
    "url":     "http://127.0.0.1:5002/api/latest",
    "timeout": 2,
}

_client = None   # kept for compatibility with api_server.py error handler


def configure(url="http://127.0.0.1:5002/api/latest",
              timeout_sec=2, **kwargs) -> None:
    _CONFIG["url"]     = url
    _CONFIG["timeout"] = int(timeout_sec or 2)
    logger.info("EM2M HTTP fetcher configured: %s", _CONFIG["url"])


def get_latest_data() -> Dict[str, Any]:
    """
    Fetch latest EM2M readings from em2m_flask_server.py.
    Raises requests.exceptions.RequestException on network error.
    """
    try:
        import requests
    except ImportError:
        raise ImportError("requests not installed. Run: pip install requests")

    resp = requests.get(_CONFIG["url"], timeout=_CONFIG["timeout"])
    resp.raise_for_status()
    raw = resp.json()

    if not isinstance(raw, dict):
        raise ValueError(f"Unexpected response from EM2M server: {type(raw)}")

    if raw.get("status") == "ERROR":
        raise ConnectionError(f"EM2M server error: {raw.get('error')}")

    # Strip meta keys not needed by dashboard
    for key in ("mock_mode", "readings", "status", "error"):
        raw.pop(key, None)
    raw["timestamp"] = time.time()
    return raw