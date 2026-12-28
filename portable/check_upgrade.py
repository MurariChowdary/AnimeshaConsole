"""Isolated integration tests. No production paths or services."""
import os,sys,tempfile,shutil,json,sqlite3
from pathlib import Path
base=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(base/'AnimeshaEdge'))
work=Path(tempfile.mkdtemp(prefix='Sangam upgrade ! '))
home=work/'dist'
root=work/'local'
os.environ.update(SANGAM_STATE=str(root),SANGAM_HOME=str(home),SANGAM_EVIDENCE='postgres',
    SANGAM_PGBIN=str(Path(os.environ.get('SANGAM_POSTGRES',r'C:\Program Files\PostgreSQL\18'))/'bin'))
import pg_runtime as pg, upgrade
from ledger import Replicator
from src import evidence
shutil.copytree(base/'portable/migrations',home/'migrations')
def release(v):
    (home/'version.json').write_text(json.dumps(dict(version=v,migrations=upgrade.hashes(upgrade.scripts(home)))))
release('1.0.0')
pg.prepare()
os.chdir(root)
old=work/'dist_previous'
for name in ('data/snapshots/belt','runtime','logs'):
    (old/name).mkdir(parents=True)
(old/'runtime/AnimeshaEdge.exe').touch()
(old/'BUILD_MANIFEST.json').write_text(json.dumps(dict(files=['runtime/AnimeshaEdge.exe'])))
legacy=sqlite3.connect(old/'data/config.db')
legacy.executescript("CREATE TABLE settings(key TEXT PRIMARY KEY,value TEXT); INSERT INTO settings VALUES('test','preserved');")
legacy.close()
key='data/snapshots/belt/test.jpg'
(old/key).write_bytes(b'unchanged media')
upgrade.stage_legacy()
with pg.server():
    upgrade.import_legacy()
    assert evidence.read(key)==b'unchanged media'
    assert not (root/key).exists()
    assert (old/key).exists()
    with pg.psycopg.connect(**pg.connection(True)) as c:
        assert c.execute('SELECT value FROM edge_config.settings').fetchone()[0]=='preserved'
        # Simulate the previous unversioned PostgreSQL build.
        c.execute('DROP TABLE sangam_releases')
        c.execute('DELETE FROM sangam_versions WHERE version>1')
    pg.provision()
    first=list((root/'backups').glob('before-*'))
    assert len(first)==1 and (first[0]/'complete').exists()
    assert (first[0]/'data/config.db').exists()
    pg.provision()
    assert list((root/'backups').glob('before-*'))==first
    restored=pg.restore(first[0]/'database.dump')
    with pg.psycopg.connect(**pg.connection(True,restored)) as c:
        assert c.execute('SELECT content FROM evidence').fetchone()[0]==b'unchanged media'
        assert c.execute('SELECT max(version) FROM sangam_versions').fetchone()==(1,)
    print('PASS SQLite import, PostgreSQL upgrade, verified backup and repeat launch')
    num=len(upgrade.scripts(home))+1
    new=home/'migrations'/f'{num:03d}_trial.sql'
    new.write_text("CREATE TABLE trial (id int); SELECT 1/0;")
    release('1.0.1')
    try: pg.provision()
    except pg.psycopg.errors.DivisionByZero: pass
    else: raise AssertionError('Invalid migration accepted')
    with pg.psycopg.connect(**pg.connection(True)) as c:
        assert c.execute("SELECT to_regclass('public.trial')").fetchone()[0] is None
        assert c.execute('SELECT count(*) FROM sangam_releases').fetchone()==(1,)
    new.write_text('CREATE TABLE trial (id int);')
    release('1.0.1')
    pg.provision()
    release('1.0.0')
    try: pg.provision()
    except RuntimeError as e: assert 'Downgrade' in str(e)
    else: raise AssertionError('Downgrade accepted')
    print('PASS broken migration rolled back, retry succeeded, downgrade blocked')
print('Disposable lab:',work)

