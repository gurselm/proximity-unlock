#!/usr/bin/env python3
"""One-time helper: get the iPhone to bond with this computer over Bluetooth LE,
so BlueZ learns the phone's Identity Resolving Key (IRK). With the IRK, BlueZ
can match the phone's rotating LE advertising addresses to the paired device
and report a real RSSI in dBm for distance.

For a short time the computer advertises as a BLE keyboard (HID). In the
iPhone's Settings > Bluetooth, the computer shows up a second time under Other
Devices (by its Bluetooth name); tap it and accept pairing. The
helper stops once the phone has an LE bond, or after the timeout.

With --watch it advertises as a heart-rate strap instead, which an Apple
Watch can pair with (Watch Settings > Bluetooth > Health Devices). The watch
never shows its real address over the air, so the helper shows each new device
that bonds, asks if it's yours, and prints the address to put in watch_device.

Usage: python3 le-pair-helper.py [IPHONE_ADDRESS] [--watch] [timeout_seconds]
The iPhone's address comes from the config, or is the only paired phone.
"""

import os
import re
import signal
import sys

import dbus
import dbus.exceptions
import dbus.mainloop.glib
import dbus.service
from gi.repository import GLib

BLUEZ = "org.bluez"
ADAPTER = "/org/bluez/hci0"
APP = "/org/proximityunlock/app"
ADV = "/org/proximityunlock/adv"
GATT_SERVICE = "org.bluez.GattService1"
GATT_CHRC = "org.bluez.GattCharacteristic1"
DBUS_OM = "org.freedesktop.DBus.ObjectManager"
DBUS_PROP = "org.freedesktop.DBus.Properties"

# Minimal boot-keyboard report map. It's never used to send keystrokes.
REPORT_MAP = bytes([
    0x05, 0x01, 0x09, 0x06, 0xA1, 0x01, 0x85, 0x01, 0x05, 0x07, 0x19, 0xE0,
    0x29, 0xE7, 0x15, 0x00, 0x25, 0x01, 0x75, 0x01, 0x95, 0x08, 0x81, 0x02,
    0x95, 0x01, 0x75, 0x08, 0x81, 0x01, 0x95, 0x06, 0x75, 0x08, 0x15, 0x00,
    0x25, 0x65, 0x05, 0x07, 0x19, 0x00, 0x29, 0x65, 0x81, 0x00, 0xC0,
])


class Advertisement(dbus.service.Object):
    def __init__(self, bus, watch=False):
        self.watch = watch
        super().__init__(bus, ADV)

    @dbus.service.method(DBUS_PROP, in_signature="ss", out_signature="v")
    def Get(self, iface, prop):
        return self.GetAll(iface)[prop]

    @dbus.service.method(DBUS_PROP, in_signature="s", out_signature="a{sv}")
    def GetAll(self, iface):
        return {
            "Type": "peripheral",
            "ServiceUUIDs": dbus.Array(["180D" if self.watch else "1812"], signature="s"),
            "Appearance": dbus.UInt16(0x0341 if self.watch else 0x03C1),  # HR belt / keyboard
            "LocalName": "proximity-unlock",
            "Discoverable": dbus.Boolean(True),
        }

    @dbus.service.method("org.bluez.LEAdvertisement1")
    def Release(self):
        pass


class Characteristic(dbus.service.Object):
    def __init__(self, bus, path, uuid, flags, service, value):
        self.path, self.uuid, self.flags, self.service, self.value = path, uuid, flags, service, value
        super().__init__(bus, path)

    def props(self):
        return {GATT_CHRC: {"Service": dbus.ObjectPath(self.service), "UUID": self.uuid,
                            "Flags": dbus.Array(self.flags, signature="s")}}

    @dbus.service.method(GATT_CHRC, in_signature="a{sv}", out_signature="ay")
    def ReadValue(self, options):
        return dbus.Array(self.value, signature="y")

    @dbus.service.method(GATT_CHRC, in_signature="aya{sv}")
    def WriteValue(self, value, options):
        pass

    @dbus.service.method(GATT_CHRC)
    def StartNotify(self):
        pass

    @dbus.service.method(GATT_CHRC)
    def StopNotify(self):
        pass


class Application(dbus.service.Object):
    def __init__(self, bus, watch=False):
        super().__init__(bus, APP)
        svc = APP + "/service0"
        self.service_path = svc
        self.uuid = "180D" if watch else "1812"
        self.svc_obj = _Service(bus, svc)
        if watch:
            # Heart Rate service. Reading the sensor location needs encryption,
            # which makes the watch pair (and share its identity key).
            self.chrcs = [
                Characteristic(bus, svc + "/c0", "2a37", ["encrypt-notify"], svc, [0x00, 60]),         # measurement
                Characteristic(bus, svc + "/c1", "2a38", ["encrypt-read"], svc, [0x02]),       # location: wrist
            ]
            return
        enc = "encrypt-authenticated-read"
        self.chrcs = [
            Characteristic(bus, svc + "/c0", "2a4a", [enc], svc, [0x11, 0x01, 0x00, 0x02]),  # HID info
            Characteristic(bus, svc + "/c1", "2a4b", [enc], svc, list(REPORT_MAP)),           # report map
            Characteristic(bus, svc + "/c2", "2a4c", ["encrypt-authenticated-write",
                                                     "write-without-response"], svc, [0]),     # control pt
            Characteristic(bus, svc + "/c3", "2a4e", [enc, "write-without-response"], svc, [1]),  # protocol
            Characteristic(bus, svc + "/c4", "2a4d", [enc, "notify"], svc, [0] * 8),        # report
        ]

    @dbus.service.method(DBUS_OM, out_signature="a{oa{sa{sv}}}")
    def GetManagedObjects(self):
        objs = {dbus.ObjectPath(self.service_path): {GATT_SERVICE: {
            "UUID": self.uuid, "Primary": dbus.Boolean(True)}}}
        for c in self.chrcs:
            objs[dbus.ObjectPath(c.path)] = c.props()
        return objs


class _Service(dbus.service.Object):
    pass


AGENT = "/org/proximityunlock/agent"


class JustWorksAgent(dbus.service.Object):
    """Pairing agent with no display or keyboard, like a real heart-rate strap.
    It only accepts pairing with devices the helper itself asked to pair."""

    def __init__(self, bus, allowed):
        self.allowed = allowed
        super().__init__(bus, AGENT)

    def _check(self, device):
        if str(device) not in self.allowed:
            raise dbus.DBusException("org.bluez.Error.Rejected", "not requested by helper")

    @dbus.service.method("org.bluez.Agent1")
    def Release(self):
        pass

    @dbus.service.method("org.bluez.Agent1", in_signature="ou")
    def RequestConfirmation(self, device, passkey):
        self._check(device)

    @dbus.service.method("org.bluez.Agent1", in_signature="o")
    def RequestAuthorization(self, device):
        self._check(device)

    @dbus.service.method("org.bluez.Agent1", in_signature="os")
    def AuthorizeService(self, device, uuid):
        self._check(device)

    @dbus.service.method("org.bluez.Agent1", in_signature="o", out_signature="s")
    def RequestPinCode(self, device):
        raise dbus.DBusException("org.bluez.Error.Rejected", "no pin")

    @dbus.service.method("org.bluez.Agent1", in_signature="o", out_signature="u")
    def RequestPasskey(self, device):
        raise dbus.DBusException("org.bluez.Error.Rejected", "no passkey")

    @dbus.service.method("org.bluez.Agent1", in_signature="ouq")
    def DisplayPasskey(self, device, passkey, entered):
        pass

    @dbus.service.method("org.bluez.Agent1", in_signature="os")
    def DisplayPinCode(self, device, pincode):
        pass

    @dbus.service.method("org.bluez.Agent1")
    def Cancel(self):
        pass


def managed_objects(bus):
    return dbus.Interface(bus.get_object(BLUEZ, "/"), DBUS_OM).GetManagedObjects()


def bonded_le_devices(bus):
    """{address: (object path, name)} of devices that have an LE bond."""
    out = {}
    for path, ifaces in managed_objects(bus).items():
        d = ifaces.get("org.bluez.Device1")
        if d and d.get("Bonded") and "org.bluez.Bearer.LE1" in ifaces:
            out[str(d["Address"])] = (str(path), str(d.get("Alias") or d.get("Name") or ""))
    return out


def phone_address(conf_text, objects):
    """The iPhone's address from the config text, else the only paired phone
    among BlueZ's objects, else None."""
    m = re.search(r"^\s*device\s*=\s*((?:[0-9A-F]{2}:){5}[0-9A-F]{2})\s*$", conf_text, re.M | re.I)
    if m and m.group(1) != "00:00:00:00:00:00":
        return m.group(1).upper()
    phones = {str(d["Address"]) for ifaces in objects.values()
              for d in [ifaces.get("org.bluez.Device1") or {}]
              if d.get("Bonded") and d.get("Icon") == "phone"}
    return phones.pop() if len(phones) == 1 else None


def confirm_watch(addr, name):
    """Pairing with a watch shows no code, so any device in range could have
    answered. Only the user can tell whose it is."""
    try:
        a = input(f"'{name or 'no name'}' ({addr}) paired. Is this your watch, and did you just tap\n"
                  "this computer on it? [y/N] ")
    except (EOFError, OSError):  # nobody there, or the terminal is closed
        return False
    return a.strip().lower() in ("y", "yes")


def has_le_bond(bus, mac):
    path = f"{ADAPTER}/dev_{mac.replace(':', '_')}"
    try:
        intro = dbus.Interface(bus.get_object(BLUEZ, path),
                               "org.freedesktop.DBus.Introspectable").Introspect()
    except dbus.exceptions.DBusException:
        return False
    return "org.bluez.Bearer.LE1" in intro


def say(text):
    """print, also when the terminal has been closed: cleaning up goes on."""
    try:
        print(text, flush=True)
    except OSError:
        pass


def pair(mac=None, watch=False, timeout=180, confirm=confirm_watch):
    """Advertise until the iPhone (mac) gets an LE bond, or (watch=True) until a
    new device bonds and confirm(address, name) says it's the user's. Returns
    the bonded address, or None on timeout/error."""
    dbus.mainloop.glib.DBusGMainLoop(set_as_default=True)
    bus = dbus.SystemBus()
    loop = GLib.MainLoop()
    adapter = bus.get_object(BLUEZ, ADAPTER)
    props = dbus.Interface(adapter, DBUS_PROP)
    was_pairable = bool(props.Get("org.bluez.Adapter1", "Pairable"))
    props.Set("org.bluez.Adapter1", "Pairable", dbus.Boolean(True))

    state = {"t": 0, "result": None, "new": None, "failed": False, "asking": False, "signal": None}
    app, adv = Application(bus, watch), Advertisement(bus, watch)
    before = bonded_le_devices(bus)
    gatt = dbus.Interface(adapter, "org.bluez.GattManager1")
    advm = dbus.Interface(adapter, "org.bluez.LEAdvertisingManager1")

    def fail(e):
        say(f"error: {e}")
        state["failed"] = True
        loop.quit()

    gatt.RegisterApplication(APP, {}, reply_handler=lambda: None, error_handler=fail)
    howto = ("On the watch: Settings > Bluetooth, wait for this computer under Health Devices\n"
             "(it may show its Bluetooth name, or an old Mac name if it used to run macOS),\n"
             "tap it, then accept any pairing prompts on the watch and on the computer."
             if watch else
             "On the iPhone: Settings > Bluetooth > tap this computer under Other Devices\n"
             "(it shows up there a second time, by its Bluetooth name),\n"
             "then accept the pairing prompts on the iPhone and on the computer.")
    advm.RegisterAdvertisement(ADV, {}, reply_handler=lambda: say(
        f"Advertising as a {'heart-rate strap' if watch else 'keyboard'}.\n" + howto),
        error_handler=fail)

    def stop(signum, _frame):  # ended or terminal closed: clean up first
        state["failed"], state["signal"] = True, signum
        loop.quit()
        if state["asking"]:
            raise KeyboardInterrupt
    old_handlers = {s: signal.signal(s, stop) for s in (signal.SIGTERM, signal.SIGHUP)}

    asked = set()
    agentm = agent = None
    if watch:
        agent = JustWorksAgent(bus, asked)
        agentm = dbus.Interface(bus.get_object(BLUEZ, "/org/bluez"), "org.bluez.AgentManager1")
        try:
            agentm.RegisterAgent(AGENT, "NoInputNoOutput")
            agentm.RequestDefaultAgent(AGENT)
        except dbus.exceptions.DBusException as e:
            say(f"warning: could not register pairing agent: {e.get_dbus_message()}")

    def on_props(iface, changed, invalidated, path=None):
        # The watch connects as central but may never start pairing itself.
        # Ask it to (SMP security request) as soon as a new device connects.
        if not watch or iface != "org.bluez.Device1" or not changed.get("Connected"):
            return
        try:
            dev = bus.get_object(BLUEZ, path)
            props = dbus.Interface(dev, DBUS_PROP).GetAll("org.bluez.Device1")
        except dbus.exceptions.DBusException:
            return
        addr = str(props.get("Address"))
        if addr in before or path in asked or props.get("Paired"):
            return
        asked.add(path)
        say(f"{addr} connected, asking it to pair...")
        dbus.Interface(dev, "org.bluez.Device1").Pair(
            reply_handler=lambda: say(f"{addr} paired."),
            error_handler=lambda e: (say(f"{addr} pairing failed: {e.get_dbus_message()}"),
                                     asked.discard(path)),
            timeout=60)

    def refuse(addr, path, name):
        if path in asked:  # paired only because we asked it to: undo that
            asked.discard(path)  # the agent doesn't accept it any more
            try:
                dbus.Interface(adapter, "org.bluez.Adapter1").RemoveDevice(path)
                say(f"Removed {name or addr} again.")
                return
            except dbus.exceptions.DBusException as e:
                say(f"Could not remove {addr}: {e.get_dbus_message()}.")
        before[addr] = (path, name)  # still paired: don't ask about it again
        say(f"{name or addr} is not used, but stays paired. To remove it: bluetoothctl remove {addr}")

    match = bus.add_signal_receiver(on_props, dbus_interface=DBUS_PROP,
                                    signal_name="PropertiesChanged", path_keyword="path")

    def tick():
        state["t"] += 2
        if state["failed"]:  # before the loop ran
            loop.quit()
            return False
        if watch:
            new = {a: v for a, v in bonded_le_devices(bus).items() if a not in before}
            if new:
                state["new"] = next(iter(new.items()))
                loop.quit()
                return False
        elif mac and has_le_bond(bus, mac):
            say(f"Done: {mac} now has an LE bond (IRK stored).")
            state["result"] = mac
            loop.quit()
            return False
        if state["t"] >= timeout:
            say("Timed out without an LE bond.")
            loop.quit()
            return False
        return True

    try:
        while True:
            state["new"] = None
            GLib.timeout_add_seconds(2, tick)
            loop.run()
            if not state["new"] or state["failed"]:
                break
            a, (path, name) = state["new"]
            yes = False
            try:
                state["asking"] = True
                yes = confirm(a, name)
            finally:
                state["asking"] = False
                if not yes:  # refused, or Ctrl-C at the question
                    refuse(a, path, name)
            if yes:
                say(f"Done: {name or 'device'} bonded over LE as {a}.")
                state["result"] = a
                asked.discard(path)
                break
            say("Still waiting for your watch...")
    except KeyboardInterrupt:
        pass
    # Whatever else we asked to pair and nobody confirmed, finished or not.
    for path in list(asked):
        asked.discard(path)
        try:
            dbus.Interface(adapter, "org.bluez.Adapter1").RemoveDevice(path)
            say(f"Removed {str(path)[-17:].replace('_', ':')}, which was not confirmed.")
        except dbus.exceptions.DBusException:
            pass  # already gone
    for s, handler in old_handlers.items():
        signal.signal(s, handler)
    for f in (lambda: props.Set("org.bluez.Adapter1", "Pairable", dbus.Boolean(was_pairable)),
              lambda: advm.UnregisterAdvertisement(ADV), lambda: gatt.UnregisterApplication(APP),
              lambda: agentm and agentm.UnregisterAgent(AGENT)):
        try:
            f()
        except dbus.exceptions.DBusException:
            pass
    # Unexport our D-Bus objects so pair() can run again in the same process.
    match.remove()
    for obj in [app, adv, app.svc_obj, *app.chrcs] + ([agent] if agent else []):
        try:
            obj.remove_from_connection()
        except (LookupError, ValueError):
            pass
    say("Stopped advertising.")
    if state["signal"]:
        os.kill(os.getpid(), state["signal"])  # what it would have done without us
    return state["result"]


def main():
    args = sys.argv[1:]
    watch = "--watch" in args
    args = [a for a in args if a != "--watch"]
    given = [a.upper() for a in args if ":" in a]
    numbers = [a for a in args if ":" not in a]
    timeout = int(numbers[0]) if numbers else 180
    mac = given[0] if given else None
    if not mac and not watch:
        try:
            conf = open("/etc/proximity-unlock.conf").read()
        except OSError:
            conf = ""
        mac = phone_address(conf, managed_objects(dbus.SystemBus()))
        if not mac:
            sys.exit("Which iPhone? Pair it over classic Bluetooth first, then pass its address:\n"
                     "  python3 le-pair-helper.py AA:BB:CC:DD:EE:FF   (see: bluetoothctl devices)")
    result = pair(mac, watch, timeout)
    if result and watch:
        print(f"Use {result} as watch_device in /etc/proximity-unlock.conf.")
    sys.exit(0 if result else 1)


if __name__ == "__main__":
    try:
        main()
    except dbus.exceptions.DBusException as e:
        if not str(e.get_dbus_name()).endswith((".ServiceUnknown", ".UnknownObject", ".NoSuchUnit")):
            raise
        sys.exit(f"Bluetooth isn't available: {e.get_dbus_message()}\n"
                 "Check that there's an adapter, and that the service runs: sudo systemctl enable --now bluetooth")
