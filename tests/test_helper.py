import importlib.util, os, sys
from types import SimpleNamespace as NS
HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location("helper", os.path.join(HERE, "..", "le-pair-helper.py"))
h = importlib.util.module_from_spec(spec); spec.loader.exec_module(h)
ok = []
def check(n, c): ok.append(c); print(("PASS " if c else "FAIL ") + n)

PHONE = "11:22:33:44:55:66"
def dev(addr, name="", le=True, bredr=False, icon="", bonded=True):
    d = {"org.bluez.Device1": {"Address": addr, "Alias": name, "Bonded": bonded, "Icon": icon}}
    if le: d["org.bluez.Bearer.LE1"] = {}
    if bredr: d["org.bluez.Bearer.BREDR1"] = {}
    return d
phone = dev(PHONE, "Gürsel'in iPhone'u", le=False, bredr=True, icon="phone")

# --- which iPhone (manual install: no config yet)
check("address from the config", h.phone_address("[p]\ndevice = 11:22:33:44:55:66\n", {}) == PHONE)
check("no config: the only paired phone", h.phone_address("", {"/a": phone, "/b": dev("22:22:22:22:22:22")}) == PHONE)
check("config still has the 00:.. placeholder: same", h.phone_address("device = 00:00:00:00:00:00\n", {"/a": phone}) == PHONE)
check("no phone, or two -> don't guess", h.phone_address("", {}) is None and
      h.phone_address("", {"/a": phone, "/b": dev("33:33:33:33:33:33", bredr=True, icon="phone")}) is None)

# --- pair() against a fake BlueZ
objects, removed, pairable = {}, [], []
class Iface:
    def __init__(self, obj, name): self.obj, self.name = obj, name
    def GetManagedObjects(self): return dict(objects)
    def Get(self, i, k): return False
    def Set(self, i, k, v): pairable.append(bool(v))
    def RemoveDevice(self, path): removed.append(path); objects.pop(path, None)
    def Introspect(self): return "".join(objects.get(self.obj, {}))
    def __getattr__(self, name): return lambda *a, **k: None
bus = NS(get_object=lambda name, path: path, add_signal_receiver=lambda *a, **k: NS(remove=lambda: None))
fake_obj = lambda *a, **k: NS(remove_from_connection=lambda: None, svc_obj=NS(remove_from_connection=lambda: None), chrcs=[])
h.dbus.SystemBus, h.dbus.Interface = (lambda: bus), Iface
h.Application = h.Advertisement = fake_obj
agent_allows = []
h.JustWorksAgent = lambda bus, allowed: agent_allows.append(allowed) or fake_obj()
tick, script = [None], []
class Loop:
    def run(self):
        self.on = True
        while self.on and tick[0]():
            if script: script.pop(0)()
    def quit(self): self.on = False
h.GLib = NS(MainLoop=Loop, timeout_add_seconds=lambda s, f: tick.__setitem__(0, f), source_remove=lambda i: None)
def pair(watch, confirm=None, mac=None):
    removed.clear(); pairable.clear(); asked.clear()
    return h.pair(mac, watch, 20, confirm) if watch else h.pair(mac, False, 20)
asked = []
def answers(**by_name):
    def confirm(addr, name): asked.append(name); return by_name[name]
    return confirm
def connects(path, d): return lambda: objects.__setitem__(path, d)

script[:] = [connects("/x", dev("AA:AA:AA:AA:AA:01", "Stranger")), lambda: None,
             connects("/w", dev("AA:AA:AA:AA:AA:02", "Saat"))]
r = pair(True, answers(Stranger=False, Saat=True))
check("asks about every new device; only the confirmed one is used", asked == ["Stranger", "Saat"] and r == "AA:AA:AA:AA:AA:02")
check("...a device this helper didn't pair is refused but not removed", removed == [])
check("computer is not left pairable", pairable == [True, False])
objects.clear(); objects["/old"] = dev("AA:AA:AA:AA:AA:09", "Old")
script[:] = [connects("/x", dev("AA:AA:AA:AA:AA:01", "Stranger"))]
check("only refused devices -> no result", pair(True, answers(Stranger=False)) is None and asked == ["Stranger"])
check("devices bonded earlier are never offered", "Old" not in asked)

# the device the helper itself asked to pair is un-paired again when refused
hook = {}
bus.add_signal_receiver = lambda f, **k: hook.update(f=f) or NS(remove=lambda: None)
Iface.GetAll = lambda self, i: {"Address": "AA:AA:AA:AA:AA:03", "Paired": False}
objects.clear()
def visit():
    hook["f"]("org.bluez.Device1", {"Connected": True}, [], path="/n")
    objects["/n"] = dev("AA:AA:AA:AA:AA:03", "Neighbour")
script[:] = [visit]
check("refused device that the helper paired is removed again",
      pair(True, answers(Neighbour=False)) is None and removed == ["/n"])
check("...and can't pair again on its own", "/n" not in agent_allows[-1])
replies = [False, True]
script[:] = [visit, visit]
check("a watch refused by mistake is offered again when it returns",
      pair(True, lambda a, n: replies.pop(0)) == "AA:AA:AA:AA:AA:03")
def ctrl_c(a, n): raise KeyboardInterrupt
objects.clear(); script[:] = [visit]
check("Ctrl-C at the question also removes it", pair(True, ctrl_c) is None and removed == ["/n"] and not objects)


addr = {"/n": "AA:AA:AA:AA:AA:03", "/w": "AA:AA:AA:AA:AA:04"}
Iface.GetAll = lambda self, i: {"Address": addr[self.obj], "Paired": False}
def visits(path, name):
    hook["f"]("org.bluez.Device1", {"Connected": True}, [], path=path); objects[path] = dev(addr[path], name)
objects.clear(); script[:] = [lambda: (visits("/w", "Saat"), visits("/n", "Neighbour"))]
check("two devices pair at once: only the confirmed one stays",
      pair(True, answers(Saat=True, Neighbour=False)) == addr["/w"] and removed == ["/n"] and list(objects) == ["/w"])
def leave(how):
    def f(): visits("/n", "Neighbour"); how()
    return f
objects.clear(); script[:] = [leave(lambda: (_ for _ in ()).throw(KeyboardInterrupt()))]
check("Ctrl-C before the question: a device that just paired is removed", pair(True, answers()) is None and not objects)
import signal
for name in ("SIGTERM", "SIGHUP"):
    sig = getattr(signal, name); got = []; before = lambda *a: got.append(1); signal.signal(sig, before)
    objects.clear(); script[:] = [leave(lambda: os.kill(os.getpid(), sig))]
    check(f"{name} while waiting: removed too", pair(True, answers()) is None and not objects)
    def closed(a, n): os.kill(os.getpid(), sig); return True
    objects.clear(); script[:] = [visit]
    check(f"{name} at the question: removed too", pair(True, closed) is None and not objects and signal.getsignal(sig) == before)
    check(f"...and {name} is passed on afterwards", len(got) == 2)

class Closed:   # stdout once the terminal is gone
    def write(self, s): raise OSError(5, "EIO")
    flush = lambda self: None
def terminal_closed(): sys.stdout = Closed(); os.kill(os.getpid(), signal.SIGHUP)
real_stdout = sys.stdout
objects.clear(); script[:] = [lambda: (visits("/w", "Saat"), visits("/n", "Neighbour"), terminal_closed())]
try: r = pair(True, answers())
finally: sys.stdout = real_stdout
check("terminal closed: all removed, not left pairable", r is None and not objects and pairable == [True, False])
objects.clear(); script[:] = []
real_loop = Loop.run
def late(self): os.kill(os.getpid(), signal.SIGTERM); real_loop(self)
signal.signal(signal.SIGTERM, lambda *a: None)
ticks = []; Loop.run = late; script[:] = [lambda: ticks.append(1)] * 5
r = pair(True, answers()); Loop.run = real_loop; script[:] = []
check("a signal before the loop runs isn't lost", r is None and not ticks)

objects.clear(); path = h.ADAPTER + "/dev_" + PHONE.replace(":", "_"); objects[path] = phone
script[:] = [lambda: phone.__setitem__("org.bluez.Bearer.LE1", {})]
check("iPhone: success is seen", pair(False, mac=PHONE) == PHONE)
h.input = lambda *a: (_ for _ in ()).throw(EOFError())
check("nobody there to answer -> no", h.confirm_watch("AA:AA:AA:AA:AA:01", "x") is False)
sys.exit(0 if all(ok) else 1)
