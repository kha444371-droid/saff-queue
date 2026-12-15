#!/usr/bin/env python3
"""SAFF queue service. SQLite-backed starter; configure durable storage before commercial use."""
from http.server import ThreadingHTTPServer,BaseHTTPRequestHandler
from urllib.parse import urlparse
from pathlib import Path
import sqlite3,json,os,secrets,hashlib,hmac,time,uuid,mimetypes

ROOT=Path(__file__).resolve().parent
STATIC=ROOT/'static'
DB=Path(os.getenv('SAFF_DB_PATH',str(ROOT/'saff.db')))
HOST=os.getenv('HOST','0.0.0.0')
PORT=int(os.getenv('PORT','10000'))
SETUP_KEY=os.getenv('SAFF_SETUP_KEY') or secrets.token_urlsafe(24)
SCHEMA="""
PRAGMA foreign_keys=ON;
CREATE TABLE IF NOT EXISTS cafes(id TEXT PRIMARY KEY,name TEXT NOT NULL,slug TEXT NOT NULL UNIQUE,created_at INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS users(id TEXT PRIMARY KEY,cafe_id TEXT NOT NULL REFERENCES cafes(id),email TEXT NOT NULL UNIQUE,password_hash TEXT NOT NULL,role TEXT NOT NULL DEFAULT 'owner',created_at INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS sessions(token TEXT PRIMARY KEY,user_id TEXT NOT NULL REFERENCES users(id),expires_at INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS tickets(id TEXT PRIMARY KEY,cafe_id TEXT NOT NULL REFERENCES cafes(id),ticket_no INTEGER NOT NULL,customer_name TEXT NOT NULL,phone TEXT NOT NULL DEFAULT '',party_size INTEGER NOT NULL DEFAULT 1,status TEXT NOT NULL DEFAULT 'waiting',created_at INTEGER NOT NULL,called_at INTEGER,seated_at INTEGER,note TEXT NOT NULL DEFAULT '',UNIQUE(cafe_id,ticket_no));
CREATE TABLE IF NOT EXISTS counters(cafe_id TEXT PRIMARY KEY REFERENCES cafes(id),next_no INTEGER NOT NULL DEFAULT 1);
CREATE INDEX IF NOT EXISTS idx_tickets_queue ON tickets(cafe_id,status,created_at);
"""
def db():
 c=sqlite3.connect(DB,timeout=20);c.row_factory=sqlite3.Row;c.execute('PRAGMA foreign_keys=ON');c.executescript(SCHEMA);return c
def ts():return int(time.time())
def clean(x,n=120):return str(x or '').strip()[:n]
def hashpw(p,s=None):
 s=s or secrets.token_bytes(16);return s.hex()+':'+hashlib.pbkdf2_hmac('sha256',p.encode(),s,260000).hex()
def checkpw(p,v):
 try:
  s,h=v.split(':');return hmac.compare_digest(hashlib.pbkdf2_hmac('sha256',p.encode(),bytes.fromhex(s),260000).hex(),h)
 except:return False
class H(BaseHTTPRequestHandler):
 server_version='SAFF'
 def log_message(self,f,*a):print('%s %s'%(self.log_date_time_string(),f%a))
 def out(self,status,data):
  b=json.dumps(data,ensure_ascii=False).encode();self.send_response(status);self.send_header('Content-Type','application/json; charset=utf-8');self.send_header('Content-Length',str(len(b)));self.send_header('Cache-Control','no-store');self.send_header('X-Content-Type-Options','nosniff');self.end_headers();self.wfile.write(b)
 def body(self):
  n=int(self.headers.get('Content-Length','0'))
  if n>20000:raise ValueError()
  return json.loads(self.rfile.read(n) or b'{}')
 def auth(self,c):
  tok=self.headers.get('Authorization','').removeprefix('Bearer ').strip()
  return c.execute('SELECT u.*,v.name cafe_name,v.slug cafe_slug FROM sessions s JOIN users u ON u.id=s.user_id JOIN cafes v ON v.id=u.cafe_id WHERE s.token=? AND s.expires_at>?',(tok,ts())).fetchone() if tok else None
 def file(self,name):
  f=(STATIC/name).resolve()
  if not str(f).startswith(str(STATIC.resolve())) or not f.is_file():return self.out(404,{'error':'Not found'})
  b=f.read_bytes();m=mimetypes.guess_type(str(f))[0] or 'application/octet-stream';self.send_response(200);self.send_header('Content-Type',m+('; charset=utf-8' if m.startswith('text/') or 'javascript' in m else ''));self.send_header('Content-Length',str(len(b)));self.end_headers();self.wfile.write(b)
 def do_GET(self):
  p=urlparse(self.path).path
  if p=='/api/health':return self.out(200,{'ok':True,'service':'SAFF'})
  if p=='/' or p in ('/index.html','/join'):return self.file('index.html')
  if p=='/display':return self.file('display.html')
  if p.startswith('/static/'):return self.file(p[8:])
  c=db()
  try:
   if p.startswith('/api/public/queue/'):
    slug=p.rsplit('/',1)[-1];v=c.execute('SELECT id,name FROM cafes WHERE slug=?',(slug,)).fetchone()
    if not v:return self.out(404,{'error':'المكان غير موجود'})
    q=c.execute("SELECT ticket_no,status,created_at,called_at,party_size FROM tickets WHERE cafe_id=? AND status IN ('waiting','called') ORDER BY created_at,ticket_no",(v['id'],)).fetchall()
    return self.out(200,{'cafe':v['name'],'queue':[dict(x) for x in q]})
   u=self.auth(c)
   if p in ('/api/me','/api/tickets','/api/metrics'):
    if not u:return self.out(401,{'error':'سجل الدخول أولاً'})
    cid=u['cafe_id']
    if p=='/api/me':return self.out(200,{'user':{'email':u['email'],'cafe_name':u['cafe_name'],'slug':u['cafe_slug'],'role':u['role']}})
    if p=='/api/tickets':
     q=c.execute('SELECT id,ticket_no,customer_name,phone,party_size,status,created_at,called_at,note FROM tickets WHERE cafe_id=? ORDER BY created_at DESC LIMIT 250',(cid,)).fetchall()
     return self.out(200,{'tickets':[dict(x) for x in q]})
    day=ts()-86400
    total=c.execute('SELECT COUNT(*) n FROM tickets WHERE cafe_id=? AND created_at>=?',(cid,day)).fetchone()['n']
    counts={s:c.execute('SELECT COUNT(*) n FROM tickets WHERE cafe_id=? AND status=?',(cid,s)).fetchone()['n'] for s in ('waiting','called','seated')}
    return self.out(200,{'today':total,**counts,'avg_wait_seconds':0})
   return self.out(404,{'error':'Not found'})
  finally:c.close()
 def do_POST(self):
  try:d=self.body()
  except:return self.out(400,{'error':'بيانات الطلب غير صالحة'})
  p=urlparse(self.path).path;c=db()
  try:
   if p=='/api/setup':
    name=clean(d.get('cafe_name'),80);email=clean(d.get('email'),160).lower();pw=str(d.get('password') or '')
    if not hmac.compare_digest(str(d.get('setup_key') or ''),SETUP_KEY):return self.out(403,{'error':'مفتاح التأسيس غير صحيح'})
    if len(name)<2 or '@' not in email or len(pw)<10:return self.out(400,{'error':'أدخل اسم المكان وبريداً صحيحاً وكلمة مرور 10 أحرف على الأقل'})
    if c.execute('SELECT 1 FROM users LIMIT 1').fetchone():return self.out(409,{'error':'تم إنشاء حساب المالك مسبقاً'})
    cid,uid=str(uuid.uuid4()),str(uuid.uuid4());slug='saff-'+secrets.token_hex(3)
    c.execute('INSERT INTO cafes VALUES(?,?,?,?)',(cid,name,slug,ts()));c.execute('INSERT INTO users VALUES(?,?,?,?,?,?)',(uid,cid,email,hashpw(pw),'owner',ts()));c.execute('INSERT INTO counters VALUES(?,1)',(cid,));tok=secrets.token_urlsafe(32);c.execute('INSERT INTO sessions VALUES(?,?,?)',(tok,uid,ts()+604800));c.commit()
    return self.out(201,{'token':tok,'user':{'email':email,'cafe_name':name,'slug':slug,'role':'owner'}})
   if p=='/api/login':
    email=clean(d.get('email'),160).lower();u=c.execute('SELECT * FROM users WHERE email=?',(email,)).fetchone()
    if not u or not checkpw(str(d.get('password') or ''),u['password_hash']):return self.out(401,{'error':'البريد أو كلمة المرور غير صحيحة'})
    tok=secrets.token_urlsafe(32);c.execute('INSERT INTO sessions VALUES(?,?,?)',(tok,u['id'],ts()+604800));c.commit();v=c.execute('SELECT name,slug FROM cafes WHERE id=?',(u['cafe_id'],)).fetchone()
    return self.out(200,{'token':tok,'user':{'email':email,'cafe_name':v['name'],'slug':v['slug'],'role':u['role']}})
   if p=='/api/public/join':
    slug=clean(d.get('slug'),80);name=clean(d.get('name'),80);phone=clean(d.get('phone'),30);party=max(1,min(20,int(d.get('party_size') or 1)));v=c.execute('SELECT id,name FROM cafes WHERE slug=?',(slug,)).fetchone()
    if not v:return self.out(404,{'error':'رابط المكان غير صحيح'})
    if len(name)<2 or len(phone)<5:return self.out(400,{'error':'أدخل الاسم ورقم الهاتف بشكل صحيح'})
    c.execute('INSERT OR IGNORE INTO counters VALUES(?,1)',(v['id'],));no=c.execute('SELECT next_no FROM counters WHERE cafe_id=?',(v['id'],)).fetchone()['next_no'];c.execute('UPDATE counters SET next_no=? WHERE cafe_id=?',(no+1,v['id']));tid=str(uuid.uuid4());c.execute('INSERT INTO tickets(id,cafe_id,ticket_no,customer_name,phone,party_size,created_at) VALUES(?,?,?,?,?,?,?)',(tid,v['id'],no,name,phone,party,ts()));c.commit()
    return self.out(201,{'ticket':{'id':tid,'number':no,'name':name,'cafe':v['name'],'party_size':party,'status':'waiting'},'slug':slug})
   u=self.auth(c)
   if p=='/api/logout':
    tok=self.headers.get('Authorization','').removeprefix('Bearer ').strip();c.execute('DELETE FROM sessions WHERE token=?',(tok,));c.commit();return self.out(200,{'ok':True})
   if not u:return self.out(401,{'error':'انتهت الجلسة، سجل الدخول مجدداً'})
   cid=u['cafe_id']
   if p=='/api/tickets':
    name=clean(d.get('name'),80);phone=clean(d.get('phone'),30);party=max(1,min(20,int(d.get('party_size') or 1)))
    if len(name)<2:return self.out(400,{'error':'اسم العميل مطلوب'})
    c.execute('INSERT OR IGNORE INTO counters VALUES(?,1)',(cid,));no=c.execute('SELECT next_no FROM counters WHERE cafe_id=?',(cid,)).fetchone()['next_no'];c.execute('UPDATE counters SET next_no=? WHERE cafe_id=?',(no+1,cid));tid=str(uuid.uuid4());c.execute('INSERT INTO tickets(id,cafe_id,ticket_no,customer_name,phone,party_size,created_at) VALUES(?,?,?,?,?,?,?)',(tid,cid,no,name,phone,party,ts()));c.commit();return self.out(201,{'id':tid,'ticket_no':no})
   if p=='/api/tickets/call-next':
    x=c.execute("SELECT * FROM tickets WHERE cafe_id=? AND status='waiting' ORDER BY created_at,ticket_no LIMIT 1",(cid,)).fetchone()
    if not x:return self.out(404,{'error':'لا يوجد عملاء بانتظار الدور'})
    c.execute("UPDATE tickets SET status='called',called_at=? WHERE id=? AND cafe_id=?",(ts(),x['id'],cid));c.commit();return self.out(200,{'ok':True,'ticket_no':x['ticket_no'],'customer_name':x['customer_name']})
   if p.startswith('/api/tickets/'):
    tid=p.rsplit('/',1)[-1];action=clean(d.get('action'),20);allowed={'seat':('seated','seated_at'),'skip':('skipped',None),'return':('waiting',None),'cancel':('cancelled',None)}
    if action not in allowed:return self.out(400,{'error':'إجراء غير معروف'})
    status,col=allowed[action];sql='UPDATE tickets SET status=?'+(f', {col}=?' if col else '')+' WHERE id=? AND cafe_id=?';args=[status,ts(),tid,cid] if col else [status,tid,cid];cur=c.execute(sql,args);c.commit()
    return self.out(200,{'ok':True}) if cur.rowcount else self.out(404,{'error':'التذكرة غير موجودة'})
   return self.out(404,{'error':'Endpoint not found'})
  except sqlite3.IntegrityError:return self.out(409,{'error':'البريد مستخدم مسبقاً أو يوجد تعارض'})
  except Exception as e:return self.out(500,{'error':'حدث خطأ داخلي','detail':str(e)})
  finally:c.close()
 def do_OPTIONS(self):self.send_response(204);self.end_headers()
if __name__=='__main__':
 DB.parent.mkdir(parents=True,exist_ok=True)
 with db() as c:pass
 print('SAFF listening on',HOST,PORT)
 if os.getenv('SAFF_SETUP_KEY'):print('Setup key loaded from environment.')
 else:print('First setup key (local only):',SETUP_KEY)
 ThreadingHTTPServer((HOST,PORT),H).serve_forever()
