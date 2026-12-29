"""Deterministic backend and direction checks without a camera or GPU."""
import json
import os
import sys
from pathlib import Path
from unittest.mock import patch
import unittest
import numpy as np
import cv2

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from src.ai.belt_inference import accelerator
from src.ai.object_detector import YOLOv8WorldObjectDetector
from src.ai.base import BoundingBox
from src.geometry.virtual_line import VirtualLine

MODEL = 'yolov8s-worldv2_industrial.onnx'


class FakeSession:
    def get_inputs(self):
        return [type('Input', (), {'name':'images'})()]

    def run(self, _, args):
        self.input = args['images']
        return [np.zeros((1, 6, 4), dtype=np.float32)]


class Tests(unittest.TestCase):
    def test_exact_input(self):
        frame = np.random.default_rng(42).integers(0,256,(1296,2304,3),dtype=np.uint8)
        d = YOLOv8WorldObjectDetector()
        d.session = FakeSession()
        d.input_size = 640
        for roi in [None, BoundingBox(.473,.095,.765,.966)]:
            x,y,r,b = roi.to_pixel(2304,1296) if roi else (0,0,2304,1296)
            s = 640/max(r-x,b-y)
            w,h = int((r-x)*s),int((b-y)*s)
            padded = np.full((640,640,3),114.0,dtype=np.float32)
            padded[:h,:w] = cv2.resize(frame[y:b,x:r],(w,h))
            old = cv2.cvtColor(padded.astype(np.uint8),cv2.COLOR_BGR2RGB).astype(np.float32)/255
            d.detect(frame,roi=roi)
            np.testing.assert_array_equal(d.session.input, old.transpose(2,0,1)[None,...])

    def test_disabled(self):
        with patch.dict(os.environ,SANGAM_CPU_ONLY='1'):
            self.assertIsNone(accelerator(MODEL))
        self.assertIsNone(accelerator('other.onnx'))

    def test_retry_same_frame(self):
        with patch.dict(os.environ,SANGAM_CPU_ONLY='0'):
            backend = accelerator(MODEL)
        def broken(_):
            raise RuntimeError('unavailable')
        backend.gpu = broken
        backend.started = True
        cpu = FakeSession()
        sample = np.ones((1,3,2,2))
        backend.run(cpu,'images',sample)
        self.assertIs(cpu.input,sample)
        self.assertIsNone(backend.gpu)

    def test_loadout(self):
        profile = json.loads((ROOT.parent/'portable/imou/IMOU-Belt.json').read_text())
        line = profile['line']
        p1,p2 = line['p1'], line['p2']
        if line['flip']:
            p1,p2 = p2,p1
        self.assertLess(VirtualLine(*p1,*p2).ny,0)
        self.assertEqual(profile['ai_config']['model']['frame_stride'],1)
        self.assertEqual(profile['ai_config']['roi']['bounds'],[.473,.095,.765,.966])


if __name__=='__main__':
    unittest.main()
