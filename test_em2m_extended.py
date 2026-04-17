import serial, time, struct

PORT = 'COM3'
BAUD = 9600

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

def make_request(slave, fc, addr, count):
    req = bytes([slave, fc, addr >> 8, addr & 0xFF, count >> 8, count & 0xFF])
    crc = crc16(req)
    return req + bytes([crc & 0xFF, crc >> 8])

def try_request(s, req):
    s.flushInput()
    s.write(req)
    time.sleep(0.3)
    n = s.in_waiting
    return s.read(n).hex() if n else None

print("=" * 56)
print("  EM2M Extended Diagnostic")
print("=" * 56)

try:
    s = serial.Serial(PORT, BAUD, parity='N', stopbits=1, bytesize=8, timeout=1)
    print(f"Port {PORT} opened OK\n")
except Exception as e:
    print(f"Cannot open {PORT}: {e}")
    input("Press Enter to exit...")
    exit()

# Try FC04 (input registers) and FC03 (holding registers)
# at address 20 (voltage) for slave IDs 1-5
print("Trying FC04 (input registers) and FC03 (holding registers)...")
print("-" * 56)
found = False
for slave in range(1, 6):
    for fc in [4, 3]:
        req = make_request(slave, fc, 20, 2)
        resp = try_request(s, req)
        status = resp if resp else "no response"
        print(f"  slave={slave} FC={fc:02d}: {status}")
        if resp:
            found = True
            print(f"  *** GOT RESPONSE! slave={slave} FC={fc} ***")
            # Try to decode as float swapped
            try:
                raw = bytes.fromhex(resp)
                if len(raw) >= 7:
                    regs = struct.unpack('>HH', raw[3:7])
                    v = struct.unpack('>f', struct.pack('>HH', regs[1], regs[0]))[0]
                    print(f"  Decoded voltage: {v:.2f} V")
            except Exception as ex:
                print(f"  Decode error: {ex}")

if not found:
    print()
    print("No response from any combination.")
    print()
    print("Trying broadcast address (slave=0)...")
    for fc in [4, 3]:
        req = make_request(0, fc, 20, 2)
        resp = try_request(s, req)
        print(f"  slave=0 FC={fc:02d}: {resp if resp else 'no response'}")

    print()
    print("Listening for any spontaneous data from meter (5 seconds)...")
    s.flushInput()
    start = time.time()
    received = b''
    while time.time() - start < 5:
        n = s.in_waiting
        if n:
            received += s.read(n)
        time.sleep(0.1)
    if received:
        print(f"Meter sent data spontaneously: {received.hex()}")
    else:
        print("Meter sent nothing — RS485 line is completely silent")
        print()
        print("CONCLUSION: Adapter is not reaching meter terminals.")
        print("Check: wire firmly seated in meter terminals 5 and 6?")

s.close()
print()
input("Press Enter to exit...")
