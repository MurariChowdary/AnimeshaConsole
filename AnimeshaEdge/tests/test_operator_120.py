"""Run in the edge build venv. No office state, camera or network needed."""
from datetime import datetime
import sys, tempfile, json
from pathlib import Path
from types import SimpleNamespace as NS
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from src import operations as ops
from src.config_store import ConfigStore
from src.item_groups import GroupStore
from src.unified_worker import UnifiedCameraWorker

def test_operator():
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        cfg = ConfigStore(root/'config.db')
        cam = NS(slot='cam', label='IMOU', purpose='conveyor_counting', enabled=True, ai_config={})
        cfg.camera = lambda slot: cam
        cfg.cameras = lambda: [cam]
        runner = NS(belt_db=root/'items.db',status=lambda slot: {'running':True})
        state = dict(config=cfg,runner=runner)
        now = datetime.now().astimezone()
        def worker():
            w = UnifiedCameraWorker.__new__(UnifiedCameraWorker)
            w.config_db = root/'config.db'
            w.group_store = GroupStore(runner.belt_db)
            w.slot = 'cam'
            w.test_mode = False
            w.config_json_path = None
            w.delivery_day = None
            w.delivery_ref = cfg.setting('belt.cam.delivery')
            if w.delivery_ref:
                w.delivery_id,_ = w.group_store.start_delivery(w.delivery_ref,'cam')
            else:
                w._rotate_day(now)
            return w
        w = worker()
        try:
            daily = w.delivery_id
            ref = ops.delivery_action(state,'cam','begin',expected_bags='50')['ref']
            assert ops.delivery_action(state,'cam','begin')['ref']==ref
            w._sync_delivery(now)
            named = w.delivery_id
            assert named!=daily
            w.group_store.close()
            w = worker()
            assert w.delivery_id==named and w.delivery_ref==ref
            db = w.group_store.connection
            db.execute("INSERT INTO item_groups(name,created,look_sum,hue_sum) VALUES ('sack',?,X'00',X'00')",(now.isoformat(),))
            for i,d in enumerate(['in','out','in','in']):
                db.execute("INSERT INTO items(delivery_id,group_id,track_id,direction,camera_id,ts) VALUES(?,1,?,?,'cam',?)",
                           (named,i,d,now.isoformat()))
            db.commit()
            new = ops.rename_delivery(state,'cam',named,ref,'Truck 07')
            assert new['id']==named and new['ref']=='Truck 07'
            w._sync_delivery(now)
            assert w.delivery_id==named and w.delivery_ref=='Truck 07'
            ref='Truck 07'
            try:
                ops.delivery_action(state,'cam','finish','wrong')
                raise AssertionError('stale finish')
            except ValueError: pass
            ops.delivery_action(state,'cam','finish',ref)
            w._sync_delivery(now)
            assert w.delivery_id==daily and not w.delivery_ref
            second = ops.delivery_action(state,'cam','begin')['ref']
            assert second != ref
            ops.delivery_action(state,'cam','finish',second)
            for bad in ['   ',second,'cam-'+now.strftime('%Y%m%d')]:
                try:
                    ops.rename_delivery(state,'cam',named,ref,bad)
                    raise AssertionError('bad name accepted')
                except ValueError: pass
            ops.rename_delivery(state,'cam',named,ref,'Warehouse A')
            try:
                ops.rename_delivery(state,'cam',named,ref,'Stale edit')
                raise AssertionError('stale rename')
            except ValueError: pass
            ref='Warehouse A'
            d = json.loads(ops.content(state,'/summary',lambda key:'','admin')[0])
            entry = next(x for x in d['deliveries'] if x['id']==named)
            assert entry['ref']==ref and entry['expected']==50 and entry['received']==3 and entry['returned']==1
            assert b'Warehouse A' in ops.content(state,'/export',lambda key:'','admin')[0]
            print('PASS active and closed rename, stable item links, expected bags, CSV and stale edit protection')
            assert d['today_counts']==[3,1] and not d['named']
            assert {r['ref']:r['net'] for r in d['deliveries'] if not r['daily']}=={ref:2,second:0}
            assert all(r['ended'] for r in d['deliveries'] if not r['daily'])
        finally:
            w.group_store.close()
            cfg.close()

def test_one_delivery_per_camera():
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        cfg = ConfigStore(root/'config.db')
        cams = {s:NS(slot=s, label=s, purpose='conveyor_counting', enabled=True, ai_config={})
                for s in ('first','second')}
        cfg.camera = cams.get
        cfg.cameras = lambda: list(cams.values())
        runner = NS(belt_db=root/'items.db',status=lambda slot: {'running':True})
        GroupStore(runner.belt_db).close()
        state = dict(config=cfg,runner=runner)
        gate = Barrier(2)
        def start(slot):
            gate.wait()
            try:
                return ops.delivery_action(state,slot,'begin',name='Truck 7',expected_bags='115')
            except ValueError as exc:
                assert 'already has' in str(exc)
        try:
            with ThreadPoolExecutor(max_workers=2) as pool:
                results=list(pool.map(start,cams))
            assert all(r['ref']=='Truck 7' for r in results)
            def summary(slot):
                return json.loads(ops.content(state,'/summary',lambda k:slot if k=='slot' else '','admin')[0])
            for slot in cams:
                d=summary(slot)
                assert d['slot']==slot and d['current']=='Truck 7' and d['expected']==115
            ops.delivery_action(state,'first','finish','Truck 7')
            assert not summary('first')['named']
            assert summary('second')['current']=='Truck 7' and not summary('second')['deliveries'][0]['ended']
            with ThreadPoolExecutor(max_workers=2) as pool:
                assert list(pool.map(start,['first','first'])).count(None)==1
            print('PASS parallel cameras, same name, independent finish, simultaneous duplicate start')
        finally:
            cfg.close()

if __name__=='__main__':
    test_one_delivery_per_camera()
    test_operator()
    print('PASS live switching, duplicate start, restart, stale finish, zero-bag delivery and net counts')
