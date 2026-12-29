"""PostgreSQL durable records plus a single-site SQLite working set.

SQLite triggers enqueue changed row IDs in the same transaction as each event.
A generation token prevents acknowledging newer changes after a slow commit.
PostgreSQL tables retain application column names, primary keys and binary fields.
"""
from pathlib import Path
import json, re, sqlite3, logging, threading, time, os
from contextlib import closing
from psycopg.types.json import Jsonb
import psycopg
from pg_runtime import pool, ROOT, config, connection
from src import evidence

def quote(s):
    if not re.fullmatch(r'[A-Za-z_][A-Za-z_0-9]{0,59}',s):
        raise ValueError('Unexpected identifier: '+s)
    return '"'+s+'"'

def tables(db):
    return [r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' AND name NOT LIKE '_pg_%' ORDER BY name")]

def info(db,t):
    return db.execute('PRAGMA table_info('+quote(t)+')').fetchall()

def schema(db):
    return [list(r) for r in db.execute("""SELECT type,name,sql FROM sqlite_master
        WHERE type IN ('table','index') AND sql IS NOT NULL AND name NOT LIKE 'sqlite_%'
        AND name NOT LIKE '_pg_%' ORDER BY type DESC,name""")]

def relation(source,t):
    return quote('edge_'+source)+'.'+quote(t)

def register(db,source,ddl):
    # DDL is performed using provisioning credentials only on schema changes.
    with psycopg.connect(**connection(True)) as c:
        ns=quote('edge_'+source)
        role=quote(config()['user'])
        c.execute('CREATE SCHEMA IF NOT EXISTS '+ns)
        c.execute(f'GRANT USAGE ON SCHEMA {ns} TO {role}')
        for t in tables(db):
            rel=relation(source,t)
            fields=[]
            pk=[]
            for _,col,typ,required,default,order in info(db,t):
                kind=typ.upper()
                pgtype='bytea' if 'BLOB' in kind else 'bigint' if 'INT' in kind else 'double precision' if kind in ('FLOAT','REAL','DOUBLE') else 'text'
                fields.append(quote(col)+' '+pgtype+(' NOT NULL' if required else ''))
                if order: pk.append((order,quote(col)))
            key=','.join(x[1] for x in sorted(pk)) or '"_edge_row"'
            c.execute(f'CREATE TABLE IF NOT EXISTS {rel} ("_edge_row" bigint UNIQUE NOT NULL,'+','.join(fields)+',PRIMARY KEY('+key+'))')
            for field in fields:
                c.execute(f'ALTER TABLE {rel} ADD COLUMN IF NOT EXISTS '+field.split(' NOT NULL')[0])
            cols={r[1] for r in info(db,t)}
            for name in ('delivery_id','camera_id','group_id','event_uuid','ts','snapshot_path'):
                if name in cols: c.execute(f'CREATE INDEX IF NOT EXISTS {quote(t+"_"+name)} ON {rel} ({quote(name)})')
        c.execute(f'GRANT SELECT,INSERT,UPDATE,DELETE ON ALL TABLES IN SCHEMA {ns} TO {role}')
        c.execute("""INSERT INTO cache_schema(source,ddl) VALUES(%s,%s)
            ON CONFLICT(source) DO UPDATE SET ddl=excluded.ddl,changed_at=now()""",(source,Jsonb(ddl)))

def links(source,t,rid,row):
    for name in ('image','snapshot_path','crop_path','sample','image_path','evidence_path','annotated_path','snapshot','crop'):
        path=evidence.key(row.get(name) or '')
        if path:
            yield (source,t,rid,name,path,row.get('camera_id') or row.get('camera_slot'),row.get('ts') or row.get('created_at') or row.get('created'))

def normalized(t,fields,rows):
    # Legacy NumPy float32 bindings landed in SQLite REAL columns as four bytes.
    if t!='benchmark_crossing_events': return rows
    import struct
    return [tuple(struct.unpack('<f',v)[0] if k.startswith('bbox_') and isinstance(v,bytes) and len(v)==4 else v
                  for k,v in zip(['rowid']+fields,row)) for row in rows]

def send(c,source,t,fields,rows):
    if not rows: return
    cols=['_edge_row']+fields
    names=','.join(map(quote,cols))
    update=','.join(f'{quote(k)}=excluded.{quote(k)}' for k in fields)
    query=f'INSERT INTO {relation(source,t)} ({names}) VALUES ('+','.join(['%s']*len(cols))+') ON CONFLICT ("_edge_row") DO UPDATE SET '+update
    c.cursor().executemany(query,normalized(t,fields,rows))
    refs=[link for row in rows for link in links(source,t,row[0],dict(zip(fields,row[1:])))]
    if refs:
        c.cursor().executemany("""INSERT INTO evidence_links VALUES(%s,%s,%s,%s,%s,%s,%s)
            ON CONFLICT(source,relation_name,record_id,field) DO UPDATE
            SET path=excluded.path,camera_id=excluded.camera_id,event_time=excluded.event_time""",refs)

def hydrate():
    with pool().connection() as c:
        for source,ddl in c.execute('SELECT source,ddl FROM cache_schema').fetchall():
            quote(source)
            dest=ROOT/'data'/(source+'.db')
            if dest.exists(): continue
            tmp=dest.with_suffix('.hydrating')
            if tmp.exists(): raise RuntimeError('Inspect interrupted hydration: '+str(tmp))
            with closing(sqlite3.connect(tmp)) as db, db:
                for kind,name,statement in ddl:
                    if not re.match('CREATE (UNIQUE )?(TABLE|INDEX) ',statement,re.I):
                        raise ValueError('Unsupported cached schema')
                    db.execute(statement)
                for t in tables(db):
                    fields=[r[1] for r in info(db,t)]
                    names=','.join(map(quote,fields))
                    records=c.execute(f'SELECT "_edge_row",{names} FROM {relation(source,t)} ORDER BY "_edge_row"')
                    db.executemany(f'INSERT INTO {quote(t)} (rowid,{names}) VALUES ('+','.join(['?']*(len(fields)+1))+')',records)
                if db.execute('PRAGMA quick_check').fetchone()[0]!='ok':
                    raise RuntimeError('Restored cache verification failed')
            tmp.rename(dest)

class Replicator:
    def __init__(self):
        self.known={}
        self.stop=threading.Event()
        self.thread=threading.Thread(target=self.run,daemon=True)
    def sync(self,path):
        source=path.stem
        with closing(sqlite3.connect(path, timeout=5)) as db:
            version=db.execute('PRAGMA schema_version').fetchone()[0]
            if self.known.get(source)!=version:
                ddl=schema(db)
                if not ddl: return 0
                with pool().connection() as c:
                    old=c.execute('SELECT ddl FROM cache_schema WHERE source=%s',(source,)).fetchone()
                if not old or old[0]!=ddl:
                    register(db,source,ddl)
                with db:
                    db.execute('BEGIN IMMEDIATE')
                    db.execute('CREATE TABLE IF NOT EXISTS _pg_dirty(t TEXT,r INTEGER,v BLOB,PRIMARY KEY(t,r))')
                    for t in tables(db):
                        trigger=quote('_pg_'+t+'_insert')
                        if not db.execute('SELECT 1 FROM sqlite_master WHERE name=?',(trigger.strip('"'),)).fetchone() or not old or old[0]!=ddl:
                            db.execute(f"INSERT OR REPLACE INTO _pg_dirty SELECT ?,rowid,randomblob(16) FROM {quote(t)}",(t,))
                        for op in ('insert','update','delete'):
                            ref='OLD' if op=='delete' else 'NEW'
                            db.execute(f"""CREATE TRIGGER IF NOT EXISTS {quote('_pg_'+t+'_'+op)}
                                AFTER {op} ON {quote(t)} BEGIN
                                INSERT INTO _pg_dirty VALUES('{t}',{ref}.rowid,randomblob(16))
                                ON CONFLICT(t,r) DO UPDATE SET v=excluded.v; END""")
                self.known[source]=db.execute('PRAGMA schema_version').fetchone()[0]
            batch=db.execute('SELECT t,r,v FROM _pg_dirty ORDER BY rowid LIMIT 512').fetchall()
            if not batch: return 0
            with pool().connection() as c:
                for t in sorted(set(row[0] for row in batch)):
                    ids=[r for table,r,_ in batch if table==t]
                    fields=[r[1] for r in info(db,t)]
                    rows=db.execute(f'SELECT rowid,* FROM {quote(t)} WHERE rowid IN ('+','.join('?'*len(ids))+')',ids).fetchall()
                    c.execute('DELETE FROM evidence_links WHERE source=%s AND relation_name=%s AND record_id=ANY(%s)',(source,t,ids))
                    # Remove replaced natural keys before inserting new SQLite row IDs.
                    c.execute(f'DELETE FROM {relation(source,t)} WHERE "_edge_row"=ANY(%s)',(ids,))
                    send(c,source,t,fields,rows)
            with db:
                db.executemany('DELETE FROM _pg_dirty WHERE t=? AND r=? AND v=?',batch)
            return len(batch)
    def step(self):
        n=evidence.flush()
        for p in sorted((ROOT/'data').glob('*.db')):
            if p.stat().st_size: n+=self.sync(p)
        return n
    def run(self):
        while not self.stop.is_set():
            try:
                if not self.step(): self.stop.wait(.75)
            except Exception:
                logging.exception('PostgreSQL sync failed. Durable changes retained for retry.')
                self.stop.wait(4)
    def drain(self):
        while self.step(): pass
    def __enter__(self):
        hydrate()
        self.drain()
        self.thread.start()
        return self
    def __exit__(self,*exc):
        self.stop.set()
        self.thread.join()
        self.drain()

