import os, sys, tempfile
HERE = os.path.dirname(os.path.abspath(__file__))
import atexit, shutil
os.environ["PROXIMITY_RUN_DIR"] = tempfile.mkdtemp(prefix="proximity-test-")
atexit.register(shutil.rmtree, os.environ["PROXIMITY_RUN_DIR"], True)
sys.path.insert(0, os.path.dirname(HERE))
import proximityd as p
ok = []
def check(n, c): ok.append(c); print(("PASS " if c else "FAIL ") + n)

# The login screen may only open on proof from this very sample. The hysteresis
# that keeps the desktop from flapping must never keep the login screen open.
p.Daemon.background_link = False
vals, unl_state, secure, unl = {}, [True], [True], []
class FakeBle:
    def __init__(self, mac): self.mac = mac; vals[mac] = None
    def unlocked(self, max_age): return (unl_state[0], 1)
    def median(self, w, m): return vals[self.mac]
    def last(self): return None if vals[self.mac] is None else (p.mono(), vals[self.mac])
class FakeDisc:
    def ensure(self): return True
p.BleRssi, p.DiscoveryKeeper = FakeBle, FakeDisc
p.SecureLink.ensure = lambda self: secure[0]
clock = [3_000_000.0]
p.boot_time = lambda: 2_999_000
p.kill_switch_on = lambda u: False
p.graphical_sessions = lambda u: {}          # login screen: nobody logged in
p.notify = lambda *a: True
p.run = lambda cmd, timeout=10: unl.append(cmd)
p.subprocess.run = lambda *a, **k: None
os.makedirs(p.RUN_DIR, exist_ok=True); p.write_atomic(p.LAST_PASSWORD_FILE, f"{int(clock[0])}\n")
def state(): return open(p.STATE_FILE).read().split()
def steps(d, n=1):
    for _ in range(n): d.step(); clock[0] += 2
def fresh(conf):
    cfg = p.load_config(os.path.join(HERE, conf))
    secure[0], unl_state[0] = True, True
    d = p.Daemon(cfg, now=lambda: clock[0])
    for m in vals: vals[m] = -33
    steps(d, 5)
    return d, cfg

d, cfg = fresh("conf_ble")
check("phone near, password used -> allowed", state()[0] == "allowed")
secure[0] = False; steps(d)
check("iPhone link lost -> denied at once, not after 30 s", state()[0] == "denied" and state()[2] == "no-secure-link")
check("...while the desktop still counts as present (no flapping)", d.present)
secure[0] = True; steps(d)
check("link back and near -> allowed again", state()[0] == "allowed")
vals[cfg["device"]] = -45; steps(d)
check("signal below the near threshold -> denied at once", d.present and state()[0] == "denied")
vals[cfg["device"]] = None; steps(d)
check("no readings -> denied at once", state()[0] == "denied")

d, cfg = fresh("conf_watch")
check("unlocked watch near -> allowed", state()[0] == "allowed" and d.dist_src == "watch")
for value, name in ((False, "locked"), (None, "lock state unknown")):
    unl_state[0] = value; got = set()
    for _ in range(450): steps(d); got.add(state()[0])      # 15 minutes on the desk
    check(f"watch {name} on the desk -> denied from the first sample on", got == {"denied"})
    unl_state[0] = True; steps(d, 3)

check("login screen (no session) -> checks every `interval`, not `idle_interval`",
      d.present and d.next_interval() == d.cfg["interval"] < d.cfg["idle_interval"])
sys.exit(0 if all(ok) else 1)
