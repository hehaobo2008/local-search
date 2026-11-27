import datetime,hashlib,html,json,pathlib,time
from http.server import BaseHTTPRequestHandler,HTTPServer
from urllib.parse import urlsplit,parse_qs,quote

def serve(search,ready,root,base,queries):
 units_path=base/'pn30_inputs_local_rebuild_20261110/runner_inputs/index_units.jsonl'
 assert hashlib.sha256(units_path.read_bytes()).hexdigest()=='d2bee80887ded0cfe4a38d100dd0ca52154e24d246ae5164f11a0589d10922c2'
 units={v['article_id']:v for v in map(json.loads,units_path.read_text(encoding='utf8').splitlines())}
 assert len(units)==1008 and set(queries)=={'PN20','PN24'}
 page=(root/'ux_trial_page.html').read_bytes(); active=None; runs={}; started=set(); events=0
 out=pathlib.Path.cwd()
 def event(kind,payload):
  nonlocal events
  events+=1
  assert events<=200
  target=out/'ui_events.jsonl'
  row=json.dumps({'utc':datetime.datetime.now(datetime.timezone.utc).isoformat(),'kind':kind,'data':payload},ensure_ascii=False).encode('utf8')+b'\n'
  assert len(row)<32768 and (target.stat().st_size if target.exists() else 0)+len(row)<2097152
  with target.open('ab') as f:f.write(row)
 class Handler(BaseHTTPRequestHandler):
  def log_message(self,*a):pass
  def setup(self):super().setup();self.connection.settimeout(5)
  def permitted(self):
   return self.headers.get('Host') in {'127.0.0.1:27645','localhost:27645'} and self.headers.get('Origin') in {None,'http://127.0.0.1:27645','http://localhost:27645'}
  def send(self,status,data,mime='application/json; charset=utf-8'):
   raw=data if isinstance(data,bytes) else json.dumps(data,ensure_ascii=False).encode('utf8')
   assert len(raw)<=2097152
   self.send_response(status);self.send_header('Content-Type',mime);self.send_header('Content-Length',str(len(raw)));self.send_header('Cache-Control','no-store');self.send_header('X-Content-Type-Options','nosniff');self.end_headers();self.wfile.write(raw)
  def do_GET(self):
   if not self.permitted():return self.send(403,{'error':'local_origin_only'})
   try:
    u=urlsplit(self.path)
    if u.path=='/':return self.send(200,page,'text/html; charset=utf-8')
    if u.path=='/health':return self.send(200,{**ready,'scope':'PC UI development regression; not a new quality score','corpus_count':1008,'top_k':7})
    if u.path=='/api/tasks':return self.send(200,{'tasks':[{'task_id':q,'label':q+' 已知长条款功能回归'} for q in queries]})
    if u.path=='/api/session':
     if active is None:return self.send(200,{'active':False})
     r=runs[active];return self.send(200,{'active':True,'run':{k:v for k,v in r.items() if k not in {'native','cards'}}|{'elapsed_ms':(time.monotonic()-r['start_monotonic'])*1000}})
    if u.path=='/article':
     ps=parse_qs(u.query,strict_parsing=True);assert set(ps)=={'run_id','article_id'} and all(len(v)==1 for v in ps.values())
     r=runs[ps['run_id'][0]];aid=ps['article_id'][0];c=r['cards'][aid];p=r['native']['provenanceByArticleId'][aid]
     full=c['fullText'];digest=hashlib.sha256(full.encode('utf8')).hexdigest()
     event('fulltext_http_served',{'run_id':r['run_id'],'article_id':aid,'codepoints':len(full),'sha256':digest,'ui_click_confirmed':False})
     esc=html.escape
     body=('<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>LS20 本地全文</title><style>body{font:18px/1.7 sans-serif;max-width:1050px;margin:24px auto}pre{white-space:pre-wrap;font:inherit}.note{background:#fff7ed;padding:12px}code{word-break:break-all}</style>'
       +'<a href="/">返回检索页面</a><h1>'+esc(c['docTitle'])+'</h1><p>'+esc(c['articleNo'])+' · '+esc(c['versionId'])+' · '+esc(aid)+'</p>'
       +'<p class="note">已知 PN20/PN24 的 PC 开发回归，非盲测；本次实时检索返回的完整条文。来源 URL 为历史记录，未核实与快照等同，不伪造 PDF 页码。</p>'
       +'<p id="fulltext-length">全文 '+str(len(full))+' Unicode 码点；卡片 '+str(len(c['snippet']))+' 码点</p><pre id="fulltext">'+esc(full)+'</pre>'
       +'<p>正文 SHA256：<code id="body-sha256">'+digest+'</code></p><p>历史来源：<code id="source-url">'+esc(c['sourceUrl'])+'</code></p>'
       +'<h2>已核本地快照出处</h2><pre id="provenance">'+esc(json.dumps(p,ensure_ascii=False,indent=2))+'</pre></html>')
     return self.send(200,body.encode('utf8'),'text/html; charset=utf-8')
    return self.send(404,{'error':'not_found'})
   except Exception as e:return self.send(400,{'error':type(e).__name__,'message':str(e)[:300]})
  def do_POST(self):
   nonlocal active
   if not self.permitted() or self.headers.get('Transfer-Encoding'):return self.send(403,{'error':'local_origin_only'})
   try:
    n=int(self.headers.get('Content-Length','0'));assert 0<n<=8192
    v=json.loads(self.rfile.read(n));assert isinstance(v,dict)
    if self.path=='/api/event':
     assert len(json.dumps(v))<8192;event('client_reported_event',v);return self.send(200,{'ok':True})
    if self.path=='/api/start':
     qid=v['task_id'];assert qid in queries
     if active is not None:return self.send(409,{'error':'session_active','active_run_id':active})
     if qid in started:return self.send(409,{'error':'regression_already_attempted'})
     started.add(qid);rid='UI-'+qid
     r={'run_id':rid,'task_id':qid,'question':queries[qid],'init_ms':ready['model_load_seconds']*1000,'config_id':'pc_ls20_ort_v1_1008_top7_UI_REGRESSION','start_monotonic':time.monotonic(),'last_result':None,'searched':False}
     runs[rid]=r;active=rid;event('started',{'qid':qid,'run_id':rid})
     return self.send(200,{k:r[k] for k in ['run_id','question','init_ms','config_id']}|{'server_received_epoch_ms':time.time()*1000})
    if self.path=='/api/search':
     rid=v['run_id'];assert rid==active;r=runs[rid]
     assert v['question']==r['question']
     if r['searched']:return self.send(409,{'error':'regression_already_attempted'})
     r['searched']=True
     raw=search(r['question']);native=json.loads(raw);assert native['query']==r['question'] and len(native['visible'])==7
     assert len({c['articleId'] for c in native['visible']})==7
     evidence=[];cards={}
     for rank,c in enumerate(native['visible'],1):
      aid=c['articleId'];body=units[aid]['body'];assert c['fullText']==body and c['snippet']==body[:400]
      assert hashlib.sha256(body.encode('utf8')).hexdigest()==units[aid]['body_sha256']
      cards[aid]=c
      evidence.append({'rank':rank,'article_id':aid,'article_no':c['articleNo'],'doc_title':c['docTitle'],'version_id':c['versionId'],'text':c['snippet'],'chars':len(c['snippet']),'full_chars':len(body),'truncated':len(body)>400,'locator_route':'/article?run_id='+quote(rid)+'&article_id='+quote(aid),'source_url':c['sourceUrl'],'source_warning':native['sourceUrlWarning']})
     with (out/(r['task_id']+'.native.json')).open('xb') as f:f.write(raw)
     r['native']=native;r['cards']=cards;r['last_result']={'decision':'candidates_only','evidence':evidence,'corpus_count':1008,'top_k':7,'native_sha256':hashlib.sha256(raw).hexdigest()}
     event('search_completed',{'qid':r['task_id'],'native_sha256':r['last_result']['native_sha256'],'count':7,'quality_scored':False})
     return self.send(200,r['last_result'])
    if self.path=='/api/end':
     rid=v['run_id'];assert rid==active;r=runs[rid];assert v['outcome'] in ['found','not_found','aborted']
     selected=v.get('selected_evidence',[]);assert isinstance(selected,list) and len(selected)<=7 and all(isinstance(x,str) and x in r.get('cards',{}) for x in selected) and len(set(selected))==len(selected)
     result={'run_id':rid,'outcome':v['outcome'],'selected_evidence':selected,'duration_ms':(time.monotonic()-r['start_monotonic'])*1000,'timing_scope':'debug_only_not_benchmark'}
     active=None;event('ended',result);return self.send(200,result)
    return self.send(404,{'error':'not_found'})
   except Exception as e:
    event('request_error',{'path':self.path,'error':type(e).__name__+':'+str(e)[:300]})
    return self.send(400,{'error':type(e).__name__,'message':str(e)[:300]})
 HTTPServer(('127.0.0.1',27645),Handler).serve_forever()
