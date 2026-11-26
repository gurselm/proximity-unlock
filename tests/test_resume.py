import os, sys, tempfile
HERE = os.path.dirname(os.path.abspath(__file__))
import atexit, shutil
os.environ["PROXIMITY_RUN_DIR"] = tempfile.mkdtemp(prefix="proximity-test-")
atexit.register(shutil.rmtree, os.environ["PROXIMITY_RUN_DIR"], True)
sys.path.insert(0, os.path.dirname(HERE))
import time
import proximityd as p
ok = []
def check(n, c): ok.append(c); print(("PASS " if c else "FAIL ") + n)

# --- BackgroundLink: a slow connect never blocks the caller
class SlowLink:
    def __init__(self): self.sock, self.last_error, self.closed, self.connect_ok = None, None, 0, True
    def ensure(self):
        if self.sock: return True
        time.sleep(0.6)                      # like a page timeout while the phone is away
        if self.connect_ok: self.sock = object()
        return self.connect_ok
    def close(self): self.closed += 1; self.sock = None
slow = SlowLink(); bl = p.BackgroundLink(slow, retry=0.1)
t = time.monotonic(); r = bl.ensure(); dt = time.monotonic() - t
check("ensure() returns at once while a connect is in progress", dt < 0.1 and r is False)
time.sleep(1.0)
check("...and reports the link once the background connect succeeds", bl.ensure() is True)
bl.close(); time.sleep(0.3)
check("close() (kill switch) drops the link and stops reconnecting", bl.up is False and slow.closed >= 1 and slow.sock is None)
time.sleep(0.5)
check("...it stays down while paused", slow.sock is None)
bl.ensure(); time.sleep(1.0)
check("ensure() after close() reconnects", bl.ensure() is True)

# --- resume after sleep
p.Daemon.background_link = False
cfg = p.load_config(os.path.join(HERE, "conf_ble"))
class FakeBle:
    val = -33
    def __init__(self, mac): pass
    def median(self, w, m): return FakeBle.val
    def last(self): return (p.mono(), FakeBle.val)
class FakeDisc:
    calls = 0
    def ensure(self): FakeDisc.calls += 1; return True
p.BleRssi, p.DiscoveryKeeper = FakeBle, FakeDisc
p.SecureLink.ensure = lambda self: True
p.SecureLink.alive = lambda self: True
clock = [7_000_000.0]; sess = {"3": False}; unl = []
p.boot_time = lambda: 6_999_000
p.kill_switch_on = lambda u: False
p.graphical_sessions = lambda u: dict(sess)
p.notify = lambda *a: True
def fake_run(cmd, timeout=10):
    if cmd[:2] == ["loginctl", "unlock-session"]: unl.append(cmd[2]); sess[cmd[2]] = False
p.run = fake_run; p.subprocess.run = lambda *a, **k: None
os.makedirs(p.RUN_DIR, exist_ok=True); p.write_atomic(p.LAST_PASSWORD_FILE, f"{int(clock[0])}\n")
slept = [100.0]; p.slept_total = lambda: slept[0]
d = p.Daemon(cfg, now=lambda: clock[0])
def steps(n):
    for _ in range(n): d.step(); clock[0] += 2
steps(5)
check("at the desk -> present (no unlock after start)", d.present and not unl)
sess["3"] = True                               # lid closed: screen locks, laptop sleeps 10 s
slept[0] += 10; steps(3)
check("short sleep at the desk -> still present, stays locked", d.present and sess["3"] and not unl)
calls = FakeDisc.calls
slept[0] += 3600; clock[0] += 3600; steps(1)   # lunch: an hour asleep, back at the desk
check("resume re-checks LE discovery right away", FakeDisc.calls > calls)
steps(2)
check("long sleep counts as away -> unlocks when you're back", unl == ["3"] and not sess["3"])
cfg["sleep_counts_as_away"] = False; sess["3"] = True
slept[0] += 3600; clock[0] += 3600; steps(3)
check("sleep_counts_as_away = no -> stays locked", sess["3"] and unl == ["3"])
# LE discovery that fails (adapter still coming back) is retried every step
FakeDisc.ok = False
FakeDisc.ensure = lambda self: (setattr(FakeDisc, "calls", FakeDisc.calls + 1), FakeDisc.ok)[1]
cfg["sleep_counts_as_away"] = True
c0 = FakeDisc.calls; d.steps = 1; steps(1)          # step 1 is not a 10th step
d.disc_ok = False; c1 = FakeDisc.calls; steps(3)
check("failing discovery -> retried every step", FakeDisc.calls - c1 == 3)
FakeDisc.ok = True; steps(1); c2 = FakeDisc.calls; steps(4)
check("once it works -> back to every 10th step", d.disc_ok and FakeDisc.calls - c2 <= 1)
sys.exit(0 if all(ok) else 1)
