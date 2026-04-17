"""
=============================================================================
vibration_flask_server.py  –  RDL850 Vibration Receiver
=============================================================================
Run this FIRST, before starting the FastAPI dashboard.

    python vibration_flask_server.py

The RDL850 sensor pushes data to:
    POST  http://<LAPTOP-IP>:5000/api/vibration-data

The dashboard polls:
    GET   http://127.0.0.1:5000/api/latest

FIREWALL:
    Allow inbound port 5000 in Windows Firewall.
=============================================================================
"""

from flask import Flask, request, jsonify
from datetime import datetime
import sys
import io
import threading
import time
import math

# Try to import optional libraries
try:
    from flask_cors import CORS
    _CORS = True
except ImportError:
    _CORS = False

try:
    from flask_socketio import SocketIO, emit
    _SOCKETIO = True
except ImportError:
    _SOCKETIO = False

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8')

# =============================================================================
# CONFIGURATION
# =============================================================================
HOST        = "0.0.0.0"
PORT        = 5000
BUFFER_SIZE = 2000

VIB_THR = {'NORMAL': 2.0, 'WARNING': 4.5, 'CRITICAL': 7.0}

# =============================================================================
# FLASK + OPTIONAL SOCKETIO
# =============================================================================
app = Flask(__name__)
app.config['SECRET_KEY'] = 'tvsnext-sensor-key'

if _CORS:
    CORS(app)

if _SOCKETIO:
    socketio = SocketIO(app, cors_allowed_origins="*", async_mode='threading')
else:
    socketio = None

# =============================================================================
# THREAD-SAFE STATE
# =============================================================================
_lock = threading.Lock()

_vib_latest = {
    'RDL850': 'N/A', 'Freq': '0.00', 'Vel': '0.00', 'vAvg': '0.00',
    'xRaw': 2048, 'yRaw': 2048, 'zRaw': 2048,
    'timestamp': None, 'sensor_status': 'WAITING',
}
_vib_stats = {
    'total_readings': 0, 'start_time': None, 'last_reading': None,
    'peak_x': 0.0, 'peak_y': 0.0, 'peak_z': 0.0, 'health_status': 'NORMAL',
    'last_sensor_ip': '',
}
_alarm_active = False


# =============================================================================
# VIBRATION HELPERS
# =============================================================================
def _add_vib(data: dict, ip: str = '') -> None:
    global _alarm_active
    with _lock:
        ts = datetime.now()
        _vib_latest.update(data)
        _vib_latest['timestamp']     = ts.isoformat()
        _vib_latest['sensor_status'] = 'ACTIVE'

        xRaw = float(data.get('xRaw', 2048))
        yRaw = float(data.get('yRaw', 2048))
        zRaw = float(data.get('zRaw', 2048))
        x = (xRaw - 2048) * 0.01
        y = (yRaw - 2048) * 0.01
        z = (zRaw - 2048) * 0.01

        _vib_stats['total_readings'] += 1
        _vib_stats['last_reading']    = ts.isoformat()
        _vib_stats['peak_x'] = max(_vib_stats['peak_x'], abs(x))
        _vib_stats['peak_y'] = max(_vib_stats['peak_y'], abs(y))
        _vib_stats['peak_z'] = max(_vib_stats['peak_z'], abs(z))
        if ip:
            _vib_stats['last_sensor_ip'] = ip
        if _vib_stats['start_time'] is None:
            _vib_stats['start_time'] = ts.isoformat()

        vel = float(data.get('Vel', 0) or 0)
        mx  = max(abs(x), abs(y), abs(z), vel)
        if mx >= VIB_THR['CRITICAL']:
            _vib_stats['health_status'] = 'CRITICAL'; _alarm_active = True
        elif mx >= VIB_THR['WARNING']:
            _vib_stats['health_status'] = 'WARNING';  _alarm_active = True
        else:
            _vib_stats['health_status'] = 'NORMAL';   _alarm_active = False


def _vib_snapshot():
    with _lock:
        return _vib_latest.copy(), _vib_stats.copy(), _alarm_active


# =============================================================================
# ROUTES — Vibration receiver
# =============================================================================
@app.route('/api/vibration-data', methods=['POST'])
@app.route('/vibration-data',     methods=['POST'])
def receive_vibration():
    try:
        data = request.get_json(force=True, silent=True)
        if not data:
            return jsonify({'status': 'ERROR', 'message': 'No JSON'}), 400
        _add_vib(data, request.remote_addr)
        _, stats, alarm = _vib_snapshot()
        if socketio:
            socketio.emit('sensor_update', {
                'data': data, 'timestamp': _vib_latest['timestamp'],
                'reading_number': stats['total_readings']
            })
        return jsonify({'status': 'OK', 'reading_number': stats['total_readings'],
                        'health': stats['health_status'], 'alarm': alarm}), 200
    except Exception as e:
        return jsonify({'status': 'ERROR', 'message': str(e)}), 500


@app.route('/api/latest')
def get_latest():
    """
    Dashboard polls this endpoint.

    Returns:
    {
        "vibration": { "RDL850":"F","Freq":"2.70","Vel":"5.83","vAvg":"11.68",
                       "xRaw":1921,"yRaw":1925,"zRaw":2294,
                       "timestamp":"...","sensor_status":"ACTIVE" },
        "stats":     { "total_readings":42, "health_status":"NORMAL", ... },
        "alarm":     false
    }
    """
    vib_lat, vib_stats, alarm = _vib_snapshot()
    return jsonify({
        'vibration': vib_lat,
        'stats':     vib_stats,
        'alarm':     alarm,
    })


@app.route('/health')
def health():
    vib_lat, vib_stats, alarm = _vib_snapshot()
    return jsonify({
        'status': 'HEALTHY', 'service': 'TVS Next Multi-Sensor Receiver',
        'vibration_sensor': vib_lat['sensor_status'],
        'health_status':    vib_stats['health_status'],
        'alarm':            alarm,
    })


@app.route('/')
def index():
    import socket
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(('8.8.8.8', 80)); ip = s.getsockname()[0]; s.close()
    except Exception:
        ip = '<unknown>'
    return jsonify({
        'service': 'TVS Next Multi-Sensor Receiver',
        'endpoints': {
            'POST vibration': f'http://{ip}:{PORT}/api/vibration-data',
            'GET latest':     f'http://127.0.0.1:{PORT}/api/latest',
            'GET health':     f'http://127.0.0.1:{PORT}/health',
        }
    })


# Optional: WebSocket handlers (if flask-socketio installed)
if _SOCKETIO:
    @socketio.on('connect')
    def _ws_connect():
        vib_lat, vib_stats, alarm = _vib_snapshot()
        emit('sensor_update', {'data': vib_lat, 'reading_number': vib_stats['total_readings']})

    @socketio.on('disconnect')
    def _ws_disconnect():
        pass


# =============================================================================
# STARTUP BANNER
# =============================================================================
def _banner():
    import socket
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(('8.8.8.8', 80)); ip = s.getsockname()[0]; s.close()
    except Exception:
        ip = '<run ipconfig>'

    print()
    print('=' * 56)
    print('  TVS Next — RDL850 Vibration Receiver')
    print('=' * 56)
    print(f'  Listening on  :  http://0.0.0.0:{PORT}')
    print()
    print('  >> Configure RDL850 sensor to POST to:')
    print(f'       http://{ip}:{PORT}/api/vibration-data')
    print()
    print('  >> Dashboard polls:')
    print(f'       http://127.0.0.1:{PORT}/api/latest')
    print('=' * 56)
    print('  Waiting for data...  (Ctrl+C to stop)')
    print()


# =============================================================================
# MAIN
# =============================================================================
if __name__ == '__main__':
    _banner()

    if _SOCKETIO:
        socketio.run(app, host=HOST, port=PORT, debug=False,
                     allow_unsafe_werkzeug=True)
    else:
        app.run(host=HOST, port=PORT, debug=False, threaded=True)
