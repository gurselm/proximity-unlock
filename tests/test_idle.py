"""unlock_after_idle: a screen that locked by itself opens on a press; one
locked by hand never does. Drives the real Daemon.step(); only the clock,
sessions, distance sample and input devices are fake."""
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

clock, slept, kill, sess, opened, logs = [1e6], [0.0], [False], {}, [], []
p.mono = lambda: clock[0]
p.slept_total = lambda: slept[0]
p.log = lambda m: logs.append(m)
p.kill_switch_on = lambda u: kill[0]
p.graphical_sessions = lambda u: None if sess is None else dict(sess)
p.notify = lambda *a: True
p.boot_time = lambda: 1
def fake_run(cmd, timeout=10):
    if cmd[:2] == ["loginctl", "unlock-session"]: opened.append(cmd[2]); sess[cmd[2]] = False
p.run = fake_run; p.subprocess.run = lambda *a, **k: None
real = NS(wanted=p.InputTimes.wanted, ioctl=p.fcntl.ioctl)

# --- fake input devices: FIFOs with real event records
DEV = os.path.join(TMP, "input"); os.mkdir(DEV)
kinds, ioctls, writers = {}, [], {}
p.InputTimes.wanted = lambda self, n: kinds[n]
p.fcntl.ioctl = lambda fd, req, arg: ioctls.append((req, arg))
p.InputTimes.__init__.__defaults__ = (DEV,)
def plug(name, wanted=True):
    if name in writers: os.close(writers.pop(name))
    path, new = os.path.join(DEV, name), os.path.join(TMP, "new-" + name)
    os.mkfifo(new); os.replace(new, path); kinds[name] = wanted
def event(name, kind, value, t=None):
    if name not in writers: writers[name] = os.open(os.path.join(DEV, name), os.O_RDWR | os.O_NONBLOCK)
    t = clock[0] if t is None else t
    os.write(writers[name], p.InputTimes.EVENT.pack(int(t), int(t % 1 * 1e6), kind, 30, value))
KEY, ABS = 1, 3
def touch(): event("event0", KEY, 1)
plug("event0"); plug("event1", wanted=False)

p.Daemon.background_link = False
flag, near, src = [True], [True], ["watch"]
class Watch:
    link_last = None
    def __init__(self, mac): pass
    def last(self): return clock[0], -40
    def unlocked(self, max_age): return (flag[0] if max_age <= 60 else True), 1
p.BleRssi, p.LinkKeeper = Watch, lambda mac: None
stall = [0]
class Disc:
    error = None
    def ensure(self): clock[0] += stall[0]; stall[0] = 0; return True
p.DiscoveryKeeper = Disc
CONF = os.path.join(TMP, "conf")
def conf(**k):
    text = open(os.path.join(os.path.dirname(HERE), "proximity-unlock.conf")).read()
    k = {"device": "AA:BB:CC:DD:EE:FF", "user": "t", "watch_device": "11:22:33:44:55:66", "unlock_after_idle": "yes", **k}
    for key, v in k.items():
        text = "\n".join(l for l in text.splitlines() if not l.startswith(key + " ")) + f"\n{key} = {v}\n"
    open(CONF, "w").write(text); return p.load_config(CONF)

def start(**k):
    """A daemon that has run for 5 minutes with you at the desk, just touched."""
    global sess
    sess = {"3": False}; kill[0] = False; flag[0], near[0], src[0] = True, True, "watch"
    opened.clear(); logs.clear(); clock[0] += 100000
    p.write_atomic(p.LAST_PASSWORD_FILE, f"{int(clock[0])}\n")
    d = p.Daemon(conf(**k), now=lambda: clock[0])
    def sample():
        d.dist_src = src[0]; d.blocker = ""; return near[0], "watch -40", False
    d.sample = sample
    d.check_bluetooth = lambda now: None
    go(d, 300, 5); touch(); return d
def go(d, seconds, every=1):
    for _ in range(int(seconds / every)): clock[0] += every; d.step()
def lock(*ids):
    for s in ids or ("3",): sess[s] = True
def tap(d): touch(); go(d, 2)

def idle_lock(d): go(d, 300, 5); lock(); go(d, 60)
d = start(); idle_lock(d); check("idle lock -> stays locked until something is pressed", not opened)
tap(d); check("...then a press opens it", opened == ["3"])
def refused(name, setup=lambda d: None, before=lambda d: None, **k):
    d = start(**k); before(d); idle_lock(d); setup(d); opened.clear(); tap(d)
    check(f"{name} -> stays locked", not opened)
refused("setting off", unlock_after_idle="no")
refused("unlock_session off", unlock_session="no")
refused("watch weak right now", lambda d: near.__setitem__(0, False))
refused("watch locked", lambda d: flag.__setitem__(0, False))
refused("watch lock unknown for a minute", lambda d: flag.__setitem__(0, None))
refused("only the iPhone near when pressed", lambda d: src.__setitem__(0, "iPhone"))
refused("only the iPhone near when it locked", lambda d: src.__setitem__(0, "watch"), lambda d: src.__setitem__(0, "iPhone"))
refused("password too old", lambda d: p.write_atomic(p.LAST_PASSWORD_FILE, f"{int(clock[0]) - 999999}\n"))
def killed(d): kill[0] = True; go(d, 3); kill[0] = False; go(d, 9)
refused("kill switch turned on and off", killed)
refused("...also when one near sample is enough", killed, near_samples="1")
def unreadable(d):
    global sess
    sess = None; go(d, 3); sess = {"3": True}; go(d, 3)
refused("session list unreadable in between", unreadable)
def restarted(d): d.__dict__.update(p.Daemon(d.cfg, now=d.now).__dict__); go(d, 300, 5)
refused("daemon restarted while locked", restarted)
def left(d): d.present = near[0] = False; go(d, 1); near[0] = True; d.present, d.seen_away = True, False; go(d, 3)
refused("left in between: the normal rule decides", left)
d = start(); idle_lock(d); sess["3"] = False; go(d, 5); touch(); lock(); go(d, 60); tap(d)
check("opened, then locked by hand -> stays locked", not opened)
d = start(); sess["9"] = False; go(d, 300, 5); lock("3"); go(d, 60); touch(); clock[0] += 0.5; lock("9"); go(d, 3)
check("only the session that idle-locked opens, not one locked by hand", opened == ["3"] and sess["9"])
d = start(); idle_lock(d); event("event0", ABS, 5); go(d, 2)
check("moving without pressing -> stays locked", not opened)
d = start(); go(d, 300, 5); clock[0] += 2; touch(); clock[0] += 1; lock(); go(d, 30)
check("a press just before the lock doesn't open it", not opened)
for gap, want in ((44, False), (46, True)):
    d = start(); go(d, 5); touch(); t = clock[0]
    clock[0] = t + gap; d.step(); clock[0] += 1; lock(); go(d, 10); tap(d)
    check(f"{gap} s without input before the lock -> {'opens' if want else 'stays locked'}", bool(opened) == want)
d = start(); idle_lock(d); near[0] = False; tap(d); go(d, 3); near[0] = True; go(d, 2)
check("a press waits a few seconds for a strong reading", opened == ["3"])
d = start(); idle_lock(d); near[0] = False; tap(d); go(d, 12); near[0] = True; go(d, 5)
check("...but not longer", not opened)

# --- locked by hand, noticed late (found in review): the delay isn't idle time
def by_hand(name, between, **k):
    d = start(**k); go(d, 100, 5); touch(); lock(); between(d); opened.clear(); go(d, 30); tap(d)
    check(f"locked by hand, {name} -> stays locked", not opened)
by_hand("noticed 5 s later", lambda d: go(d, 5, 5))
by_hand("noticed 59 s later", lambda d: go(d, 59, 59))
def hang(d): d.steps = 0; stall[0] = 50; go(d, 2)
by_hand("Bluetooth hangs for 50 s", hang)
def suspend(d): clock[0] += 3600; slept[0] += 3600; go(d, 1)
by_hand("then a sleep without input on waking", suspend, sleep_counts_as_away="no")
def disk_full(d):
    real_stamp = d.stamp_password
    def boom(*a): raise OSError(28, "No space left on device")
    d.stamp_password = boom; sess.update({"1": False, "3": True})
    for _ in range(60):
        try: go(d, 1)
        except OSError: pass
    d.stamp_password = real_stamp
by_hand("another session can't be handled for a minute", disk_full)
d = start(sleep_counts_as_away="no"); idle_lock(d); suspend(d); opened.clear(); tap(d)
check("idle lock, then a sleep -> stays locked", not opened)
d = start(); go(d, 100, 5); plug("event1", wanted=True)  # was an audio jack; same name, no poll in between
go(d, 100, 5); event("event1", KEY, 1); lock(); go(d, 60); tap(d)
check("a keyboard that got an ignored device's name is watched", not opened)
plug("event1", wanted=False)

# --- idle lock, then opened with a password and locked by hand, while we were stuck
def stuck(name, before_lock, after_lock, where):
    d = start(); idle_lock(d)
    def busy():
        clock[0] += 20; touch(); clock[0] += before_lock; touch(); clock[0] += after_lock
    if where == "list": d.steps = 0; d.disc = NS(ensure=lambda: busy() or True, error=None)
    else:
        usual = d.sample
        d.sample = lambda: busy() or usual()
    clock[0] += 1; d.step()
    if where == "list": d.disc = None
    else: d.sample = usual
    at_once = list(opened); go(d, 20); tap(d)
    check(f"opened and locked by hand while stuck {name} -> stays locked", not at_once and not opened)
stuck("before the session list, just now", 5, 3, "list")
stuck("before the session list, a while ago", 5, 25, "list")
stuck("after the session list, just now", 5, 3, "sample")
stuck("after the session list, a while ago", 5, 25, "sample")
d = start(); idle_lock(d); d.stamp_password = lambda *a: 1 / 0
sess = {"1": False, "3": False}  # the failing one comes first
try: go(d, 1)
except ZeroDivisionError: pass
del d.stamp_password; touch(); lock(); go(d, 20); tap(d)
check("a missed unlock, then locked by hand -> the old idle lock is gone", not opened)

# --- a password use that can't be saved is saved later, with its own time
d = start(); lock(); go(d, 5); real_write = p.write_atomic
def full(path, *a):
    if path == p.LAST_PASSWORD_FILE: raise OSError(28, "No space left on device")
    real_write(path, *a)
p.write_atomic = full; sess["3"] = False; clock[0] += 1; d.step(); used = int(clock[0]); go(d, 30)
said = sum("can't save" in m for m in logs); p.write_atomic = real_write; go(d, 2)
check("password time not saved -> says so once, saves it later", said == 1 and p.read_ts(p.LAST_PASSWORD_FILE) == used)

# --- InputTimes itself
it = p.InputTimes(); t = clock[0]
check("opens only devices with keys or the lid, on the boot clock",
      [n for n, v in it.devices.items() if v[1] is not None] == ["event0"]
      and ioctls[-1] == (0x400445A0, p.struct.pack("i", time.CLOCK_BOOTTIME)))
check("just started -> not known to be idle", it.idle_at(t) == 0)
clock[0] = t + 100
event("event0", ABS, 5, t + 89); event("event0", ABS, 1, t + 90); it.poll()
check("movement is input but not a press", it.idle_at(t + 100) == 10 and it.last_press is None)
event("event0", KEY, 0, t + 95); event("event0", KEY, 2, t + 96); it.poll()
check("releasing or holding a key isn't a press", it.last_press is None and it.idle_at(t + 100) == 4)
event("event0", KEY, 1, t + 97); it.poll()
check("pressing one is", it.last_press == t + 97 and it.idle_at(t + 50) < 0)
check("which key it was isn't kept", 30 not in vars(it).values())
def blind_after(change):
    clock[0] += 500; it.poll(); seen = it.idle_at(clock[0]) > 100
    change(); it.poll(); return seen and it.idle_at(clock[0]) == 0
check("same device name, new device -> not known to be idle", blind_after(lambda: plug("event0")))
check("...and the new one is watched", it.devices["event0"][1] is not None)
check("a newly plugged-in device -> not known to be idle", blind_after(lambda: plug("event5")))
os.unlink(os.path.join(DEV, "event5")); it.poll()
real_read = os.read
def gone(fd, n): raise OSError(19, "No such device")
def vanish(): p.os.read = gone; it.poll(); p.os.read = real_read
check("a device that vanishes -> not known to be idle", blind_after(vanish))
def flood(): p.os.read = lambda fd, n: p.InputTimes.EVENT.pack(1, 0, ABS, 0, 1); it.poll(); p.os.read = real_read
check("a device that never stops -> poll still returns, not known to be idle", blind_after(flood))
check("fds are closed again", len({fd for _n, fd in it.devices.values() if fd is not None}) == 1)
before = len(os.listdir("/proc/self/fd"))
for _ in range(20): it.reset(); it.poll()
check("no fd leak over 20 resets", len(os.listdir("/proc/self/fd")) == before)
plug("event3"); plug("event4"); real_wanted = p.InputTimes.wanted
def broken(self, n):
    if n == "event3": raise ValueError("bad capabilities")
    return real_wanted(self, n)
p.InputTimes.wanted = broken; it.reset(); logs.clear()
for _ in range(20): clock[0] += 60; it.poll()
check("a device we can't watch -> says so once, watches the others, never idle",
      sum("event3" in m for m in logs) == 1 and it.devices["event4"][1] is not None and it.idle_at(clock[0]) == 0)
p.InputTimes.wanted = real_wanted
for n in ("event3", "event4"): os.unlink(os.path.join(DEV, n))
it.poll(); clock[0] += 500; it.poll(); plug("event1", wanted=False); it.poll()
check("an audio jack coming or going doesn't matter", it.idle_at(clock[0]) == 500)
def refuse(*a): raise OSError(22, "Invalid argument")
def no_clock(): it.reset(); p.fcntl.ioctl = refuse; it.poll()
check("a device that refuses the clock -> not known to be idle, no fd leak",
      blind_after(no_clock) and len(os.listdir("/proc/self/fd")) == before - 1)
p.fcntl.ioctl = lambda *a: 0; it.poll()
check("input folder unreadable -> not known to be idle", blind_after(lambda: setattr(it, "folder", TMP + "/none")))

# --- which devices count, on a fake /sys
SYS = os.path.join(TMP, "sys"); p.InputTimes.SYS = SYS
def caps(name, ev, sw):
    c = os.path.join(SYS, name, "device", "capabilities"); os.makedirs(c)
    for k, v in (("ev", ev), ("sw", sw)): open(os.path.join(c, k), "w").write(v + "\n")
caps("lid", "21", "1"); caps("keyboard", "120013", "0"); caps("touchpad", "1b", "0")
caps("jack", "21", "40"); caps("speaker", "40001", "0"); caps("wide", "3 0 120013", "0")
check("keyboard, touchpad and lid count; audio jack and speaker don't",
      [n for n in ("lid", "keyboard", "touchpad", "jack", "speaker", "wide") if real.wanted(it, n)]
      == ["lid", "keyboard", "touchpad", "wide"])
def exits(**k):
    try: conf(**k)
    except SystemExit as e: return str(e)
check("the setting needs a watch", "needs watch_device" in (exits(watch_device="") or ""))
check("...and an interval of 3 s or less, or a lock by hand could be missed",
      "interval" in (exits(interval="3.5") or "") and exits(interval="3") is None
      and exits(interval="30", unlock_after_idle="no") is None)
check("off unless turned on", not p.load_config(os.path.join(HERE, "conf_watch"))["unlock_after_idle"])
p.fcntl.ioctl = real.ioctl
sys.exit(0 if all(ok) else 1)
