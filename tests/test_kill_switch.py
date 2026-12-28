# The kill switch with watch_identity: the watch link's last reading is as old as
# the switch was on. That silence isn't "away".
import atexit,os,shutil,sys,tempfile
os.environ["PROXIMITY_RUN_DIR"]=tempfile.mkdtemp(prefix="proximity-test-")
atexit.register(shutil.rmtree, os.environ["PROXIMITY_RUN_DIR"], True)
sys.path.insert(0,os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import proximityd as p
T=[5000.0]; p.mono=lambda:T[0]; wall=lambda:3e6+T[0]
kill=[False]; sess={"3":True}; unl=[]; phone_delay=[0]
class Link:
    last_error="connecting"; sock=None
    def __init__(s,l=None):pass
    def ensure(s):
        if phone_delay[0]>0: phone_delay[0]-=1; s.sock=None; return False
        s.sock=object(); return True
    def close(s): s.sock=None; phone_delay[0]=PD
    wake=close
PD=3
p.BackgroundLink=Link
p.threading.Thread=lambda *a,**k:type("X",(),{"start":lambda s:None})()
class D:
    def ensure(s):return True
p.DiscoveryKeeper=D
p.LinkKeeper=type("K",(),{"__init__":lambda s,m:None,"wake":lambda s:None})
p.le_link_encrypted=lambda m:True
p.boot_time=lambda:0; p.slept_total=lambda:0; p.kill_switch_on=lambda u:kill[0]
p.graphical_sessions=lambda u:dict(sess); p.notify=lambda *a:True
def run(c,timeout=10):
    if c[:2]==["loginctl","unlock-session"]: unl.append(c[2]); sess[c[2]]=False
p.run=run; p.subprocess.run=lambda *a,**k:None
p.write_atomic(p.LAST_PASSWORD_FILE,f"{wall()}\n")
cfg=dict(p.load_config(os.path.join(os.path.dirname(__file__),"conf_watch")),watch_identity=True)
d=p.Daemon(cfg,now=wall)
flag=[(0x10,bytes([0,0x98]))]
def req(*a):   # reply arrives after the sample, as with the reader thread
    pend.append(1); return True
pend=[]; d.watch.request_conn_info=req
def steps(n):
    for _ in range(n):
        d.watch.apple=(T[0],-35,flag); d.watch.add(-35,T[0]); d.ble.add(-35,T[0])
        d.step(); T[0]+=2
        if pend: pend.clear(); d.watch_link.add(-35,T[0]-1.9); d.watch.link_last=T[0]
ok = []
def check(n, c): ok.append(c); print(("PASS " if c else "FAIL ") + n)
steps(30); check("watch_identity: at the desk, not seen away -> no unlock", d.present and not unl)
kill[0] = True; steps(100); kill[0] = False; steps(30)
check("watch_identity: kill switch off at the desk after a long while -> no unlock", d.present and not unl)
sys.exit(0 if all(ok) else 1)
