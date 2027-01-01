#!/usr/bin/env python3
"""Bluetooth proximity login/unlock daemon (run as root).

Presence = the bonded phone completes an *encrypted, authenticated* L2CAP
connection (only the real device holds the link key, so address spoofing and
replay fail) AND its link RSSI stays above a calibrated threshold.

Policy: proximity only works if a real password was used since boot and
within max_password_age_hours. Unlocks happen only when the phone comes back
(far -> near), each one is logged and shown as a desktop notification, and a
kill switch file disables everything instantly.

State for the PAM helper goes to /run/proximity-unlock/state as
"allowed|denied <unix-ts> <reason>".

Subcommands: run (default), calibrate.
"""

import configparser
import ctypes
import fcntl
import os
import threading
import pwd
import re
import select
import socket
import statistics
import struct
import subprocess
import sys
import time
from collections import deque

CONFIG_PATH = os.environ.get("PROXIMITY_CONFIG", "/etc/proximity-unlock.conf")
RUN_DIR = os.environ.get("PROXIMITY_RUN_DIR", "/run/proximity-unlock")
STATE_FILE = os.path.join(RUN_DIR, "state")
LAST_PASSWORD_FILE = os.path.join(RUN_DIR, "last-password")  # tmpfs: gone after reboot
PAM_LOGIN_FILE = os.path.join(RUN_DIR, "pam-login")  # written by pam-check.sh
READINGS_FILE = os.path.join(RUN_DIR, "readings")  # live readings, for `proximity-unlock status`
GLOBAL_KILL = "/etc/proximity-unlock.disabled"

SOL_BLUETOOTH, BT_SECURITY = 274, 4
SEC_LEVELS = {"medium": 2, "high": 3}  # medium: encrypted; high: + MITM-protected key
MAC_RE = re.compile(r"^([0-9A-F]{2}:){5}[0-9A-F]{2}$")


def log(msg):
    print(msg, flush=True)


def awake():
    """Seconds that don't count sleep, like the kernel's jiffies."""
    return time.monotonic()


def mono():
    """Seconds on a clock that keeps counting while the computer sleeps
    (CLOCK_BOOTTIME), so readings from before a suspend age correctly."""
    return time.clock_gettime(time.CLOCK_BOOTTIME)


def slept_total():
    """Total seconds spent suspended since boot."""
    return time.clock_gettime(time.CLOCK_BOOTTIME) - time.monotonic()


def run(cmd, timeout=10):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except (subprocess.TimeoutExpired, FileNotFoundError):
        return None


# ---------------------------------------------------------------- config

LIMITS = {  # smallest and largest value that makes sense
    "near_samples": (1, 100), "far_samples": (1, 100), "window": (1, 100), "ble_min_readings": (1, 100),
    "interval": (0.2, 60), "idle_interval": (0.2, 60), "ble_window_seconds": (1, 60),
    "ble_away_seconds": (0, 3600), "ble_silent_seconds": (1, 86400), "watch_flag_max_age": (1, 86400),
    "max_password_age_hours": (0.01, 8760),
}


def load_config(path=CONFIG_PATH):
    try:
        cfg = read_config(path)
    except ValueError as e:
        sys.exit(f"bad value in {path}: {e}")
    for key, (low, high) in LIMITS.items():
        if not low <= cfg[key] <= high:  # also refuses nan
            sys.exit(f"{key} in {path} must be between {low} and {high}, not {cfg[key]}")
    return cfg


def read_config(path):
    cp = configparser.ConfigParser()
    if not cp.read(path):
        sys.exit(f"cannot read {path}")
    c = cp["proximity"]
    cfg = {
        "device": c.get("device", "").strip().upper(),
        "user": c.get("user", "").strip(),
        "security": c.get("security", "high").strip(),
        "psm": c.getint("psm", 1),
        "distance": c.get("distance", "ble").strip(),
        "ble_rssi_threshold": c.getint("ble_rssi_threshold", -50),
        "ble_window_seconds": c.getfloat("ble_window_seconds", 12),
        "ble_min_readings": c.getint("ble_min_readings", 2),
        "ble_away_threshold": c.getint("ble_away_threshold", -50),
        "ble_away_seconds": c.getfloat("ble_away_seconds", 30),
        "ble_silent_seconds": c.getfloat("ble_silent_seconds", 120),
        "watch_device": c.get("watch_device", "").strip().upper(),
        "watch_link_rssi": c.getboolean("watch_link_rssi", True),
        "watch_reconnect": c.getboolean("watch_reconnect", True),
        "sleep_counts_as_away": c.getboolean("sleep_counts_as_away", True),
        "watch_require_unlocked": c.getboolean("watch_require_unlocked", True),
        "watch_flag_max_age": c.getfloat("watch_flag_max_age", 300),
        "watch_identity": c.getboolean("watch_identity", False),
        "unlock_after_idle": c.getboolean("unlock_after_idle", False),
        "trace": c.getboolean("trace", False),
        "rssi_threshold": c.getint("rssi_threshold", 0),
        "window": c.getint("window", 3),
        "near_samples": c.getint("near_samples", 2),
        "far_samples": c.getint("far_samples", 3),
        "interval": c.getfloat("interval", 2.0),
        "idle_interval": c.getfloat("idle_interval", 5.0),
        "max_password_age_hours": c.getfloat("max_password_age_hours", 12),
        "unlock_session": c.getboolean("unlock_session", True),
        "notify": c.getboolean("notify", True),
    }
    cfg["watch_rssi_threshold"] = c.getint("watch_rssi_threshold", cfg["ble_rssi_threshold"])
    cfg["watch_away_threshold"] = c.getint("watch_away_threshold", cfg["ble_away_threshold"])
    if cfg["watch_device"] and not MAC_RE.match(cfg["watch_device"]):
        sys.exit(f"invalid watch_device MAC in {path}: {cfg['watch_device']!r}")
    if cfg["watch_identity"] and not cfg["watch_device"]:
        sys.exit("watch_identity needs watch_device")
    if cfg["unlock_after_idle"] and not cfg["watch_device"]:
        sys.exit("unlock_after_idle needs watch_device")
    if cfg["unlock_after_idle"] and cfg["interval"] > 3:
        # In a longer gap the screen could be opened and locked by hand unseen.
        sys.exit("unlock_after_idle needs interval = 3 or less")
    if cfg["watch_device"] and cfg["distance"] != "ble":
        sys.exit("watch_device needs distance = ble")
    if not MAC_RE.match(cfg["device"]):
        sys.exit(f"invalid device MAC in {path}: {cfg['device']!r}")
    if not cfg["user"]:
        sys.exit(f"no user set in {path}")
    if cfg["security"] not in SEC_LEVELS:
        sys.exit("security must be medium or high")
    if cfg["distance"] not in ("ble", "classic"):
        sys.exit("distance must be ble or classic")
    return cfg


# ---------------------------------------------------------------- bluetooth

class SecureLink:
    """Holds an L2CAP channel to the phone that the kernel refuses to open
    unless the link is authenticated and encrypted with the bonded key."""

    def __init__(self, mac, psm, level):
        self.mac, self.psm, self.level = mac, psm, level
        self.sock = None
        self.last_error = None
        self._bonded = False
        self._bond_checked = -1e9

    def close(self):
        if self.sock:
            try:
                self.sock.close()
            except OSError:
                pass
        self.sock = None

    def alive(self):
        if not self.sock:
            return False
        try:
            r, _, x = select.select([self.sock], [], [self.sock], 0)
            if x:
                return False
            if r:  # readable on a channel we never send on = data or hangup
                data = self.sock.recv(1024, socket.MSG_DONTWAIT)
                if not data:
                    return False
            return True
        except OSError:
            return False

    def ensure(self):
        if self.alive():
            return True
        self.close()
        # Never connect to an unbonded device: a secure connect would start a
        # pairing request on the phone every cycle.
        now = mono()
        if now - self._bond_checked > 30 or not self._bonded:
            self._bonded = is_paired(self.mac)
            self._bond_checked = now
        if not self._bonded:
            self.last_error = "device not paired/bonded (pair it with bluetoothctl first)"
            return False
        s = socket.socket(socket.AF_BLUETOOTH, socket.SOCK_SEQPACKET, socket.BTPROTO_L2CAP)
        s.settimeout(8)
        try:
            s.setsockopt(SOL_BLUETOOTH, BT_SECURITY, struct.pack("BB", self.level, 0))
            s.connect((self.mac, self.psm))
            got = s.getsockopt(SOL_BLUETOOTH, BT_SECURITY, 2)[0]
            if got < self.level:
                raise OSError(f"link security {got} < required {self.level}")
        except OSError as e:
            self.last_error = str(e)
            s.close()
            return False
        s.setblocking(False)
        self.sock = s
        self.last_error = None
        return True


LINK_GRACE = 60  # seconds a first connect may take before "no link" means "away"


class BackgroundLink:
    """Keeps the iPhone's secure link up from a background thread. A connect
    attempt can block for up to 8 s while the phone is out of range; done in
    the sampling loop, that froze sampling and delayed the unlock on return.
    ensure() now only reports the current state."""

    def __init__(self, link, retry=2):
        self.link, self.retry = link, retry
        self.up, self.paused = False, False
        self.kick = threading.Event()
        threading.Thread(target=self._run, daemon=True).start()

    @property
    def sock(self):
        return self.link.sock

    @property
    def last_error(self):
        return self.link.last_error

    def ensure(self):
        if self.paused:
            self.paused = False
            self.kick.set()
        return self.up

    def close(self):  # kill switch: drop the link and stop reconnecting
        self.paused = True
        self.up = False
        self.kick.set()

    def wake(self):  # e.g. after resume: check again right away
        self.up = False  # not up until checked again
        self.kick.set()

    def _run(self):
        while True:
            try:
                if self.paused:
                    self.link.close()
                    self.up = False
                else:
                    self.up = self.link.ensure()  # may block; that's fine here
            except Exception as e:  # never die
                self.up = False
                log(f"secure link error: {e!r}")
            self.kick.wait(1 if self.up else self.retry)
            self.kick.clear()


rssi_doubt = {}  # (mac, addr_type) -> awake() time of the last query, if it failed


def read_rssi(mac, addr_type=0):
    """Link RSSI of an existing connection. BR/EDR (addr_type 0) is relative
    to the controller's 'golden range' (0 = inside it); LE (1 = public) is in
    dBm. Needs root. After a failed query the kernel may answer with an old
    value (see BleRssi), so the next one waits until that has expired."""
    key = (mac, addr_type)
    if key in rssi_doubt and awake() - rssi_doubt[key] < CACHE_SECONDS:
        return None, None
    r = run(["btmgmt", "conn-info", "-t", str(addr_type), mac], timeout=5)
    m = re.search(r"RSSI (-?\d+)\s+TX power (-?\d+)", r.stdout) if r else None
    if m or (r and "Not Connected" in r.stdout + (r.stderr or "")):
        rssi_doubt.pop(key, None)
    else:
        rssi_doubt[key] = awake()
    return (int(m.group(1)), int(m.group(2))) if m else (None, None)


def apple_tlvs(eir):
    """Apple Continuity messages in BLE advertising data: [(type, bytes)].
    eir is a list of AD structures (len, ad_type, data...); Apple's are
    manufacturer data (0xFF) with company ID 0x004C, holding type/len/value
    messages (e.g. 0x10 Nearby Info). Unofficial, reverse-engineered format."""
    out, i = [], 0
    while i < len(eir):
        n = eir[i]
        if n == 0 or i + 1 + n > len(eir):
            break
        ad_type, data = eir[i + 1], eir[i + 2:i + 1 + n]
        if ad_type == 0xFF and len(data) >= 2 and data[0] == 0x4C and data[1] == 0x00:
            j = 2
            while j + 2 <= len(data):
                t, ln = data[j], data[j + 1]
                out.append((t, bytes(data[j + 2:j + 2 + ln])))
                j += 2 + ln
        i += 1 + n
    return out


CACHE_SECONDS = 3.1  # how long the kernel may repeat an old link RSSI, see BleRssi


class BleRssi:
    """Collects RSSI (dBm) of the phone's BLE advertisements.

    Listens on the kernel's mgmt control channel for Device Found events. The
    kernel already resolves the phone's rotating private addresses to its
    identity address using the IRK from the LE bond, so we only match the MAC.
    Needs root and an active LE discovery (see DiscoveryKeeper).
    """

    MGMT_EV_DEVICE_FOUND = 0x0012
    MGMT_EV_CMD_COMPLETE = 0x0001
    MGMT_EV_CMD_STATUS = 0x0002
    MGMT_OP_GET_CONN_INFO = 0x0031
    NO_LINK = (0x02, 0x0F, 0x11)  # not connected, adapter off, no adapter
    link_readings = None  # LinkReadings that also gets the link RSSI replies

    # The kernel answers Get Connection Information from a cache for 1-3 s
    # after it last *asked* the chip, even if the chip never answered. So a
    # dead chip looks like a steady signal. Once a request fails or stays
    # unanswered, only replies to requests further apart than that count.
    asked = None  # awake() time of the last request
    waiting = False  # ...it has no reply yet
    spaced = True  # ...its reply can't come from the cache
    failing = None  # mono() time since when the chip doesn't answer
    doubt = False  # like failing, but only because the cache may be old
    heard = None  # mono() time of the last advertisement from any device

    def __init__(self, mac, keep_seconds=60):
        self.mac = mac.upper()
        self.readings = deque()  # (mono() time, rssi)
        self.started = mono()
        self.apple = None  # (time, rssi, [(type, bytes)]) from the latest Apple advertisement
        self.keep = keep_seconds
        self.lock = threading.Lock()
        self.error = None
        self.sock = None
        self.link_last = None  # mono() time of the last link RSSI reply
        threading.Thread(target=self._run, daemon=True).start()

    def _open(self):
        s = socket.socket(socket.AF_BLUETOOTH, socket.SOCK_RAW, socket.BTPROTO_HCI)

        class SockaddrHci(ctypes.Structure):
            _fields_ = [("family", ctypes.c_ushort), ("dev", ctypes.c_ushort),
                        ("channel", ctypes.c_ushort)]

        addr = SockaddrHci(socket.AF_BLUETOOTH, 0xFFFF, 3)  # HCI_DEV_NONE, HCI_CHANNEL_CONTROL
        libc = ctypes.CDLL(None, use_errno=True)
        if libc.bind(s.fileno(), ctypes.byref(addr), ctypes.sizeof(addr)) != 0:
            err = ctypes.get_errno()
            s.close()
            raise OSError(err, os.strerror(err))
        return s

    def _run(self):
        while True:
            try:
                s = self._open()
                self.sock, self.error = s, None
                while True:
                    self.handle(s.recv(4096), mono())
            except OSError as e:
                self.sock, self.error = None, str(e)
                time.sleep(5)

    def request_conn_info(self, addr_type=1, index=0):
        """Ask the kernel for the RSSI of our LE connection to this device
        (mgmt Get Connection Information). The reply arrives on the same
        socket and handle() adds it as a reading. Much cheaper than running
        btmgmt every second. addr_type 1 = LE public, index 0 = hci0."""
        s, now = self.sock, awake()
        if not s:
            return False
        gap = CACHE_SECONDS if self.asked is None else now - self.asked
        if self.waiting and gap < 1:
            return False
        if self.waiting and self.failing is None:
            self.failing = mono()
        spaced = gap >= CACHE_SECONDS
        if (self.failing is not None or self.doubt) and not spaced:
            return False
        self.asked, self.waiting, self.spaced = now, True, spaced
        addr = bytes(int(x, 16) for x in reversed(self.mac.split(":")))
        try:
            s.send(struct.pack("<HHH", self.MGMT_OP_GET_CONN_INFO, index, 7) + addr + bytes([addr_type]))
            return True
        except OSError:
            return False

    def clear(self):
        """Forget all readings and the watch's lock flag; silence is counted
        from now."""
        with self.lock:
            self.readings.clear()
            self.apple = None
        self.started = mono()
        self.doubt = True  # what the kernel has cached is from before, too

    def add(self, rssi, now):
        with self.lock:
            self.readings.append((now, rssi))
            while self.readings and now - self.readings[0][0] > self.keep:
                self.readings.popleft()

    def answered(self, status, now):
        """A reply to request_conn_info came. True if its RSSI is a real one."""
        self.waiting = False
        if status in self.NO_LINK:
            self.failing, self.doubt = None, False  # nothing cached: the next link starts fresh
        elif status != 0:
            self.failing = self.failing or now
        elif (self.failing is None and not self.doubt) or self.spaced:
            self.failing, self.doubt = None, False
            return True
        return False

    def handle(self, pkt, now):
        if len(pkt) < 6:
            return
        opcode, _index, _plen = struct.unpack_from("<HHH", pkt, 0)
        if opcode == self.MGMT_EV_CMD_STATUS and len(pkt) >= 9:
            cmd, status = struct.unpack_from("<HB", pkt, 6)
            if cmd == self.MGMT_OP_GET_CONN_INFO:
                self.answered(status, now)
            return
        if opcode == self.MGMT_EV_CMD_COMPLETE:
            # reply to request_conn_info: cmd opcode, status, addr, type, rssi, ...
            if len(pkt) >= 6 + 3 + 10:
                cmd, status = struct.unpack_from("<HB", pkt, 6)
                mac = ":".join(f"{b:02X}" for b in reversed(pkt[9:15]))
                rssi = struct.unpack_from("<b", pkt, 16)[0]
                if (cmd == self.MGMT_OP_GET_CONN_INFO and mac == self.mac
                        and self.answered(status, now) and rssi not in (127, -127)):
                    self.add(rssi, now)
                    self.link_last = now
                    if self.link_readings is not None:
                        self.link_readings.add(rssi, now)
            return
        if opcode != self.MGMT_EV_DEVICE_FOUND or len(pkt) < 6 + 14:
            return
        self.heard = now
        mac = ":".join(f"{b:02X}" for b in reversed(pkt[6:12]))
        addr_type, rssi = pkt[12], struct.unpack_from("<b", pkt, 13)[0]
        if mac != self.mac or addr_type not in (1, 2) or rssi in (127, -127):
            return
        self.add(rssi, now)
        if len(pkt) >= 20:
            eir_len = struct.unpack_from("<H", pkt, 18)[0]
            tlvs = apple_tlvs(pkt[20:20 + eir_len])
            if tlvs:
                with self.lock:
                    self.apple = (now, rssi, tlvs)

    def median(self, window_seconds, min_readings, now=None):
        now = mono() if now is None else now
        with self.lock:
            vals = [r for t, r in self.readings if now - t <= window_seconds]
        if len(vals) < min_readings:
            return None
        return statistics.median(vals)

    def last(self):
        with self.lock:
            return self.readings[-1] if self.readings else None

    def unlocked(self, max_age, now=None):
        """Watch lock state from its Apple Nearby Info (0x10) flags byte:
        bit 0x80 is set while the watch is on the wrist and unlocked (seen on
        this watch and reported by others; unofficial). Returns (True/False/None
        for unknown, age in seconds)."""
        now = mono() if now is None else now
        with self.lock:
            a = self.apple
        if not a:
            return None, None
        nearby = [v for t, v in a[2] if t == 0x10 and len(v) >= 2]
        age = now - a[0]
        if not nearby or age > max_age:
            return None, age
        return bool(nearby[0][1] & 0x80), age

    def recent(self, n, window_seconds, now=None):
        """The last n readings, if all of them are from the last window_seconds."""
        now = mono() if now is None else now
        with self.lock:
            vals = [r for t, r in list(self.readings)[-n:] if now - t <= window_seconds]
        return vals if len(vals) == n else None

    def since(self, t):
        """Readings newer than mono() time t."""
        with self.lock:
            return [(ts, r) for ts, r in self.readings if ts > t]

    def count(self, window_seconds, now=None):
        now = mono() if now is None else now
        with self.lock:
            return sum(1 for t, _ in self.readings if now - t <= window_seconds)


class LinkReadings(BleRssi):
    """RSSI readings from the watch's LE connection only (no advertisements,
    no reader thread): the distance source when the watch proves identity."""

    def __init__(self, keep_seconds=60):
        self.readings, self.keep = deque(), keep_seconds
        self.lock, self.started = threading.Lock(), mono()


HCIGETCONNLIST = 0x800448D4
LINK_CENTRAL, LINK_ENCRYPT, LE_LINK, LINK_CONNECTED = 0x1, 0x4, 0x80, 1


def parse_conn_list(buf):
    """struct hci_conn_list_req -> [(mac, type, state, link_mode)]."""
    out = []
    for i in range(struct.unpack_from("<H", buf, 2)[0]):
        _h, addr, typ, _out, state, mode = struct.unpack_from("<H6sBBHI", buf, 4 + 16 * i)
        out.append((":".join(f"{b:02X}" for b in reversed(addr)), typ, state, mode))
    return out


def le_link_encrypted(mac, index=0, max_conns=16):
    """True if the kernel has an encrypted LE connection to this bonded device,
    opened by us. Encryption starts from the key stored when pairing, so a
    device that only copies the watch's address or advertisements can't get
    here (BlueZ also refuses silent re-pairing: JustWorksRepairing=never)."""
    buf = bytearray(struct.pack("<HH", index, max_conns) + bytes(16 * max_conns))
    try:
        with socket.socket(socket.AF_BLUETOOTH, socket.SOCK_RAW, socket.BTPROTO_HCI) as s:
            fcntl.ioctl(s.fileno(), HCIGETCONNLIST, buf, True)
    except OSError:
        return False
    need = LINK_CENTRAL | LINK_ENCRYPT
    return any(m == mac and t == LE_LINK and st == LINK_CONNECTED and mode & need == need
               for m, t, st, mode in parse_conn_list(buf))


class LinkKeeper:
    """Reconnects the watch's LE link when it drops (e.g. after you were out of
    range). The link gives an RSSI reading every sample instead of an
    advertisement every ~6 s. Runs in its own thread so a slow connect never
    delays sampling.

    Uses BlueZ's LE-only bearer (org.bluez.Bearer.LE1). The general Connect
    (`bluetoothctl connect`) prefers classic Bluetooth for the watch, then
    tries audio profiles and makes the desktop ask to pair with a PIN."""

    BLUEZ = "org.bluez"

    def __init__(self, mac, every=15, fast=2, fast_window=30):
        self.mac, self.every, self.fast, self.fast_window = mac, every, fast, fast_window
        self.fast_until = 0.0
        self.attempts = self.successes = 0
        self.unsupported = False
        self._bus = None
        self.kick = threading.Event()
        threading.Thread(target=self._run, daemon=True).start()

    def wake(self):
        """Try now, then every `fast` seconds for `fast_window` seconds: right
        after a resume the adapter may still be coming back."""
        self.fast_until = mono() + self.fast_window
        self.kick.set()

    def next_wait(self):
        return self.fast if mono() < self.fast_until else self.every

    def _device(self):
        """The watch's BlueZ object. Its path is named after the address it
        first paired from, not its identity address, so look it up."""
        import dbus
        if self._bus is None:
            self._bus = dbus.SystemBus(private=True)  # this thread's own connection
        om = dbus.Interface(self._bus.get_object(self.BLUEZ, "/"), "org.freedesktop.DBus.ObjectManager")
        for path, ifaces in om.GetManagedObjects().items():
            d = ifaces.get("org.bluez.Device1")
            if d and str(d.get("Address", "")).upper() == self.mac:
                return self._bus.get_object(self.BLUEZ, path), ifaces
        return None, {}

    def tick(self):
        import dbus
        dev, ifaces = self._device()
        if dev is None:
            return
        le, bredr = ifaces.get("org.bluez.Bearer.LE1"), ifaces.get("org.bluez.Bearer.BREDR1")
        if le is None:
            if not self.unsupported:
                log("watch reconnect: this BlueZ has no LE bearer interface; not reconnecting")
            self.unsupported = True
            return
        if bredr and bredr.get("Connected") and not le.get("Connected"):
            # A classic connection to the watch is never wanted (no bond, PIN prompts).
            log("dropping classic Bluetooth connection to the watch")
            try:
                dbus.Interface(dev, "org.bluez.Device1").Disconnect()
            except dbus.exceptions.DBusException:
                pass
            time.sleep(2)
        if le.get("Connected"):
            return
        self.attempts += 1
        try:
            dbus.Interface(dev, "org.bluez.Bearer.LE1").Connect(timeout=20)
            self.successes += 1
            log("watch link reconnected")
        except dbus.exceptions.DBusException:
            pass  # out of range, or a connect already in progress

    def _run(self):
        while True:
            try:
                self.tick()
            except Exception as e:  # never die
                log(f"watch reconnect error: {e!r}")
                self._bus = None
            self.kick.wait(self.next_wait())
            self.kick.clear()


class DiscoveryKeeper:
    """Keeps a BlueZ LE discovery session open so advertisements are reported."""

    # Seconds per call. The main loop waits for this, and right after a resume
    # bluetoothd may not answer at all; D-Bus itself would wait 25 s.
    PATIENCE = 2

    def __init__(self):
        self.bus = None
        self.error = None

    def ensure(self):
        try:
            import dbus
            if self.bus is None:
                self.bus = dbus.SystemBus()
            # introspect=False: that would be one more call, without a time limit
            obj = self.bus.get_object("org.bluez", "/org/bluez/hci0", introspect=False)
            props = dbus.Interface(obj, "org.freedesktop.DBus.Properties")
            if props.Get("org.bluez.Adapter1", "Discovering", timeout=self.PATIENCE):
                return True
            ad = dbus.Interface(obj, "org.bluez.Adapter1")
            le_only = dbus.Dictionary({"Transport": "le", "DuplicateData": dbus.Boolean(True)}, signature="sv")
            ad.SetDiscoveryFilter(le_only, timeout=self.PATIENCE)
            ad.StartDiscovery(timeout=self.PATIENCE)
            self.error = None
            return True
        except Exception as e:  # bluetoothd restarting, adapter off, ...
            self.error = str(e)
            self.bus = None
            return False


def is_paired(mac):
    r = run(["bluetoothctl", "info", mac])
    return bool(r and re.search(r"^\s*Paired: yes", r.stdout, re.M)
                and re.search(r"^\s*Bonded: yes", r.stdout, re.M))


# ---------------------------------------------------------------- sessions / policy

def read_ts(path):
    try:
        with open(path) as f:
            return float(f.read().split()[0])
    except (OSError, ValueError, IndexError):
        return None


def write_atomic(path, text):
    os.makedirs(os.path.dirname(path), mode=0o755, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        f.write(text)
    os.chmod(tmp, 0o644)
    os.replace(tmp, path)


def boot_time():
    with open("/proc/stat") as f:
        for line in f:
            if line.startswith("btime "):
                return int(line.split()[1])
    return 0


def kill_switch_on(user):
    if os.path.exists(GLOBAL_KILL):
        return True
    try:
        home = pwd.getpwnam(user).pw_dir
    except KeyError:
        return True
    return os.path.exists(os.path.join(home, ".config/proximity-unlock/disabled"))


def password_policy(cfg, now):
    """Returns (ok, reason)."""
    last = read_ts(LAST_PASSWORD_FILE)
    if last is None or last < boot_time():
        return False, "no-password-since-boot"
    if not now - last >= 0:  # the clock was set back: the real age is unknown
        return False, "password-time-in-future"
    if now - last > cfg["max_password_age_hours"] * 3600:
        return False, "password-too-old"
    return True, "ok"


def graphical_sessions(user):
    """{session_id: locked_bool} for the user's local graphical sessions, or
    None if they can't be read (which is not the same as "no sessions").
    Asks logind over D-Bus (no process per check); loginctl as a fallback."""
    try:
        return sessions_dbus(user)
    except Exception:
        return sessions_loginctl(user)


def sessions_dbus(user):
    import dbus
    bus = dbus.SystemBus()  # dbus-python reuses one shared connection
    login1 = "org.freedesktop.login1"
    mgr = dbus.Interface(bus.get_object(login1, "/org/freedesktop/login1"), login1 + ".Manager")
    out = {}
    for sid, _uid, name, _seat, path in mgr.ListSessions():
        if str(name) != user:
            continue
        props = dbus.Interface(bus.get_object(login1, path),
                               "org.freedesktop.DBus.Properties").GetAll(login1 + ".Session")
        if str(props["Type"]) in ("wayland", "x11") and not props["Remote"] \
                and str(props["State"]) != "closing":
            out[str(sid)] = bool(props["LockedHint"])
    return out


def sessions_loginctl(user):
    r = run(["loginctl", "list-sessions", "--no-legend"])
    out = {}
    if not r or r.returncode != 0:
        return None
    for line in r.stdout.splitlines():
        parts = line.split()
        if len(parts) < 3 or parts[2] != user:
            continue
        sid = parts[0]
        p = run(["loginctl", "show-session", sid, "-p", "Type", "-p", "LockedHint",
                 "-p", "Remote", "-p", "State"])
        if not p or p.returncode != 0:
            return None
        props = dict(l.split("=", 1) for l in p.stdout.splitlines() if "=" in l)
        if props.get("Type") in ("wayland", "x11") and props.get("Remote") == "no" \
                and props.get("State") != "closing":
            out[sid] = props.get("LockedHint") == "yes"
    return out


def notify(cfg, title, body):
    log(f"notify: {title} - {body}")
    if not cfg["notify"]:
        return True
    try:
        uid = pwd.getpwnam(cfg["user"]).pw_uid
    except KeyError:
        return False
    bus = f"/run/user/{uid}/bus"
    if not os.path.exists(bus):
        return False
    r = run(["runuser", "-u", cfg["user"], "--", "env", f"DBUS_SESSION_BUS_ADDRESS=unix:path={bus}",
             "notify-send", "-a", "Proximity Login", "-i", "bluetooth", "-u", "normal",
             title, body], timeout=10)
    return bool(r and r.returncode == 0)


def lock_screen_text(cfg, text):
    """Shows a line for 2 s, on Plasma's lock screen too (like the volume display)."""
    if not cfg["notify"]:
        return
    try:
        uid = pwd.getpwnam(cfg["user"]).pw_uid
    except KeyError:
        return
    if os.path.exists(f"/run/user/{uid}/bus"):
        # Not runuser: that opens a login session every time.
        run(["setpriv", f"--reuid={uid}", f"--regid={pwd.getpwuid(uid).pw_gid}", "--clear-groups",
             "busctl", f"--address=unix:path=/run/user/{uid}/bus", "--timeout=2", "--auto-start=no", "call", "org.kde.plasmashell", "/org/kde/osdService", "org.kde.osdService",
             "showText", "ss", "network-bluetooth-inactive", text], timeout=4)


class InputTimes:
    """When a key, button or the lid was last used: only the times. Which key
    it was is never looked at, kept or logged. Reads what the kernel buffered
    whenever poll() is called, so typing doesn't wake the daemon."""
    EVENT = struct.Struct("llHHi")  # struct input_event: time, type, code, value
    EV_KEY, EV_SW, SW_LID = 1, 5, 0
    SET_CLOCK = 0x400445A0  # EVIOCSCLOCKID
    SYS = "/sys/class/input"
    MAX_READS = 64  # per device and poll, so a broken device can't keep us here

    def __init__(self, folder="/dev/input"):
        self.folder = folder
        # name -> (which device node, fd or None if we don't need this one).
        # Names get reused: after a driver reload, event10 can be a keyboard.
        self.devices = {}
        self.last_input = None  # mono() time of anything at all, movement too
        self.last_press = None  # mono() time of a key press, click or touch
        self.blind = mono()  # nothing is known from before this
        self.trouble = {}  # name -> error already logged
        self.poll()

    def wanted(self, name):
        """Has keys or buttons, or is the lid. (Not audio jacks, the speaker, ...)"""
        def bits(kind):
            with open(f"{self.SYS}/{name}/device/capabilities/{kind}") as f:
                return int(f.read().split()[-1], 16)
        return bool(bits("ev") & 1 << self.EV_KEY or bits("sw") & 1 << self.SW_LID)

    @staticmethod
    def node(st):
        return st.st_ino, st.st_rdev  # devtmpfs gives every new node a new number

    def drop(self, name):
        _node, fd = self.devices.pop(name)
        if fd is not None:  # one we don't need coming or going hides nothing
            self.blind = mono()
            try:
                os.close(fd)
            except OSError:
                pass

    def reset(self):
        """Forget everything: after a resume the devices may be new ones."""
        for name in list(self.devices):
            self.drop(name)
        self.last_press = None
        self.blind = mono()

    def rescan(self):
        names = [n for n in os.listdir(self.folder) if n.startswith("event")]
        for name in set(self.devices) - set(names):
            self.drop(name)
        for name in names:
            try:
                self.watch(name)
                self.trouble.pop(name, None)
            except (OSError, ValueError, IndexError) as e:
                self.cannot(name, e)

    def cannot(self, name, e):
        """There's a device we can't watch: never call it idle."""
        self.blind = mono()
        if self.trouble.get(name) != str(e):
            self.trouble[name] = str(e)
            log(f"can't watch input device {name} ({e}): idle unlock is off until that works")

    def watch(self, name):
        path, fd = os.path.join(self.folder, name), None
        node = self.node(os.stat(path))
        if name in self.devices:
            if self.devices[name][0] == node:
                return
            self.drop(name)
        try:
            if self.wanted(name):
                self.blind = mono()
                fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC)
                fcntl.ioctl(fd, self.SET_CLOCK, struct.pack("i", time.CLOCK_BOOTTIME))
            # Still the device that was looked up above?
            if self.node(os.stat(path)) != node or (fd is not None and self.node(os.fstat(fd)) != node):
                raise OSError("replaced just now")
        except BaseException:
            if fd is not None:
                os.close(fd)
            raise
        self.devices[name] = node, fd

    def poll(self):
        try:
            self.rescan()
            self.trouble.pop(self.folder, None)
        except OSError as e:
            self.cannot(self.folder, e)
        for name, (_node, fd) in list(self.devices.items()):
            if fd is None:
                continue
            try:
                for _ in range(self.MAX_READS):
                    data = os.read(fd, self.EVENT.size * 256)
                    if not data:
                        break
                    for sec, usec, kind, _code, value in self.EVENT.iter_unpack(data):
                        t = sec + usec / 1e6
                        self.last_input = max(self.last_input or 0, t)
                        if kind == self.EV_KEY and value == 1:
                            self.last_press = max(self.last_press or 0, t)
                else:
                    self.blind = mono()  # there's more that we haven't seen
            except BlockingIOError:
                pass
            except (OSError, struct.error):  # unplugged, or its driver was reloaded
                self.drop(name)

    def idle_at(self, t):
        """Seconds without any input up to t, as far as we can be sure.
        Negative if there was input after t."""
        return t - max(self.last_input or 0, self.blind)


class Daemon:
    IDLE_LOCK = 45  # no input for this long before a lock: nobody locked it by hand
    LIST_SLACK = 3  # seconds a session list may be late and still tell us everything
    TOUCH_VALID = 10  # seconds a press waits for a strong enough watch reading
    stamp_due = stamp_error = None  # time of a password use that isn't saved yet
    HURRY_AGAIN = 30, 30, 60, 300  # seconds to wait after 0, 1, 2, 3 or more hurried reconnects
    hurries = 0  # hurried reconnects since you were last near
    inputs = None  # InputTimes when unlock_after_idle is on
    BT_GRACE = 15  # seconds
    background_link = True  # tests turn this off to drive the link synchronously

    def __init__(self, cfg, now=time.time, elapsed=None):
        self.cfg = cfg
        self.now = now
        # For durations: the wall clock can jump when it gets set after a start
        # or resume. Tests that bring their own clock use it for both.
        self.elapsed = elapsed or (mono if now is time.time else now)
        link = SecureLink(cfg["device"], cfg["psm"], SEC_LEVELS[cfg["security"]])
        self.link = BackgroundLink(link) if self.background_link else link
        self.link_keeper = None
        self.slept_ref = None  # slept_total() at the previous step
        self.watch_link = None  # LinkReadings when watch_identity is on
        self.watch_ok = False  # encrypted link to the watch is up
        self.prev_far = False
        self.blocker, self.blocker_logged = "", None
        self.resumed_at = None  # mono() time of the last resume
        self.disc_ok = True
        self.rssi = deque(maxlen=cfg["window"])
        self.near_run = 0
        self.far_run = 0
        self.far_since = None
        self.link_seen = False  # the secure link was up since the start, resume or kill switch
        self.link_wait = None  # ...and since when we've been waiting for it
        self.far_why = ""
        self.readings_note = []
        self.silent_gone = False  # silence already lasted ble_silent_seconds: gone now
        self.present = False
        self.seen_away = False  # unlock only after the phone was really seen away
        self.sessions_unknown = False  # the last poll failed
        self.sessions = None  # unknown until first poll; pre-existing ones are ignored
        self.our_unlocks = {}  # sid -> time we unlocked it
        self.pending_notes = []  # (due_time, deadline, title, body)
        self.ble = self.disc = self.watch = None
        self.dist_src = None  # "watch" or "iPhone" when a watch is configured
        self.trace_t = mono()  # advertisements already traced
        self.bt_why, self.bt_since = "", None  # what's wrong with Bluetooth, since when
        self.bt_dead = None  # mono() time since when the chip doesn't answer
        self.bt_told, self.bt_noted, self.bt_shown = False, False, None
        self.hurried_at = None  # mono() time hurry_watch_link last woke the reconnector
        self.steps = 0
        self.listed_at = None  # mono() time just before the last session list was read
        self.idle_locks = {}  # sid -> mono() time we saw it lock from inactivity, you still here
        if cfg["unlock_after_idle"]:
            self.inputs = InputTimes()
        if cfg["distance"] == "ble":
            self.ble = BleRssi(cfg["device"])
            self.disc = DiscoveryKeeper()
            if cfg["watch_device"]:
                self.watch = BleRssi(cfg["watch_device"])
                if cfg["watch_identity"]:
                    self.watch_link = self.watch.link_readings = LinkReadings()
                if cfg["watch_link_rssi"] and cfg["watch_reconnect"]:
                    self.link_keeper = LinkKeeper(cfg["watch_device"])

    # --- presence
    def sample(self):
        """Returns (near, rssi, far). Identity always comes from the secure
        classic link; distance from BLE advertisements or classic link RSSI.
        In BLE mode "far" is stricter than "not near": readings between the
        away and near thresholds count as neither, so presence doesn't flap.
        A pocketed or locked iPhone may stop advertising for a while, so a gap
        in readings only counts as far once it lasts ble_silent_seconds."""
        self.far_why, self.silent_gone = "", False
        self.readings_note = []
        self.blocker = ""  # why this sample isn't "near" (for the log)
        phone_ok = self.link.ensure()
        self.link_seen = self.link_seen or phone_ok
        if self.watch_link is not None:
            self.watch_ok = le_link_encrypted(self.cfg["watch_device"])
            if not self.watch_ok:
                self.watch_link.clear()  # never reuse readings from another link
            if isinstance(self.link, BackgroundLink):
                # Paging an absent phone hogs the radio; go easy while the watch vouches.
                self.link.retry = 15 if self.watch_ok else 2
            self.link_seen = self.link_seen or self.watch_ok
            if self.watch_ok and not phone_ok:
                return self.sample_watch_only()
        if not phone_ok and not self.link_seen:
            if self.link_wait is None:
                self.link_wait = self.elapsed()
            if self.elapsed() - self.link_wait < LINK_GRACE:
                # Still connecting: not near, but no sign of being away either.
                self.readings_note.append(f"secure link to iPhone: connecting ({self.link.last_error})")
                self.rssi.clear()
                self.blocker = "iPhone secure link down"
                return False, None, False
        if not phone_ok:
            self.readings_note.append(f"secure link to iPhone: down ({self.link.last_error})")
            self.rssi.append(None)
            self.far_why = "secure link lost"
            self.blocker = ("no encrypted link to the iPhone or the watch" if self.watch_link is not None
                            else "iPhone secure link down")
            return False, None, True
        if self.ble:
            # Identity always comes from the iPhone's secure link above (BLE
            # advertisements can be recorded and replayed). Distance comes from
            # the watch when one is set and heard, so the phone can stay on the
            # desk; otherwise from the iPhone.
            phone = self.ble_eval(
                self.ble, "iPhone", self.cfg["ble_rssi_threshold"], self.cfg["ble_away_threshold"])
            if self.watch:
                if self.cfg["watch_link_rssi"] and hasattr(self.watch, "add"):
                    # The watch keeps an LE connection to the laptop (it bonded
                    # as a heart-rate strap). Its link RSSI is in dBm like the
                    # advertisements but available every sample, not every ~6 s.
                    if hasattr(self.watch, "request_conn_info"):
                        # reply is added by the reader thread, used from the next sample
                        self.watch.request_conn_info()
                    else:
                        conn, _ = read_rssi(self.cfg["watch_device"], 1)
                        if conn is not None and conn not in (127, -127):
                            self.watch.add(conn, mono())
                watch = self.ble_eval(self.watch, "watch", self.cfg["watch_rssi_threshold"],
                                      self.cfg["watch_away_threshold"])
                wsilent = watch[3]
                unlocked, age = self.watch.unlocked(self.cfg["watch_flag_max_age"])
                self.readings_note.append(
                    "watch lock: " + {True: "unlocked", False: "LOCKED", None: "unknown"}[unlocked]
                    + (f" (flag {age:.0f}s old)" if age is not None else ""))
                # A locked (or unknown) watch can't vouch for you: it may be off
                # someone's wrist. It still measures distance (so walking off
                # with it counts as away), but it never counts as near.
                ll = getattr(self.watch, "link_last", None)
                if self.cfg["watch_link_rssi"] and hasattr(self.watch, "link_last"):
                    self.readings_note.append(
                        "watch link: " + (f"last reading {mono() - ll:.0f}s ago" if ll else "no readings yet"))
                usable = not self.cfg["watch_require_unlocked"] or unlocked is True
                if self.watch.last() is not None and not wsilent:
                    src = "watch"
                elif self.dist_src == "watch" and not self.present:
                    # The watch left with you and is out of range. Stay on the
                    # watch so the phone left on the desk can't unlock before
                    # an unlocked watch comes back.
                    src = "watch"
                else:
                    # Never heard yet, or went quiet while you were here
                    # (taken off and out of battery, ...): fall back to the iPhone.
                    src = "iPhone"
                if src == "watch" and not usable:
                    watch = (False, None, watch[2], watch[3], watch[4])
                if src != self.dist_src and self.dist_src is not None:
                    log(f"distance now from {src}")
                self.dist_src = src
                self.readings_note.append(f"distance from: {src}")
                near, rssi, far, silent, why = watch if src == "watch" else phone
            else:
                near, rssi, far, silent, why = phone
            self.silent_gone = silent
            if not near:
                self.blocker = f"{self.dist_src or 'iPhone'} signal weak or too few readings"
                if self.watch and self.dist_src == "watch" and not usable:
                    self.blocker = "watch locked" if unlocked is False else "watch lock state unknown"
            if far:
                self.far_why = why
            return near, rssi, far
        if self.resumed_at is not None and mono() - self.resumed_at < CACHE_SECONDS + 0.5:
            # read_rssi can't answer yet; that's no sign of being away.
            self.blocker = "waiting for a fresh signal"
            return False, None, False
        rssi, tx = read_rssi(self.cfg["device"])
        self.rssi.append(rssi)
        vals = [v for v in self.rssi if v is not None]
        if len(vals) < len(self.rssi):  # any failed reading in window = not near
            return False, rssi, True
        near = statistics.median(vals) >= self.cfg["rssi_threshold"]
        return near, rssi, not near

    def sample_watch_only(self):
        """The iPhone isn't reachable, but the watch's encrypted link is up and
        proves it's the bonded watch. Distance then comes only from that link's
        RSSI: advertisements can be replayed. The lock flag does come from
        advertisements, so it must be fresh."""
        if hasattr(self.watch, "request_conn_info"):
            self.watch.request_conn_info()
        near, rssi, far, silent, why = self.ble_eval(
            self.watch_link, "watch link", self.cfg["watch_rssi_threshold"],
            self.cfg["watch_away_threshold"])
        if self.watch_link.last() is None:
            far = self.prev_far  # just reconnected: unknown, don't reset the away countdown
            why = "watch link: no readings yet"
        unlocked, age = self.watch.unlocked(min(60, self.cfg["watch_flag_max_age"]))
        self.readings_note += [
            "watch lock: " + {True: "unlocked", False: "LOCKED", None: "unknown"}[unlocked]
            + (f" (flag {age:.0f}s old)" if age is not None else ""),
            "identity and distance from: watch (iPhone not reachable)"]
        if self.cfg["watch_require_unlocked"] and unlocked is not True:
            near = False
            self.blocker = "watch locked" if unlocked is False else "watch lock state unknown"
        elif not near:
            self.blocker = "watch link signal weak or too few readings"
        self.dist_src, self.silent_gone = "watch", silent
        if far:
            self.far_why = why
        return near, rssi, far

    def ble_eval(self, ble, label, near_thr, away_thr):
        """Returns (near, rssi label, far, silent_gone, why) for one BLE device.
        Near: the latest ble_min_readings readings are all at or above the
        threshold (reacts within a couple of advertisements when you sit down).
        Far: the median over ble_window_seconds (slow on purpose)."""
        rssi = ble.median(self.cfg["ble_window_seconds"], self.cfg["ble_min_readings"])
        if hasattr(ble, "recent"):
            latest = ble.recent(self.cfg["ble_min_readings"], self.cfg["ble_window_seconds"])
            near = latest is not None and min(latest) >= near_thr
            near_rssi = min(latest) if near else rssi
        else:  # test doubles
            near, near_rssi = rssi is not None and rssi >= near_thr, rssi
        last = ble.last()
        n = ble.count(self.cfg["ble_window_seconds"]) if hasattr(ble, "count") else "?"
        self.readings_note.append(
            f"{label}: median {rssi if rssi is not None else '-'} dBm (need >= {near_thr}, away < {away_thr}), "
            f"{n} readings in {self.cfg['ble_window_seconds']:.0f}s, last "
            + (f"{last[1]} dBm {mono() - last[0]:.0f}s ago" if last else "never"))
        if rssi is None:
            # Too few readings for a median (devices advertise every few seconds).
            # Near still needs a median, but judge "far" by the last reading, so a
            # short gap doesn't reset the away countdown while walking off.
            # Silence counts from the last reading, or from startup if none yet,
            # so a fresh start doesn't look like "away" (which would arm an unlock).
            since = last[0] if last else getattr(ble, "started", mono())
            gap = mono() - since
            if gap >= self.cfg["ble_silent_seconds"]:
                why = f"{label}: no BLE readings for {gap:.0f}s"
                return False, None, True, True, why
            if last is None:
                return False, None, False, False, f"{label}: no readings yet"
            return False, None, last[1] < away_thr, False, f"{label}: last rssi {last[1]} ({gap:.0f}s ago)"
        return (near, f"{label} {near_rssi}", rssi < away_thr, False,
                f"{label}: median rssi {rssi}")

    def trace_away(self):
        """trace = yes: while away, log every new watch reading (advertisements
        and link RSSI), to see how quickly a return shows up."""
        if not hasattr(self.watch, "since"):
            return
        new = self.watch.since(self.trace_t)
        if new:
            self.trace_t = new[-1][0]
            log("away trace: watch " + " ".join(str(r) for _, r in new))

    def forget_link(self):
        """After a start, resume or kill switch: count nothing from before, and
        give the iPhone's link time to come up before its absence means away."""
        self.near_run, self.far_run, self.far_since = 0, 0, None
        self.link_seen, self.link_wait = False, None
        self.prev_far = False
        self.rssi.clear()
        for source in (self.ble, self.watch, self.watch_link):
            if hasattr(source, "clear"):
                source.clear()  # old readings would look like a long silence

    def update_presence(self, near, far, now):
        """Hysteresis. Near needs near_samples in a row. Away needs "far"
        continuously for ble_away_seconds (BLE) or far_samples in a row
        (classic). Returns True on an away->near edge, but only once the
        phone has actually been seen away. After a (re)start the first "near"
        never unlocks, so restarting the daemon at the desk can't unlock a
        locked screen."""
        if near:
            # Coming back, the last readings are strong (near) while the slower
            # median still holds weak ones (far). Near wins, and the away
            # countdown resets, so it can't flip straight back to away.
            far = False
        self.near_run = self.near_run + 1 if near else 0
        if far:
            self.far_run += 1
            if self.far_since is None:
                self.far_since = now
                if self.present:
                    log(f"may be leaving: {self.far_why}")
        else:
            if self.present and self.far_since is not None:
                log(f"still here after {now - self.far_since:.0f}s")
            self.far_run, self.far_since = 0, None
        if near and not self.present and self.near_run >= self.cfg["near_samples"]:
            self.present = True
            edge, self.seen_away = self.seen_away, False
            log("device near" if edge else "device near (not seen away since start: no unlock)")
            return edge
        if far:
            if self.ble:
                gone = self.silent_gone or now - self.far_since >= self.cfg["ble_away_seconds"]
            else:
                gone = self.far_run >= self.cfg["far_samples"]
            if gone and not self.seen_away:
                self.seen_away = True
                if self.present:
                    log(f"device away ({self.far_why})")
                else:
                    log(f"device confirmed away ({self.far_why})")
                self.present = False
        return False

    # --- sessions: learn about real password authentications
    def track_sessions(self, now):
        asked = mono()
        cur = graphical_sessions(self.cfg["user"])
        if cur is None:
            if not self.sessions_unknown:
                log("cannot read the session list")
            self.sessions_unknown = True  # keep the last known sessions
            if self.inputs:
                self.idle_locks.clear()
            return
        missed, self.sessions_unknown = self.sessions_unknown, False
        if self.sessions is None or missed:
            # What changed while we couldn't look proves nothing about a password.
            self.sessions, self.listed_at = cur, asked
            return
        # Taken over first: if handling one session fails, the same change must
        # not be looked at again later, with a newer listed_at.
        before, self.sessions = self.sessions, cur
        listed_at, self.listed_at = self.listed_at, asked
        if self.idle_locks and (listed_at is None or asked - listed_at > self.cfg["interval"] + self.LIST_SLACK):
            # Long enough to be opened and locked by hand without us seeing it.
            self.idle_locks.clear()
        for sid, locked in cur.items():
            if sid not in before:
                pam = read_ts(PAM_LOGIN_FILE)
                if pam is not None and now - pam < 90:
                    log(f"session {sid} started by proximity login")
                    self.pending_notes.append((now + 8, now + 120, "Logged in by Bluetooth proximity",
                                               "No password was used. Not you? Run: proximity-unlock disable"))
                else:
                    self.stamp_password(f"new session {sid}", now)
            elif locked and not before[sid]:
                self.note_lock(sid, listed_at)
            elif before[sid] and not locked:
                if self.inputs and self.idle_locks.pop(sid, None) and sid not in self.our_unlocks:
                    log(f"password used after an idle lock: {self.blocker or 'no press seen yet'}")
                t = self.our_unlocks.pop(sid, None)
                if t is None or now - t > 30:
                    self.stamp_password(f"session {sid} unlocked", now)
                    if not self.present and self.readings_note:  # previous sample
                        log(f"password was needed: {self.blocker}; " + "; ".join(self.readings_note))

    def stamp_password(self, why, now):
        log(f"password authentication observed ({why})")
        self.stamp_due = int(now)
        self.write_stamp()

    def write_stamp(self):
        """Also called every step, to try again after e.g. a full disk."""
        if self.stamp_due is None:
            return
        try:
            write_atomic(LAST_PASSWORD_FILE, f"{self.stamp_due}\n")
            self.stamp_due = self.stamp_error = None
        except OSError as e:
            if self.stamp_error != str(e):
                log(f"can't save the time of your password ({e}): trying again")
            self.stamp_error = str(e)

    def note_lock(self, sid, unlocked_at):
        """A session just locked. Remember it if the idle timer did it and
        you're still here with the watch. It was still unlocked at unlocked_at
        (mono() time), so the lock came later: only the time without input up
        to then counts, not how long we took to notice the lock."""
        if not self.inputs:
            return
        self.idle_locks.pop(sid, None)
        self.inputs.poll()
        idle = -1 if unlocked_at is None else self.inputs.idle_at(unlocked_at)
        if idle < self.IDLE_LOCK:
            log(f"session {sid} locked by hand, or touched around then: opens when you've been away, or by password")
        elif self.present and self.dist_src == "watch":
            log(f"session {sid} locked after {idle:.0f}s without input: the first press opens it while the watch is near")
            self.idle_locks[sid] = mono()

    def check_idle_unlock(self, near, ok, rssi, now):
        """Opens an idle-locked session on the first press, if this very sample
        says the watch is near and unlocked. If you leave in between, the
        normal rule (come back after being away) takes over."""
        if not self.inputs:
            return
        self.inputs.poll()  # every step, so the buffers don't go stale
        self.idle_locks = {s: t for s, t in self.idle_locks.items() if (self.sessions or {}).get(s)}
        if not self.present:
            self.idle_locks.clear()
        press = self.inputs.last_press
        if not self.idle_locks or press is None or mono() - press > self.TOUCH_VALID:
            return
        # Same after a delay within this step: that press may have been typing a
        # password, and the screen may be locked by hand since.
        if self.listed_at is None or mono() - self.listed_at > self.LIST_SLACK:
            self.idle_locks.clear()
            return
        # The iPhone doesn't count here: it may be lying next to the laptop.
        if not (near and ok and self.dist_src == "watch" and self.watch.unlocked(60)[0] is True):
            return
        sids = [s for s, t in self.idle_locks.items() if press > t]
        if sids and self.cfg["unlock_session"] and not kill_switch_on(self.cfg["user"]):
            log("pressed after an idle lock, watch near")
            self.do_unlock(now, rssi, sids)
            for s in sids:
                del self.idle_locks[s]

    def do_unlock(self, now, rssi, only=None):
        unlocked = []
        for sid, locked in (self.sessions or {}).items():
            if locked and (only is None or sid in only):
                log(f"unlocking session {sid}")
                self.our_unlocks[sid] = now
                run(["loginctl", "unlock-session", sid])
                unlocked.append(sid)
        if unlocked:
            subprocess.run(["logger", "-t", "proximity-unlock",
                            f"unlocked session(s) {' '.join(unlocked)} for {self.cfg['user']} (rssi {rssi})"])
            self.pending_notes.append((now, now + 30, "Unlocked by Bluetooth proximity",
                                       f"{rssi} dBm. Not you? Run: proximity-unlock disable"))

    def flush_notes(self, now):
        keep = []
        for due, deadline, title, body in self.pending_notes:
            if now < due:
                keep.append((due, deadline, title, body))
            elif not notify(self.cfg, title, body) and now < deadline:
                keep.append((now + 5, deadline, title, body))
        self.pending_notes = keep

    # --- main step
    def log_blocker(self):
        """For a minute after a resume, log what keeps you from counting as
        near, each time it changes. Explains slow or missed unlocks."""
        if self.resumed_at is None or mono() - self.resumed_at > 60:
            return
        state = "" if self.present else self.blocker
        if state and state != self.blocker_logged:
            log(f"after resume, waiting: {state}")
        self.blocker_logged = state

    def check_resume(self):
        """Notice a suspend/resume between two steps. Bluetooth scanning and
        links don't survive a suspend, so restart them right away. Any sleep
        counts as being away, however short: closing and opening the lid is a
        return, and unlocking still needs fresh "near" readings after it."""
        slept = slept_total()
        gap = 0 if self.slept_ref is None else slept - self.slept_ref
        self.slept_ref = slept
        if gap < 0.5:
            return
        log(f"resumed after {gap:.0f}s asleep")
        self.resumed_at, self.blocker_logged = mono(), None
        self.steps = 0  # re-check LE discovery in this step
        self.idle_locks = {}
        if self.inputs:
            self.inputs.reset()
        self.bt_since, self.bt_shown = None, None  # the driver may still be coming back
        for key in list(rssi_doubt) + [(self.cfg["device"], 0)]:
            rssi_doubt[key] = awake()
        self.forget_link()
        for keeper in (self.link, self.link_keeper):
            if hasattr(keeper, "wake"):
                keeper.wake()
        if self.cfg["sleep_counts_as_away"]:
            if self.present or not self.seen_away:
                log("sleep: counting as away")
            self.present, self.seen_away = False, True
            self.near_run, self.far_since = 0, None

    def check_bluetooth(self, now):
        """Say so when Bluetooth itself is broken, not just your devices away:
        on the lock screen while it's locked, and once as a notification."""
        if self.disc is None:
            return
        t, asked, failing = mono(), getattr(self.watch, "asked", None), getattr(self.watch, "failing", None)
        alive = max(getattr(self.ble, "heard", None) or 0, getattr(self.watch, "link_last", None) or 0)
        if failing is not None and asked is not None and awake() - asked < 10 and t - failing >= 5 and t - alive >= 10:
            self.bt_dead = self.bt_dead or t
        # Once the links are gone nobody asks the chip any more, so this stays
        # until there's a sign of life.
        if self.bt_dead is not None and alive > self.bt_dead:
            self.bt_dead = None
        if not self.disc_ok:
            why = "the adapter is off or missing"
        elif self.bt_dead is not None:
            why = "the chip doesn't answer"
        else:
            if self.bt_told:
                log("Bluetooth works again")
            self.bt_since, self.bt_told, self.bt_noted, self.bt_shown = None, False, False, None
            return
        self.bt_why = why
        if self.bt_since is None:
            self.bt_since = t
        if t - self.bt_since < self.BT_GRACE:
            return
        if not self.bt_told:
            log(f"Bluetooth isn't working: {why}")
            self.bt_told = True
        if any((self.sessions or {}).values()):
            every = 6 if t - self.bt_since < 120 else 30
            if self.bt_shown is None or t - self.bt_shown >= every:
                self.bt_shown = t
                lock_screen_text(self.cfg, "Bluetooth isn't working: use your password")
        elif self.sessions and not self.bt_noted:
            self.bt_noted = True
            self.pending_notes.append((now, now + 60, "Bluetooth isn't working",
                                       f"No unlocking by proximity until it's back ({why})."))

    def hurry_watch_link(self):
        """Back after a while: the first strong advertisement from the watch
        says it's in range, so reconnect its link now instead of at the next
        15 s retry. Strong means near enough to unlock, so a watch resting
        across the room doesn't keep the radio busy. If you still don't count
        as near, wait longer each time. This only speeds up getting readings;
        it never counts as near by itself."""
        if self.present:
            self.hurries = 0
            return
        if not hasattr(self.link_keeper, "wake") or getattr(self.link_keeper, "unsupported", False):
            return
        now, last = mono(), self.watch.last()
        if last is None or now - last[0] > 5 or last[1] < self.cfg["watch_rssi_threshold"]:
            return
        if self.hurried_at is not None and now - self.hurried_at < self.HURRY_AGAIN[min(self.hurries, 3)]:
            return
        if le_link_encrypted(self.cfg["watch_device"]):
            return  # it's up already
        self.hurried_at, self.hurries = now, self.hurries + 1
        log(f"watch heard ({last[1]} dBm): reconnecting its link now")
        self.link_keeper.wake()

    def step(self):
        now, elapsed = self.now(), self.elapsed()
        self.check_resume()
        # Re-check LE discovery every 10 steps, and every step while it's failing
        # (e.g. the adapter is still coming back after a resume or driver reload).
        if self.disc and (self.steps % 10 == 0 or not self.disc_ok):
            ok = self.disc.ensure()
            if not ok and self.disc_ok:
                log(f"cannot start LE discovery: {self.disc.error}")
            elif ok and not self.disc_ok:
                log("LE discovery running again")
            self.disc_ok = ok
        self.steps += 1
        self.track_sessions(now)
        self.write_stamp()
        if kill_switch_on(self.cfg["user"]):
            self.link.close()
            # Also forget "seen away": turning the switch off at the desk mustn't
            # unlock, even if you were away when it was turned on.
            self.present, self.seen_away = False, False
            self.idle_locks = {}
            self.forget_link()
            write_atomic(STATE_FILE, f"denied {int(now)} disabled\n")
            return
        near, rssi, far = self.sample()
        self.prev_far = far
        self.hurry_watch_link()
        edge = self.update_presence(near, far, elapsed)
        self.log_blocker()
        self.check_bluetooth(now)
        if self.watch and not self.present and self.cfg["trace"]:
            self.trace_away()
        if self.ble:
            write_atomic(READINGS_FILE, "".join(f"{line}\n" for line in self.readings_note)
                         + f"presence: {'near' if self.present else 'away'}"
                         + (f", leaving for {elapsed - self.far_since:.0f}s ({self.far_why})"
                            if self.present and self.far_since is not None else "") + "\n")
        ok, reason = password_policy(self.cfg, now)
        # `present` is kept through short gaps so the desktop doesn't flap. The
        # login screen reads this state, so it also needs proof from this sample.
        allowed = self.present and near and ok
        if not near and not (self.link.sock or self.watch_ok):
            reason = "no-secure-link"
        elif not self.present:
            reason = "away"
        elif not near and ok:
            reason = "not-near-right-now"
        write_atomic(STATE_FILE, f"{'allowed' if allowed else 'denied'} {int(now)} {reason}\n")
        if edge and allowed and self.cfg["unlock_session"] and not kill_switch_on(self.cfg["user"]):
            self.do_unlock(now, rssi)
        elif edge and not ok:
            log(f"near but not unlocking: {reason}")
        self.check_idle_unlock(near, ok, rssi, now)
        self.flush_notes(now)

    def next_interval(self):
        """Check every `interval` seconds while a session is locked (to unlock
        quickly when you return) or at the login screen (so a lost device closes
        it quickly), but only every `idle_interval` while you're
        here and unlocked: noticing that you left takes ble_away_seconds anyway.
        Saves CPU wake-ups and battery most of the day."""
        locked = any((self.sessions or {}).values())
        if locked or not self.present or not self.sessions:
            return self.cfg["interval"]
        return max(self.cfg["interval"], self.cfg["idle_interval"])

    def loop(self):
        write_atomic(STATE_FILE, f"denied {int(self.now())} starting\n")
        while True:
            try:
                self.step()
            except Exception as e:  # never die; a stale state file means "denied"
                log(f"error: {e!r}")
            time.sleep(self.next_interval())


# ---------------------------------------------------------------- entry points

def calibrate(cfg):
    print(f"Calibrating {cfg['device']}: move the phone to the distance where it should\n"
          f"start counting as near and note the RSSI. Ctrl-C to stop.\n")
    link = SecureLink(cfg["device"], cfg["psm"], SEC_LEVELS[cfg["security"]])
    if cfg["distance"] == "ble":
        ble, disc = BleRssi(cfg["device"]), DiscoveryKeeper()
        watch = BleRssi(cfg["watch_device"]) if cfg["watch_device"] else None
        print("Distance source: BLE advertisements (dBm). Readings arrive every few seconds.\n")
        n = 0
        while True:
            if n % 10 == 0 and not disc.ensure():
                print(f"LE discovery error: {disc.error}")
            n += 1
            secure = link.ensure()
            last = ble.last()
            age = f"{mono() - last[0]:4.0f}s ago" if last else "never"
            med = ble.median(cfg["ble_window_seconds"], cfg["ble_min_readings"])
            near = secure and med is not None and med >= cfg["ble_rssi_threshold"]
            print(f"secure link {'ok ' if secure else 'NO '} last ble rssi "
                  f"{last[1] if last else '-':>4} ({age})  median {med if med is not None else '-':>5}  "
                  f"{'NEAR' if near else 'far '} (threshold {cfg['ble_rssi_threshold']})"
                  + (f"  [{ble.error}]" if ble.error else ""))
            if watch:
                last = watch.last()
                age = f"{mono() - last[0]:4.0f}s ago" if last else "never"
                med = watch.median(cfg["ble_window_seconds"], cfg["ble_min_readings"])
                wnear = med is not None and med >= cfg["watch_rssi_threshold"]
                print(f"     watch            last ble rssi {last[1] if last else '-':>4} ({age})  "
                      f"median {med if med is not None else '-':>5}  {'NEAR' if wnear else 'far '} "
                      f"(threshold {cfg['watch_rssi_threshold']})")
            time.sleep(1)
    win = deque(maxlen=cfg["window"])
    while True:
        if not link.ensure():
            print(f"no secure link: {link.last_error}")
            win.clear()
        else:
            rssi, tx = read_rssi(cfg["device"])
            if rssi is not None:
                win.append(rssi)
            med = statistics.median(win) if win else None
            print(f"rssi {rssi:>4}  median {med}  local tx power {tx}  "
                  f"{'NEAR' if med is not None and med >= cfg['rssi_threshold'] else 'far'} "
                  f"(threshold {cfg['rssi_threshold']})")
        time.sleep(1)


NEARBY_FLAG_NAMES = {0x80: "0x80 auto-unlock?/unlocked?", 0x40: "0x40 auto-unlock-watch?",
                     0x20: "0x20 watch-locked?", 0x10: "0x10 auth-tag", 0x08: "0x08 ?",
                     0x04: "0x04 wifi", 0x02: "0x02 4-byte-tag", 0x01: "0x01 ?"}


def describe_nearby(v):
    if len(v) < 2:
        return f"nearby {v.hex()}"
    st, fl = v[0], v[1]
    names = ",".join(name.split()[0] for bit, name in NEARBY_FLAG_NAMES.items() if fl & bit)
    return (f"status 0x{st:02x} (hi {st >> 4:x} action 0x{st & 0xF:x})  "
            f"flags 0x{fl:02x} {fl:08b} [{names}]  tag {v[2:].hex()}")


def watch_flags(cfg):
    """Experiment: print the watch's Apple Nearby Info bytes whenever they
    change. Type a note and press Enter to mark what you just did."""
    if not cfg["watch_device"]:
        sys.exit("no watch_device in config")
    ble, disc = BleRssi(cfg["watch_device"]), DiscoveryKeeper()
    print(f"Watching Apple advertisement data from {cfg['watch_device']}.\n"
          "Type a note (e.g. 'off wrist', 'on wrist', 'unlocked') and press Enter to mark it. Ctrl-C to stop.\n")
    last_key, last_t, n = None, None, 0
    while True:
        if n % 20 == 0 and not disc.ensure():
            print(f"LE discovery error: {disc.error}")
        n += 1
        r, _, _ = select.select([sys.stdin], [], [], 0.5)
        stamp = time.strftime("%H:%M:%S")
        if r:
            note = sys.stdin.readline().strip()
            print(f"{stamp}  ---- NOTE: {note}", flush=True)
        a = ble.apple
        if a and a[0] != last_t:
            last_t = a[0]
            _, rssi, tlvs = a
            nearby = [v for t, v in tlvs if t == 0x10]
            key = (nearby[0][:2] if nearby else None, tuple(t for t, _ in tlvs))
            if key != last_key:
                last_key = key
                others = " ".join(f"{t:02x}:{v.hex()}" for t, v in tlvs if t != 0x10)
                print(f"{stamp}  rssi {rssi:>4}  " + (describe_nearby(nearby[0]) if nearby else "no nearby info")
                      + (f"  other: {others}" if others else ""), flush=True)


def main():
    if os.geteuid() != 0:
        sys.exit("must run as root")
    cmd = sys.argv[1] if len(sys.argv) > 1 else "run"
    cfg = load_config()
    if not is_paired(cfg["device"]):
        log(f"warning: {cfg['device']} is not paired")
    if cmd == "watch-flags":
        try:
            watch_flags(cfg)
        except KeyboardInterrupt:
            pass
        return
    if cmd == "calibrate":
        try:
            calibrate(cfg)
        except KeyboardInterrupt:
            pass
        return
    dist = (f"ble rssi>={cfg['ble_rssi_threshold']}dBm" if cfg["distance"] == "ble"
            else f"classic rssi>={cfg['rssi_threshold']}")
    if cfg["watch_device"]:
        dist += f", watch {cfg['watch_device']} rssi>={cfg['watch_rssi_threshold']}dBm"
    if cfg["watch_identity"]:
        dist += ", watch alone may unlock"
    log(f"watching {cfg['device']} for {cfg['user']} (security={cfg['security']}, "
        f"{dist}, password every {cfg['max_password_age_hours']}h)")
    Daemon(cfg).loop()


if __name__ == "__main__":
    main()
