"""Stop one video job without changing other jobs or same-named camera records."""
import sqlite3
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from src import video_delivery_processor as video


def test_video_stop():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        with patch.multiple(video, UPLOADS_DIR=root/'uploads', BELT_DB_PATH=root/'items.db',
                            JOBS_STORE_PATH=root/'jobs.json', BELT_PICTURES_DIR=root/'pics'):
            proc = video.VideoDeliveryProcessor()
            first = video.VideoJob('one', 'one.mp4', 'one.mp4', 'Delivery', 'live', status='processing')
            second = video.VideoJob('two', 'two.mp4', 'two.mp4', 'Second', 'live')
            proc.jobs = {'one': first, 'two': second}
            try:
                proc.request_stop('stale')
                raise AssertionError("Unknown job accepted")
            except ValueError:
                pass
            assert all(not row['stopping'] for row in proc.active_videos())
            proc.request_stop('one')
            assert first.stop_requested.is_set() and not second.stop_requested.is_set()
            first.status = 'stopped'
            first.out_count = 3
            assert proc.request_stop('one')['status'] == 'stopped'
            assert [v['job_id'] for v in proc.active_videos()] == ['two']
            proc._save_jobs()
            saved = video.VideoDeliveryProcessor().get_job('one')
            assert saved['status'] == 'stopped' and saved['out_count'] == 3
            db = sqlite3.connect(video.BELT_DB_PATH)
            db.execute('CREATE TABLE deliveries(id INTEGER PRIMARY KEY,ref TEXT,ended TEXT)')
            db.executemany('INSERT INTO deliveries VALUES (?, ?, NULL)', [(1, 'Delivery'), (2, 'Delivery')])
            db.commit()
            proc._close_failed_delivery(2)
            assert db.execute('SELECT id FROM deliveries WHERE ended IS NULL').fetchall() == [(1,)]
            db.close()


if __name__ == '__main__':
    test_video_stop()
    print('PASS independent stop, stale request, saved partial result and same-name isolation')
