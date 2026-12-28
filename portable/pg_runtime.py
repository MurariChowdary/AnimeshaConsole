"""Deployment-local PostgreSQL. Never discover or operate a Windows service."""
import os, json, socket, secrets, subprocess, time, tempfile, sys, re
from pathlib import Path
from contextlib import contextmanager
import psycopg
from psycopg import sql
from psycopg_pool import ConnectionPool

HOME = Path(os.environ.get('SANGAM_HOME',Path.cwd())).resolve()
ROOT = Path(os.environ.get('SANGAM_STATE',Path(os.environ['LOCALAPPDATA'])/'AnimeshaEdge'/'Sangam')).resolve()
BIN = Path(os.environ.get('SANGAM_PGBIN', HOME/'postgresql'/'bin'))
CONFIG = ROOT/'config'/'database.json'
PGDATA = ROOT/'pgdata'
_pool = None

def prepare():
    ROOT.mkdir(parents=True,exist_ok=True)
    if not (ROOT/'config').exists():
        sid = re.search(r'S-1-\d+(?:-\d+)+',subprocess.check_output(['whoami','/user','/fo','csv','/nh']).decode(errors='replace'))[0]
        subprocess.run(['icacls',str(ROOT),'/inheritance:r','/grant:r',f'*{sid}:(OI)(CI)F','*S-1-5-18:(OI)(CI)F'],check=True,stdout=subprocess.DEVNULL)
    for name in ('data','logs','backups','spool','known_faces','config'):
        (ROOT/name).mkdir(exist_ok=True)

def config():
    return json.loads(CONFIG.read_text(encoding='utf-8-sig'))

def connection(admin=False,dbname=None):
    cfg=config()
    return dict(host=cfg['host'],port=cfg['port'],dbname=dbname or cfg['dbname'],
        user=cfg['admin'] if admin else cfg['user'],
        password=cfg['admin_password'] if admin else cfg['password'],
        sslmode=cfg.get('sslmode','disable'),connect_timeout=5,
        **({'sslrootcert':cfg['sslrootcert']} if cfg.get('sslrootcert') else {}))

def pool():
    global _pool
    if _pool is None:
        _pool=ConnectionPool(kwargs=connection(),min_size=1,max_size=4,
            timeout=5,check=ConnectionPool.check_connection,open=True)
    return _pool

def close():
    global _pool
    if _pool is not None:
        _pool.close()
        _pool=None

def command(tool,*args,auth=None):
    env=os.environ.copy()
    env['PATH']=str(BIN)+os.pathsep+os.environ['SystemRoot']+r'\System32'
    for k in list(env):
        if k.startswith('PG'): env.pop(k)
    if auth:
        for key,value in auth.items():
            env['PG'+('DATABASE' if key=='dbname' else key.upper())]=str(value)
    subprocess.run([str(BIN/(tool+'.exe')),*map(str,args)],env=env,check=True,cwd=BIN,timeout=1800)

def initial_port(root):
    # Keep the standard profile's port available even when a test starts first.
    default_root = Path(os.environ['LOCALAPPDATA'], 'AnimeshaEdge', 'Sangam').resolve()
    preferred = 5544 if root.resolve() == default_root else 0
    with socket.socket() as probe:
        try:
            probe.bind(('127.0.0.1', preferred))
        except OSError:
            if not preferred:
                raise
            probe.bind(('127.0.0.1', 0))
        return probe.getsockname()[1]

def initialize():
    if not CONFIG.exists():
        if PGDATA.exists() or (ROOT/'config'/'initialized').exists() or any((ROOT/'data').glob('*.db')) or any((ROOT/'spool').iterdir()):
            raise RuntimeError('Existing state without credentials. Recover database.json before continuing.')
        port=initial_port(ROOT)
        cfg=dict(mode='portable',host='127.0.0.1',port=port,dbname='sangam_db',admin='sangam_admin',
                 user='sangam_app',password=secrets.token_urlsafe(36),admin_password=secrets.token_urlsafe(36))
        tmp=CONFIG.with_suffix('.new')
        tmp.write_text(json.dumps(cfg,indent=2))
        tmp.rename(CONFIG)
    cfg=config()
    if cfg['mode']=='external':
        if cfg.get('sslmode')!='verify-full':
            raise ValueError('External PostgreSQL requires sslmode verify-full')
        return False
    if cfg['mode']!='portable' or cfg['host']!='127.0.0.1':
        raise ValueError('Invalid portable database settings')
    if not PGDATA.exists():
        if (ROOT/'config'/'initialized').exists():
            raise RuntimeError('Existing PostgreSQL cluster missing. Restore a backup.')
        stage=ROOT/'cluster-initializing'
        if stage.exists():
            # Only an incomplete first init can reach here. Keep it for diagnostics.
            stage.rename(ROOT/('interrupted-init-'+secrets.token_hex(6)))
        with tempfile.TemporaryDirectory(dir=ROOT) as folder:
            pw=Path(folder)/'secret'
            pw.write_text(cfg['admin_password']+'\n',encoding='ascii')
            command('initdb','-D',stage,'-U',cfg['admin'],'--auth=scram-sha-256','--encoding=UTF8',
                    '--locale=C','--pwfile',pw,'--no-instructions')
        with (stage/'postgresql.conf').open('a') as f:
            f.write("\nlisten_addresses = '127.0.0.1'\npassword_encryption = 'scram-sha-256'\nport = %d\n"%cfg['port'])
        stage.rename(PGDATA)
    if (PGDATA/'PG_VERSION').read_text().strip()!='18':
        raise RuntimeError('PostgreSQL major version mismatch. Migrate with dump and restore.')
    (ROOT/'config'/'initialized').touch()
    if (PGDATA/'postmaster.pid').exists():
        # A power cut can leave a stale PID file. Never delete it ourselves.
        # Only reuse a verified live cluster. Otherwise let pg_ctl/postgres
        # arbitrate its lock and perform normal WAL recovery on a free port.
        if verified_local_server():
            print('Recovered the running portable PostgreSQL instance.')
            return True
    with socket.socket() as probe:
        try: probe.bind(('127.0.0.1',cfg['port']))
        except OSError as exc: raise RuntimeError(f"PostgreSQL port {cfg['port']} busy. Check database.json") from exc
    command('pg_ctl','-D',PGDATA,'-l',ROOT/'logs'/'postgres.log','-w','-t','90','start')
    return True

def verified_local_server():
    if not CONFIG.exists() or not (PGDATA/'postmaster.pid').exists():
        return False
    cfg=config()
    if cfg.get('mode')!='portable' or cfg.get('host')!='127.0.0.1':
        return False
    for attempt in range(10):
        try:
            with psycopg.connect(**connection(True,'postgres')) as c:
                if Path(c.execute('SHOW data_directory').fetchone()[0]).resolve()!=PGDATA:
                    raise RuntimeError('Unexpected PostgreSQL cluster')
            return True
        except psycopg.OperationalError:
            with socket.socket() as probe:
                if probe.connect_ex(('127.0.0.1',cfg['port'])):
                    return False
            if attempt==9: raise
            time.sleep(1)

def provision():
    import upgrade
    cfg=config()
    role=sql.Identifier(cfg['user'])
    db=sql.Identifier(cfg['dbname'])
    if cfg['mode']=='portable':
        with psycopg.connect(**connection(True,'postgres'),autocommit=True) as c:
            if Path(c.execute('SHOW data_directory').fetchone()[0]).resolve()!=PGDATA:
                raise RuntimeError('Unexpected PostgreSQL instance. Startup cancelled.')
            exists=c.execute('SELECT 1 FROM pg_database WHERE datname=%s',(cfg['dbname'],)).fetchone()
            if not exists and ((ROOT/'config'/'database.ready').exists() or any((ROOT/'data').glob('*.db'))):
                raise RuntimeError('Existing Sangam database is missing. Refusing to create an empty replacement.')
            if not c.execute('SELECT 1 FROM pg_roles WHERE rolname=%s',(cfg['user'],)).fetchone():
                c.execute(sql.SQL('CREATE ROLE {} LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE PASSWORD {}').format(role,sql.Literal(cfg['password'])))
            if not exists:
                c.execute(sql.SQL('CREATE DATABASE {}').format(db))
    with psycopg.connect(**connection()) as check:
        if check.execute('SHOW is_superuser').fetchone()[0]!='off':
            raise RuntimeError('Use a non-superuser application role')
    with psycopg.connect(**connection(True)) as c:
        upgrade.apply(c,role)
    (ROOT/'config'/'database.ready').touch()
    with pool().connection() as c:
        if c.execute('SHOW is_superuser').fetchone()[0]!='off':
            raise RuntimeError('Use a non-superuser application role')
        c.execute('SELECT version FROM sangam_versions WHERE version=1').fetchone()
        print('Authenticated PostgreSQL:',cfg['dbname'],'port',cfg['port'])

@contextmanager
def server():
    owned=initialize()
    try:
        provision()
        yield
    finally:
        close()
        if owned: command('pg_ctl','-D',PGDATA,'-m','fast','-w','stop')

def backup():
    path=ROOT/'backups'/time.strftime('sangam-%Y%m%d-%H%M%S.dump')
    if path.exists(): raise FileExistsError(path)
    tmp=path.with_suffix('.partial')
    # JPEG evidence is already compressed. Avoid recompressing it on the edge CPU.
    command('pg_dump','-Fc','-Z','0','-f',tmp,auth=connection(True))
    tmp.rename(path)
    print('Backup:',path)
    return path

def restore(path):
    if not path.is_file(): raise FileNotFoundError(path)
    name='sangam_recovery_'+secrets.token_hex(5)
    with psycopg.connect(**connection(True,'postgres'),autocommit=True) as c:
        c.execute(sql.SQL('CREATE DATABASE {}').format(sql.Identifier(name)))
    command('pg_restore','--exit-on-error','--single-transaction','--no-owner','-d',name,path,auth=connection(True,name))
    with psycopg.connect(**connection(True,name)) as c:
        c.execute('SELECT * FROM sangam_versions')
        result=c.execute("SELECT count(*),count(*) FILTER (WHERE sha256<>encode(sha256(content),'hex')) FROM evidence").fetchone()
        if result[1]: raise ValueError('Evidence checksum mismatch')
        print('Restored into separate database',name,'verified images:',result[0])
    return name

