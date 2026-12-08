"""Per-frame face pipeline: Detection -> Embedding -> Matching.

This is the Phase 1 (laptop webcam) implementation of stages 4-7 of the
architecture in person-detection-system-journey.md.

Deviation from the target edge stack, deliberate and temporary: the doc's
pipeline runs YOLOX person detection first and crops faces out of each person
box. On a CPU-only laptop that costs 150-400ms/frame for no benefit at this
stage, so Phase 1 detects faces directly with YuNet. The person-detection
stage slots in ahead of `detect()` later without changing anything below it.

Model choices follow the same licensing rule that picked YOLOX over YOLOv8
(section 6): YuNet and SFace both ship inside OpenCV itself, with permissively
licensed weights in OpenCV Zoo -- $0, no negotiation, no AGPL obligation.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np

UNKNOWN = "Unknown"

# Claiming someone is a *named* person needs a bar the evidence can actually
# clear. 0.50 could not: measured on this repo's own gallery, two photos of the
# same person score a *median* 0.490, so the bar sat on top of the median and
# naming was a coin flip per frame. Measured against 30 hand-labelled doorway
# crops of two household members, 0.50 named 53% of them -- every miss minting
# or feeding an Unknown-NNN, which is what inflated a two-person morning into
# eighteen "distinct people".
#
# What makes a lower bar safe is Gallery.match() scoring against a person's
# *centroid* rather than their best single photo (see gallery.py). Best-of-N
# lets one unlucky enrolment image of A sit 0.516 away from B -- above the old
# bar. Centroids drop that worst impostor pair to 0.473 while lifting the
# genuine median to 0.616, and flip-TTA in embed() adds a little more.
#
# Measured on those same 30 crops, centroid + TTA:
#
#     0.50  ->  67% named, 0 wrong
#     0.44  ->  80% named, 0 wrong
#     0.40  ->  83% named, 0 wrong      <- here
#     0.34  ->  90% named, 0 wrong, but under the 0.473 impostor ceiling
#
# 0.40 keeps the failure mode "Unknown", never a confident wrong name, while
# naming 1.6x as many real sightings as 0.50 did. Below ~0.38 the margin to
# that impostor ceiling stops being comfortable.
DEFAULT_MATCH_THRESHOLD = 0.40

# How far the best-matching person must beat the runner-up before the match is
# trusted. A high score is not the same as a confident one: when two enrolled
# people genuinely resemble each other -- this household has two adult men with
# dark-rimmed glasses and beards -- a degraded crop of one lands near *both*
# centroids, and whichever wins is close to arbitrary.
#
# That is not hypothetical. A crop of one of them scored 0.309 against the
# other and 0.240 against himself: the wrong man won by 0.069, and on a longer
# appearance the running average carried it over the naming bar and logged a
# confident wrong name.
#
# Measured on 40 ground-truthed crops off this camera, the separation is clean:
#
#     correct matches   margin never below 0.127 (median 0.261)
#     the wrong match   margin 0.069
#
# So 0.10 sits in the gap: it rejected the wrong name and cost none of the 39
# correct ones. Unlike raising --threshold, this costs nothing on a face the
# gallery is actually sure about, however low its absolute score -- it only
# refuses to guess between two people who look alike.
DEFAULT_MIN_MARGIN = 0.10

# The best gallery score above which a face is assumed to be an *enrolled*
# person having a bad frame, rather than a new person to be registered.
#
# This band -- between this floor and the naming threshold -- is the single
# biggest source of one housemate becoming several. A face that scores 0.403
# against Akshaya is not a stranger; it is Akshaya, half-turned. Minting it a
# brand-new Unknown-NNN creates a permanent phantom person, and every later
# bad frame of Akshaya either joins that phantom or mints another. Measured on
# this repo's earlier register, 35 of 59 accumulated stranger ids sat between
# 0.40 and 0.50 against somebody enrolled -- they were nearly all housemates.
#
# Faces that genuinely belong to nobody enrolled sit lower: a man on a
# television scored 0.212-0.283, a cartoon face 0.262. The separation is not
# clean -- a badly blurred housemate can fall to 0.261 -- so this errs toward
# *not* creating people: below the floor a genuine stranger is still
# registered, above it the sighting is logged as a plain "Unknown" with no id
# and no new identity invented.
DEFAULT_STRANGER_FLOOR = 0.30

# Deciding two *unidentified* faces are the same visitor only has to separate
# one stranger from another, not pin a name on anyone -- but it is the *harder*
# comparison in practice, because both sides are doorway-camera crops. A named
# match at least has a clean enrolment photo on one side; two strangers are
# degraded on both.
#
# Measured on this repo's own captures (pairwise, crops that clear
# DEFAULT_MIN_FACE_PX): same person scores a median 0.748 and a 10th percentile
# of 0.515, while two different people score a median 0.136 and a 90th
# percentile of 0.247. Those distributions barely touch, so the bar belongs
# between them rather than underneath both:
#
#     0.25  ->  95% of same-person pairs merged, but 10.4% of *different*
#               people merged too -- which is what smeared real visitors
#               across each other's ids.
#     0.45  ->  94.3% merged, 0.7% wrongly merged.
#
# Same recall, ~15x fewer wrong merges. Note this is only true for crops above
# the size floor below; loosen that and these numbers collapse together again.
DEFAULT_UNKNOWN_THRESHOLD = 0.45

# A face this short (in pixels) is too coarse to embed reliably: SFace aligns
# everything to 112x112, so a 50px face is mostly upscaling artefacts. Those
# embeddings match almost anything, which produces both wrong names and
# needless new stranger ids -- better to ignore the face than to guess.
#
# 50 was too generous, and it was the root cause of unusable stranger ids
# rather than the threshold that got blamed for it. Same-person similarity
# measured against face height on this camera:
#
#     >= 50px   median 0.482, and different people reach 0.328 -- overlapping
#     >= 70px   median 0.748, different people reach 0.247 -- clean gap
#
# Below ~70px the embedding carries no identity worth matching on. The cost is
# real: a face further from the camera is now dropped rather than logged. It
# was never logged *correctly* before, though -- it was logged as somebody.
DEFAULT_MIN_FACE_PX = 70

# Size isn't the only way a crop can be unusable: a face tall enough to clear
# DEFAULT_MIN_FACE_PX can still be an extreme angle, motion-blurred, or badly
# lit, and that produces just as unreliable an embedding. eDifFIQA (OpenCV
# Zoo, same source and license family as the two models above) scores exactly
# that -- how usable an aligned face crop is for recognition, not how large it
# is.
#
# Measured on this repo's own captures (crops that already clear
# DEFAULT_MIN_FACE_PX, leave-one-out against every other real crop of the same
# person): the quality score predicts how well a crop's embedding actually
# matches its own person (correlation 0.43) noticeably better than pixel
# height does (0.19). The clearest case: a 115px face -- comfortably past the
# size floor -- scored quality 0.135, the lowest in the dataset, and its
# embedding matched real photos of that same person at only 0.23 similarity
# against a normal ~0.48. It was a steep side angle in dim light; nothing
# about its size would have flagged it.
#
# That said, this is a real signal, not a clean one -- several of the worst
# *actual* mismatches in the dataset scored mid-range quality, so a strict
# cutoff here would discard plenty of perfectly usable crops without catching
# most of the bad ones. The floor is set low on purpose: it removes the clear,
# severe failures (like the one above) rather than chasing separation on a
# noisy middle band. --min-face-px stays the primary filter; this catches what
# it structurally can't.
DEFAULT_MIN_QUALITY = 0.20

DETECTOR_FILE = "face_detection_yunet_2023mar.onnx"
RECOGNIZER_FILE = "face_recognition_sface_2021dec.onnx"
QUALITY_FILE = "ediffiqa_tiny_jun2024.onnx"
EXPRESSION_FILE = "emotion-ferplus-8.onnx"
EXPRESSION_LABELS = (
    "Neutral",
    "Happy",
    "Surprised",
    "Sad",
    "Angry",
    "Disgusted",
    "Fearful",
    "Contempt",
)


@dataclass
class Face:
    """One detected face, plus whatever the pipeline has worked out about it."""

    box: tuple[int, int, int, int]  # x, y, w, h in frame pixels
    score: float  # detector confidence
    landmarks: np.ndarray  # (5, 2) eyes, nose, mouth corners
    row: np.ndarray  # raw YuNet row; alignCrop needs it verbatim
    name: str = UNKNOWN
    similarity: float = 0.0  # cosine similarity to the matched gallery face
    embedding: np.ndarray | None = None  # kept so strangers can be told apart
    quality: float | None = None  # eDifFIQA score on the aligned crop; see DEFAULT_MIN_QUALITY
    # Filled in by identify() when a tracker is supplied -- see track.py.
    # track_embedding is this appearance's running average (better evidence
    # than any one frame); track_frames is how many frames back it goes.
    track_embedding: np.ndarray | None = None
    track_id: int | None = None
    track_frames: int = 0
    # True when the gallery found somebody close enough to name but could not
    # say which of two look-alikes it was. Such a face is almost certainly an
    # enrolled person and must never be minted a stranger id -- see
    # DEFAULT_STRANGER_FLOOR and Gallery.match_detail().
    ambiguous: bool = False
    # Who this face scored highest against, whatever the verdict. Set even
    # when the face is left Unknown, so a review queue can say who it nearly
    # was instead of showing an anonymous crop.
    candidate: str | None = None
    expression: str | None = None
    expression_confidence: float = 0.0

    @property
    def identified(self) -> bool:
        return self.name != UNKNOWN


def crop_face(frame: np.ndarray, face: Face, padding: float = 0.4) -> np.ndarray:
    """Cut a face out of the frame, keeping some context around it.

    The padding is not cosmetic: a crop tight to the detector box often fails to
    re-detect later, which would make a saved image useless for enrolment.
    """
    height, width = frame.shape[:2]
    x, y, w, h = face.box
    pad_x, pad_y = int(w * padding), int(h * padding)
    x0, y0 = max(x - pad_x, 0), max(y - pad_y, 0)
    x1, y1 = min(x + w + pad_x, width), min(y + h + pad_y, height)
    return frame[y0:y1, x0:x1]


def l2_normalize(vector: np.ndarray) -> np.ndarray:
    """Scale to unit length so a dot product is a cosine similarity."""
    norm = np.linalg.norm(vector)
    return vector if norm == 0 else vector / norm


class FacePipeline:
    """Loads both models once, then runs detect / embed / identify per frame."""

    def __init__(
        self,
        models_dir: str | Path = "models",
        score_threshold: float = 0.9,
        nms_threshold: float = 0.3,
        match_threshold: float = DEFAULT_MATCH_THRESHOLD,
        min_margin: float = DEFAULT_MIN_MARGIN,
    ) -> None:
        models_dir = Path(models_dir)
        detector_path = models_dir / DETECTOR_FILE
        recognizer_path = models_dir / RECOGNIZER_FILE
        quality_path = models_dir / QUALITY_FILE
        for path in (detector_path, recognizer_path, quality_path):
            if not path.exists():
                raise FileNotFoundError(
                    f"Model not found: {path}\nRun: python -m src.download_models"
                )

        self.detector = cv2.FaceDetectorYN.create(
            str(detector_path), "", (320, 320), score_threshold, nms_threshold, 5000
        )
        self.recognizer = cv2.FaceRecognizerSF.create(str(recognizer_path), "")
        # eDifFIQA has no dedicated OpenCV wrapper (unlike the two above), so
        # it's a plain DNN net -- readNetFromONNX plus the preprocessing its
        # own reference implementation uses (BGR->RGB, scaled to [-1, 1]).
        self.quality_net = cv2.dnn.readNetFromONNX(str(quality_path))
        self.match_threshold = match_threshold
        self.min_margin = min_margin
        self._input_size: tuple[int, int] | None = None
        self.expression_session = None
        self.expression_input: str | None = None
        expr_path = models_dir / EXPRESSION_FILE
        if expr_path.is_file():
            try:
                import onnxruntime as ort
                opts = ort.SessionOptions()
                opts.intra_op_num_threads = 2
                opts.inter_op_num_threads = 1
                opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
                self.expression_session = ort.InferenceSession(
                    str(expr_path), opts, providers=["CPUExecutionProvider"]
                )
                self.expression_input = self.expression_session.get_inputs()[0].name
            except Exception:
                self.expression_session = None
                self.expression_input = None

    def detect(self, frame: np.ndarray) -> list[Face]:
        """Find every face in a BGR frame."""
        height, width = frame.shape[:2]
        # YuNet must be told the frame size; only re-set it when it changes.
        if self._input_size != (width, height):
            self.detector.setInputSize((width, height))
            self._input_size = (width, height)

        _, raw = self.detector.detect(frame)
        if raw is None:
            return []

        faces = []
        for row in raw:
            x, y, w, h = row[:4].astype(int)
            faces.append(
                Face(
                    box=(x, y, w, h),
                    score=float(row[-1]),
                    landmarks=row[4:14].reshape(5, 2),
                    row=row,
                )
            )
        return faces

    def embed(
        self, frame: np.ndarray, face: Face, aligned: np.ndarray | None = None
    ) -> np.ndarray:
        """Turn one face into a 128-number fingerprint.

        alignCrop uses the landmarks to rotate and scale the face to a canonical
        112x112 before embedding, which is what makes the fingerprint stable
        across head tilt and distance.

        The crop is embedded twice -- as-is and mirrored -- and the two are
        averaged. A doorway camera almost never sees a face straight on, and
        the half of the face turned away carries most of the noise; averaging
        with the mirror image cancels some of it. Measured on this repo's
        gallery it lifts the same-person median from 0.616 to 0.628 without
        moving the worst impostor pair (0.473) at all, which is the shape of
        improvement worth having. It costs a second forward pass per face,
        which is a few milliseconds on CPU and invisible next to detection.
        """
        if aligned is None:
            aligned = self.recognizer.alignCrop(frame, face.row)
        straight = l2_normalize(self.recognizer.feature(aligned).flatten())
        mirrored = l2_normalize(self.recognizer.feature(cv2.flip(aligned, 1)).flatten())
        return l2_normalize(straight + mirrored)

    def classify_expression(self, aligned_bgr: np.ndarray) -> tuple[str | None, float]:
        """Classify facial expression from an aligned 112x112 face crop using FER+."""
        if self.expression_session is None or self.expression_input is None:
            return None, 0.0
        gray = cv2.cvtColor(cv2.resize(aligned_bgr, (64, 64)), cv2.COLOR_BGR2GRAY)
        blob = gray.astype(np.float32)[None, None, :, :]
        logits = self.expression_session.run(None, {self.expression_input: blob})[0][0]
        exp_l = np.exp(logits - np.max(logits))
        probs = exp_l / exp_l.sum()
        idx = int(np.argmax(probs))
        label = EXPRESSION_LABELS[idx] if idx < len(EXPRESSION_LABELS) else None
        return label, round(float(probs[idx]), 4)

    def quality(self, frame: np.ndarray, face: Face) -> float:
        """How usable this face crop is for recognition -- see DEFAULT_MIN_QUALITY.

        Runs on the same aligned 112x112 crop embed() uses, so a size check
        and a quality check are judging the same image, not two different
        crops of the face.
        """
        aligned = self.recognizer.alignCrop(frame, face.row)
        blob = cv2.dnn.blobFromImage(
            aligned, scalefactor=1 / 127.5, size=(112, 112),
            mean=(127.5, 127.5, 127.5), swapRB=True, crop=False,
        )
        self.quality_net.setInput(blob)
        return float(self.quality_net.forward().squeeze())

    def identify(
        self,
        frame: np.ndarray,
        faces: list[Face],
        gallery,
        tracker=None,
        min_name_frames: int = 1,
    ) -> list[Face]:
        """Fill in name + similarity on each face, in place.

        With a `tracker`, the name is decided on the average of the embeddings
        seen so far in this appearance rather than on this one frame -- see
        track.py's observe(). face.embedding stays the single-frame vector
        either way: the stranger register wants genuinely different looks as
        representatives, and feeding it averages would flatten exactly the
        variety that makes a cluster robust.
        """
        for face in faces:
            aligned = self.recognizer.alignCrop(frame, face.row)
            embedding = self.embed(frame, face, aligned=aligned)
            if self.expression_session is not None:
                face.expression, face.expression_confidence = self.classify_expression(aligned)
            for_matching = embedding
            if tracker is not None:
                for_matching, face.track_id, face.track_frames = tracker.observe(
                    face.box, frame.shape, embedding
                )
                face.track_embedding = for_matching
            name, similarity, face.ambiguous, face.candidate = gallery.match_detail(
                for_matching, self.match_threshold, self.min_margin
            )
            # A name is a claim about a person, not about a frame. Until this
            # appearance has been seen enough times to be a person at all, it
            # stays anonymous -- the same bar new stranger ids have to clear,
            # and for the same reason: the running average is excellent
            # evidence by its third frame and barely evidence at all on its
            # first.
            if tracker is not None and face.track_frames < min_name_frames:
                name, similarity = UNKNOWN, similarity
            face.embedding = embedding
            face.name = name
            face.similarity = similarity
        return faces

    @staticmethod
    def largest(faces: list[Face]) -> Face | None:
        """The closest face to the camera -- used when enrolling one person."""
        if not faces:
            return None
        return max(faces, key=lambda f: f.box[2] * f.box[3])
