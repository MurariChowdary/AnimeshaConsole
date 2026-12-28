"""Day boundaries are local to the conveyor PC. Never split a named order."""
from collections import deque
from statistics import median
import hashlib
import json


def daily_delivery(store, slot, now):
    ref = f"{slot}-{now:%Y%m%d}"
    db = store.connection
    with db:
        # Also close a previous day left open by power loss.
        db.execute("""UPDATE deliveries SET ended=? WHERE camera_id=? AND ended IS NULL
                      AND substr(ref,1,?)=? AND substr(ref,?) GLOB '[0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9]'
                      AND ref < ?""",
                   (now.isoformat(timespec="seconds"), slot, len(slot)+1, slot+"-", len(slot)+2, ref))
        row = db.execute("SELECT id FROM deliveries WHERE ref=? AND camera_id=?", (ref,slot)).fetchone()
        if row:
            db.execute("UPDATE deliveries SET ended=NULL WHERE id=?", (row[0],))
            return row[0]
        return db.execute("INSERT INTO deliveries(ref,camera_id,started) VALUES(?,?,?)",
                          (ref, slot, now.isoformat(timespec="seconds"))).lastrowid


def review_path(db, slot):
    return db.parent / ("review-" + hashlib.sha256(slot.encode()).hexdigest()[:24] + ".json")


def mark_boundaries(frame, tracks):
    """Segment only overlapping confirmed instances for visual review.
    The image must never create a second track from a single model observation.
    """
    import cv2
    import numpy as np
    live = [t for t in tracks if t.hits >= 3 and not t.time_since_update]
    h,w = frame.shape[:2]
    for i, a in enumerate(live):
        for b in live[i+1:]:
            if a.box.iou(b.box) < .12:
                continue
            x,y,r,d = a.box.to_pixel(w,h)
            u,v,s,t = b.box.to_pixel(w,h)
            x0,y0 = min(x,u),min(y,v)
            crop = frame[y0:max(d,t), x0:max(r,s)]
            if min(crop.shape[:2]) < 16:
                continue
            seeds = np.zeros(crop.shape[:2],np.uint8)
            seeds[y-y0:d-y0,x-x0:r-x0] += 1
            seeds[v-y0:t-y0,u-x0:s-x0] += 2
            markers = np.where(seeds==3,0,np.where(seeds==0,3,seeds)).astype(np.int32)
            if not (np.any(markers==1) and np.any(markers==2)):
                continue
            cv2.watershed(np.ascontiguousarray(crop),markers)
            crop[(markers==-1) & (seeds==3)] = (0,190,255)


class StackReview:
    """A review hint only. Never turn an ambiguous silhouette into extra counts."""
    def __init__(self):
        self.samples = deque(maxlen=40)
        self.seen = deque(maxlen=100)
        self.streak = 0
        self.last = None

    def observe(self, tracks, now):
        live = [t for t in tracks if t.hits >= 3 and not t.time_since_update]
        overlapping = any(a.box.iou(b.box) >= .12 for i,a in enumerate(live) for b in live[i+1:])
        big = len(self.samples) >= 8 and any(t.box.area > 1.8*median(self.samples) for t in live)
        if len(live)==1 and not big and live[0].track_id not in self.seen:
            self.seen.append(live[0].track_id)
            self.samples.append(live[0].box.area)
        self.streak = self.streak + 1 if overlapping or big else 0
        if self.streak >= 2 and (self.last is None or (now-self.last).total_seconds() >= 5):
            self.last = now
            return {"time":now.isoformat(timespec="seconds"),
                    "reason":"Overlapping tracks" if overlapping else "Large silhouette, possible stack"}

    def save(self, path, alert):
        try:
            alerts = json.loads(path.read_text())
        except (OSError, ValueError):
            alerts = []
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps([alert]+alerts[:99]))
        tmp.replace(path)
