#!/usr/bin/env bash
# =============================================================
#  TVS Next – Equipment Monitoring Dashboard  (Raspberry Pi)
#  Run: chmod +x start_dashboard.sh && ./start_dashboard.sh
# =============================================================

set -e
cd "$(dirname "$0")"

echo ""
echo " ============================================================"
echo "  TVS Next | Real-time Equipment Monitoring Dashboard"
echo " ============================================================"
echo ""

# ── 1. Start the RDL850 vibration receiver in the background ──────────────────
echo " [1] Starting RDL850 vibration receiver on port 5000..."
python3 _rdl_extracted/DashBoard/vibration_app.py &
VIB_PID=$!
sleep 2
echo "     Receiver PID: $VIB_PID"

# ── 2. Launch Streamlit dashboard ─────────────────────────────────────────────
echo " [2] Launching Streamlit dashboard on port 8501..."
echo ""
echo "     Access at:  http://$(hostname -I | awk '{print $1}'):8501"
echo ""

python3 -m streamlit run dashboard.py \
  --server.headless true \
  --server.address 0.0.0.0 \
  --server.port 8501 \
  --server.fileWatcherType none \
  -- --config config.yaml

# On exit, also stop the vibration receiver
kill $VIB_PID 2>/dev/null || true
echo " Stopped vibration receiver."
