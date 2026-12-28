import os, sys, tempfile
HERE = os.path.dirname(os.path.abspath(__file__))
import atexit, shutil
os.environ["PROXIMITY_RUN_DIR"] = T = tempfile.mkdtemp(prefix="proximity-test-")
atexit.register(shutil.rmtree, T, True)
sys.path.insert(0, os.path.dirname(HERE))
import proximityd as p
ok = []
def check(n, c): ok.append(c); print(("PASS " if c else "FAIL ") + n)

# --- password time
p.boot_time = lambda: 1000
cfg = {"max_password_age_hours": 12}
def policy(text, now=100_000):
    open(p.LAST_PASSWORD_FILE, "w").write(text)
    return p.password_policy(cfg, now)[0]
check("password just now / 11 h ago -> ok", policy("100000\n") and policy(f"{100_000 - 11 * 3600}\n"))
check("password time in the future (clock set back) -> denied", not policy("100500\n"))
check("nan, inf, text, empty -> denied", not any(policy(t) for t in ("nan", "inf", "soon", "")))

# --- config values that would switch a check off or crash the daemon
base = open(os.path.join(HERE, "conf_watch")).read()
def loads(**kv):
    lines = [l for l in base.splitlines() if l.split("=")[0].strip() not in kv]
    path = os.path.join(T, "conf"); open(path, "w").write("\n".join(lines + [f"{k} = {v}" for k, v in kv.items()]))
    try: p.load_config(path); return True
    except SystemExit as e: return not e.code
    except ValueError: return "crash"
check("normal config loads", loads() is True)
bad = {"near_samples": (0, -1), "far_samples": (0,), "window": (0,), "ble_min_readings": (0,), "interval": (0, "nan", -2),
       "idle_interval": (0, "inf"), "ble_window_seconds": (0, "inf"), "ble_away_seconds": (-1, "nan"),
       "ble_silent_seconds": (0, "inf"), "watch_flag_max_age": (0, "inf"),
       "max_password_age_hours": (0, -1, "inf", "nan", "twelve")}
for key, values in bad.items():
    check(f"{key} = {' / '.join(map(str, values))} -> refused with a message", all(loads(**{key: v}) is False for v in values))
d = p.Daemon.__new__(p.Daemon)
d.cfg = {"near_samples": 0, "ble_away_seconds": 30}; d.ble = object(); d.silent_gone = False
d.present, d.seen_away, d.near_run, d.far_run, d.far_since, d.far_why = False, True, 0, 0, None, ""
check("not near -> never an unlock, whatever near_samples says", not d.update_presence(False, True, 10) and not d.present)
sys.exit(0 if all(ok) else 1)
