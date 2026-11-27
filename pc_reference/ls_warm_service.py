import ctypes,datetime,hashlib,importlib.util,json,os,pathlib,queue,subprocess,sys,threading,time,types
from http.server import BaseHTTPRequestHandler,HTTPServer
ROOT=pathlib.Path(__file__).resolve().parent
BASE=ROOT.parent
BIND=BASE/'ls20_pn30_adapter_v12_resume_20261112T070529Z'/'execution_bindings.json'
def sha(p):
 h=hashlib.sha256()
 with pathlib.Path(p).open('rb') as f:
  for b in iter(lambda:f.read(1048576),b''):h.update(b)
 return h.hexdigest()
bind=json.loads(BIND.read_bytes())
for a in bind['assets'].values():assert pathlib.Path(a['path']).stat().st_size==a['bytes'] and sha(a['path'])==a['sha256']
for dep in bind['dependencies'].values():
 for a in dep['metadata_files'].values():assert sha(a['path'])==a['sha256']
source_manifest=json.loads((ROOT/'source_manifest.json').read_bytes())
for name,h in source_manifest['sha256'].items():assert sha(ROOT/name)==h
if os.environ.get('NODE_OPTIONS') or os.environ.get('NODE_PATH'):raise RuntimeError('Node injected environment refused')
sys.path.insert(0, __import__('sysconfig').get_path('purelib'))
entry=pathlib.Path(bind['fixed_query_entry']);spec=importlib.util.spec_from_file_location('frozen_ls20_query',entry);original=importlib.util.module_from_spec(spec);spec.loader.exec_module(original)
pre=original.preflight(types.SimpleNamespace(query='',top_k=7));start=time.perf_counter();bge,encoder,full_tokenizer,load_time=original.load_embedder(pre)
# Only replace the loader with its already-loaded objects; original encode_query body unchanged.
original.load_embedder=lambda ignored:(bge,encoder,full_tokenizer,0.0)
env={k:v for k,v in os.environ.items() if k.upper() in {'SYSTEMROOT','WINDIR','SYSTEMDRIVE','TEMP','TMP','PROGRAMFILES','PROGRAMFILES(X86)','LANG'}}
stderr=(pathlib.Path.cwd()/'node.stderr.log').open('xb');node_argv=[str(original.NODE_EXE),str(ROOT/'resident_runner.js')]
node=subprocess.Popen(node_argv,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=stderr,close_fds=True,env=env,creationflags=0)
responses=queue.Queue(maxsize=2)
def reader():
 try:
  while True:
   raw=node.stdout.readline(2097153)
   if not raw:raise RuntimeError('Node EOF')
   if len(raw)>2097152 or not raw.endswith(b'\n'):raise RuntimeError('Node frame limit')
   responses.put(raw,timeout=2)
 except BaseException as e:
  try:responses.put(e,timeout=2)
  except queue.Full:pass
threading.Thread(target=reader,daemon=True).start()
def receive():
 v=responses.get(timeout=20)
 if isinstance(v,BaseException):raise v
 return v
assert json.loads(receive())=={'ready':True}
qpath=pathlib.Path(bind['inputs_directory'])/'queries.jsonl';assert sha(qpath)=='3a99aebf6ed330097f077a0f4653bd6f84cde0352166dbda763035342183d1cd'
allowed={x['question'] for x in map(json.loads,qpath.read_text(encoding='utf8').splitlines())};warmup='合成计时预热：蓝色工具箱位于第三层架子。';allowed.add(warmup)
ready={'pid':os.getpid(),'node_pid':node.pid,'node_argv':node_argv,'node_creationflags':0,'model_load_seconds':load_time,'startup_seconds':time.perf_counter()-start,'algorithm_identity':'original frozen pc_ls20_ort_v1; PC UI regression transport','answer_cache':False,'generation':False,'port':27645,'binding_sha256':sha(BIND),'original_encode_query_source_sha256':sha(entry)}
(pathlib.Path.cwd()/'ready.json').write_text(json.dumps(ready,indent=2),encoding='utf8');print(json.dumps(ready),flush=True)

def ui_search(query):
 encoded=original.encode_query(pre,query)
 payload={'query':query,'queryVector':encoded['query_vector'],'topK':7,'configSha256':original.CONFIG_SHA,'modelSha256':original.MODEL_SHA,'tokenizerSha256':original.TOKENIZER_SHA}
 node.stdin.write(json.dumps(payload,ensure_ascii=False).encode('utf8')+b'\n');node.stdin.flush();raw=receive();json.loads(raw);return raw
ui_spec=importlib.util.spec_from_file_location('ui_compat',ROOT/'ui_compat.py');ui=importlib.util.module_from_spec(ui_spec);ui_spec.loader.exec_module(ui)
ui.serve(ui_search,ready,ROOT,BASE,{r['id']:r['question'] for r in map(json.loads,qpath.read_text(encoding='utf8').splitlines()) if r['id'] in {'PN20','PN24'}})
