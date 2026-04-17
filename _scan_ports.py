import serial.tools.list_ports
ports = serial.tools.list_ports.comports()
if not ports:
    print("No COM ports found.")
for p in sorted(ports, key=lambda x: x.device):
    vid = hex(p.vid) if p.vid else "none"
    pid = hex(p.pid) if p.pid else "none"
    print(f"{p.device:<10}  vid={vid:<8}  pid={pid:<8}  desc={p.description}")
    print(f"           hwid={p.hwid}")
