"""Integration check. Always uses a unique disposable Windows state directory."""
import os, sys, tempfile, sqlite3, hashlib, shutil, time
from pathlib import Path
root=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(root/'AnimeshaEdge'))
state=Path(tempfile.mkdtemp(prefix='Sangam PG test ! '))
os.environ.update(SANGAM_STATE=str(state),SANGAM_EVIDENCE='postgres',
    SANGAM_HOME=str(root/'portable'),SANGAM_PGBIN=str(Path(os.environ['ProgramFiles'])/'PostgreSQL/18/bin'))
import pg_runtime as pg
from ledger import Replicator,hydrate
from src import evidence,config_store,events
import cv2,numpy as np

pg.prepare()
os.chdir(state)
print(state,flush=True)
key='data/snapshots/belt/cross_19_in_111.jpg'
img=np.full((100,150,3),120,np.uint8)
raw=cv2.imencode('.jpg',img,[cv2.IMWRITE_JPEG_QUALITY,85])[1].tobytes()
with pg.server():
    with Replicator() as writer:
        store=config_store.ConfigStore('data/config.db')
        store.save_camera(dict(slot='demo',host='192.0.2.1',role='belt',scheme='rtsp',path='/Streaming/Channels/101',enabled=False))
        store.close()
        log=events.CrossingLog('data/events.db')
        log.record(track_id=19,direction='in',camera_id='belt',snapshot_path=key)
        evidence.imwrite(key,img,[cv2.IMWRITE_JPEG_QUALITY,85])
        assert evidence.read(key)==raw and not Path(key).exists()
        log.connection.close()
        time.sleep(3)
    assert evidence.read(key)==raw
    with pg.pool().connection() as c:
        assert c.execute('select count(*) from edge_events.crossings').fetchone()==(1,)
        assert c.execute('select count(*) from evidence_links join evidence using(path)').fetchone()==(1,)
        assert c.execute('select count(*) from edge_config.cameras').fetchone()==(1,)
    print('image, link and records ok',flush=True)
    pg.restore(pg.backup())
state.joinpath('data').rename(state/'prior')
state.joinpath('data').mkdir()
# Database offline: durable evidence and pending count must survive restart.
evidence.imwrite('data/snapshots/belt/second.jpg',img)
assert evidence.read('data/snapshots/belt/second.jpg')
with pg.server():
    hydrate()
    store=config_store.ConfigStore('data/config.db')
    assert store.camera('demo').path=='/Streaming/Channels/101'
    store.close()
    with Replicator():
        log=events.CrossingLog('data/events.db')
        log.record(track_id=20,direction='out',camera_id='belt')
        log.connection.close()
    with pg.pool().connection() as c:
        assert c.execute('select count(*) from edge_events.crossings').fetchone()==(2,)
        assert c.execute('select count(*) from evidence').fetchone()==(2,)
    print('recovery, replay and hydration ok',flush=True)

