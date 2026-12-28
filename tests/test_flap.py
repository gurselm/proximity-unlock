import os, sys, tempfile
HERE = os.path.dirname(os.path.abspath(__file__))
import atexit, shutil
os.environ["PROXIMITY_RUN_DIR"] = tempfile.mkdtemp(prefix="proximity-test-")
atexit.register(shutil.rmtree, os.environ["PROXIMITY_RUN_DIR"], True)
sys.path.insert(0, os.path.dirname(HERE))
import os, sys, time
import proximityd as p
p.Daemon.background_link = False  # drive the iPhone link synchronously
ok = []
def check(n, c): ok.append(c); print(("PASS " if c else "FAIL ") + n)
cfg = p.load_config(os.path.join(HERE, "conf_ble"))
class FakeBle:
    val = None
    def __init__(self, mac): pass
    silent = 0  # seconds since the last reading
    def median(self, w, m): return FakeBle.val
    lastval = -40
    def last(self): return (p.mono() - FakeBle.silent, FakeBle.lastval)
class FakeDisc:
    def ensure(self): return True
p.BleRssi, p.DiscoveryKeeper = FakeBle, FakeDisc
secure = [True]
p.SecureLink.ensure = lambda self: secure[0]
p.SecureLink.alive = lambda self: secure[0]
clock = [2_000_000.0]; sess = {"3": False}; unl = []
p.boot_time = lambda: 1_999_000
p.kill_switch_on = lambda u: False
p.graphical_sessions = lambda u: dict(sess)
p.notify = lambda *a: True
def fake_run(cmd, timeout=10):
    if cmd[:2] == ["loginctl", "unlock-session"]: unl.append(cmd[2]); sess[cmd[2]] = False
p.run = fake_run; p.subprocess.run = lambda *a, **k: None
os.makedirs(p.RUN_DIR, exist_ok=True); p.write_atomic(p.LAST_PASSWORD_FILE, f"{int(clock[0])}\n")
d = p.Daemon(cfg, now=lambda: clock[0])
def run_for(seconds, val):
    FakeBle.val = val
    for _ in range(int(seconds / 2)):
        FakeBle.silent = FakeBle.silent + 2 if val is None else 0
        if val is not None: FakeBle.lastval = val
        d.step(); clock[0] += 2
run_for(6, -33); check("phone near -> present", d.present)
sess["3"] = True                                  # user locks screen at desk
run_for(20, -45)                                  # pocketed: weaker, between thresholds
run_for(10, -36)
check("lock at desk + weaker readings (-45) -> stays locked", sess["3"] and not unl)
run_for(20, None)                                 # locked phone goes quiet 20s
run_for(10, -35)
check("readings stop for 20s -> still present, stays locked", d.present and sess["3"] and not unl)
run_for(20, -55); run_for(6, -33)
check("dips below -50 for only 20s -> stays locked", sess["3"] and not unl)
run_for(40, -60)
check("really away (below -50 for 40s) -> away", not d.present)
run_for(6, -34)
check("comes back -> unlocks once", unl == ["3"] and not sess["3"])
sess["3"] = True; run_for(90, None); run_for(6, -34)
check("locked phone in pocket silent 90s, then wakes -> stays locked", unl == ["3"] and sess["3"])
run_for(130, None); run_for(6, -34)
check("phone silent 130s, then back -> unlocks", unl == ["3", "3"])
sess["3"] = True; secure[0] = False; run_for(34, -30); secure[0] = True; run_for(6, -33)
check("secure link lost 34s (phone out of classic range) then back -> unlocks", len(unl) == 3)
# walking away: deep readings, but every other sample has too few for a median
sess["3"] = True; n = len(unl)
for _ in range(10): run_for(2, -80); run_for(2, None)
check("walk away with gaps between readings -> away within 40s", not d.present)
run_for(6, -33)
check("back after gappy walk-away -> unlocks", len(unl) == n + 1)
# daemon restarts while the screen is locked and the phone is at the desk
sess["3"] = True; n = len(unl)
d = p.Daemon(cfg, now=lambda: clock[0])
run_for(20, -33)
check("restart at desk with screen locked -> no unlock", d.present and len(unl) == n and sess["3"])
run_for(40, -60); run_for(6, -33)
check("after restart: really away then back -> unlocks", len(unl) == n + 1)
# kill switch on then off at the desk
sess["3"] = True; n = len(unl)
p.kill_switch_on = lambda u: True; run_for(40, -33)
p.kill_switch_on = lambda u: False; run_for(10, -33)
check("kill switch off at desk -> no unlock", len(unl) == n and sess["3"])
# switched off while away, back at the desk, switched on again
run_for(40, -60)
p.kill_switch_on = lambda u: True; run_for(10, -60); run_for(10, -33)
p.kill_switch_on = lambda u: False; run_for(10, -33)
check("kill switch used while away, off at desk -> no unlock", len(unl) == n and sess["3"])
run_for(40, -60); run_for(6, -33)
check("...a real return after that unlocks", len(unl) == n + 1)
# switched on in the middle of a check
sess["3"] = True; run_for(40, -60); n = len(unl); FakeBle.val = -33
d.step(); clock[0] += 2
answers = [False]; p.kill_switch_on = lambda u: answers.pop(0) if answers else True
d.step(); clock[0] += 2
check("kill switch turned on during the check -> no unlock", len(unl) == n and sess["3"])
p.kill_switch_on = lambda u: False
# coming back: last readings strong (near) while the median is still weak (far)
d2 = p.Daemon(cfg, now=lambda: clock[0]); t = 5_000_000.0
for i in range(20): d2.update_presence(False, True, t + 2 * i)      # away for 40 s
d2.update_presence(True, True, t + 42)                              # back: near and "far"
edge = d2.update_presence(True, True, t + 43)
check("return with stale weak median -> unlock edge", edge and d2.present)
d2.update_presence(False, True, t + 44); d2.update_presence(False, True, t + 45)
check("...and no instant flip back to away", d2.present)
sys.exit(0 if all(ok) else 1)
