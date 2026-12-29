"""
Isolated Benchmark Database Subsystem for AnimeshaAI.
Manages data/test_benchmarks.db with strict isolation from production databases.
Enforces foreign keys, WAL mode, transaction safety, and schema migrations.
"""

import os
import sqlite3
import json
import logging
from typing import Dict, Any, List, Optional
import threading

log = logging.getLogger("animesha.benchmarking.db")

SCHEMA_SQL = """
PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;

-- 1. Model Registry Metadata
CREATE TABLE IF NOT EXISTS model_registry_meta (
    model_id TEXT PRIMARY KEY,
    display_name TEXT NOT NULL,
    capability TEXT NOT NULL,
    file_name TEXT NOT NULL,
    input_resolution TEXT NOT NULL,
    classes_json TEXT,
    default_confidence REAL,
    default_nms REAL,
    file_size_bytes INTEGER,
    sha256 TEXT,
    is_verified INTEGER DEFAULT 0,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- 2. Test Videos Catalog
CREATE TABLE IF NOT EXISTS test_videos (
    video_id TEXT PRIMARY KEY,
    filename TEXT NOT NULL,
    file_path TEXT NOT NULL,
    file_size_bytes INTEGER NOT NULL,
    sha256 TEXT NOT NULL UNIQUE,
    duration_sec REAL NOT NULL,
    total_frames INTEGER NOT NULL,
    fps REAL NOT NULL,
    width INTEGER NOT NULL,
    height INTEGER NOT NULL,
    tags TEXT,  -- comma-separated tags e.g. "conveyor,portrait,sacks"
    uploaded_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- 3. Ground Truth Annotations
CREATE TABLE IF NOT EXISTS ground_truth_annotations (
    annotation_id TEXT PRIMARY KEY,
    video_id TEXT NOT NULL,
    expected_total_count INTEGER NOT NULL,
    expected_in_count INTEGER NOT NULL,
    expected_out_count INTEGER NOT NULL,
    frame_annotations_json TEXT,  -- Optional JSON for IoU frame bounding boxes
    annotator_notes TEXT,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY(video_id) REFERENCES test_videos(video_id) ON DELETE CASCADE
);

-- 4. Benchmark Experiments
CREATE TABLE IF NOT EXISTS benchmark_experiments (
    experiment_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    description TEXT,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- 5. Benchmark Runs (Immutable Execution Record)
CREATE TABLE IF NOT EXISTS benchmark_runs (
    run_id TEXT PRIMARY KEY,
    experiment_id TEXT,
    video_id TEXT NOT NULL,
    model_id TEXT NOT NULL,
    tracker_id TEXT NOT NULL,
    status TEXT NOT NULL,  -- "QUEUED", "RUNNING", "COMPLETED", "FAILED"
    
    -- Immutable Configuration Snapshot JSON
    config_snapshot_json TEXT NOT NULL,
    
    -- Operational Performance
    execution_time_sec REAL,
    avg_fps REAL,
    avg_inference_latency_ms REAL,
    error_message TEXT,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    completed_at TIMESTAMP,
    FOREIGN KEY(video_id) REFERENCES test_videos(video_id),
    FOREIGN KEY(experiment_id) REFERENCES benchmark_experiments(experiment_id)
);

-- 6. Benchmark Metrics (Decoupled Detection vs Tracking vs Counting)
CREATE TABLE IF NOT EXISTS benchmark_metrics (
    metric_id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL UNIQUE,
    
    -- Detection Metrics
    true_positives INTEGER,
    false_positives INTEGER,
    false_negatives INTEGER,
    precision REAL,
    recall REAL,
    f1_score REAL,
    
    -- Tracking Metrics
    total_tracks_instantiated INTEGER,
    id_switches INTEGER,
    track_fragmentations INTEGER,
    
    -- Counting Metrics
    expected_count INTEGER,
    predicted_count INTEGER,
    count_error INTEGER,          -- predicted - expected
    abs_count_error INTEGER,      -- abs(predicted - expected)
    count_accuracy_pct REAL,
    direction_errors INTEGER,
    
    FOREIGN KEY(run_id) REFERENCES benchmark_runs(run_id) ON DELETE CASCADE
);

-- 7. Benchmark Crossing Events
CREATE TABLE IF NOT EXISTS benchmark_crossing_events (
    event_id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL,
    track_id INTEGER NOT NULL,
    video_timestamp_sec REAL NOT NULL,
    frame_number INTEGER NOT NULL,
    direction TEXT NOT NULL,
    class_name TEXT NOT NULL,
    confidence REAL NOT NULL,
    bbox_x1 REAL NOT NULL,
    bbox_y1 REAL NOT NULL,
    bbox_x2 REAL NOT NULL,
    bbox_y2 REAL NOT NULL,
    snapshot_filename TEXT,
    FOREIGN KEY(run_id) REFERENCES benchmark_runs(run_id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_runs_video ON benchmark_runs(video_id);
CREATE INDEX IF NOT EXISTS idx_events_run ON benchmark_crossing_events(run_id);
"""


class BenchmarkDatabase:
    """Thread-safe manager for test_benchmarks.db."""

    def __init__(self, db_path: Optional[str] = None):
        self.db_path = db_path or r"C:\Animesha\data\test_benchmarks.db"
        os.makedirs(os.path.dirname(self.db_path), exist_ok=True)
        self._local = threading.local()
        self.init_db()

    def get_connection(self) -> sqlite3.Connection:
        if not hasattr(self._local, "conn") or self._local.conn is None:
            conn = sqlite3.connect(self.db_path, timeout=30.0)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode = WAL;")
            conn.execute("PRAGMA foreign_keys = ON;")
            self._local.conn = conn
        return self._local.conn

    def init_db(self):
        """Initializes tables and indexes."""
        conn = self.get_connection()
        with conn:
            conn.executescript(SCHEMA_SQL)
        log.info(f"Initialized benchmark database at {self.db_path}")

    # Video Catalog
    def register_video(self, video_id: str, filename: str, file_path: str,
                       file_size_bytes: int, sha256: str, duration_sec: float,
                       total_frames: int, fps: float, width: int, height: int,
                       tags: str = ""):
        conn = self.get_connection()
        with conn:
            conn.execute("""
                INSERT INTO test_videos (
                    video_id, filename, file_path, file_size_bytes, sha256,
                    duration_sec, total_frames, fps, width, height, tags
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(video_id) DO UPDATE SET
                    file_path=excluded.file_path,
                    tags=excluded.tags
            """, (video_id, filename, file_path, file_size_bytes, sha256,
                  duration_sec, total_frames, fps, width, height, tags))

    def list_videos(self) -> List[Dict[str, Any]]:
        conn = self.get_connection()
        cursor = conn.execute("SELECT * FROM test_videos ORDER BY uploaded_at DESC")
        return [dict(row) for row in cursor.fetchall()]

    def get_video(self, video_id: str) -> Optional[Dict[str, Any]]:
        conn = self.get_connection()
        cursor = conn.execute("SELECT * FROM test_videos WHERE video_id = ?", (video_id,))
        row = cursor.fetchone()
        return dict(row) if row else None

    # Ground Truth Annotations
    def set_ground_truth(self, annotation_id: str, video_id: str,
                         expected_total: int, expected_in: int, expected_out: int,
                         notes: str = "", frame_annotations: Optional[List[Dict[str, Any]]] = None):
        conn = self.get_connection()
        fa_json = json.dumps(frame_annotations) if frame_annotations else None
        with conn:
            conn.execute("""
                INSERT INTO ground_truth_annotations (
                    annotation_id, video_id, expected_total_count,
                    expected_in_count, expected_out_count,
                    frame_annotations_json, annotator_notes
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(annotation_id) DO UPDATE SET
                    expected_total_count=excluded.expected_total_count,
                    expected_in_count=excluded.expected_in_count,
                    expected_out_count=excluded.expected_out_count,
                    frame_annotations_json=excluded.frame_annotations_json,
                    annotator_notes=excluded.annotator_notes,
                    updated_at=CURRENT_TIMESTAMP
            """, (annotation_id, video_id, expected_total, expected_in, expected_out, fa_json, notes))

    def get_ground_truth(self, video_id: str) -> Optional[Dict[str, Any]]:
        conn = self.get_connection()
        cursor = conn.execute("SELECT * FROM ground_truth_annotations WHERE video_id = ? ORDER BY updated_at DESC LIMIT 1", (video_id,))
        row = cursor.fetchone()
        if not row:
            return None
        res = dict(row)
        if res.get("frame_annotations_json"):
            res["frame_annotations"] = json.loads(res["frame_annotations_json"])
        else:
            res["frame_annotations"] = None
        # Ensure standard keys for seamless UI and API compatibility
        if "expected_total_count" in res:
            res["expected_total"] = res["expected_total_count"]
        if "expected_in_count" in res:
            res["expected_in"] = res["expected_in_count"]
        if "expected_out_count" in res:
            res["expected_out"] = res["expected_out_count"]
        return res

    # Benchmark Runs
    def create_run(self, run_id: str, video_id: str, model_id: str, tracker_id: str,
                   config_snapshot: Dict[str, Any], experiment_id: Optional[str] = None):
        conn = self.get_connection()
        with conn:
            conn.execute("""
                INSERT INTO benchmark_runs (
                    run_id, experiment_id, video_id, model_id, tracker_id,
                    status, config_snapshot_json
                ) VALUES (?, ?, ?, ?, ?, 'QUEUED', ?)
            """, (run_id, experiment_id, video_id, model_id, tracker_id, json.dumps(config_snapshot)))

    def update_run_status(self, run_id: str, status: str,
                          execution_time_sec: Optional[float] = None,
                          avg_fps: Optional[float] = None,
                          avg_latency_ms: Optional[float] = None,
                          error_message: Optional[str] = None):
        conn = self.get_connection()
        with conn:
            conn.execute("""
                UPDATE benchmark_runs SET
                    status = ?,
                    execution_time_sec = coalesce(?, execution_time_sec),
                    avg_fps = coalesce(?, avg_fps),
                    avg_inference_latency_ms = coalesce(?, avg_inference_latency_ms),
                    error_message = ?,
                    completed_at = CASE WHEN ? IN ('COMPLETED', 'FAILED') THEN CURRENT_TIMESTAMP ELSE completed_at END
                WHERE run_id = ?
            """, (status, execution_time_sec, avg_fps, avg_latency_ms, error_message, status, run_id))

    def save_run_metrics(self, metric_id: str, run_id: str,
                         tp: Optional[int], fp: Optional[int], fn: Optional[int],
                         precision: Optional[float], recall: Optional[float], f1: Optional[float],
                         total_tracks: int, id_switches: int,
                         expected_count: Optional[int], predicted_count: int,
                         count_error: Optional[int], count_acc_pct: Optional[float]):
        conn = self.get_connection()
        abs_err = abs(count_error) if count_error is not None else None
        with conn:
            conn.execute("""
                INSERT INTO benchmark_metrics (
                    metric_id, run_id, true_positives, false_positives, false_negatives,
                    precision, recall, f1_score, total_tracks_instantiated, id_switches,
                    expected_count, predicted_count, count_error, abs_count_error, count_accuracy_pct
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(run_id) DO UPDATE SET
                    true_positives=excluded.true_positives,
                    false_positives=excluded.false_positives,
                    false_negatives=excluded.false_negatives,
                    precision=excluded.precision,
                    recall=excluded.recall,
                    f1_score=excluded.f1_score,
                    total_tracks_instantiated=excluded.total_tracks_instantiated,
                    id_switches=excluded.id_switches,
                    expected_count=excluded.expected_count,
                    predicted_count=excluded.predicted_count,
                    count_error=excluded.count_error,
                    abs_count_error=excluded.abs_count_error,
                    count_accuracy_pct=excluded.count_accuracy_pct
            """, (metric_id, run_id, tp, fp, fn, precision, recall, f1,
                  total_tracks, id_switches, expected_count, predicted_count,
                  count_error, abs_err, count_acc_pct))

    def record_crossing_event(self, event_id: str, run_id: str, track_id: int,
                              timestamp_sec: float, frame_num: int, direction: str,
                              class_name: str, confidence: float,
                              bbox: tuple, snapshot_filename: Optional[str] = None):
        conn = self.get_connection()
        with conn:
            conn.execute("""
                INSERT INTO benchmark_crossing_events (
                    event_id, run_id, track_id, video_timestamp_sec, frame_number,
                    direction, class_name, confidence, bbox_x1, bbox_y1, bbox_x2, bbox_y2,
                    snapshot_filename
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (event_id, run_id, int(track_id), float(timestamp_sec), int(frame_num), str(direction),
                  str(class_name), float(confidence), float(bbox[0]), float(bbox[1]), float(bbox[2]), float(bbox[3]), snapshot_filename))

    def get_run_details(self, run_id: str) -> Optional[Dict[str, Any]]:
        conn = self.get_connection()
        cursor = conn.execute("""
            SELECT r.*, m.precision, m.recall, m.f1_score, m.expected_count,
                   m.predicted_count, m.count_error, m.abs_count_error, m.count_accuracy_pct,
                   m.total_tracks_instantiated, m.id_switches
            FROM benchmark_runs r
            LEFT JOIN benchmark_metrics m ON r.run_id = m.run_id
            WHERE r.run_id = ?
        """, (run_id,))
        row = cursor.fetchone()
        if not row:
            return None
        res = dict(row)
        res["config_snapshot"] = json.loads(res["config_snapshot_json"])
        
        # Load crossing events
        ev_cursor = conn.execute("SELECT * FROM benchmark_crossing_events WHERE run_id = ? ORDER BY video_timestamp_sec ASC", (run_id,))
        ev_list = []
        import struct
        for r in ev_cursor.fetchall():
            rd = dict(r)
            for k in ("bbox_x1", "bbox_y1", "bbox_x2", "bbox_y2"):
                if isinstance(rd[k], bytes):
                    try:
                        rd[k] = float(struct.unpack("f", rd[k])[0] if len(rd[k]) == 4 else struct.unpack("d", rd[k])[0])
                    except Exception:
                        rd[k] = 0.0
                elif rd[k] is not None:
                    rd[k] = float(rd[k])
            ev_list.append(rd)
        res["crossing_events"] = ev_list
        return res
