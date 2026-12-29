"""Transactional startup upgrades for the current Windows account."""
import hashlib, json, re, shutil, sqlite3, time, uuid, os
from contextlib import closing
from pathlib import Path
from psycopg.types.json import Jsonb
from psycopg import sql
import pg_runtime as pg

def version_number(value):
    if not re.fullmatch(r'\d+\.\d+\.\d+',value):
        raise ValueError('Invalid Sangam release version')
    return tuple(map(int,value.split('.')))

def scripts(root):
    files={}
    for path in sorted((root/'migrations').glob('*.sql')):
        if not re.fullmatch(r'\d{3}_[A-Za-z0-9_]+\.sql',path.name):
            raise ValueError('Expected NNN_description.sql: '+path.name)
        number=int(path.name[:3])
        if number in files:
            raise ValueError('Duplicate migration number '+str(number))
        files[number]=path
    if list(files)!=list(range(1,len(files)+1)) or len(files)<2:
        raise ValueError('Missing migration. Keep all historical scripts in order.')
    return files

def hashes(files):
    return {p.name:hashlib.sha256(p.read_text(encoding='utf-8-sig').encode()).hexdigest()
            for p in files.values()}

def snapshot_file(src,dst):
    dst.parent.mkdir(exist_ok=True,parents=True)
    with closing(sqlite3.connect(src.resolve().as_uri()+'?mode=ro',uri=True)) as db, \
            closing(sqlite3.connect(dst)) as copy:
        db.backup(copy)
        if copy.execute('PRAGMA quick_check').fetchall()!=[('ok',)]:
            raise RuntimeError('Working database integrity check failed: '+src.name)

def checkpoint(version):
    folder=pg.ROOT/'backups'/('before-'+version+'-'+time.strftime('%Y%m%d-%H%M%S')+'-'+uuid.uuid4().hex[:6])
    folder.mkdir()
    print('Saving pre-upgrade backup:',folder,flush=True)
    dump=folder/'database.dump'
    pg.command('pg_dump','-Fc','-Z','0','-f',dump,auth=pg.connection(True))
    pg.command('pg_restore','--list','--file',folder/'contents.txt',dump)
    if not dump.stat().st_size or 'TABLE DATA' not in (folder/'contents.txt').read_text(errors='replace'):
        raise RuntimeError('Empty backup. Upgrade cancelled.')
    for sub in ('data','spool'):
        for path in (pg.ROOT/sub).iterdir():
            if path.suffix in ('.db','.sqlite','.sqlite3'):
                snapshot_file(path,folder/sub/path.name)
            elif path.suffix=='.json':
                (folder/sub).mkdir(exist_ok=True)
                shutil.copy2(path,folder/sub/path.name)
    shutil.copytree(pg.ROOT/'config',folder/'config')
    (folder/'complete').write_text(version)
    return folder.name

def apply(c,role):
    files=scripts(pg.HOME)
    digests=hashes(files)
    release=pg.HOME/'version.json'
    meta=json.loads(release.read_text()) if release.exists() else {'version':'1.0.0','migrations':digests}
    target=meta['version']
    version_number(target)
    if meta['migrations']!=digests:
        raise RuntimeError('Migration files differ from version.json. Extract a complete release.')
    c.execute("SELECT pg_advisory_xact_lock(177683,8817)")
    def present(table):
        return c.execute('SELECT to_regclass(%s)',('public.'+table,)).fetchone()[0] is not None
    applied=[r[0] for r in c.execute('SELECT version FROM public.sangam_versions ORDER BY version')] if present('sangam_versions') else []
    if applied!=list(files)[:len(applied)]:
        raise RuntimeError('Unknown or newer database schema. Use the matching release.')
    history=present('sangam_releases')
    if (2 in applied)!=history:
        raise RuntimeError('Inconsistent database version history. Check your backup.')
    previous=None
    if history:
        previous=c.execute('SELECT version,migration_hashes FROM public.sangam_releases ORDER BY installed_at DESC LIMIT 1').fetchone()
    if previous:
        old,known=previous
        if version_number(old)>version_number(target):
            raise RuntimeError('Database already upgraded to '+old+'. Downgrade blocked.')
        if any(digests.get(k)!=v for k,v in known.items()):
            raise RuntimeError('Previously applied SQL changed. Add a new migration instead.')
        if old==target:
            if len(applied)!=len(files) or known!=digests:
                raise RuntimeError('Schema changed without a new release number.')
            print('Reusing current database, release',target)
            return
    existing=bool(applied) or present('evidence') or present('cache_schema')
    if not existing and any((pg.ROOT/'data').glob('*.db')) and not (pg.ROOT/'config'/'legacy.pending').exists():
        raise RuntimeError('Working databases exist without a matching PostgreSQL schema. Check database.json.')
    backup_id=checkpoint(target) if existing else None
    print('Upgrading existing database to' if existing else 'Initializing database for',target,flush=True)
    c.execute('CREATE TABLE IF NOT EXISTS public.sangam_versions(version integer PRIMARY KEY,applied_at timestamptz DEFAULT now())')
    for number,path in files.items():
        if number in applied:
            continue
        print('Applying',path.name,flush=True)
        # One outer transaction covers all DDL and the version journal.
        script=path.read_text(encoding='utf-8-sig')
        if re.search(r'(?im)(?:^|;)\s*(?:commit|rollback|begin|end|start\s+transaction)\b',script):
            raise ValueError('Migration must not control transactions: '+path.name)
        c.execute(script)
        c.execute('INSERT INTO public.sangam_versions(version) VALUES (%s) ON CONFLICT DO NOTHING',(number,))
    c.execute(sql.SQL('GRANT USAGE ON SCHEMA public TO {}').format(role))
    c.execute(sql.SQL('GRANT SELECT,INSERT,UPDATE,DELETE ON evidence,evidence_links,cache_schema TO {}').format(role))
    c.execute(sql.SQL('GRANT SELECT ON sangam_versions TO {}').format(role))
    c.execute('INSERT INTO public.sangam_releases(version,schema_version,migration_hashes,backup_id) VALUES(%s,%s,%s,%s)',
              (target,len(files),Jsonb(digests),backup_id))
    print('Database schema validated for',target)

def legacy_source():
    """Only inspect recognized sibling distributions, never installed services."""
    if pg.CONFIG.exists() or pg.PGDATA.exists():
        return
    candidates=[]
    for folder in pg.HOME.parent.iterdir():
        if folder==pg.HOME or not folder.name.lower().startswith(('dist','sangam')):
            continue
        if folder.is_symlink() or folder.is_junction() or not (folder/'data/config.db').is_file():
            continue
        if (folder/'postgresql').exists() or not (folder/'runtime/AnimeshaEdge.exe').is_file():
            continue
        manifest=folder/'BUILD_MANIFEST.json'
        if manifest.is_file() and 'runtime/AnimeshaEdge.exe' in json.loads(manifest.read_text())['files']:
            candidates.append(folder)
    if len(candidates)>1:
        raise RuntimeError('Multiple old SQLite installations. Keep only the desired one beside dist: '+str(candidates))
    return candidates[0] if candidates else None

def stage_legacy():
    if (pg.HOME/'data/config.db').exists():
        raise RuntimeError('Extract into a clean dist beside the old dist_previous folder.')
    marker=pg.ROOT/'config'/'legacy.pending'
    if marker.exists():
        return
    source=legacy_source()
    if source is None:
        return
    if (pg.ROOT/'config'/'initialized').exists() or any((pg.ROOT/'data').iterdir()):
        raise RuntimeError('Existing local state needs recovery. Automatic import blocked.')
    print('Backing up previous SQLite installation:',source,flush=True)
    import msvcrt
    folder=pg.ROOT/'backups'/('legacy-'+uuid.uuid4().hex)
    with (source/'logs/instance.lock').open('a+b') as lock:
        lock.seek(0)
        try: msvcrt.locking(lock.fileno(),msvcrt.LK_NBLCK,1)
        except OSError as exc: raise RuntimeError('Stop the previous version before upgrading.') from exc
        for section in ('data','known_faces','config'):
            parent=source/section
            if not parent.exists(): continue
            for old in parent.rglob('*'):
                if old.is_symlink() or old.is_junction() or not old.resolve().is_relative_to(parent.resolve()):
                    raise ValueError('Unexpected linked legacy data: '+str(old))
                if not old.is_file() or old.name.endswith(('-wal','-shm','-journal')): continue
                dest=folder/old.relative_to(source)
                dest.parent.mkdir(parents=True,exist_ok=True)
                if old.suffix=='.db': snapshot_file(old,dest)
                else: shutil.copy2(old,dest)
    if not (folder/'data/config.db').exists():
        raise RuntimeError('Legacy snapshot incomplete')
    tmp=marker.with_suffix('.tmp')
    tmp.write_text(folder.name)
    tmp.replace(marker)

def import_legacy():
    from src import evidence
    marker=pg.ROOT/'config'/'legacy.pending'
    if not marker.exists(): return
    folder=pg.ROOT/'backups'/marker.read_text()
    if not folder.is_dir() or folder.resolve().parent!=(pg.ROOT/'backups').resolve():
        raise RuntimeError('Missing pre-import backup.')
    print('Importing previous data. Leave this window open.',flush=True)
    batch=[]
    def flush():
        if not batch: return
        with pg.pool().connection() as c:
            c.cursor().executemany(evidence.UPSERT,batch)
            found=dict(c.execute('SELECT path,sha256 FROM evidence WHERE path=ANY(%s)',([x[0] for x in batch],)))
            if any(found.get(x[0])!=x[4] for x in batch):
                raise RuntimeError('Evidence verification failed')
        batch.clear()
    for old in folder.rglob('*'):
        if not old.is_file(): continue
        rel=old.relative_to(folder)
        key=evidence.key(rel)
        if key:
            batch.append(evidence.record(key,old.read_bytes(),old.stat().st_mtime))
            if len(batch)>=32: flush()
        elif rel.parts[0] in ('known_faces','data'):
            target=pg.ROOT/rel
            if not target.exists():
                target.parent.mkdir(parents=True,exist_ok=True)
                tmp=target.with_suffix(target.suffix+'.import')
                shutil.copy2(old,tmp)
                tmp.replace(target)
    flush()
    from ledger import Replicator
    Replicator().drain()
    marker.rename(marker.with_suffix('.imported'))
    print('Legacy data imported. Backup:',folder)

