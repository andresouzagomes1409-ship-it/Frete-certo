import os, sqlite3, secrets, hashlib, hmac, json, time, smtplib, re, urllib.request, urllib.parse, csv, io, datetime, logging
from email.message import EmailMessage
from pathlib import Path
from contextlib import contextmanager
from fastapi import FastAPI, Request, HTTPException, Response
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from engine import calculate, serial, CalcError
ROOT=Path(__file__).resolve().parent; DB=Path(os.getenv('FRETE_DB',str(ROOT/'data'/'frete.db')));DB.parent.mkdir(parents=True,exist_ok=True)
app=FastAPI(title='Frete Certo',docs_url=None,redoc_url=None); logger=logging.getLogger('frete')
SECURE=os.getenv('COOKIE_SECURE','0')=='1'; SESSION='frete_session'; ORIGIN=os.getenv('APP_ORIGIN','').rstrip('/')
@contextmanager
def db():
    c=sqlite3.connect(DB,timeout=15);c.row_factory=sqlite3.Row;c.execute('PRAGMA foreign_keys=ON');c.execute('PRAGMA busy_timeout=15000')
    try:
        yield c;c.commit()
    except: c.rollback();raise
    finally:c.close()
with db() as c:
    c.executescript('''PRAGMA journal_mode=WAL;
    CREATE TABLE IF NOT EXISTS users(id TEXT PRIMARY KEY,email TEXT UNIQUE NOT NULL,name TEXT NOT NULL,phone TEXT,company TEXT,document TEXT,password TEXT NOT NULL,plan TEXT NOT NULL DEFAULT 'teste',created INTEGER NOT NULL);
    CREATE TABLE IF NOT EXISTS sessions(token TEXT PRIMARY KEY,user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,expires INTEGER NOT NULL);
    CREATE TABLE IF NOT EXISTS resets(token TEXT PRIMARY KEY,user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,expires INTEGER NOT NULL);
    CREATE TABLE IF NOT EXISTS records(id TEXT PRIMARY KEY,user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,kind TEXT NOT NULL,data TEXT NOT NULL,created INTEGER NOT NULL,updated INTEGER NOT NULL);
    CREATE INDEX IF NOT EXISTS idx_records_owner ON records(user_id,kind,created);
    CREATE TABLE IF NOT EXISTS attempts(key TEXT PRIMARY KEY,count INTEGER NOT NULL,window INTEGER NOT NULL);
    CREATE TABLE IF NOT EXISTS route_queries(created INTEGER NOT NULL);
    CREATE INDEX IF NOT EXISTS idx_route_queries_created ON route_queries(created);
    CREATE TABLE IF NOT EXISTS audit(id INTEGER PRIMARY KEY,user_id TEXT,action TEXT,created INTEGER NOT NULL);''')

def now():return int(time.time())
def digest(s):return hashlib.sha256(s.encode()).hexdigest()
def password(p):
    if not isinstance(p,str) or not 10<=len(p)<=128:raise HTTPException(400,'Senha deve ter de 10 a 128 caracteres.')
    salt=secrets.token_bytes(16);return salt.hex()+':'+hashlib.scrypt(p.encode(),salt=salt,n=2**14,r=8,p=1).hex()
def verify(p,stored):
    try:
        if not isinstance(p,str) or len(p)>128:return False
        salt,expected=stored.split(':'); actual=hashlib.scrypt(p.encode(),salt=bytes.fromhex(salt),n=2**14,r=8,p=1).hex();return hmac.compare_digest(actual,expected)
    except:return False
DUMMY=password('nao-uma-senha-real')
def rate(req,action,limit=12):
    key=digest(action+':'+(req.client.host if req.client else 'unknown'));t=now()
    with db() as c:
        c.execute('DELETE FROM attempts WHERE window<?',(t-3600,));r=c.execute('SELECT * FROM attempts WHERE key=?',(key,)).fetchone()
        if r and t-r['window']<900:
            if r['count']>=limit:raise HTTPException(429,'Muitas tentativas; tente novamente mais tarde.')
            c.execute('UPDATE attempts SET count=count+1 WHERE key=?',(key,))
        else:c.execute('INSERT OR REPLACE INTO attempts VALUES(?,?,?)',(key,1,t))
def audit(c,uid,action):c.execute('INSERT INTO audit(user_id,action,created) VALUES(?,?,?)',(uid,action,now()))
def user(req):
    token=req.cookies.get(SESSION,'')
    with db() as c:r=c.execute('SELECT u.* FROM users u JOIN sessions s ON u.id=s.user_id WHERE s.token=? AND s.expires>?',(digest(token),now())).fetchone()
    if not r:raise HTTPException(401,'Entre na sua conta.')
    return dict(r)
def public(u):return {k:u[k] for k in ('id','name','email','phone','company','document','plan')}
def login_session(u,remember):
    token=secrets.token_urlsafe(32);duration=30*86400 if remember else 12*3600
    with db() as c:
        c.execute('DELETE FROM sessions WHERE expires<=?',(now(),));c.execute('INSERT INTO sessions VALUES(?,?,?)',(digest(token),u['id'],now()+duration));audit(c,u['id'],'login')
    r=JSONResponse(public(u));r.set_cookie(SESSION,token,httponly=True,secure=SECURE,samesite='strict',max_age=duration if remember else None,path='/');return r
@app.middleware('http')
async def security(req,call_next):
    if req.method in ('POST','PUT','PATCH','DELETE'):
        origin=req.headers.get('origin');expected=ORIGIN or str(req.base_url).rstrip('/')
        if origin and origin!=expected:return JSONResponse({'detail':'Origem não autorizada.'},403)
        if req.headers.get('sec-fetch-site')=='cross-site':return JSONResponse({'detail':'Origem não autorizada.'},403)
        try:
            if int(req.headers.get('content-length','0'))>1_000_000:return JSONResponse({'detail':'Requisição muito grande.'},413)
        except ValueError:return JSONResponse({'detail':'Tamanho inválido.'},400)
    r=await call_next(req);r.headers['X-Content-Type-Options']='nosniff';r.headers['X-Frame-Options']='DENY';r.headers['Referrer-Policy']='same-origin';r.headers['Content-Security-Policy']="default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'";r.headers['Cache-Control']='no-store' if req.url.path.startswith('/api/') else 'no-cache'
    return r
@app.exception_handler(CalcError)
async def calc_error(req,exc):return JSONResponse({'detail':str(exc)},400)
@app.get('/')
def home():return FileResponse(ROOT/'static/index.html')
@app.post('/api/register')
def register(req:Request,a:dict):
    rate(req,'register',6);email=str(a.get('email','')).strip().lower();name=str(a.get('name','')).strip();pw=a.get('password')
    if not re.fullmatch(r'[^\s@]+@[^\s@]+\.[^\s@]+',email) or len(email)>254 or not name:raise HTTPException(400,'Informe nome e e-mail válidos.')
    if pw!=a.get('confirmation'):raise HTTPException(400,'As senhas não coincidem.')
    uid=secrets.token_hex(16)
    try:
        with db() as c:
            c.execute('INSERT INTO users(id,email,name,phone,company,document,password,created) VALUES(?,?,?,?,?,?,?,?)',(uid,email,name[:200],str(a.get('phone',''))[:60],str(a.get('company',''))[:200],str(a.get('document',''))[:40],password(pw),now()));u=dict(c.execute('SELECT * FROM users WHERE id=?',(uid,)).fetchone());audit(c,uid,'register')
    except sqlite3.IntegrityError:raise HTTPException(409,'E-mail já cadastrado.')
    return login_session(u,False)
@app.post('/api/login')
def login(req:Request,a:dict):
    rate(req,'login');email=str(a.get('email','')).strip().lower()
    with db() as c:r=c.execute('SELECT * FROM users WHERE email=?',(email,)).fetchone()
    if not verify(a.get('password'),r['password'] if r else DUMMY) or not r:raise HTTPException(401,'E-mail ou senha incorretos.')
    return login_session(dict(r),bool(a.get('remember')))
@app.get('/api/me')
def me(req:Request):return public(user(req))
@app.post('/api/logout')
def logout(req:Request):
    with db() as c:c.execute('DELETE FROM sessions WHERE token=?',(digest(req.cookies.get(SESSION,'')),))
    r=JSONResponse({'ok':True});r.delete_cookie(SESSION,path='/');return r
@app.post('/api/password')
def change(req:Request,a:dict):
    u=user(req);rate(req,'password')
    if not verify(a.get('current'),u['password']):raise HTTPException(400,'Senha atual incorreta.')
    if a.get('password')!=a.get('confirmation'):raise HTTPException(400,'As senhas não coincidem.')
    with db() as c:c.execute('UPDATE users SET password=? WHERE id=?',(password(a.get('password')),u['id']));c.execute('DELETE FROM sessions WHERE user_id=?',(u['id'],));audit(c,u['id'],'password')
    return login_session(u,False)
@app.post('/api/forgot')
def forgot(req:Request,a:dict):
    rate(req,'forgot',5);host=os.getenv('SMTP_HOST');origin=ORIGIN
    if not host or not origin:raise HTTPException(503,'Recuperação por e-mail ainda não configurada pelo administrador.')
    with db() as c:
        u=c.execute('SELECT id,email FROM users WHERE email=?',(str(a.get('email','')).strip().lower(),)).fetchone()
        if u:
            token=secrets.token_urlsafe(32);c.execute('DELETE FROM resets WHERE user_id=? OR expires<?',(u['id'],now()));c.execute('INSERT INTO resets VALUES(?,?,?)',(digest(token),u['id'],now()+1800))
            msg=EmailMessage();msg['Subject']='Frete Certo — recuperação de senha';msg['From']=os.getenv('SMTP_FROM',os.getenv('SMTP_USER',''));msg['To']=u['email'];msg.set_content(f'Altere sua senha em até 30 minutos: {origin}/#reset={token}')
            try:
                with smtplib.SMTP(host,int(os.getenv('SMTP_PORT','587')),timeout=10) as smtp:
                    smtp.starttls();
                    if os.getenv('SMTP_USER'):smtp.login(os.getenv('SMTP_USER'),os.getenv('SMTP_PASSWORD',''))
                    smtp.send_message(msg)
            except Exception:logger.exception('SMTP falhou')
    return {'message':'Se o e-mail estiver cadastrado, as instruções serão enviadas.'}
@app.post('/api/reset')
def reset(req:Request,a:dict):
    rate(req,'reset');token=digest(str(a.get('token','')))
    if a.get('password')!=a.get('confirmation'):raise HTTPException(400,'As senhas não coincidem.')
    with db() as c:
        r=c.execute('SELECT * FROM resets WHERE token=? AND expires>?',(token,now())).fetchone()
        if not r:raise HTTPException(400,'Link inválido ou expirado.')
        c.execute('UPDATE users SET password=? WHERE id=?',(password(a.get('password')),r['user_id']));c.execute('DELETE FROM sessions WHERE user_id=?',(r['user_id'],));c.execute('DELETE FROM resets WHERE user_id=?',(r['user_id'],));audit(c,r['user_id'],'reset')
    return {'ok':True}
KINDS={'veiculos','clientes','rotas','historico','custos','parametros','medicoes'}
def kindok(kind):
    if kind not in KINDS:raise HTTPException(404,'Coleção inválida.')
def pack(r):return {'id':r['id'],'created':r['created'],'updated':r['updated'],**json.loads(r['data'])}
def records(uid,kind):
    with db() as c:return [pack(r) for r in c.execute('SELECT * FROM records WHERE user_id=? AND kind=? ORDER BY created DESC',(uid,kind))]
@app.get('/api/records/{kind}')
def listing(req:Request,kind:str):kindok(kind);return records(user(req)['id'],kind)
def clean(a):return {k:v for k,v in a.items() if k not in ('id','user_id','created','updated','kind')}
@app.post('/api/records/{kind}')
def create(req:Request,kind:str,a:dict):
    uid=user(req)['id'];kindok(kind);a=clean(a);rid=secrets.token_hex(16);t=now()
    if kind=='historico' and a.get('calculadora'):
        a['resultado']=serial(calculate(a['calculadora'],a.get('entrada',{})))
    with db() as c:c.execute('INSERT INTO records VALUES(?,?,?,?,?,?)',(rid,uid,kind,json.dumps(a,ensure_ascii=False),t,t));audit(c,uid,'create:'+kind)
    return {'id':rid,'created':t,'updated':t,**a}
@app.put('/api/records/{kind}/{rid}')
def update(req:Request,kind:str,rid:str,a:dict):
    uid=user(req)['id'];kindok(kind);a=clean(a)
    with db() as c:
        old=c.execute('SELECT * FROM records WHERE id=? AND user_id=? AND kind=?',(rid,uid,kind)).fetchone()
        if not old:raise HTTPException(404,'Registro não encontrado.')
        merged={**json.loads(old['data']),**a}
        if kind=='historico' and merged.get('calculadora'):merged['resultado']=serial(calculate(merged['calculadora'],merged.get('entrada',{})))
        c.execute('UPDATE records SET data=?,updated=? WHERE id=? AND user_id=? AND kind=?',(json.dumps(merged,ensure_ascii=False),now(),rid,uid,kind));audit(c,uid,'update:'+kind)
    return {'id':rid,**merged}
@app.delete('/api/records/{kind}/{rid}')
def delete(req:Request,kind:str,rid:str):
    uid=user(req)['id'];kindok(kind)
    with db() as c:
        r=c.execute('DELETE FROM records WHERE id=? AND user_id=? AND kind=?',(rid,uid,kind))
        if not r.rowcount:raise HTTPException(404,'Registro não encontrado.')
        audit(c,uid,'delete:'+kind)
    return {'ok':True}
@app.post('/api/calculate/{kind}')
def calc(req:Request,kind:str,a:dict):user(req);return serial(calculate(kind,a))
# Reserve each outbound request, including failed attempts, before contacting Google.
# A rolling 32-day window covers every calendar billing month.
def reserve_route_query():
    with db() as c:
        c.execute('BEGIN IMMEDIATE')
        cutoff = now() - 32 * 86400
        c.execute('DELETE FROM route_queries WHERE created < ?', (cutoff,))
        count = c.execute('SELECT COUNT(*) FROM route_queries').fetchone()[0]
        if count >= 9000:
            raise HTTPException(429, 'Limite gratuito de rotas atingido. Abra a rota no Google Maps e informe os km.')
        c.execute('INSERT INTO route_queries(created) VALUES (?)', (now(),))

@app.post('/api/maps')
def maps(req:Request,a:dict):
    user(req);rate(req,'maps',60);key=os.getenv('GOOGLE_MAPS_API_KEY')
    if not key:raise HTTPException(503,'Importação automática pendente de ativação. Toque em “Abrir rota no Google Maps” e informe os km.')
    def waypoint(value):
        s=str(value or '').strip();m=re.fullmatch(r'(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)',s)
        if s.startswith('https://'):
            url=urllib.parse.urlparse(s);qs=urllib.parse.parse_qs(url.query);candidate=(qs.get('query') or qs.get('q') or [''])[0];coords=re.search(r'@(-?\d+\.\d+),(-?\d+\.\d+)',s)
            if candidate:return waypoint(candidate)
            if coords:return waypoint(','.join(coords.groups()))
            raise HTTPException(400,'Link não contém coordenadas/endereço explícitos. Cole as coordenadas ou o endereço.')
        if m:
            lat,lng=map(float,m.groups());
            if not -90<=lat<=90 or not -180<=lng<=180:raise HTTPException(400,'Coordenadas inválidas.')
            return {'location':{'latLng':{'latitude':lat,'longitude':lng}}}
        if not s:raise HTTPException(400,'Informe origem e destino.')
        return {'address':s}
    payload={'origin':waypoint(a.get('origem')),'destination':waypoint(a.get('destino')),'travelMode':'DRIVE','routingPreference':'TRAFFIC_UNAWARE','regionCode':'BR','languageCode':'pt-BR'}
    reserve_route_query()
    try:
        r=urllib.request.Request('https://routes.googleapis.com/directions/v2:computeRoutes',data=json.dumps(payload).encode(),headers={'Content-Type':'application/json','X-Goog-Api-Key':key,'X-Goog-FieldMask':'routes.distanceMeters,routes.duration'},method='POST')
        with urllib.request.urlopen(r,timeout=15) as f:route=json.load(f)['routes'][0]
        return {'km':route['distanceMeters']/1000,'duracao':route.get('duration'),'fonte':'Google Routes API — automóvel; validar restrições para caminhão.'}
    except Exception:raise HTTPException(503,'Não foi possível obter distância oficial. Informe manualmente.')
@app.get('/api/antt')
def antt(req:Request):
    user(req);return {'status':'indisponivel','fonte':'https://calculadorafrete.antt.gov.br/','metodologia':'https://www.gov.br/antt/pt-br/assuntos/cargas/politica-nacional-de-pisos-minimos-de-frete/como-calcular','message':'Não há integração validada com coeficientes oficiais vigentes. Consulte a calculadora oficial.'}
@app.get('/api/export')
def export(req:Request,format:str='csv'):
    data=records(user(req)['id'],'historico');fields=['data','cliente','origem','destino','veiculo','produto','status','frete','custo','lucro','margem','km'];rows=[]
    def safe(v):
        if isinstance(v,str) and v.startswith(('=','+','-','@','\t','\r')):return "'"+v
        return v
    for r in data:
        a=r.get('entrada',{});v=r.get('resultado',{});rows.append([datetime.datetime.fromtimestamp(r['created']).isoformat(timespec='minutes'),r.get('cliente',''),a.get('origem',''),a.get('destino',''),r.get('veiculo',''),a.get('produto',''),r.get('status',''),v.get('receita_bruta',v.get('frete_total','')),v.get('custo_total',''),v.get('lucro',''),v.get('margem_real',''),v.get('km_total','')])
    if format=='xlsx':
        from openpyxl import Workbook
        w=Workbook();s=w.active;s.title='Histórico';s.append(fields)
        for row in rows:s.append([safe(v) for v in row])
        s.freeze_panes='A2';buf=io.BytesIO();w.save(buf);return Response(buf.getvalue(),media_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',headers={'Content-Disposition':'attachment; filename=frete-certo.xlsx'})
    if format=='pdf':
        from reportlab.platypus import SimpleDocTemplate,Table,Paragraph,Spacer
        from reportlab.lib.styles import getSampleStyleSheet
        from reportlab.lib.pagesizes import A4,landscape
        from xml.sax.saxutils import escape
        buf=io.BytesIO();style=getSampleStyleSheet();doc=SimpleDocTemplate(buf,pagesize=landscape(A4));items=[Paragraph('FRETE CERTO | Histórico',style['Title']),Spacer(1,12)];selected=[0,1,2,3,6,7,8,9,11];table=[[fields[i] for i in selected]]+[[Paragraph(escape(str(row[i] or '')),style['Normal']) for i in selected] for row in rows];items.append(Table(table,repeatRows=1,colWidths=[90,90,100,100,65,65,65,65,55]));doc.build(items);return Response(buf.getvalue(),media_type='application/pdf',headers={'Content-Disposition':'attachment; filename=frete-certo.pdf'})
    buf=io.StringIO();w=csv.writer(buf,delimiter=';');w.writerow(fields);w.writerows([[safe(v) for v in row] for row in rows]);return Response('\ufeff'+buf.getvalue(),media_type='text/csv',headers={'Content-Disposition':'attachment; filename=frete-certo.csv'})
app.mount('/static',StaticFiles(directory=ROOT/'static'),name='static')
@app.get('/sw.js')
def sw():return FileResponse(ROOT/'static/sw.js',media_type='application/javascript',headers={'Service-Worker-Allowed':'/'})
