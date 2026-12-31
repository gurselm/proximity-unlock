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
vals, silent, lastv, unl_state = {}, {}, {}, {}
class FakeBle:
    def __init__(self, mac): self.mac = mac; vals[mac] = None; silent[mac] = 0; lastv[mac] = None; unl_state[mac] = True
    def unlocked(self, max_age): return (unl_state[self.mac], 1)
    def median(self, w, m): return vals[self.mac]
    def last(self):
        return None if lastv[self.mac] is None else (p.mono() - silent[self.mac], lastv[self.mac])
class FakeDisc:
    def ensure(self): return True
p.BleRssi, p.DiscoveryKeeper = FakeBle, FakeDisc
secure = [True]
p.SecureLink.ensure = lambda self: secure[0]
clock = [3_000_000.0]; sess = {"3": False}; unl = []
p.boot_time = lambda: 2_999_000
p.kill_switch_on = lambda u: False
p.graphical_sessions = lambda u: dict(sess)
p.notify = lambda *a: True
def fake_run(cmd, timeout=10):
    if cmd[:2] == ["loginctl", "unlock-session"]: unl.append(cmd[2]); sess[cmd[2]] = False
p.run = fake_run; p.subprocess.run = lambda *a, **k: None
cfg = p.load_config(os.path.join(HERE, "conf_watch"))
PH, W = cfg["device"], cfg["watch_device"]
check("watch thresholds loaded", cfg["watch_rssi_threshold"] == -45 and cfg["watch_away_threshold"] == cfg["ble_away_threshold"])
os.makedirs(p.RUN_DIR, exist_ok=True); p.write_atomic(p.LAST_PASSWORD_FILE, f"{int(clock[0])}\n")

def run_for(seconds, ph, w):
    """ph/w: rssi (reading arrives), or None (no reading this step)."""
    for _ in range(int(seconds / 2)):
        for mac, v in ((PH, ph), (W, w)):
            vals[mac] = v
            if v is None: silent[mac] += 2
            else: silent[mac], lastv[mac] = 0, v
        d.step(); clock[0] += 2

d = p.Daemon(cfg, now=lambda: clock[0])
run_for(10, -35, None)
check("watch not heard yet -> iPhone decides, near", d.present and d.dist_src == "iPhone")
run_for(6, -35, -40)
check("watch heard -> watch decides", d.dist_src == "watch" and d.present)

# phone stays on the desk, you walk off with the watch
sess["3"] = True
run_for(40, -33, -65)
check("watch away 40s, phone on desk -> away", not d.present)
run_for(200, -33, None)
check("watch out of range 200s, phone on desk -> stays away, no unlock", not d.present and not unl)
run_for(6, -33, -40)
check("watch comes back -> unlocks", unl == ["3"] and not sess["3"])

# watch says near but it's only the watch: someone at the desk with your phone, you away
sess["3"] = True
run_for(40, -33, -65)
run_for(30, -30, -62)
check("stranger at desk next to phone, watch still away -> stays locked", len(unl) == 1 and sess["3"])
run_for(6, -33, -40); sess["3"] = False

# locked at desk, watch on wrist, phone in pocket reading weak -> stays locked
sess["3"] = True
run_for(60, -60, -42)
check("locked at desk, phone weak in pocket, watch near -> stays locked", len(unl) == 2 and sess["3"])
sess["3"] = False

# watch taken off (goes silent) while at desk -> phone takes over
run_for(130, -35, None)
check("watch silent while here -> iPhone decides, still near", d.dist_src == "iPhone" and d.present)
sess["3"] = True
run_for(40, -60, None)
check("then phone walks away -> away", not d.present)
run_for(6, -35, None)
check("phone comes back (no watch) -> unlocks", len(unl) == 3)

# --- watch lock state (watch_require_unlocked defaults to yes)
check("require_unlocked defaults on", cfg["watch_require_unlocked"] is True)
run_for(10, -35, -40)                       # watch back on, unlocked, at the desk
check("unlocked watch heard again -> watch decides", d.dist_src == "watch" and d.present)
n = len(unl)
unl_state[W] = False; run_for(6, -35, -42)   # taken off at the desk (locks)
check("watch locks while here -> still watch distance, still near", d.dist_src == "watch" and d.present)
# what the user did: walk off carrying the locked watch, come back, unlock it
sess["3"] = True
run_for(40, -55, -65)
check("walk away with locked watch (phone weak in pocket) -> away", not d.present)
run_for(10, -45, -42)
check("back at desk, watch still locked -> stays locked", sess["3"] and len(unl) == n)
unl_state[W] = True; run_for(4, -45, -42)
check("unlock the watch at the desk -> unlocks", len(unl) == n + 1 and not sess["3"])
n = len(unl)
unl_state[W] = True; run_for(6, -35, -42); sess["3"] = True
run_for(40, -33, -65)                        # walk off with the watch, phone on desk
check("walk away with watch -> away", not d.present)
unl_state[W] = False; run_for(30, -33, -62)   # take the watch off while away (locks)
check("watch locked while away, phone on desk -> stays away and locked", not d.present and sess["3"] and len(unl) == n)
run_for(20, -33, -40)                        # someone brings the locked watch to the desk
check("locked watch brought to desk -> no unlock", not d.present and sess["3"] and len(unl) == n)
unl_state[W] = True; run_for(4, -33, -40)    # you're back and unlock the watch
check("watch unlocked at desk -> unlocks", len(unl) == n + 1 and not sess["3"])
sess["3"] = True; unl_state[W] = None; run_for(40, -33, -65); run_for(10, -33, -40)
check("watch lock state unknown -> can't unlock", sess["3"] and len(unl) == n + 1)
sess["3"] = False
unl_state[W] = True; run_for(4, -35, -40)

# no secure link -> never near, whatever the watch says
sess["3"] = True; secure[0] = False; n = len(unl)
run_for(40, -30, -30)
check("watch near but no iPhone secure link -> away, locked", not d.present and sess["3"] and len(unl) == n)
# --- watch link reconnect (LE bearer only, never classic)
class FakeDev:
    def __init__(self): self.calls = []
    def get_dbus_method(self, name, dbus_interface=None):
        def m(*a, **k):
            self.calls.append((dbus_interface, name))
            if (dbus_interface, name) == ("org.bluez.Bearer.LE1", "Connect"): bearers["le"] = True
            if name == "Disconnect": bearers["bredr"] = False
        return m
bearers = {"le": False, "bredr": False}
dev = FakeDev()
k = p.LinkKeeper.__new__(p.LinkKeeper)
k.mac, k.attempts, k.successes, k.unsupported = W, 0, 0, False
k._device = lambda: (dev, {"org.bluez.Bearer.LE1": {"Connected": bearers["le"]},
                           "org.bluez.Bearer.BREDR1": {"Connected": bearers["bredr"]}})
p.time.sleep, real_sleep = (lambda x: None), p.time.sleep
k.tick()
check("LE link down -> reconnects over the LE bearer", bearers["le"] and k.successes == 1
      and ("org.bluez.Bearer.LE1", "Connect") in dev.calls)
check("never uses the general (classic-preferring) Connect", ("org.bluez.Device1", "Connect") not in dev.calls)
dev.calls.clear(); k.tick()
check("LE link up -> nothing to do", dev.calls == [] and k.attempts == 1)
bearers.update(le=False, bredr=True); dev.calls.clear(); k.tick()
check("classic connection to the watch -> dropped, then LE connect",
      dev.calls[:1] == [("org.bluez.Device1", "Disconnect")] and bearers == {"le": True, "bredr": False})
k2 = p.LinkKeeper.__new__(p.LinkKeeper); k2.mac, k2.attempts, k2.successes, k2.unsupported = W, 0, 0, False
k2._device = lambda: (dev, {})
k2.tick()
check("BlueZ without LE bearer -> gives up quietly", k2.unsupported and k2.attempts == 0)
p.time.sleep = real_sleep
k3 = p.LinkKeeper.__new__(p.LinkKeeper)
k3.every, k3.fast, k3.fast_window, k3.fast_until = 15, 2, 30, 0.0
k3.kick = p.threading.Event()
check("normally retries every 15 s", k3.next_wait() == 15)
k3.wake()
check("after resume (wake) retries every 2 s", k3.next_wait() == 2 and k3.kick.is_set())
k3.fast_until = p.mono() - 1
check("...and back to 15 s after the window", k3.next_wait() == 15)
# blocker names the watch's lock state
secure[0] = True; d.watch.unlocked = lambda m: (False, 1); run_for(4, -33, -40)
check("locked watch -> blocker says so", d.blocker == "watch locked")
d.watch.unlocked = lambda m: (None, 400); run_for(4, -33, -40)
check("stale lock flag -> blocker says unknown", d.blocker == "watch lock state unknown")

# --- watch_identity: the encrypted watch link vouches when the iPhone is absent
import struct
def entry(mac, typ=0x80, state=1, mode=0x7):
    return struct.pack("<H6sBBHI", 1, bytes(int(x, 16) for x in reversed(mac.split(":"))), typ, 1, state, mode)
def enc(*es):
    def io(fd, req, buf, mut): buf[2:4] = struct.pack("<H", len(es)); buf[4:4+16*len(es)] = b"".join(es)
    saved, p.fcntl.ioctl = p.fcntl.ioctl, io
    sock, p.socket.socket = p.socket.socket, lambda *a: type("S", (), {"fileno": lambda s: 0,
        "__enter__": lambda s: s, "__exit__": lambda s, *a: None})()
    try: return p.le_link_encrypted(W)
    finally: p.fcntl.ioctl, p.socket.socket = saved, sock
check("encrypted LE link to the watch accepted", enc(entry(PH, 1), entry(W)) is True)
check("unencrypted link (spoofed address) refused", enc(entry(W, mode=0x1)) is False)
check("other device / classic / not connected / incoming refused",
      not any((enc(entry(PH)), enc(entry(W, typ=1)), enc(entry(W, state=5)), enc(entry(W, mode=0x4)), enc())))
check("watch_identity is off by default", cfg["watch_identity"] is False)

link = [True]; p.le_link_encrypted = lambda mac: link[0]
d = p.Daemon(dict(cfg, watch_identity=True), now=lambda: clock[0])
secure[0] = False; sess["3"] = False; n = len(unl)
def go(seconds, w, adv=None):
    """w: RSSI on the watch's encrypted link (None = no reading)."""
    for _ in range(int(seconds / 2)):
        if w is not None and link[0]:
            d.watch_link.clear()
            for _ in range(2): d.watch_link.add(w, p.mono())
        vals[W], lastv[W], silent[W] = adv, adv, 0
        d.step(); clock[0] += 2
unl_state[W] = True
go(6, -40); check("watch alone at desk -> near, no unlock after start", d.present and len(unl) == n)
sess["3"] = True; go(40, -65)
check("watch link weak for 40s -> away", not d.present)
go(4, -40); check("watch alone comes back -> unlocks", len(unl) == n + 1)
sess["3"] = True; go(40, -65); unl_state[W] = False; go(10, -40)
check("locked watch alone -> stays locked", len(unl) == n + 1 and d.blocker == "watch locked")
unl_state[W] = True; go(40, -65); go(20, -65, adv=-30)
check("strong (replayed) advertisements, weak encrypted link -> stays locked", len(unl) == n + 1)
link[0] = False; go(40, -30, adv=-30)
check("no encrypted link at all -> stays locked", len(unl) == n + 1 and "no encrypted link" in d.blocker)
link[0] = True; go(4, -40); check("link back and strong -> unlocks", len(unl) == n + 2)
# walking off with a flapping link: reconnects without readings must not reset the countdown
sess["3"] = True
for _ in range(6): link[0] = False; go(4, None); link[0] = True; go(2, None)
check("flapping link while leaving still counts as away", not d.present)
d = p.Daemon(cfg, now=lambda: clock[0]); link[0] = True
go(6, None, adv=-40)
check("watch_identity off -> watch alone never counts", not d.present and d.watch_link is None)

# first strong advertisement after an absence wakes the reconnector; runs step()
from types import SimpleNamespace as NS
real_link_check, linkup, woke = p.le_link_encrypted, [False], []
p.le_link_encrypted = lambda mac, **k: linkup[0]
def hurry(seconds, rssi=-40, age=0, up=False, unsupported=False, back_at=None):
    d = p.Daemon(cfg, now=lambda: clock[0]); secure[0] = False; linkup[0] = up; woke.clear()
    d.link_keeper = NS(wake=lambda: woke.append(t), unsupported=unsupported)
    d.watch.last = lambda: None if rssi is None else (p.mono() - age, rssi)
    skew = [0.0]; real_mono = p.mono; p.mono = lambda: real_mono() + skew[0]
    try:
        for t in range(seconds):
            if back_at == t: d.present = True; d.hurry_watch_link(); d.present = False
            d.step(); skew[0] += 1; clock[0] += 1
    finally: p.mono = real_mono
    return list(woke)
check("strong advertisement while away -> reconnects now, once", hurry(20) == [0])
check("still not near -> waits longer each time", hurry(800) == [0, 30, 90, 390, 690])
check("...and starts over once you've been near", hurry(450, back_at=400) == [0, 30, 90, 390, 420])
check("link already up -> nothing to hurry", hurry(60, up=True) == [])
check("BlueZ can't reconnect it -> no hurry", hurry(60, unsupported=True) == [])
check("weak, old or never heard -> no hurry",
      hurry(60, rssi=cfg["watch_rssi_threshold"] - 1) == hurry(60, age=9) == hurry(60, rssi=None) == [])
p.le_link_encrypted = real_link_check
sys.exit(0 if all(ok) else 1)
