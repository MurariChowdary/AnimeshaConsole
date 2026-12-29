"""Optional full precision GPU inference for the industrial sack model."""
import logging
import os
from pathlib import Path
from statistics import median
import threading
import time
import numpy as np

log = logging.getLogger("animesha.belt.inference")


class BeltInference:
    """Keep using the CPU until a faster device passes a same-frame comparison."""
    def __init__(self, model_path):
        self.path = str(model_path)
        self.engine = "ONNX CPU"
        self.gpu = None
        self.started = False
        self.times = []
        self.slow = 0
        self.ready = threading.Event()

    def _prepare(self, blob, reference):
        try:
            import openvino as ov
            core = ov.Core()
            if not any(d.split('.')[0] == 'GPU' for d in core.available_devices):
                return
            model = core.compile_model(self.path, "GPU", {
                "INFERENCE_PRECISION_HINT":"f32", "PERFORMANCE_HINT":"LATENCY"})
            candidate = model([blob])[0]
            if (candidate.shape != reference.shape or not np.isfinite(candidate).all()
                    or not np.allclose(candidate[:,4:], reference[:,4:], atol=1e-4, rtol=1e-4)
                    or not np.allclose(candidate[:,:4], reference[:,:4], atol=.25, rtol=1e-4)):
                log.warning("GPU output outside tolerance. Keeping CPU.")
                return
            samples = []
            for _ in range(4):
                t = time.perf_counter()
                model([blob])
                samples.append(time.perf_counter()-t)
            self.baseline = median(self.times)
            if median(samples) < .90*self.baseline:
                self.engine = "OpenVINO GPU FP32"
                self.gpu = model
                log.info("Sack model switched to GPU FP32 (%.0f vs %.0f ms)",
                         1000*median(samples), 1000*self.baseline)
        except Exception as exc:
            log.info("Using ONNX CPU. Optional GPU unavailable: %s", exc)
        finally:
            self.ready.set()

    def run(self, session, name, blob):
        gpu = self.gpu
        if gpu is not None:
            try:
                t = time.perf_counter()
                output = gpu([blob])[0]
                self.slow = self.slow+1 if time.perf_counter()-t > self.baseline*1.25 else 0
                if self.slow < 10 and np.isfinite(output).all():
                    return output
            except Exception as exc:
                log.warning("GPU failed. Retrying frame on CPU: %s", exc)
            self.engine = "ONNX CPU"
            self.gpu = None
        t = time.perf_counter()
        output = session.run(None, {name:blob})[0]
        if not self.started:
            self.times.append(time.perf_counter()-t)
            if len(self.times) == 4:
                self.started = True
                threading.Thread(target=self._prepare, args=(blob.copy(), output.copy()),
                                 daemon=True, name="belt-gpu-check").start()
        return output


def accelerator(path):
    if (Path(path).name.lower() == "yolov8s-worldv2_industrial.onnx"
            and os.environ.get("SANGAM_CPU_ONLY") != "1"):
        return BeltInference(path)
    return None
