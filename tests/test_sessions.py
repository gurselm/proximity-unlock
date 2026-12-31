import os, sys, tempfile
HERE = os.path.dirname(os.path.abspath(__file__))
import atexit, shutil
os.environ["PROXIMITY_RUN_DIR"] = tempfile.mkdtemp(prefix="proximity-test-")
atexit.register(shutil.rmtree, os.environ["PROXIMITY_RUN_DIR"], True)
sys.path.insert(0, os.path.dirname(HERE))
import proximityd as p
ok = []
def check(n, c): ok.append(c); print(("PASS " if c else "FAIL ") + n)

# A session list that can't be read is "unknown", never "nobody is logged in".
from types import SimpleNamespace as NS
real_run, sess, loginctl = p.run, {"3": False}, {}
def broken(user): raise OSError("no D-Bus")
p.sessions_dbus = broken
def fake(cmd, timeout=10): return loginctl.get(cmd[1])
p.run = fake
LIST = NS(returncode=0, stdout="3 1000 tester seat0 1234 user tty2 no -\n")
SHOW = NS(returncode=0, stdout="Type=wayland\nRemote=no\nState=active\nLockedHint=no\n")
for name, answers, want in (
        ("both work", {"list-sessions": LIST, "show-session": SHOW}, {"3": False}),
        ("no sessions", {"list-sessions": NS(returncode=0, stdout="")}, {}),
        ("list hangs or is missing", {"list-sessions": None}, None),
        ("list fails", {"list-sessions": NS(returncode=1, stdout="")}, None),
        ("one session can't be read", {"list-sessions": LIST, "show-session": None}, None),
        ("one session gives an error", {"list-sessions": LIST, "show-session": NS(returncode=1, stdout="")}, None)):
    loginctl.clear(); loginctl.update(answers)
    check(f"loginctl: {name} -> {want}", p.graphical_sessions("tester") == want)

p.graphical_sessions = lambda u: None if sess is None else dict(sess)
d = p.Daemon.__new__(p.Daemon)
d.cfg, d.sessions, d.sessions_unknown = {"user": "tester"}, None, False
d.idle_locks, d.listed_at = {}, None
d.our_unlocks, d.pending_notes, d.present, d.readings_note = {}, [], True, []
stamps = []; d.stamp_password = lambda why, now: stamps.append(why)
d.track_sessions(0); sess = None; d.track_sessions(2)
check("unreadable list keeps the last known sessions", d.sessions == {"3": False})
sess = {"3": False}; d.track_sessions(4)
check("the same session reappearing is not a password login", stamps == [])
sess = {"3": True}; d.track_sessions(6); sess = None; d.track_sessions(8); sess = {"3": False}; d.track_sessions(10)
check("a change nobody saw happen is not counted as a password", stamps == [])
sess = {"3": True}; d.track_sessions(12); sess = {"3": False}; d.track_sessions(14)
check("a password unlock seen normally still counts", len(stamps) == 1)
sess = {"3": False, "5": False}; d.track_sessions(16)
check("a new session seen normally still counts", len(stamps) == 2)
sys.exit(0 if all(ok) else 1)
