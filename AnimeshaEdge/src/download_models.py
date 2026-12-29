"""Fetch the ONNX models from OpenCV Zoo into models/.

Run once after cloning:  python -m src.download_models
Optional extras:         python -m src.download_models --ocr
"""

from __future__ import annotations

import argparse
import sys
import urllib.request
from pathlib import Path

BASE = "https://github.com/opencv/opencv_zoo/raw/main/models"
MODELS = {
    # YuNet face detector -- tiny (227 KB), runs comfortably on CPU.
    "face_detection_yunet_2023mar.onnx": f"{BASE}/face_detection_yunet/face_detection_yunet_2023mar.onnx",
    # SFace recognizer -- produces the 128-d fingerprint used for matching.
    "face_recognition_sface_2021dec.onnx": f"{BASE}/face_recognition_sface/face_recognition_sface_2021dec.onnx",
    # eDifFIQA -- scores how usable an aligned crop is, independent of size.
    "ediffiqa_tiny_jun2024.onnx": f"{BASE}/face_image_quality_assessment_ediffiqa/ediffiqa_tiny_jun2024.onnx",
    # YOLOX-s -- person detection for the counting chain (src/detect.py).
    # Only the fp32 weights: the zoo's int8 build loads and runs through
    # cv2.dnn but returns an all-zero objectness head, so it detects nothing
    # while looking perfectly healthy. See detect.py.
    "object_detection_yolox_2022nov.onnx": f"{BASE}/object_detection_yolox/object_detection_yolox_2022nov.onnx",
    # YoutuReID -- whole-body appearance embedding for visit de-duplication
    # (src/reid.py). Only needed for `count --reid`; 102 MB, the largest file
    # here by some way.
    "person_reid_youtu_2021nov.onnx": f"{BASE}/person_reid_youtureid/person_reid_youtu_2021nov.onnx",
    # FER+ facial expression classifier (ONNX Model Zoo, MIT) -- lightweight ~5-15ms CPU head.
    "emotion-ferplus-8.onnx": "https://github.com/onnx/models/raw/main/validated/vision/body_analysis/emotion_ferplus/model/emotion-ferplus-8.onnx",
}

# Reading printed text off belt items (src/item_text.py). Optional, so a plain
# download stays the size it was: nothing else needs these, and item_text
# reports itself unavailable rather than failing when they are missing.
# Both are Apache-2.0 per their model cards in the zoo (the LICENSE file in
# each model's directory).
OCR_MODELS = {
    # PP-OCRv3 English text detector (2.4 MB) -- finds where the text is, as
    # rotated boxes, so a sack lying askew still yields its lines.
    "text_detection_en_ppocrv3_2023may.onnx": f"{BASE}/text_detection_ppocr/text_detection_en_ppocrv3_2023may.onnx",
    # CRNN English recogniser (34 MB) -- reads one line: digits and a-z only,
    # case-insensitive, which is all a sack's brand/weight print needs.
    "text_recognition_CRNN_EN_2021sep.onnx": f"{BASE}/text_recognition_crnn/text_recognition_CRNN_EN_2021sep.onnx",
}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Fetch the ONNX models into models/.")
    parser.add_argument("--ocr", action="store_true",
                        help="also fetch the text detector + recogniser for src/item_text.py")
    args = parser.parse_args(argv)

    models_dir = Path(__file__).resolve().parent.parent / "models"
    models_dir.mkdir(exist_ok=True)

    wanted = dict(MODELS)
    if args.ocr:
        wanted.update(OCR_MODELS)

    for filename, url in wanted.items():
        destination = models_dir / filename
        if destination.exists() and destination.stat().st_size > 100_000:
            print(f"already present: {filename}")
            continue
        print(f"downloading {filename} ...")
        urllib.request.urlretrieve(url, destination)
        size_mb = destination.stat().st_size / 1e6
        if size_mb < 0.1:
            print(f"  WARNING: {filename} is only {size_mb:.3f} MB -- download looks wrong.")
            return 1
        print(f"  saved {size_mb:.1f} MB")

    print(f"\nModels ready in {models_dir}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
