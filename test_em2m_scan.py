import serial, time, struct

PORT   = 'COM3'
BAUD   = 9600
SLAVE  = 1

def crc16(data):
    crc = 0xFFFF
    for b in data:
        crc ^= b
        for _ in range(8):
            if crc & 0x0001:
                crc = (crc >> 1) ^ 0xA001
            else:
                crc >>= 1
    return crc & 0xFFFF

def read_regs(s, fc, addr, count=2):
    req = bytes([SLAVE, fc, addr >> 8, addr & 0xFF, count >> 8, count & 0xFF])
    crc = crc16(req)
    req += bytes([crc & 0xFF, crc >> 8])
    s.flushInput()
    s.write(req)
    time.sleep(0.2)
    n = s.in_waiting
    raw = s.read(n) if n else b''
    if len(raw) >= 7 and raw[0] == SLAVE and raw[1] == fc:
        regs = struct.unpack('>HH', raw[3:7])
        return regs
    return None

def decode_float_swapped(regs):
    try:
        v = struct.unpack('>f', struct.pack('>HH', regs[1], regs[0]))[0]
        if v != v or abs(v) > 1_000_000:
            return None
        return round(v, 3)
    except:
        return None

def decode_float_normal(regs):
    try:
        v = struct.unpack('>f', struct.pack('>HH', regs[0], regs[1]))[0]
        if v != v or abs(v) > 1_000_000:
            return None
        return round(v, 3)
    except:
        return None

s = serial.Serial(PORT, BAUD, parity='N', stopbits=1, bytesize=8, timeout=1)
print(f"Scanning EM2M registers on {PORT}...")
print("Looking for value ~240 (voltage)")
print("=" * 70)
print(f"{'Addr':>6}  {'FC':>3}  {'Reg0':>6}  {'Reg1':>6}  {'Swapped':>10}  {'Normal':>10}")
print("-" * 70)

for addr in range(0, 70, 2):
    for fc in [4, 3]:
        regs = read_regs(s, fc, addr)
        if regs:
            swapped = decode_float_swapped(regs)
            normal  = decode_float_normal(regs)
            # Highlight if either decode is close to 240V or 50Hz
            flag = ""
            if swapped and (200 < swapped < 280 or 45 < swapped < 55):
                flag = " ← VOLTAGE/FREQ?"
            if normal  and (200 < normal  < 280 or 45 < normal  < 55):
                flag = " ← VOLTAGE/FREQ?"
            print(f"  {addr:4d}  FC{fc}  {regs[0]:6d}  {regs[1]:6d}  {str(swapped):>10}  {str(normal):>10}{flag}")
        time.sleep(0.05)

s.close()
print("=" * 70)
input("Done — press Enter to exit...")
