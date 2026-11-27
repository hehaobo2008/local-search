import ctypes,json,sys,subprocess,time,datetime,hashlib,importlib.util
from pathlib import Path
from ctypes import wintypes as W
ROOT=Path(__file__).resolve().parent
BASE=ROOT.parent
SERVICE=ROOT/'ls_warm_service.py'
assert hashlib.sha256(SERVICE.read_bytes()).hexdigest()=='d88788f3e939bf2282266bba5ca92ff6c892c9b17df7de199f61a5bf262b9e7c'
HELPER=BASE/'pc_bounded_runner_r3'/'win32_min.py'
spec=importlib.util.spec_from_file_location('w',HELPER);w=importlib.util.module_from_spec(spec);spec.loader.exec_module(w)
class P(ctypes.Structure):_fields_=[('cb',W.DWORD)]+[(x,ctypes.c_size_t) for x in ('CommitTotal','CommitLimit','CommitPeak','PhysicalTotal','PhysicalAvailable','SystemCache','KernelTotal','KernelPaged','KernelNonpaged','PageSize')]+[(x,W.DWORD) for x in ('HandleCount','ProcessCount','ThreadCount')]
ps=ctypes.WinDLL('psapi',use_last_error=True);ps.GetPerformanceInfo.argtypes=[ctypes.POINTER(P),W.DWORD]
def sample():
 x=P();x.cb=ctypes.sizeof(x);w.ok(ps.GetPerformanceInfo(ctypes.byref(x),ctypes.sizeof(x)));return {'utc':datetime.datetime.now(datetime.timezone.utc).isoformat(),'ram_available':x.PhysicalAvailable*x.PageSize,'commit_headroom':(x.CommitLimit-x.CommitTotal)*x.PageSize}
run=ROOT/('ls_resident_runtime_'+datetime.datetime.now(datetime.timezone.utc).strftime('%Y%m%dT%H%M%SZ'));run.mkdir();(ROOT/'ls_resident_runtime_pointer.json').open('x').write(json.dumps({'directory':str(run)}))
f=(run/'resources.jsonl').open('x',encoding='utf8');p=None;j=None;status='FAIL';reason=None;start=time.monotonic()
try:
 for i in range(3):
  a=sample();f.write(json.dumps(a)+'\n');f.flush()
  if a['ram_available']<2.25*2**30 or a['commit_headroom']<2.5*2**30:raise RuntimeError('START_RESOURCE_FLOOR')
  if i<2:time.sleep(1)
 j,lim=w.make_job(1207959552)
 boot="import sys,os,threading,runpy;t=threading.Timer(5,lambda:os._exit(90));t.start();v=sys.stdin.buffer.readline(4);t.cancel();assert v==bytes([71,79,10]);runpy.run_path(sys.argv[1],run_name='__main__')"
 stdout=(run/'service.stdout.log').open('xb');stderr=(run/'service.stderr.log').open('xb')
 p=subprocess.Popen([sys.executable,'-I','-S','-B','-c',boot,str(SERVICE)],stdin=subprocess.PIPE,stdout=stdout,stderr=stderr,close_fds=True,creationflags=0x08000000,cwd=str(run))
 w.ok(w.K.AssignProcessToJobObject(j,p._handle));assert w.member(j,p._handle);readback=w.limits(j);assert readback['memory_bytes']==1207959552 and readback['kill_on_close'];a=sample();assert a['ram_available']>=2.25*2**30 and a['commit_headroom']>=2.5*2**30
 (run/'launch.json').write_text(json.dumps({'pid':p.pid,'job':readback,'service_sha256':hashlib.sha256(SERVICE.read_bytes()).hexdigest(),'go_resource':a,'python_and_node_job_cap':True},indent=2),encoding='utf8');p.stdin.write(b'GO\n');p.stdin.flush();p.stdin.close()
 node_verified=False
 while p.poll() is None:
  a=sample();a['job']=w.limits(j)
  ready=run/'ready.json'
  if ready.exists() and not node_verified:
   info=json.loads(ready.read_bytes());nh=w.open_process(info['node_pid'])
   try:assert w.member(j,nh);node_verified=True;(run/'node_job_membership.json').write_text(json.dumps({'node_pid':info['node_pid'],'in_job':True,'observed_utc':a['utc']}),encoding='utf8')
   finally:w.ok(w.K.CloseHandle(nh))
  a['node_membership_verified']=node_verified;f.write(json.dumps(a)+'\n');f.flush()
  if a['ram_available']<1.5*2**30 or a['commit_headroom']<1*2**30:raise RuntimeError('RUN_RESOURCE_FLOOR')
  if time.monotonic()-start>600:raise RuntimeError('600S_SERVICE_LIFETIME')
  if (ROOT/'stop_ls_resident_service.flag').exists():status='STOP_REQUESTED';break
  time.sleep(.2)
 if p.poll() is not None:reason='SERVICE_EXIT_'+str(p.returncode)
except Exception as e:reason=type(e).__name__+':'+str(e)
finally:
 if j is not None:
  if w.active(j)>0:w.ok(w.K.TerminateJobObject(j,0 if status=='STOP_REQUESTED' else 91))
  if p is not None:p.wait(timeout=10)
  for _ in range(25):
   if w.active(j)==0:break
   time.sleep(.2)
  cleanup=w.active(j)==0;peak=w.limits(j);w.ok(w.K.CloseHandle(j))
 else:cleanup=p is None;peak=None
 f.close();(run/'exit.json').write_text(json.dumps({'status':status,'reason':reason,'pid':p.pid if p else None,'exit_code':p.returncode if p else None,'cleanup_confirmed':cleanup,'final_job':peak},indent=2),encoding='utf8')
