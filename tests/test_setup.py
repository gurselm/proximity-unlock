import importlib.machinery, importlib.util, os, sys
HERE = os.path.dirname(os.path.abspath(__file__))
path = os.path.join(os.path.dirname(HERE), "proximity-setup")
loader = importlib.machinery.SourceFileLoader("proximity_setup", path)
spec = importlib.util.spec_from_loader("proximity_setup", loader)
s = importlib.util.module_from_spec(spec); loader.exec_module(s)
ok = []
def check(n, c): ok.append(c); print(("PASS " if c else "FAIL ") + n)

# --- device detection from BlueZ objects
def dev(addr, name, icon=None, bonded=True, bearers=()):
    d = {"org.bluez.Device1": {"Address": addr, "Name": name, "Alias": name, "Bonded": bonded}}
    if icon: d["org.bluez.Device1"]["Icon"] = icon
    for b in bearers: d[f"org.bluez.Bearer.{b}1"] = {}
    return d
objs = {
    "/a": dev("11:22:33:44:55:66", "My iPhone", "phone", bearers=("BREDR", "LE")),
    "/a2": dev("11:22:33:44:55:66", "My iPhone", "phone", bearers=("BREDR",)),   # listed twice
    "/b": dev("66:55:44:33:22:11", "Apple Watch", bearers=("LE",)),
    "/c": dev("AA:AA:AA:AA:AA:01", "Headphones", "audio-headphones", bearers=("BREDR",)),
    "/d": dev("AA:AA:AA:AA:AA:02", "Old phone", "phone", bonded=False, bearers=("BREDR",)),
    "/e": dev("AA:AA:AA:AA:AA:03", "Some watch", bonded=False, bearers=("LE",)),
    "/hci0": {"org.bluez.Adapter1": {}},
}
phones, watches = s.pick_devices(objs)
check("finds the bonded iPhone once", phones == [("11:22:33:44:55:66", "My iPhone")])
check("finds the bonded watch", watches == [("66:55:44:33:22:11", "Apple Watch")])
check("ignores unbonded and non-phone devices", len(phones) == 1 and len(watches) == 1)

# --- thresholds from calibration readings (real numbers from this project's setup)
near, away, err = s.thresholds([-45, -44, -46, -43, -45, -47, -44], [-60, -62, -58, -61, -59])
check("watch -45/-60 -> near -50, away -55", (near, away, err) == (-50, -55, None))
near, away, err = s.thresholds([-31, -30, -33, -32, -29], [-52, -53, -51, -52])
check("phone -31/-52 -> near about -38, away below it", err is None and -40 <= near <= -36 and away <= near - 4)
near, away, err = s.thresholds([-45, -44, -46, -43, -45, -47, -44], [-75, -77, -73, -76, -74])
check("walked far (-45/-75) -> thresholds stay near the desk, not loose", near >= -52 and away >= -60)
near, away, err = s.thresholds([-45, -44, -46, -45], [-51, -52, -50, -51])
check("small gap -> still at least 3 dB between near and away", near is not None and away <= near - 3)
near, away, err = s.thresholds([-50, -49, -51, -50], [-52, -53, -51, -52])
check("no difference with distance -> problem reported", near is None and "barely" in err)
near, away, err = s.thresholds([-45, -44], [-60, -61, -62])
check("too few readings -> problem reported", near is None and "few" in err)
near, away, _ = s.thresholds([-40, -40, -41, -55, -40, -40, -40, -40], [-70, -72, -71, -69])
check("near stays below most desk readings", near <= -41)

# --- config writing
conf = "[proximity]\ndevice = X\n#watch_rssi_threshold = -45\nnear_samples = 2\n"
out = s.set_conf(conf, "near_samples", 1)
check("replaces an existing key", "near_samples = 1" in out and "near_samples = 2" not in out)
out = s.set_conf(conf, "watch_rssi_threshold", -50)
check("appends when only a commented line exists",
      out.count("watch_rssi_threshold = -50") == 1 and "#watch_rssi_threshold = -45" in out)
out = s.set_conf("[proximity]\nble_rssi_threshold = -40\n", "ble_rssi_threshold", -38)
check("doesn't touch similar keys", out == "[proximity]\nble_rssi_threshold = -38\n")
check("prefix keys stay separate",
      s.set_conf("[p]\nwatch_rssi_threshold = -45\n", "ble_rssi_threshold", -40).count("=") == 2)
sys.exit(0 if all(ok) else 1)
