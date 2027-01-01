import os, shutil, subprocess, sys, tempfile, time
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ok = []
def check(n, c): ok.append(c); print(("PASS " if c else "FAIL ") + n)

# Without the Bluetooth service, bluetoothctl waits for it forever.
tmp = tempfile.mkdtemp(prefix="proximity-test-")
with open(os.path.join(tmp, "bluetoothctl"), "w") as f: f.write("#!/bin/sh\nexec sleep 20\n")
os.chmod(os.path.join(tmp, "bluetoothctl"), 0o755)
with open(os.path.join(ROOT, "install.sh")) as f: text = f.read()
line = next((l for l in text.splitlines() if l.startswith("bt_info()")), "")
start = time.monotonic()
subprocess.run(["sh", "-c", line + "\nbt_info AA:BB:CC:DD:EE:FF"], env={**os.environ, "PATH": f"{tmp}:{os.environ['PATH']}"})
check("install.sh: gives up on a bluetoothctl that hangs",
      line and time.monotonic() - start < 8 and "bluetoothctl info" not in text.replace(line, ""))
shutil.rmtree(tmp)

if shutil.which("dbus-daemon"):   # a bus with no BlueZ on it
    bus = subprocess.Popen(["dbus-daemon", "--session", "--nofork", "--print-address"], stdout=subprocess.PIPE, text=True)
    env = {**os.environ, "DBUS_SYSTEM_BUS_ADDRESS": bus.stdout.readline().strip()}
    r = subprocess.run([sys.executable, os.path.join(ROOT, "le-pair-helper.py"), "--watch"], env=env,
                       capture_output=True, text=True, timeout=20)
    check("pairing helper: says so when there's no Bluetooth",
          r.returncode == 1 and r.stderr.startswith("Bluetooth isn't available") and "Traceback" not in r.stderr)
    # bluetoothd is there but doesn't answer (seen for 25 s right after a resume)
    mute = subprocess.Popen([sys.executable, "-c", "import dbus, time; b = dbus.SystemBus(); "
                             "b.request_name('org.bluez'); print('up', flush=True); time.sleep(60)"],
                            env=env, stdout=subprocess.PIPE, text=True)
    up = mute.stdout.readline().strip()
    r = subprocess.run([sys.executable, "-c", "import sys, time; sys.path.insert(0, sys.argv[1]); import proximityd as p; "
                        "d = p.DiscoveryKeeper(); t = time.monotonic(); print(d.ensure(), time.monotonic() - t < 5, d.error)", ROOT],
                       env=env, capture_output=True, text=True, timeout=60)
    check("daemon: a Bluetooth service that doesn't answer holds it up for a moment only",
          up == "up" and r.stdout.startswith("False True ") and "reply" in r.stdout)
    mute.kill(); mute.wait()
    bus.kill(); bus.wait()
sys.exit(0 if all(ok) else 1)
