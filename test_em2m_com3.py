import serial, time

s = serial.Serial('COM3', 9600, parity='N', stopbits=1, bytesize=8, timeout=2)
s.flushInput()
print("Port opened OK")

request = bytes([0x01, 0x04, 0x00, 0x14, 0x00, 0x02, 0x70, 0x0A])
print("Sending request...")
s.write(request)
time.sleep(0.5)

n = s.in_waiting
if n > 0:
    resp = s.read(n)
    print("Response:", resp.hex())
else:
    print("No response at 9600 baud, trying 19200...")
    s.baudrate = 19200
    s.flushInput()
    s.write(request)
    time.sleep(0.5)
    n = s.in_waiting
    print("19200 response:", s.read(n).hex() if n else "No response either")

s.close()
input("Press Enter to exit...")
