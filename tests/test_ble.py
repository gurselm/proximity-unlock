import os, sys, tempfile
HERE = os.path.dirname(os.path.abspath(__file__))
import atexit, shutil
os.environ["PROXIMITY_RUN_DIR"] = tempfile.mkdtemp(prefix="proximity-test-")
atexit.register(shutil.rmtree, os.environ["PROXIMITY_RUN_DIR"], True)
sys.path.insert(0, os.path.dirname(HERE))
import time
import os, sys, struct
import proximityd as p
p.Daemon.background_link = False  # drive the iPhone link synchronously
ok = []
def check(n, c): ok.append(c); print(("PASS " if c else "FAIL ") + n)
def pkt(mac, atype, rssi, opcode=0x0012):
    addr = bytes(int(x, 16) for x in reversed(mac.split(":")))
    params = addr + bytes([atype]) + struct.pack("<bIH", rssi, 0, 0)
    return struct.pack("<HHH", opcode, 0, len(params)) + params
class NoThread(p.BleRssi):
    def __init__(self, mac):
        from collections import deque; import threading
        self.mac, self.readings, self.keep, self.lock, self.error = mac, deque(), 60, threading.Lock(), None
b = NoThread("11:22:33:44:55:66")
b.handle(pkt("11:22:33:44:55:66", 1, -35), 100)
b.handle(pkt("AA:BB:CC:DD:EE:01", 1, -20), 100)   # other device
b.handle(pkt("11:22:33:44:55:66", 0, -10), 100)   # BR/EDR inquiry result, ignore
b.handle(pkt("11:22:33:44:55:66", 2, -127), 100)  # invalid rssi
b.handle(pkt("11:22:33:44:55:66", 1, -30, opcode=0x000B), 100)  # other event
check("parses only the iPhone's LE Device Found events", [r for _, r in b.readings] == [-35])
b.handle(pkt("11:22:33:44:55:66", 1, -45), 104); b.handle(pkt("11:22:33:44:55:66", 2, -40), 108)
check("median over window", b.median(12, 2, now=108) == -40)
check("old readings drop out of window", b.median(12, 2, now=118) is None)
check("needs min readings", b.median(3, 2, now=108) is None)
# daemon decisions in BLE mode
cfg = p.load_config(os.path.join(HERE, "conf_ble"))
class FakeBle:
    val = None
    def __init__(self, mac): pass
    silent = 0  # seconds since the last reading
    def median(self, w, m): return FakeBle.val
    def last(self): return (p.mono() - FakeBle.silent, -40)
class FakeDisc:
    def ensure(self): return True
p.BleRssi, p.DiscoveryKeeper = FakeBle, FakeDisc
p.SecureLink.ensure = lambda self: secure[0]
secure = [True]
d = p.Daemon(cfg)
FakeBle.val = -38; check("BLE near above threshold", d.sample()[0] is True)
FakeBle.val = -62; check("BLE far below threshold", d.sample()[0] is False)
FakeBle.val = None; FakeBle.silent = 30
r = d.sample(); check("BLE gap of 30s = neither near nor far", r[0] is False and r[2] is False)
FakeBle.silent = 130
r = d.sample(); check("BLE gap of 130s = far", r[0] is False and r[2] is True)
FakeBle.val = -30; secure[0] = False
check("strong BLE but no secure link = far (spoofed/replayed adverts)", d.sample()[0] is False)
# real BleRssi: no readings yet right after start -> not silent, not far
def fresh(age):
    x = NoThread("11:22:33:44:55:66"); x.started = p.mono() - age; return x
r = d.ble_eval(fresh(0), "iPhone", -40, -50)
check("fresh start, no readings yet -> not far, not silent", r[2] is False and r[3] is False)
r = d.ble_eval(fresh(200), "iPhone", -40, -50)
check("no readings 200s after start -> silent, far", r[2] is True and r[3] is True)
# walking back: weak readings, then two strong ones -> near right away
m = "11:22:33:44:55:66"; b3 = fresh(60); t0 = p.mono()
for age, v in ((11, -80), (9, -78), (7, -76), (3, -45), (1, -44)):
    b3.handle(pkt(m, 1, v), t0 - age)
r = d.ble_eval(b3, "watch", -50, -55)
check("2 strong readings after weak ones -> near (median alone would still say no)",
      r[0] is True and b3.median(12, 2) < -50)
b3.handle(pkt(m, 1, -70), t0)
check("latest reading weak again -> not near", d.ble_eval(b3, "watch", -50, -55)[0] is False)
# link RSSI readings added directly count like advertisements
b4 = fresh(60); t1 = p.mono()
b4.handle(pkt(m, 1, -75), t1 - 6); b4.add(-46, t1 - 2); b4.add(-44, t1)
check("link rssi readings via add() -> near", d.ble_eval(b4, "watch", -50, -55)[0] is True)
# --- watch link RSSI via mgmt Get Connection Information
class FakeSock:
    def __init__(self): self.sent = []
    def send(self, b): self.sent.append(b); return len(b)
w = NoThread("66:55:44:33:22:11"); w.sock, w.link_last = FakeSock(), None
check("request_conn_info sends the mgmt command", w.request_conn_info() and
      w.sock.sent[0] == bytes.fromhex("3100" "0000" "0700") + bytes.fromhex("112233445566") + b"\x01")
def reply(mac, rssi, status=0, cmd=0x0031):
    a = bytes(int(x, 16) for x in reversed(mac.split(":")))
    params = struct.pack("<HB", cmd, status) + a + bytes([1]) + struct.pack("<bbb", rssi, 4, 8)
    return struct.pack("<HHH", 0x0001, 0, len(params)) + params
w.handle(reply("66:55:44:33:22:11", -44), 50.0)
check("reply adds a link reading", list(w.readings) == [(50.0, -44)] and w.link_last == 50.0)
w.handle(reply("AA:BB:CC:DD:EE:01", -30), 51.0)
w.handle(reply("66:55:44:33:22:11", -30, status=2), 52.0)     # not connected
w.handle(reply("66:55:44:33:22:11", 127), 53.0)                # RSSI unknown
w.handle(reply("66:55:44:33:22:11", -30, cmd=0x0012), 54.0)    # other command's reply
check("ignores other devices, errors, unknown RSSI, other commands", len(w.readings) == 1)
w.sock = None
check("no socket yet -> request is skipped", w.request_conn_info() is False)

# --- adaptive check interval
d2 = p.Daemon(cfg); d2.cfg = dict(cfg, interval=1, idle_interval=5)
d2.present, d2.sessions = True, {"3": False}
check("here and unlocked -> check every 5 s", d2.next_interval() == 5)
d2.sessions = {"3": True}
check("screen locked -> check every second", d2.next_interval() == 1)
d2.present, d2.sessions = False, {"3": False}
check("away -> check every second", d2.next_interval() == 1)
sys.exit(0 if all(ok) else 1)
