"""Small allow-listed dashboard. No remote access to the admin API or database."""
import csv, hashlib, hmac, io, ipaddress, json, re, secrets, sqlite3, ssl, threading, time, socket
from contextlib import closing
from datetime import date, datetime, timedelta, timezone
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from urllib.request import build_opener, ProxyHandler
from .belt_daily import review_path

SETTINGS = Path('config/lan.json')
PAGE = Path(__file__).parent/'web'/'operations.html'
PORT = 8818
delivery_lock = threading.Lock()


def _parse_expected_bags(raw):
    if raw is None or raw == '':
        return None
    if isinstance(raw, dict):
        vals = [int(v) for v in raw.values() if str(v).strip().isdigit()]
        return sum(vals) if vals else None
    text = str(raw).strip()
    if not text:
        return None
    if text.isdigit():
        val = int(text)
        if val < 0:
            raise ValueError('Expected bags cannot be negative.')
        return val
    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict):
            return sum(int(v) for v in parsed.values())
        if isinstance(parsed, (int, float)):
            return max(0, int(parsed))
    except (ValueError, TypeError):
        pass
    raise ValueError('Expected bags must be a whole number.')


def delivery_name(slot, name):
    value = ' '.join(name.split()) if isinstance(name, str) else ''
    if not value or len(value)>80:
        raise ValueError('Enter a delivery name of 1 to 80 characters.')
    if re.fullmatch(re.escape(slot)+r'-[0-9]{8}',value):
        raise ValueError('This name is reserved for automatic daily counts.')
    return value


def rename_delivery(state, slot, record_id, old, name):
    config = state['config']
    with delivery_lock:
        camera = config.camera(slot)
        if not camera or camera.purpose!='conveyor_counting' or type(record_id) is not int:
            raise ValueError('Select a conveyor delivery and try again.')
        new = delivery_name(slot, name)
        key = f'belt.{slot}.delivery'
        if config.setting(f'belt.{slot}.session') and config.setting(key)==old:
            raise ValueError('Finish the Stock2Track session before renaming.')
        db = Path(state['runner'].belt_db)
        if not db.is_file():
            raise ValueError('Delivery history is unavailable.')
        with closing(sqlite3.connect(db, timeout=5)) as con:
            con.execute('ATTACH DATABASE ? AS cfg',(str(config.path.resolve()),))
            with con:
                con.execute('BEGIN IMMEDIATE')
                row = con.execute('SELECT started FROM deliveries WHERE id=? AND camera_id=? AND ref=?',
                                  (record_id,slot,old)).fetchone()
                if not row or old==slot+'-'+row[0][:10].replace('-',''):
                    raise ValueError('Delivery changed. Refresh history and try again.')
                if con.execute('SELECT 1 FROM deliveries WHERE camera_id=? AND ref=? COLLATE NOCASE AND id<>?',
                               (slot,new,record_id)).fetchone():
                    raise ValueError('This camera already has a delivery with that name.')
                con.execute('UPDATE deliveries SET ref=? WHERE id=?',(new,record_id))
                con.execute('UPDATE cfg.settings SET value=?,updated=? WHERE key=? AND value=?',
                            (new,datetime.now().isoformat(timespec='seconds'),key,old))
        return {'ok':True,'ref':new,'id':record_id}


def delivery_action(state, slot, action, expected='', name='', expected_bags=None):
    config, runner = state['config'], state['runner']
    with delivery_lock:
        cam = config.camera(slot)
        if not cam or not cam.enabled or cam.purpose!='conveyor_counting':
            raise ValueError('Choose an enabled conveyor camera.')
        if (getattr(cam,'ai_config',None) or {}).get('motion',{}).get('mode')=='bright_belt':
            raise ValueError('Apply the IMOU sack preset first.')
        prefix = f'belt.{slot}.'
        ref = config.setting(prefix+'delivery').strip()
        if config.setting(prefix+'session'):
            raise ValueError('Finish the Stock2Track session first.')
        if action=='begin':
            if ref and name:
                raise ValueError('This camera already has a running delivery. Finish it before starting another.')
            if not ref:
                custom = ' '.join(str(name or '').split())[:80]
                base_ref = custom or (datetime.now().strftime('D-%Y%m%d-%H%M%S-')+secrets.token_hex(2).upper())
                if expected_bags not in (None,'') and not str(expected_bags).strip().isdigit():
                    raise ValueError('Expected bags must be a non-negative whole number.')
                exp_int = _parse_expected_bags(expected_bags)
                exp_json = json.dumps({'bags': exp_int}) if exp_int is not None else None
                exp_str = str(exp_int) if exp_int is not None else ''
                ref = base_ref
                db = Path(runner.belt_db)
                if db.exists():
                    with closing(sqlite3.connect(db,timeout=5)) as con:
                        if con.execute("SELECT 1 FROM sqlite_master WHERE name='deliveries'").fetchone():
                            existing = con.execute("SELECT 1 FROM deliveries WHERE camera_id=? AND ref=?", (slot, ref)).fetchone()
                            if existing is not None:
                                ref = f"{base_ref} ({datetime.now():%H%M%S}-{secrets.token_hex(2)})"
                            con.execute("INSERT INTO deliveries(ref,camera_id,started,expected) VALUES(?,?,?,?)",
                                        (ref,slot,datetime.now().astimezone().isoformat(timespec='seconds'),exp_json))
                            con.commit()
                config.save_settings({prefix+'delivery':ref, prefix+'expected':exp_str})
            if not runner.status(slot).get('running'):
                result = runner.start(slot, cam.role, cam.body_reid)
                if not result.get('started') and not result.get('already'):
                    raise ValueError('Delivery saved. Waiting for camera startup. Check the camera in Settings.')
        elif action=='finish':
            if not ref or expected!=ref:
                raise ValueError('Delivery changed. Refresh to see the current delivery.')
            db = Path(runner.belt_db)
            if db.exists():
                with closing(sqlite3.connect(db,timeout=5)) as con:
                    if con.execute("SELECT 1 FROM sqlite_master WHERE name='deliveries'").fetchone():
                        con.execute("UPDATE deliveries SET ended=? WHERE camera_id=? AND ref=? AND ended IS NULL",
                                    (datetime.now().astimezone().isoformat(timespec='seconds'),slot,ref))
                        con.commit()
            config.save_settings({prefix+'delivery':'',prefix+'expected':''})
        else:
            raise ValueError('Unknown action.')
        return {'ok':True,'ref':ref}


def runs(db, slot, day, current):
    if not db.exists(): return []
    with closing(sqlite3.connect(db.as_uri()+'?mode=ro',uri=True,timeout=3)) as conn:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if not {'items','deliveries'} <= tables: return []
        if 'delivery_id' not in {r[1] for r in conn.execute('PRAGMA table_info(items)')}: return []
        rows = conn.execute("""
            SELECT d.id,d.ref,d.started,d.ended,d.expected,
                COALESCE(SUM(lower(i.direction)='in'),0), COALESCE(SUM(lower(i.direction)='out'),0)
            FROM deliveries d LEFT JOIN items i ON i.delivery_id=d.id
            WHERE d.camera_id=? AND (substr(d.started,1,10)=? OR d.ref=? OR
                (substr(d.started,1,10)<? AND substr(d.ended,1,10)>=?))
            GROUP BY d.id ORDER BY d.id DESC""",(slot,day,current,day,day))
        out = []
        for record_id,r,s,e,exp_raw,a,b in rows:
            if not s:
                continue
            try:
                exp_val = _parse_expected_bags(exp_raw)
            except ValueError:
                exp_val = None
            out.append(dict(id=record_id,ref=r,started=s,ended=e,expected=exp_val,received=a,returned=b,net=a-b,
                            daily=r==slot+'-'+s[:10].replace('-','')))
        return out


def telemetry(status):
    if not status.get('running') or not status.get('stream_port'): return {}
    try:
        url=f"http://127.0.0.1:{int(status['stream_port'])}/counts"
        with build_opener(ProxyHandler({})).open(url,timeout=.8) as response:
            return json.load(response)
    except (ValueError,OSError): return {}


def report(db, slot, period, end):
    if period not in ('day','week','month'):
        raise ValueError()
    start = {'day':end, 'week':end-timedelta(days=end.weekday()), 'month':end.replace(day=1)}[period]
    rows = {}
    if db.is_file():
        with closing(sqlite3.connect(db.as_uri()+'?mode=ro', uri=True, timeout=3)) as conn:
            if conn.execute("SELECT 1 FROM sqlite_master WHERE name='items'").fetchone():
                for day, a, b in conn.execute("""
                    SELECT substr(ts,1,10),sum(lower(direction)='in'),sum(lower(direction)='out')
                    FROM items WHERE camera_id=? AND ts>=? AND ts<? GROUP BY 1""",
                    (slot,start.isoformat(),(end+timedelta(days=1)).isoformat())):
                    rows[day] = a,b
    return [[d,*rows.get(d,(0,0))] for d in
            ((start+timedelta(days=i)).isoformat() for i in range((end-start).days+1))]


def stop_video(job_id):
    from .video_delivery_processor import VideoDeliveryProcessor
    if not isinstance(job_id, str) or not job_id:
        raise ValueError("Select an active video first.")
    return VideoDeliveryProcessor.instance().request_stop(job_id)


def content(state, route, one, role):
    runner = state['runner']
    cameras = {c.slot:c for c in state['config'].cameras()
               if c.purpose=='conveyor_counting' or (not c.purpose and c.role=='belt')}
    slot = one('slot') or next(iter(cameras),'')
    if slot and slot not in cameras:
        raise ValueError()
    db = Path(runner.belt_db).resolve()
    status = runner.status(slot) if slot else {}
    if route=='/photo':
        port = status.get('stream_port')
        if not port or not status.get('running'):
            raise ValueError()
        with build_opener(ProxyHandler({})).open(f'http://127.0.0.1:{int(port)}/shot.jpg',timeout=3) as f:
            data = f.read(5000000)
            if not data.startswith(b'\xff\xd8'):
                raise ValueError()
            return data,'image/jpeg'
    if route not in ('/summary','/export'):
        raise ValueError()
    today = date.today()
    end = date.fromisoformat(one('date')) if one('date') else today
    rows = report(db,slot,one('period') or 'day',end) if slot else []
    ref = (state['config'].setting(f'belt.{slot}.delivery') or '').strip() if slot else ''
    batches = runs(db,slot,end.isoformat(),ref) if slot else []
    if route=='/export':
        if role not in ('manager','admin'):
            raise PermissionError()
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerows([['Date','IN','OUT','Net'],*[[d,a,b,a-b] for d,a,b in rows]])
        writer.writerow([])
        writer.writerow(['Delivery','Started','Ended','Expected','IN','OUT','Net'])
        for b in batches:
            label = b['ref']
            if label.lstrip().startswith(('=','+','-','@')): label="'"+label
            writer.writerow([label,b['started'],b['ended'],b['expected'] if b['expected'] is not None else '',b['received'],b['returned'],b['net']])
        return buf.getvalue().encode(),'text/csv'
    try:
        alerts = json.loads(review_path(db,slot).read_text())[:8]
    except (OSError, ValueError):
        alerts = []
    live = telemetry(status)
    age = live.get('frame_age')
    active_exp = None
    if slot and ref:
        try:
            active_exp = _parse_expected_bags(state['config'].setting(f'belt.{slot}.expected'))
        except ValueError:
            active_exp = None
    if active_exp is None and ref:
        active_batch = next((b for b in batches if b['ref'] == ref), None)
        if active_batch:
            active_exp = active_batch.get('expected')
    lan_ops_urls = []
    try:
        from .site_api import local_lan_ips
        bport = int(state.get('bind_port') or 8817)
        lan_ops_urls = [f"http://{ip}:{bport}/operations" for ip in local_lan_ips()]
    except Exception:
        pass
    from .video_delivery_processor import VideoDeliveryProcessor
    proc = VideoDeliveryProcessor._instance
    videos = proc.active_videos() if proc and role in ('admin','manager') else []
    return json.dumps(dict(role=role, videos=videos, cameras={k:c.label for k,c in cameras.items()},
                           deliveries=batches, current=ref, expected=active_exp, fps=live.get('det_fps',0),
                           online=age is not None and age<10, counting=live.get('delivery_ref')==ref,
                           slot=slot, running=bool(status.get('running')), rows=rows, alerts=alerts,
                           today=today.isoformat(), named=bool(ref), lan_urls=lan_ops_urls,
                           today_counts=(rows[-1][1:] if rows and end==today else
                                         report(db,slot,'day',today)[0][1:] if slot else [0,0])
                           )).encode(),'application/json'


def derive(password,salt):
    return hashlib.pbkdf2_hmac('sha256',password.encode(),bytes.fromhex(salt),600000).hex()


def setup():
    from getpass import getpass
    cfg = json.loads(SETTINGS.read_text()) if SETTINGS.exists() else {'users':{}}
    print('LAN dashboard setup. Restart the application after changes.')
    action = input('Add/update account [A], remove account [R], disable LAN [D]: ').strip().lower()
    if action=='d':
        SETTINGS.unlink(missing_ok=True)
        return
    if action not in ('a','r'):
        return
    user = input('Account name: ').strip().lower()
    if not re.fullmatch('[a-z0-9_-]{1,40}',user):
        raise ValueError('Use letters, numbers, _ or -')
    if action=='r':
        cfg['users'].pop(user,None)
    else:
        address = ipaddress.IPv4Address(input('Private IPv4 address of this laptop: ').strip())
        if not any(address in ipaddress.ip_network(n) for n in ('10.0.0.0/8','172.16.0.0/12','192.168.0.0/16')):
            raise ValueError('Use a private LAN address')
        role = input('Role (viewer or manager): ').strip().lower()
        if role not in ('viewer','manager'):
            raise ValueError('Unknown role')
        pwd = getpass('New dashboard password (15+ characters): ')
        if not 15<=len(pwd)<=128 or pwd!=getpass('Repeat password: '):
            raise ValueError('Check password length and confirmation')
        salt = secrets.token_hex(16)
        cfg['users'][user] = dict(role=role,salt=salt,digest=derive(pwd,salt))
        if cfg.get('hostname')!=socket.gethostname().lower() or cfg.get('address')!=str(address) or not Path('config/monitor.pem').exists() or input('Renew certificate? [y/N] ').lower()=='y':
            certificate(address)
        cfg['address']=str(address)
        cfg['hostname']=socket.gethostname().lower()
        print(f"https://{cfg['hostname']}:{PORT}/")
        print(f'https://{address}:{PORT}/')
        print('Confirm certificate SHA-256 on each viewer before signing in:',
              hashlib.sha256(Path('config/monitor.cer').read_bytes()).hexdigest())
    tmp = SETTINGS.with_suffix('.tmp')
    tmp.write_text(json.dumps(cfg))
    tmp.replace(SETTINGS)


def certificate(ip):
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization as ser
    from cryptography.hazmat.primitives.asymmetric import ec
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME,str(ip))])
    now = datetime.now(timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now-timedelta(minutes=5))
            .not_valid_after(now+timedelta(days=365)).add_extension(x509.SubjectAlternativeName([
                x509.IPAddress(ip),x509.DNSName(socket.gethostname().lower())]),False)
            .add_extension(x509.BasicConstraints(ca=False,path_length=None),True).sign(key,hashes.SHA256()))
    Path('config/monitor.cer').write_bytes(cert.public_bytes(ser.Encoding.DER))
    Path('config/monitor.pem').write_bytes(cert.public_bytes(ser.Encoding.PEM)+
        key.private_bytes(ser.Encoding.PEM,ser.PrivateFormat.PKCS8,ser.NoEncryption()))


def listener(state, cfg, port=PORT):
    sessions, attempts = {}, {}
    lock = threading.Lock()
    host = cfg['address']
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.minimum_version=ssl.TLSVersion.TLSv1_2
    tls.load_cert_chain('config/monitor.pem')

    class Server(ThreadingHTTPServer):
        def get_request(self):
            sock,peer=super().get_request()
            sock.settimeout(8)
            return tls.wrap_socket(sock,server_side=True,do_handshake_on_connect=False),peer

    class Handler(BaseHTTPRequestHandler):
        def log_message(self,*args): pass

        def send(self,status,data=b'',kind='text/plain',cookie=None):
            self.send_response(status)
            self.send_header('Content-Type',kind)
            self.send_header('Content-Length',str(len(data)))
            self.send_header('Cache-Control','no-store')
            self.send_header('X-Content-Type-Options','nosniff')
            self.send_header('Content-Security-Policy',"default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'")
            if kind=='text/csv':
                self.send_header('Content-Disposition','attachment; filename=counts.csv')
            if cookie is not None:
                self.send_header('Set-Cookie',f'__Host-monitor={cookie}; Path=/; HttpOnly; Secure; SameSite=Strict')
            self.end_headers()
            self.wfile.write(data)

        def handle_request(self):
            authority=self.headers.get('Host','').lower()
            if authority not in {f'{name}:{self.server.server_port}' for name in (host,cfg.get('hostname')) if name}:
                return self.send(403)
            u=urlsplit(self.path)
            post=self.command=='POST'
            if post and (self.headers.get('X-Operations')!='1' or
                         self.headers.get('Origin')!=f'https://{authority}'):
                return self.send(403)
            if not post and u.path=='/':
                return self.send(200,PAGE.read_bytes(),'text/html; charset=utf-8')
            now=time.monotonic()
            if post and u.path=='/login':
                size=int(self.headers.get('Content-Length','0'))
                if not 0<size<=2048:
                    return self.send(400)
                body=json.loads(self.rfile.read(size))
                ip=self.client_address[0]
                with lock:
                    for k in list(attempts):
                        if attempts[k][1]<=now: del attempts[k]
                    n,expiry=attempts.get(ip,(0,now+60))
                    if n>=6 or len(attempts)>500:
                        return self.send(429)
                    attempts[ip]=(n+1,expiry)
                user=cfg['users'].get(str(body['user']).lower())
                actual=derive(str(body['password']),user['salt'] if user else '00'*16)
                if not user or not hmac.compare_digest(actual,user['digest']):
                    return self.send(401)
                token=secrets.token_urlsafe(32)
                with lock:
                    attempts.pop(ip,None)
                    for k in list(sessions):
                        if sessions[k][1]<=now: del sessions[k]
                    if len(sessions)>=128: return self.send(429)
                    sessions[token]=(user['role'],now+28800)
                return self.send(200,cookie=token)
            cookies=SimpleCookie(self.headers.get('Cookie',''))
            token=cookies['__Host-monitor'].value if '__Host-monitor' in cookies else ''
            with lock:
                role,expiry=sessions.get(token,(None,0))
                if now>=expiry: return self.send(401)
                if post and u.path=='/logout':
                    sessions.pop(token,None)
                    return self.send(200,cookie='')
            q=parse_qs(u.query)
            one=lambda k:(q.get(k) or [''])[0]
            if post:
                if role=='manager' and u.path in ('/begin','/finish','/rename','/stop-video'):
                    body_data = {}
                    clen = int(self.headers.get('Content-Length') or '0')
                    if 0 < clen <= 4096:
                        try:
                            body_data = json.loads(self.rfile.read(clen))
                        except (ValueError, UnicodeDecodeError):
                            body_data = {}
                    slot_val = body_data.get('slot') or one('slot')
                    ref_val = body_data.get('ref') if 'ref' in body_data else one('ref')
                    try:
                        if u.path == '/stop-video':
                            result = stop_video(body_data.get('job_id'))
                        elif u.path == '/rename':
                            result = rename_delivery(state, slot_val, body_data.get('id'), ref_val, body_data.get('name'))
                        elif u.path == '/begin':
                            result = delivery_action(
                                state, slot_val, 'begin',
                                name=delivery_name(slot_val, body_data.get('name') or ref_val or one('name')),
                                expected_bags=body_data.get('expected_bags', body_data.get('expected', one('expected'))),
                            )
                        else:
                            result = delivery_action(state, slot_val, 'finish', ref_val or '')
                    except ValueError as exc:
                        return self.send(409,str(exc).encode())
                    return self.send(200,json.dumps(result).encode(),'application/json')
                if role!='manager' or u.path not in ('/start','/stop'):
                    return self.send(403)
                cam=state['config'].camera(one('slot'))
                if not cam or not cam.enabled or cam.purpose!='conveyor_counting':
                    return self.send(403)
                runner=state['runner']
                if u.path=='/start': runner.start(cam.slot,cam.role)
                else: runner.stop(cam.slot)
                return self.send(200)
            self.send(200,*content(state,u.path,one,role))

        def do_GET(self):
            try: self.handle_request()
            except PermissionError: self.send(403)
            except (KeyError,ValueError,TypeError): self.send(400)
            except Exception: self.send(503)
        do_POST=do_GET

    return Server((host,port),Handler)


def lan_target(cfg):
    # Follow DHCP changes on the configured private subnet only. An ambiguous
    # choice should wait for the configured address instead of exposing all NICs.
    if cfg.get('hostname') != socket.gethostname().lower():
        return cfg
    subnet = ipaddress.ip_network(cfg['address']+'/24',strict=False)
    try:
        interfaces=socket.getaddrinfo(cfg['hostname'],None,socket.AF_INET)
    except OSError:
        return cfg
    addresses = {x[4][0] for x in interfaces
                 if ipaddress.ip_address(x[4][0]) in subnet}
    if len(addresses)==1 and cfg['address'] not in addresses:
        return dict(cfg,address=next(iter(addresses)))
    return cfg


def launch(state, stop):
    if not SETTINGS.exists():
        return
    def run():
        while not stop.is_set():
            try:
                cfg=json.loads(SETTINGS.read_text())
                if not cfg['users']: return
                target=lan_target(cfg)
                with listener(state,target) as server:
                    print(f"Operations at https://{target.get('hostname') or target['address']}:{PORT}/")
                    server.timeout=1
                    check=time.monotonic()+20
                    while not stop.is_set():
                        server.handle_request()
                        if time.monotonic()>=check:
                            if not SETTINGS.exists() or lan_target(cfg)!=target: break
                            check=time.monotonic()+20
            except Exception as exc:
                print('LAN dashboard unavailable, retrying in 30 seconds:',exc)
                stop.wait(30)
    threading.Thread(target=run,daemon=True).start()
