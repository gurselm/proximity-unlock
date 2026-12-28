import os, sys, tempfile
HERE = os.path.dirname(os.path.abspath(__file__))
import atexit, shutil
os.environ["PROXIMITY_RUN_DIR"] = tempfile.mkdtemp(prefix="proximity-test-")
atexit.register(shutil.rmtree, os.environ["PROXIMITY_RUN_DIR"], True)
sys.path.insert(0, os.path.dirname(HERE))
import proximityd as p
ok = []
def check(n, c): ok.append(c); print(("PASS " if c else "FAIL ") + n)

# The iPhone link is made in the background, so it's "down" for the first
# samples after a start, a resume or the kill switch. That isn't "away".
up, pending, unl, sess, kill = [True], [0], [], {"3": False}, [False]
class Link:
    """BackgroundLink as step() sees it: up again some samples after a reset."""
    def __init__(self, link=None): self.last_error = None; pending[0] = CONNECT
    @property
    def sock(self): return object() if up[0] and not pending[0] else None
    def ensure(self):
        if pending[0]: pending[0] -= 1; return False
        return up[0]
    def close(self): pending[0] = CONNECT
    wake = close
class Ble:
    def __init__(self, mac): pass
    def median(self, w, m): return -33
    def last(self): return (p.mono(), -33)
class Disc:
    def ensure(self): return True
CONNECT = 8
p.BackgroundLink, p.BleRssi, p.DiscoveryKeeper = Link, Ble, Disc
rssi = [2]; p.read_rssi = lambda mac, t=0: (rssi[0], 4)
clock, slept = [3_000_000.0], [0.0]
p.boot_time = lambda: 2_999_000
p.slept_total = lambda: slept[0]
p.mono = lambda: clock[0]
p.kill_switch_on = lambda u: kill[0]
p.graphical_sessions = lambda u: dict(sess)
p.notify = lambda *a: True
def fake_run(cmd, timeout=10):
    if cmd[:2] == ["loginctl", "unlock-session"]: unl.append(cmd[2]); sess[cmd[2]] = False
p.run = fake_run; p.subprocess.run = lambda *a, **k: None
os.makedirs(p.RUN_DIR, exist_ok=True); p.write_atomic(p.LAST_PASSWORD_FILE, f"{int(clock[0])}\n")

for conf, extra in (("conf_classic", {}), ("conf_ble", {"ble_away_seconds": 0})):
    cfg = dict(p.load_config(os.path.join(HERE, conf)), sleep_counts_as_away=False, **extra)
    unl.clear(); up[0] = True; sess["3"] = True
    d = p.Daemon(cfg, now=lambda: clock[0])
    def steps(n):
        for _ in range(n): d.step(); clock[0] += 2
    steps(20); check(f"{conf}: start at the desk, slow connect -> no unlock", d.present and not unl)
    kill[0] = True; steps(5); kill[0] = False; steps(20)
    check(f"{conf}: kill switch off at the desk, slow reconnect -> no unlock", d.present and not unl)
    slept[0] += 600; clock[0] += 600; steps(20)
    check(f"{conf}: sleep_counts_as_away = no, slow reconnect after a sleep -> no unlock", d.present and not unl)
    up[0] = False; steps(40); up[0] = True; steps(10)
    check(f"{conf}: really away, then back -> unlocks once", unl == ["3"])
    up[0] = False; sess["3"] = True; d = p.Daemon(cfg, now=lambda: clock[0]); unl.clear()
    steps(60); up[0] = True; steps(10)
    check(f"{conf}: started while away, then back -> unlocks", unl == ["3"])

# the wall clock is set (NTP) while the iPhone is still connecting
run_time = [0.0]
def clock_jump(conf, at_desk, jump, n):
    cfg = dict(p.load_config(os.path.join(HERE, conf)), sleep_counts_as_away=False, ble_away_seconds=20)
    unl.clear(); up[0] = at_desk; sess["3"] = True; clock[0] = 3_100_000.0
    p.write_atomic(p.LAST_PASSWORD_FILE, f"{int(clock[0]) - 5000}\n")
    d = p.Daemon(cfg, now=lambda: clock[0], elapsed=lambda: run_time[0])
    def steps(n):
        for _ in range(n): d.step(); clock[0] += 2; run_time[0] += 2
    steps(2); clock[0] += jump; steps(n)
    return d, steps
for conf in ("conf_classic", "conf_ble"):
    d, steps = clock_jump(conf, True, 900, 20)
    check(f"{conf}: clock set forward while connecting at the desk -> no unlock", d.present and not unl)
    d, steps = clock_jump(conf, False, -3600, 60); up[0] = True; steps(12)
    check(f"{conf}: clock set back while really away -> still unlocks on return", unl == ["3"])
sys.exit(0 if all(ok) else 1)
