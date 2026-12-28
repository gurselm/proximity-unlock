import os, sys, tempfile
HERE = os.path.dirname(os.path.abspath(__file__))
import atexit, shutil
os.environ["PROXIMITY_RUN_DIR"] = tempfile.mkdtemp(prefix="proximity-test-")
atexit.register(shutil.rmtree, os.environ["PROXIMITY_RUN_DIR"], True)
sys.path.insert(0, os.path.dirname(HERE))
import os, sys, struct, threading, time
from collections import deque
import proximityd as p
ok = []
def check(n, c): ok.append(c); print(("PASS " if c else "FAIL ") + n)
# ESPHome README example: 4c00 10 05 01 98 86b356, plus a Flags AD and a second Apple TLV
mfr = bytes.fromhex("4c00" "1005" "0198" "86b356" "0c0e" + "00" * 14)
eir = bytes([2, 0x01, 0x1A]) + bytes([len(mfr) + 1, 0xFF]) + mfr
t = p.apple_tlvs(eir)
check("parses Apple TLVs", [x[0] for x in t] == [0x10, 0x0c])
check("nearby value", t[0][1] == bytes.fromhex("019886b356"))
check("describe", "flags 0x98" in p.describe_nearby(t[0][1]) and "action 0x1" in p.describe_nearby(t[0][1]))
check("non-Apple mfr ignored", p.apple_tlvs(bytes([5, 0xFF, 0x06, 0x00, 1, 2])) == [])
check("truncated AD safe", p.apple_tlvs(bytes([9, 0xFF, 0x4C])) == [])
# full mgmt Device Found event through BleRssi.handle
class NoThread(p.BleRssi):
    def __init__(self, mac):
        self.mac, self.readings, self.keep, self.lock, self.error = mac, deque(), 60, threading.Lock(), None
        self.started, self.apple = p.mono(), None
mac = "66:55:44:33:22:11"
addr = bytes(int(x, 16) for x in reversed(mac.split(":")))
params = addr + bytes([1]) + struct.pack("<bIH", -45, 0, len(eir)) + eir
ev = struct.pack("<HHH", 0x0012, 0, len(params)) + params
b = NoThread(mac); b.handle(ev, 5.0)
check("handle stores rssi", list(b.readings) == [(5.0, -45)])
check("handle stores apple data", b.apple and b.apple[1] == -45 and b.apple[2][0][0] == 0x10)
def event(flags, rssi=-45):
    m = bytes.fromhex("4c00" "1005" "2d") + bytes([flags]) + bytes.fromhex("c96423")
    e = bytes([len(m) + 1, 0xFF]) + m
    pr = addr + bytes([1]) + struct.pack("<bIH", rssi, 0, len(e)) + e
    return struct.pack("<HHH", 0x0012, 0, len(pr)) + pr
w = NoThread(mac); now = p.mono()
check("no apple data -> unknown", w.unlocked(300) == (None, None))
w.handle(event(0x98), now); check("flags 0x98 -> unlocked", w.unlocked(300, now)[0] is True)
w.handle(event(0x18), now); check("flags 0x18 -> locked", w.unlocked(300, now)[0] is False)
check("flag older than max age -> unknown", w.unlocked(300, now + 400)[0] is None)
# a resume forgets the lock flag too: only a flag from after it counts
b = NoThread(mac); now = p.mono(); b.handle(ev, now)
check("flag before the sleep: unlocked", b.unlocked(300, now + 1)[0] is True)
b.clear()
check("after clear() (resume) -> lock state unknown", b.unlocked(300, now + 1)[0] is None)
b.handle(ev, now + 2)
check("new advertisement -> known again", b.unlocked(300, now + 3)[0] is True)
class Slow:
    sock, last_error = None, None
    def ensure(self): time.sleep(0.4); return True
bl = p.BackgroundLink(Slow(), retry=0.1); time.sleep(0.6)
was = bl.up; bl.wake()
check("resume: the iPhone link must be checked again before it counts", was and bl.ensure() is False)
time.sleep(0.9); check("...and counts once it was", bl.ensure() is True)
sys.exit(0 if all(ok) else 1)
