from pathlib import Path
import io, tempfile, sys
from types import SimpleNamespace as NS
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from src import site_api, video_delivery_processor as video

def test_upload():
    with tempfile.TemporaryDirectory() as tmp, patch.object(video,'UPLOADS_DIR',Path(tmp)), patch.object(video.VideoDeliveryProcessor,'instance') as proc:
        camera=NS(ai_config={'roi':{'enabled':True}},preset_id='conveyor_motion_assisted')
        state={'config':NS(camera=lambda slot: camera if slot=='belt' else None),'activity':NS(add=lambda *a:None)}
        proc.return_value.create_and_start_job.return_value=NS(ref='Test',to_dict=lambda:{'job_id':'1'})
        replies=[]
        route='/api/deliveries/upload_video'
        def send(raw,length):
            h=NS(path=route+'?filename=clip.mp4&camera_slot=belt&ref=Test',headers={'Content-Length':str(length)},rfile=io.BytesIO(raw),_json=replies.append,_fail=lambda message,status:replies.append((message,status)))
            site_api.handle_video_upload(h,route,state)
            return replies.pop()
        first=send(b'abc',3)
        assert first['ok'],first
        args=proc.return_value.create_and_start_job.call_args.kwargs
        assert args['ai_config']==camera.ai_config and args['preset_id']==camera.preset_id
        second=send(b'def',3)
        assert Path(first['video_path']).read_bytes()==b'abc'
        assert Path(second['video_path']).read_bytes()==b'def'
        assert send(b'x',12)[1]==500
        assert not list(Path(tmp).glob('*.part'))
        assert proc.return_value.create_and_start_job.call_count==2
        print('PASS camera settings, duplicate filename, interrupted upload')

if __name__=='__main__':
    test_upload()
