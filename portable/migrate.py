"""Run on a trusted offline backup, into a NEW isolated state only."""
import json, hashlib, sqlite3, sys, os, time
from pathlib import Path
from contextlib import closing
import pg_runtime as pg
from ledger import tables, info, relation, register, schema, send, normalized
from src import evidence

def migrate(base):
    import cv2,numpy as np
    report={'tables':{},'foreign_key_errors':{},'directions':{},'corrupt':[],'images':0}
    pg.prepare()
    marker=pg.ROOT/'config'/'migration-source'
    if marker.exists():
        if marker.read_text()!=str(base): raise ValueError('Different migration source')
    else:
        if pg.CONFIG.exists() or pg.PGDATA.exists(): raise ValueError('Choose a NEW empty SANGAM_STATE')
        marker.write_text(str(base))
    with pg.server(),pg.pool().connection() as c:
        for file in sorted((base/'data').glob('*.db')):
            if not file.stat().st_size: continue
            source=file.stem
            with closing(sqlite3.connect(file.as_uri()+'?mode=ro',uri=True)) as db:
                if db.execute('PRAGMA integrity_check').fetchone()[0]!='ok': raise ValueError(file.name)
                report['foreign_key_errors'][source]=db.execute('PRAGMA foreign_key_check').fetchall()
                register(db,source,schema(db))
                for t in tables(db):
                    fields=[r[1] for r in info(db,t)]
                    rows=db.execute('SELECT rowid,* FROM "'+t+'" ORDER BY rowid').fetchall()
                    rel=relation(source,t)
                    rows=normalized(t,fields,rows)
                    send(c,source,t,fields,rows)
                    dst=c.execute('SELECT "_edge_row",'+','.join('"'+k+'"' for k in fields)+' FROM '+rel+' ORDER BY "_edge_row"').fetchall()
                    if rows!=dst:
                        raise ValueError(f'Row mismatch {source}.{t} fields: '+str([k for k,x,y in zip(['rowid']+fields,*next((x,y) for x,y in zip(rows,dst) if x!=y)) if x!=y]))
                    report['tables'][source+'.'+t]=len(rows)
                    if 'direction' in fields:
                        report['directions'][source+'.'+t]=dict(c.execute('SELECT direction,count(*) FROM '+rel+' GROUP BY direction').fetchall())
                c.commit()
                print('Verified',file.name,flush=True)
        batch=[]
        def store():
            c.cursor().executemany(evidence.UPSERT,batch)
            digests=dict(c.execute("SELECT path,encode(sha256(content),'hex') FROM evidence WHERE path=ANY(%s)",([x[0] for x in batch],)))
            if any(digests.get(r[0])!=r[4] for r in batch): raise ValueError('Image mismatch')
            c.commit()
            report['images']+=len(batch)
            batch.clear()
        for p in (base/'data').rglob('*'):
            name=evidence.key(p.relative_to(base))
            if not name or not p.is_file(): continue
            raw=p.read_bytes()
            if not raw or cv2.imdecode(np.frombuffer(raw,np.uint8),cv2.IMREAD_REDUCED_COLOR_8) is None:
                report['corrupt'].append(name)
            batch.append(evidence.record(name,raw,p.stat().st_mtime))
            if len(batch)>=48: store()
        if batch: store()
        report['missing']=[r[0] for r in c.execute('SELECT DISTINCT l.path FROM evidence_links l LEFT JOIN evidence e USING(path) WHERE e.path IS NULL ORDER BY l.path')]
        report['linked_records']=c.execute('SELECT count(*) FROM evidence_links JOIN evidence USING(path)').fetchone()[0]
        (pg.ROOT/'migration-report.json').write_text(json.dumps(report,indent=2))
        print('Images',report['images'],'missing',len(report['missing']),'corrupt',len(report['corrupt']))
        c.commit()
        if os.environ.get('SANGAM_TEST_RECOVERY')=='1':
            backup=pg.backup()
            name=pg.restore(backup)
            with pg.psycopg.connect(**pg.connection(True,name)) as restored:
                for table,n in report['tables'].items():
                    if restored.execute('SELECT count(*) FROM '+relation(*table.split('.'))).fetchone()[0]!=n:
                        raise RuntimeError('Restore row count mismatch')
                print('Restored all tables',flush=True)

if __name__=='__main__':
    if not os.environ.get('SANGAM_STATE'): raise ValueError('Set a disposable SANGAM_STATE for migration')
    migrate(Path(sys.argv[1]).resolve())

