import os, sys, tempfile, time
HERE = os.path.dirname(os.path.abspath(__file__))
import atexit, shutil
TMP = os.environ["PROXIMITY_RUN_DIR"] = tempfile.mkdtemp(prefix="proximity-test-")
atexit.register(shutil.rmtree, TMP, True)
sys.path.insert(0, os.path.dirname(HERE))
import proximityd as p
from types import SimpleNamespace as NS
ok = []
def check(n, c): ok.append(bool(c)); print(("PASS " if c else "FAIL ") + n)

# --- unlock_after_idle: which locks open on a press
clock = [1000.0]
p.mono = lambda: clock[0]
p.log = lambda *a: None
kill = [False]; p.kill_switch_on = lambda u: kill[0]
sess = {}; p.graphical_sessions = lambda u: None if sess is None else dict(sess)

class Inputs(p.InputTimes):
    def __init__(self): self.last_input = self.last_press = None; self.blind = clock[0]
    def poll(self): pass

def case(idle=300, present=True, near=True, policy=True, src="watch", watch=True, press=True,
         wait=60, between=None, unlock_session=True, on=True):
    """Lock after `idle` s without input, wait, press, and take one step."""
    global sess
    kill[0] = False
    d = p.Daemon.__new__(p.Daemon)
    d.cfg = {"user": "t", "unlock_session": unlock_session}
    d.sessions, d.sessions_unknown, d.our_unlocks, d.pending_notes = {"3": False, "9": True}, False, {}, []
    d.idle_locks, d.present, d.dist_src, d.readings_note, d.blocker = {}, present, src, [], ""
    d.watch = NS(unlocked=lambda age: (watch, 1))
    opened = []; d.do_unlock = lambda now, rssi, only=None: opened.extend(only)
    d.stamp_password = lambda why, now: None
    d.inputs = Inputs() if on else None
    if on:
        clock[0] += 1000; d.inputs.last_input = clock[0]
    clock[0] += idle
    sess = {"3": True, "9": True}; d.track_sessions(clock[0])
    clock[0] += wait
    if between: between(d)
    if press and on: d.inputs.last_input = d.inputs.last_press = clock[0]
    clock[0] += 1
    d.track_sessions(clock[0]); d.check_idle_unlock(near, policy, "x", clock[0])
    return opened

check("idle lock, watch near, press -> opens only that session", case() == ["3"])
check("no press -> stays locked", case(press=False) == [])
check("locked by hand -> stays locked", case(idle=3) == [])
check("setting off -> stays locked", case(on=False) == [])
check("watch weak right now -> stays locked", case(near=False) == [])
check("watch locked or unknown -> stays locked", case(watch=False) == [] and case(watch=None) == [])
check("only the iPhone near -> stays locked", case(src="iPhone") == [])
check("away when it locked -> stays locked", case(present=False) == [])
check("password too old -> stays locked", case(policy=False) == [])
check("unlock_session off -> stays locked", case(unlock_session=False) == [])
def away(d): d.present = False; d.check_idle_unlock(False, True, "x", 0); d.present = True
check("left in between -> the normal rule decides", case(between=away) == [])
def blindly(d): globals().update(sess=None); d.track_sessions(0); globals().update(sess={"3": True, "9": True})
check("session list unreadable in between -> stays locked", case(between=blindly) == [])
def switch(d): kill[0] = True
check("kill switch on -> stays locked", case(between=switch) == [])
def reopened(d): globals().update(sess={"3": False, "9": True}); d.track_sessions(0); \
    d.inputs.last_input = clock[0]; globals().update(sess={"3": True, "9": True}); d.track_sessions(0)
check("opened, then locked by hand -> stays locked", case(between=reopened) == [])

def late(gap):
    out = []
    def b(d):
        d.inputs.last_press = clock[0]; d.check_idle_unlock(False, True, "x", 0); clock[0] += gap
        d.check_idle_unlock(True, True, "x", 0)
        out.append(not d.idle_locks)
    case(press=False, between=b); return out[0]
check("a press waits a few seconds for a strong reading, not longer", late(5) and not late(12))

# --- InputTimes: reads times from a fake device (a FIFO with real event records)
dev = os.path.join(TMP, "input"); os.mkdir(dev)
os.mkfifo(os.path.join(dev, "event0")); os.mkfifo(os.path.join(dev, "event1"))
p.InputTimes.wanted = staticmethod(lambda n: n == "event0")
real_ioctl, asked = p.fcntl.ioctl, []
p.fcntl.ioctl = lambda fd, req, arg: asked.append((req, arg))
it = p.InputTimes(dev)
wr = os.open(os.path.join(dev, "event0"), os.O_WRONLY)
def send(t, kind, value): os.write(wr, p.InputTimes.EVENT.pack(int(t), 0, kind, 30, value)); it.poll()
check("opens only devices with keys or the lid, on the boot clock",
      set(it.fds) == {"event0"} and asked == [(0x400445A0, p.struct.pack("i", time.CLOCK_BOOTTIME))])
t = clock[0]
check("just started -> not idle yet", it.idle_for() == 0)
clock[0] = t + 100; send(t + 90, 3, 5)
check("movement is input but not a press", it.idle_for() == 10 and it.last_press is None)
send(t + 95, 1, 0); check("releasing a key isn't a press", it.last_press is None and it.idle_for() == 5)
send(t + 96, 1, 1); check("pressing one is", it.last_press == t + 96)
check("which key it was isn't kept", 30 not in [v for v in vars(it).values() if isinstance(v, int)])
clock[0] = t + 500
real_read = p.os.read
def gone(fd, n): raise OSError(19, "No such device")
p.os.read = gone; it.poll(); p.os.read = real_read
check("a device that vanishes -> not known to be idle", it.idle_for() == 0 and not it.fds)
clock[0] = t + 900; it.poll()
check("...and it's opened again when it's back", set(it.fds) == {"event0"} and it.idle_for() == 0)
shutil.rmtree(dev); clock[0] = t + 2000; it.poll()
check("input folder unreadable -> not known to be idle", it.idle_for() == 0)
p.fcntl.ioctl = real_ioctl
sys.exit(0 if all(ok) else 1)
