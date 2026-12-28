"""28 Dec 2026: the Bluetooth chip stopped answering. The kernel kept its
connections, and kept replying to Get Connection Information with the last
RSSI it knew, as a success, for 1-3 s after every failed query (it stamps the
cache when it asks, not when it gets an answer). That made a dead chip "near"."""
import os, sys, tempfile, atexit, shutil, struct
HERE = os.path.dirname(os.path.abspath(__file__))
os.environ["PROXIMITY_RUN_DIR"] = tempfile.mkdtemp(prefix="proximity-test-")
atexit.register(shutil.rmtree, os.environ["PROXIMITY_RUN_DIR"], True)
sys.path.insert(0, os.path.dirname(HERE))
import proximityd as p
ok = []
def check(n, c): ok.append(bool(c)); print(("PASS " if c else "FAIL ") + n)

t = [5_000_000.0]
slept = [0.0]  # the kernel's jiffies stop during sleep
p.mono = lambda: t[0]
p.awake = lambda: t[0] - slept[0]
p.BleRssi._run = lambda self: None
W = "11:22:33:44:55:66"

class Kernel:
    """The kernel's side of the mgmt socket, as in get_conn_info() in mgmt.c."""
    def __init__(self, ble, rssi=-40, age=2.0, fail_after=2.0):
        self.ble, self.rssi, self.age, self.fail_after = ble, rssi, age, fail_after
        self.cached, self.stamp, self.dead, self.connected, self.index = None, None, False, True, True
        self.queue, self.sent = [], 0
    def send(self, b):
        self.sent += 1
        if not self.index: return self.status(0x11)
        if not self.connected: return self.reply(2, 127)
        if self.stamp is not None and p.awake() - self.stamp <= self.age: return self.reply(0, self.cached)
        self.stamp = p.awake()
        if self.dead: self.queue.append(t[0] + self.fail_after)
        else: self.cached = self.rssi; self.reply(0, self.cached)
    def reply(self, status, rssi):
        a = bytes(int(x, 16) for x in reversed(W.split(":")))
        self.ble.handle(struct.pack("<HHHHB", 1, 0, 13, 0x31, status) + a + struct.pack("<Bbbb", 1, rssi, 4, 8), t[0])
    def status(self, s): self.ble.handle(struct.pack("<HHHHB", 2, 0, 3, 0x31, s), t[0])
    def tick(self):
        while self.queue and self.queue[0] <= t[0]: self.queue.pop(0); self.reply(8, 127)
def drive(k, seconds, every=1.0):
    n = len(k.ble.readings) and k.ble.readings[-1][0]
    end = t[0] + seconds
    while t[0] < end: t[0] += every; k.tick(); k.ble.request_conn_info()
    return [x for x in k.ble.readings if x[0] > n]

for every in (0.2, 1.0, 5.0):
    for fail_after in (0, 0.5, 2.0, 30.0):
        b = p.BleRssi(W); k = b.sock = Kernel(b, fail_after=fail_after)
        live = drive(k, 30, every)
        k.dead = True; died = t[0]
        stale = [x for x in drive(k, 200, every) if x[0] > died + 3]
        good = len(live) >= 30 / max(every, 1) - 1 and not stale
        k.dead, k.queue = False, []
        back = drive(k, 12, every)
        check(f"every {every} s, failure after {fail_after} s: no reading from a dead chip, and it recovers", good and back and b.failing is None)
b = p.BleRssi(W); k = b.sock = Kernel(b); drive(k, 5); k.connected = False; drive(k, 5); k.connected, k.stamp = True, None
check("a dropped link isn't a dead chip: the first reading after reconnecting counts", len(drive(k, 1)) == 1)
k.dead = True; drive(k, 10); k.index = False; drive(k, 4); k.index, k.dead, k.stamp, k.queue = True, False, None, []
check("...nor is a reloaded driver", len(drive(k, 1)) == 1)

# --- the whole daemon
p.Daemon.background_link = False
class FakeDisc:
    ok = True; error = "gone"
    def ensure(self): return FakeDisc.ok
p.DiscoveryKeeper = FakeDisc
class NoKeeper:
    def __init__(self, mac): pass
p.LinkKeeper = NoKeeper
up = [True]
p.SecureLink.ensure = lambda self: up[0]
p.le_link_encrypted = lambda mac, *a: up[0]
p.boot_time = lambda: t[0] - 9000
p.kill_switch_on = lambda u: False
p.slept_total = lambda: slept[0]
sess, unl, shown, notes = {"3": False}, [], [], []
p.graphical_sessions = lambda u: dict(sess)
p.notify = lambda cfg, title, body: notes.append(title) or True
real_text = p.lock_screen_text
p.lock_screen_text = lambda cfg, text: shown.append((t[0], text))
def fake_run(cmd, timeout=10):
    if cmd[:2] == ["loginctl", "unlock-session"]: unl.append(cmd[2])
p.run = fake_run; p.subprocess.run = lambda *a, **k: None
os.makedirs(p.RUN_DIR, exist_ok=True)
cfg = p.load_config(os.path.join(HERE, "conf_watch"))
W = cfg["watch_device"]

def daemon():
    global d, k
    FakeDisc.ok, up[0], sess["3"] = True, True, False
    for l in (unl, shown, notes): l.clear()
    p.write_atomic(p.LAST_PASSWORD_FILE, f"{int(t[0])}\n")
    d = p.Daemon(cfg, now=lambda: t[0]); k = d.watch.sock = Kernel(d.watch)
def adv(ble, rssi, unlocked=True):
    a = bytes(int(x, 16) for x in reversed(ble.mac.split(":")))
    eir = bytes([8, 0xFF, 0x4C, 0, 0x10, 3, 0x01, 0x98 if unlocked else 0x18, 0])
    ble.handle(struct.pack("<HHH", 0x12, 0, 14 + len(eir)) + a + struct.pack("<BbIH", 1, rssi, 0, len(eir)) + eir, t[0])
def go(seconds):
    end = t[0] + seconds
    while t[0] < end:
        t[0] += d.next_interval(); k.tick()
        if not k.dead and k.index: adv(d.watch, k.rssi); adv(d.ble, -60)
        d.step()

daemon(); go(20); near = d.present
k.dead = True; sess["3"] = True; go(400)
check("chip dies, screen gets locked, you leave: never unlocks", near and not unl and not d.present)
check("...and the lock screen says so, every few seconds", len(shown) > 20 and "password" in shown[0][1]
      and 5 < shown[1][0] - shown[0][0] < 9 and not notes)
sess["3"] = False; go(20)
check("...and one notification after you're in", len(notes) == 1 and "Bluetooth" in notes[0])
up[0] = False; sess["3"] = True; shown.clear(); go(90)
check("...still says so once the kernel has dropped the links", len(shown) >= 2)
up[0], k.dead, k.queue = True, False, []; go(10); shown.clear(); go(60)
check("chip back: the message stops, and you get unlocked", not shown and d.present and unl == ["3"])

daemon(); go(20); sess["3"] = True; FakeDisc.ok = False; go(8); early = list(shown); go(40)
check("no adapter: said too, but not in the first seconds", not early and shown)
FakeDisc.ok = True; go(3); shown.clear(); go(60)
check("...until it's back", not shown)

daemon(); go(20); sess["3"] = True; d.watch.request_conn_info(); d.watch.waiting = True; up[0] = False; k.connected = False
FakeDisc.ok = True; k.rssi = -90; go(300)
check("walking off normally isn't reported as broken Bluetooth", not shown and not notes)

# --- sleep: the kernel's cache doesn't age then
def sleep(s): t[0] += s; slept[0] += s
for known in (False, True):
    cfg["watch_require_unlocked"] = False
    daemon(); go(20); sess["3"] = True; go(20 if known else 1)
    k.dead = True; go(10 if known else 1); sleep(3600); n = t[0]; go(400)
    check(f"chip dead (noticed before: {known}), then a sleep: no old reading counts, no unlock",
          not unl and not [x for x in d.watch.readings if x[0] > n])
cfg["watch_require_unlocked"] = True
daemon(); go(20); sess["3"] = True; k.dead = True; go(60); had = len(shown); up[0] = False; sleep(600); shown.clear(); go(60)
check("reported, then a sleep and no links: still reported", had and shown)
daemon(); go(20); sess["3"] = True; k.dead = True; go(12); up[0] = False; go(60)
check("links gone 12 s after the chip died: still reported", shown)
up[0], k.dead, k.queue = True, False, []; ad, adv = adv, lambda *a: None; go(20); shown.clear(); go(60); adv = ad
check("the watch's link answers again: the message stops, without any advertisement", not shown)
daemon(); go(20); sess["3"] = True; FakeDisc.ok = False; d.disc_ok = False; start = t[0]; go(600)
check("missing adapter: first said 15 s after noticing", 14 < shown[0][0] - start < 22)
check("...and rarely after two minutes", 25 < len(shown) < 45)
daemon(); go(20); sess["3"] = True; k.dead = True
for _ in range(60): adv(d.ble, -60); go(1)
check("advertisements still arrive: not called broken", not shown)

for gap in (0.3, 1.0, 2.0):
    for lost in (False, True):  # noticed before the sleep, or asked just before it
        b = p.BleRssi(W); k = b.sock = Kernel(b, age=2.9); drive(k, 20); k.dead = True
        if lost: drive(k, 8)
        sleep(3600); b.clear(); n = t[0]
        check(f"asked {gap} s after a sleep, noticed before: {lost}: the kernel's old value isn't used", not [x for x in drive(k, 60, gap) if x[0] > n])
b = p.BleRssi(W); k = b.sock = Kernel(b, age=2.9); drive(k, 20); k.dead = True; drive(k, 3); b.waiting = False; b.failing = t[0]
sleep(3600); drive(k, 1)
check("sleep doesn't count as time for the kernel's value to expire", not [x for x in b.readings if x[0] > t[0] - 100])

# --- no false alarms, no missed ones
nobody = lambda *a: None
def silent(f):
    global adv
    ad, adv = adv, nobody
    try: f()
    finally: adv = ad
def left(): up[0] = False; k.connected = False
daemon(); go(20); sess["3"] = True; go(4); sleep(3600); left(); silent(lambda: go(300))
check("opened after a sleep with your devices away and nothing else around: not called broken", not shown and not notes)
daemon(); go(20); kill = p.kill_switch_on; p.kill_switch_on = lambda u: True; go(6); p.kill_switch_on = kill; left(); silent(lambda: go(300))
check("kill switch on and off, then you leave: not called broken", not shown and not notes)
for late in (0.1, 1.1, 3.1):
    daemon(); go(20); sess["3"] = True; k.dead = True
    for _ in range(20):
        if d.watch.failing is None: silent(lambda: go(1))
    t[0] += late; adv(d.ble, -60); go(300)
    check(f"one more advertisement {late} s after the chip died: still noticed", shown)

# --- the reply for a missing adapter (command status)
b = p.BleRssi(W); k = b.sock = Kernel(b); k.dead = True; drive(k, 10); failing = b.failing; k.index = False; drive(k, 4)
check("no adapter: nothing cached to doubt any more", failing and b.failing is None and not b.waiting)

# --- classic: btmgmt conn-info has the same cache
class R:
    returncode = 0; stderr = ""
    def __init__(self, out): self.stdout = out
def btmgmt(cmd, timeout=5):
    if link_down[0]: return R("Get Connection Information failed with status 0x02 (Not Connected)")
    if stamp[0] is not None and p.awake() - stamp[0] <= 2.9: return R("RSSI 0\tTX power 4\tmaximum TX power 4")
    stamp[0] = p.awake()
    if dead[0]:
        t[0] += took; return None if took == 5 else R("Get Connection Information failed with status 0x08 (Timeout)")
    return R("RSSI 0\tTX power 4\tmaximum TX power 4")
p.run = btmgmt
for every in (0.2, 1, 2):
    for took in (0, 2, 5):
        dead, stamp, link_down = [False], [None], [False]; p.rssi_doubt.clear()
        def ask(n):
            got = []
            for _ in range(n): t[0] += every; got.append((t[0], p.read_rssi(W)[0]))
            return got
        live = all(r == 0 for _, r in ask(30)); dead[0] = True; died = t[0]
        stale = [x for x in ask(300) if x[1] is not None and x[0] > died + 3]
        dead[0] = False; back = any(r == 0 for _, r in ask(20))
        check(f"classic, every {every} s, failure after {took} s: nothing from a dead chip, and it recovers", live and not stale and back)
dead, stamp, link_down = [False], [None], [False]; p.rssi_doubt.clear(); took = 0
ccfg = dict(p.load_config(os.path.join(HERE, "conf_classic")), sleep_counts_as_away=False)
for every in (0.5, 1, 2):
    up[0] = True; unl.clear(); sess["3"] = False; p.write_atomic(p.LAST_PASSWORD_FILE, f"{int(t[0])}\n")
    p.run = lambda cmd, timeout=5: fake_run(cmd) if cmd[0] != "btmgmt" else btmgmt(cmd, timeout)
    c = p.Daemon(dict(ccfg, interval=every), now=lambda: t[0])
    def csteps(n):
        for _ in range(n): t[0] += every; c.step()
    csteps(30); was = c.present; sess["3"] = True; csteps(5); sleep(600); csteps(60)
    check(f"classic, every {every} s, sleep_counts_as_away = no: a sleep at the desk doesn't unlock", was and c.present and not unl)
p.run = btmgmt
link_down[0] = True; ask(1); link_down[0] = False
check("classic: right after reconnecting, the first query counts", ask(1)[0][1] == 0)

# --- the message itself
sent = []; p.run = lambda cmd, timeout=10: sent.append(cmd)
exists = os.path.exists; p.os.path.exists = lambda f: True if f.startswith("/run/user/") else exists(f)
import pwd
me = pwd.getpwuid(os.getuid())
real_text({"notify": True, "user": me.pw_name}, "x y"); real_text({"notify": False, "user": me.pw_name}, "x")
check("message: sent as the user, without a login session, as one argument; off with notify = no",
      len(sent) == 1 and sent[0][:3] == ["setpriv", f"--reuid={me.pw_uid}", f"--regid={me.pw_gid}"] and sent[0][-1] == "x y"
      and "runuser" not in sent[0])
sys.exit(0 if all(ok) else 1)
