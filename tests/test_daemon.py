import os, sys, tempfile
HERE = os.path.dirname(os.path.abspath(__file__))
import atexit, shutil
os.environ["PROXIMITY_RUN_DIR"] = tempfile.mkdtemp(prefix="proximity-test-")
atexit.register(shutil.rmtree, os.environ["PROXIMITY_RUN_DIR"], True)
sys.path.insert(0, os.path.dirname(HERE))
import os, sys
import proximityd as p
p.Daemon.background_link = False  # drive the iPhone link synchronously

cfg = p.load_config(os.path.join(HERE, "conf_classic"))
clock = [1_000_000.0]
phone = {"secure": True, "rssi": 2}
sess = {"3": False}
calls, notes, kill = [], [], [False]

p.boot_time = lambda: 999_000
p.kill_switch_on = lambda u: kill[0]
p.read_rssi = lambda mac: (phone["rssi"], 4)
p.graphical_sessions = lambda u: dict(sess)
p.notify = lambda c, t, b: notes.append(t) or True
def fake_run(cmd, timeout=10):
    calls.append(cmd)
    if cmd[:2] == ["loginctl", "unlock-session"]: sess[cmd[2]] = False
p.run = fake_run
p.subprocess.run = lambda *a, **k: None  # logger
p.SecureLink.ensure = lambda self: phone["secure"]
p.SecureLink.alive = lambda self: phone["secure"]

d = p.Daemon(cfg, now=lambda: clock[0])
def steps(n=1):
    for _ in range(n):
        d.step(); clock[0] += 2
def state(): return open(p.STATE_FILE).read().split()
def unlocks(): return [c for c in calls if c[:2] == ["loginctl", "unlock-session"]]
results = []
def check(name, cond): results.append(cond); print(("PASS " if cond else "FAIL ") + name)

steps(3)
check("near but no password since boot -> denied", state()[0] == "denied" and state()[2] == "no-password-since-boot")
sess["3"] = True; steps(); sess["3"] = False; steps()
check("manual password unlock is recorded", os.path.exists(p.LAST_PASSWORD_FILE))
check("phone near + recent password -> allowed", state()[0] == "allowed")
sess["3"] = True; steps(3)
check("locking while phone stays near does NOT unlock", sess["3"] and not unlocks())
phone["rssi"] = -12; steps(4)
check("weak RSSI -> away/denied", state()[0] == "denied" and not d.present)
phone["rssi"] = 2; steps(1)
check("single near sample is not enough (hysteresis)", not unlocks())
steps(2)
check("phone returns -> session unlocked exactly once", len(unlocks()) == 1 and not sess["3"])
check("unlock notification shown", "Unlocked by Bluetooth proximity" in notes)
pw = p.read_ts(p.LAST_PASSWORD_FILE); steps(2)
check("our own unlock is not counted as a password auth", p.read_ts(p.LAST_PASSWORD_FILE) == pw)
phone["secure"] = False; steps(4)
check("no secure link -> denied", state()[0] == "denied" and state()[2] == "no-secure-link")
phone["secure"] = True; steps(3)
kill[0] = True; steps()
check("kill switch -> denied", state()[0] == "denied" and state()[2] == "disabled")
kill[0] = False; steps(3)
clock[0] += 13 * 3600; steps()
check("password older than 12h -> denied", state()[0] == "denied" and state()[2] == "password-too-old")
sess["3"] = True; phone["rssi"] = -20; steps(4); phone["rssi"] = 2; n = len(unlocks()); steps(3)
check("old password: phone returning does not unlock", len(unlocks()) == n and sess["3"])
sess["3"] = False; steps()  # user types password
check("password unlock re-arms proximity", state()[0] == "allowed")
open(p.PAM_LOGIN_FILE, "w").write(f"{int(clock[0])}\n"); pw = p.read_ts(p.LAST_PASSWORD_FILE)
sess["7"] = False; steps(6)
check("proximity greeter login is not counted as password", p.read_ts(p.LAST_PASSWORD_FILE) == pw)
check("greeter login notification shown", "Logged in by Bluetooth proximity" in notes)
clock[0] += 200; sess["9"] = False; steps()
check("new session without proximity stamp = password login", p.read_ts(p.LAST_PASSWORD_FILE) > pw)
sys.exit(0 if all(results) else 1)
