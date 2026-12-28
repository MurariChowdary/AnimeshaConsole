"""Logical media keys preserve the existing /media and /face URLs.
A durable bounded outbox separates JPEG encoding from PostgreSQL latency.
"""
import hashlib
import logging
import os
import sqlite3
import threading
import time
from pathlib import Path
from urllib.parse import unquote

ACTIVE = os.environ.get("SANGAM_EVIDENCE") == "postgres"
ROOTS = {"snapshots", "belt_items", "faces", "goods", "goods_evidence", "session_recordings"}
TYPES = {".jpg":"image/jpeg", ".jpeg":"image/jpeg", ".png":"image/png", ".webp":"image/webp"}
local = threading.local()
MAX_PENDING = 10000
UPSERT = """INSERT INTO evidence(path,captured_at,mime,size_bytes,sha256,content)
VALUES (%s,to_timestamp(%s),%s,%s,%s,%s)
ON CONFLICT(path) DO UPDATE SET captured_at=excluded.captured_at,mime=excluded.mime,
size_bytes=excluded.size_bytes,sha256=excluded.sha256,content=excluded.content
WHERE evidence.sha256<>excluded.sha256"""

def key(path):
    value=str(path).replace("\\","/")
    if value.startswith("/media?path="):
        value=unquote(value[12:])
    if ".." in value.split("/") or "\0" in value:
        return None
    if "/data/" in value:
        value="data/"+value.rsplit("/data/",1)[1]
    parts=Path(value).parts
    if len(parts)<3 or parts[0]!="data" or parts[1] not in ROOTS:
        return None
    if Path(value).suffix.lower() not in TYPES or Path(value).stem.startswith("live_annotated"):
        return None
    return "/".join(parts)

def queue():
    if not hasattr(local, "outbox"):
        db=sqlite3.connect(Path(os.environ["SANGAM_STATE"])/"spool"/"pending.sqlite",timeout=15)
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA synchronous=FULL")
        db.execute("""CREATE TABLE IF NOT EXISTS pending (
            path TEXT PRIMARY KEY, captured REAL, mime TEXT, size INTEGER, digest TEXT, content BLOB)""")
        local.outbox=db
    return local.outbox

def record(name,data,ts):
    return (name,ts,TYPES[Path(name).suffix.lower()],len(data),hashlib.sha256(data).hexdigest(),data)

def put(path,data):
    name=key(path)
    if not ACTIVE or not name:
        return Path(path).write_bytes(data)
    db=queue()
    with db:
        db.execute("BEGIN IMMEDIATE")
        if db.execute("SELECT count(*) FROM pending").fetchone()[0]>=MAX_PENDING:
            logging.critical("Evidence queue full. Restore PostgreSQL connectivity.")
            raise BufferError("Evidence outbox full. Counting requires operator attention.")
        db.execute("INSERT OR REPLACE INTO pending VALUES (?,?,?,?,?,?)",record(name,data,time.time()))
    return len(data)

def imwrite(path, image, params=()):
    import cv2
    if not ACTIVE or not key(path):
        return cv2.imwrite(str(path),image,list(params))
    ok,buf=cv2.imencode(Path(path).suffix,image,list(params))
    if not ok: raise ValueError("Could not encode evidence")
    put(path,buf.tobytes())
    return True

def flush(limit=32):
    from pg_runtime import pool
    db=queue()
    rows=db.execute("SELECT * FROM pending ORDER BY rowid LIMIT ?",(limit,)).fetchall()
    if rows:
        with pool().connection() as c:
            c.cursor().executemany(UPSERT,rows)
        with db:
            db.executemany("DELETE FROM pending WHERE path=? AND digest=?",[(r[0],r[4]) for r in rows])
    return len(rows)

def lookup(path, just_exists=False):
    name=key(path)
    if not ACTIVE or not name:
        return None
    field="1" if just_exists else "content"
    row=queue().execute(f"SELECT {field} FROM pending WHERE path=?",(name,)).fetchone()
    if not row:
        from pg_runtime import pool
        with pool().connection() as c:
            row=c.execute(f"SELECT {field} FROM evidence WHERE path=%s",(name,)).fetchone()
    return row[0] if row else None

def exists(path):
    return bool(lookup(path,True)) or Path(path).is_file()

def read(path):
    data=lookup(path)
    return data if data is not None else Path(path).read_bytes()

def imread(path,*args):
    import cv2
    import numpy as np
    data=lookup(path)
    if data is None: return cv2.imread(str(path),*args)
    return cv2.imdecode(np.frombuffer(data,np.uint8),args[0] if args else cv2.IMREAD_COLOR)

def images(folder, pattern):
    paths=set(Path(folder).glob(pattern))
    if ACTIVE:
        from pg_runtime import pool
        prefix=key(Path(folder)/'x.jpg')
        if prefix:
            prefix=prefix[:-5]
            with pool().connection() as c:
                keys=c.execute("SELECT path FROM evidence WHERE starts_with(path,%s)",(prefix,)).fetchall()
            keys+=queue().execute("SELECT path FROM pending WHERE instr(path,?)=1",(prefix,)).fetchall()
            for name, in keys:
                tail=name[len(prefix):]
                if "/" not in tail and Path(tail).match(pattern):
                    paths.add(Path(folder)/tail)
    return sorted(paths)

