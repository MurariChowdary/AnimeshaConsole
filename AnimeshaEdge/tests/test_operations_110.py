"""Run directly in the build environment. No office database or camera is opened."""
import http.client, ipaddress, json, os, sqlite3, ssl, sys, tempfile, threading
from types import SimpleNamespace as NS
from pathlib import Path
from datetime import datetime, timedelta
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from src import operations as ops
from src.belt_daily import daily_delivery, StackReview, mark_boundaries
from src.ai.base import BoundingBox, Detection
from src.ai.object_detector import YOLOv8WorldObjectDetector, _apply_size_and_containment_filters
from src.camera_ai_config import BUILTIN_PRESETS
from src.tracking.hungarian_tracker import HungarianVelocityTracker
from src.geometry.crossing_engine import DirectionalCountingEngine, VirtualLine
import numpy as np

def day_test(path):
    db=sqlite3.connect(path)
    db.executescript("""CREATE TABLE deliveries(id INTEGER PRIMARY KEY,ref TEXT,camera_id TEXT,started TEXT,ended TEXT);
        CREATE TABLE items(camera_id TEXT,ts TEXT,direction TEXT);
        INSERT INTO deliveries(ref,camera_id) VALUES('order','a');
        INSERT INTO items VALUES('a','2026-12-20T00:00:00','out'),('a','2026-12-21T12:00:00','in'),
        ('b','2026-12-21T12:00:00','out');""")
    store=NS(connection=db)
    end=datetime(2026,12,20,23,59,59)
    first=daily_delivery(store,'a',end)
    assert first==daily_delivery(store,'a',end)
    nxt=end+timedelta(seconds=1)
    assert first!=daily_delivery(store,'a',nxt)
    assert db.execute("select ref from deliveries where ended is not null").fetchall()==[('a-20261220',)]
    db.close()
    assert ops.report(path,'a','week',nxt.date())==[['2026-12-21',1,0]]
    assert ops.report(path,'a','month',nxt.date())[-2:]==[['2026-12-20',0,1],['2026-12-21',1,0]]
    assert ops.report(path,'a','day',end.date())[0][2]==1
    print('PASS midnight, same-day restart, named order, period reports and camera isolation')

def pairs_test():
    detector=YOLOv8WorldObjectDetector()
    def filtered(ds,profile):
        cfg=BUILTIN_PRESETS[profile]['config']['detection']
        return _apply_size_and_containment_filters(ds,detector._apply_nms,cfg['nms_iou_threshold'],
            True,cfg['containment_iou_threshold'],cfg['duplicate_iou_threshold'],4,75,.65,4.2,None,0)[0]
    tracker=HungarianVelocityTracker()
    engine=DirectionalCountingEngine(VirtualLine(0,.5,1,.5,margin_norm=.03))
    review=StackReview()
    events=[]
    flags=[]
    now=datetime.now()
    for i in range(24):
        y=.04+i*.026
        ds=[Detection(BoundingBox(x,y,x+.35,y+.24),0,'sack',.91) for x in (.2,.33)]
        assert len(filtered(ds,'conveyor_sacks_roi'))==1
        kept=filtered(ds+[ds[0]],'conveyor_sacks_pairs')
        assert len(kept)==2
        tracks=tracker.update(kept,timestamp=1+i*.1)
        events.extend(engine.update(tracks,timestamp=1+i*.1,frame_width=640,frame_height=480))
        alert=review.observe(tracks,now+timedelta(seconds=i*.1))
        if alert: flags.append(alert)
    frame=np.zeros((480,640,3),np.uint8)
    mark_boundaries(frame,tracks)
    assert frame.any() and len(flags)==1 and len(events)==len({e.track_id for e in events})==2
    print('PASS synthetic pair, duplicate suppression, segmentation preview, alert and two track crossings')

def lan_test(path):
    Path('config').mkdir()
    ops.certificate(ipaddress.ip_address('127.0.0.1'))
    cam=NS(slot='a',role='belt',purpose='conveyor_counting',label='Test',enabled=True)
    config=NS(cameras=lambda:[cam],camera=lambda slot:cam if slot=='a' else None,setting=lambda key:'')
    called=[]
    runner=NS(belt_db=path,status=lambda slot:{'running':False},start=lambda *args:called.append('start'),stop=lambda slot:called.append('stop'))
    cfg={'address':'127.0.0.1','users':{}}
    for role in ['viewer','manager']:
        salt=os.urandom(16).hex()
        cfg['users'][role]=dict(role=role,salt=salt,digest=ops.derive('temporary password',salt))
    with ops.listener(dict(config=config,runner=runner),cfg,0) as server:
        threading.Thread(target=server.serve_forever,daemon=True).start()
        ctx=ssl.create_default_context(cadata=Path('config/monitor.cer').read_bytes())
        port=server.server_port
        def req(url,expected,body=None,cookie='',origin=True):
            con=http.client.HTTPSConnection('127.0.0.1',port,context=ctx,timeout=12)
            headers={'Cookie':cookie,'X-Operations':'1'}
            if origin: headers['Origin']=f'https://127.0.0.1:{port}'
            con.request('GET' if body is None else 'POST',url,json.dumps(body) if body else None,headers)
            r=con.getresponse()
            r.read()
            assert r.status==expected,(url,r.status,expected)
            con.close()
            return r.getheader('Set-Cookie','').split(';')[0]
        try:
            req('/',200)
            req('/summary',401)
            req('/login',401,dict(user='viewer',password='wrong'))
            for role in ['viewer','manager']:
                c=req('/login',200,dict(user=role,password='temporary password'))
                req('/summary',200,cookie=c)
                req('/api/bootstrap',400,cookie=c)
                req('/export',403 if role=='viewer' else 200,cookie=c)
                req('/start?slot=a',403,{},c,False)
                for action in ('start','stop'):
                    req('/'+action+'?slot=a',403 if role=='viewer' else 200,{},c)
                req('/logout',200,{},c)
                req('/summary',401,cookie=c)
            assert called==['start','stop']
        finally: server.shutdown()
    print('PASS TLS, password login, sessions, access controls, cross-origin denial, manager actions and logout')

if __name__=='__main__':
    old=Path.cwd()
    with tempfile.TemporaryDirectory() as folder:
        os.chdir(folder)
        try:
            path=Path(folder)/'test.db'
            day_test(path)
            pairs_test()
            lan_test(path)
        finally: os.chdir(old)
