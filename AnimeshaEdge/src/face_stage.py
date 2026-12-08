"""Finding, naming and logging faces -- one of the jobs a camera can take on.

    Frame -> Face Detection -> size / quality gates -> Embedding -> Matching
          -> stranger ids (optional) -> Event Storage

This is the body of what used to be app.py's frame loop, moved here so that a
camera can identify people *alongside* its other jobs (see run.py) -- counting
a door and naming the workers who walk through it on the same frames. How a
face is named, and how a stranger id is resolved or minted, did not change in
the move; arch-design.md draws the whole path.

Three switches decide what this stage writes, and run.py sets them from the
flags a camera was started with:

  * `strangers` -- unrecognised faces get an Unknown-NNN id from the shared
    register (strangers.py). Off, an unrecognised face is never given an
    identity of any kind.
  * `log_unknown` -- unrecognised faces are written to the event log at all.
    The face-only preset (app.py) always logs them, as it always has; a
    camera that only identifies workers does not, so a customer's face never
    reaches disk unless the camera was explicitly asked to track strangers.
  * `attendance` -- every confident name is also passed to attendance.py.
"""

from __future__ import annotations

import argparse
import time
from dataclasses import dataclass, field
from pathlib import Path

from .archive import DEFAULT_MAX_PER_PERSON, DEFAULT_MIN_CONFIDENCE, FaceArchive
from .config_store import ConfigStore
from .daycloser import maybe_close_day
from .draw import draw_body, draw_face
from .events import EventLog
from .gallery import Gallery
from .merge_strangers import apply_merges, reclaim_named
from .pipeline import (
    DEFAULT_MATCH_THRESHOLD,
    DEFAULT_MIN_FACE_PX,
    DEFAULT_MIN_MARGIN,
    DEFAULT_MIN_QUALITY,
    DEFAULT_STRANGER_FLOOR,
    DEFAULT_UNKNOWN_THRESHOLD,
    Face,
    FacePipeline,
)
from .reid import DEFAULT_REID_THRESHOLD
from .s2t_sync import notify_new_data
from .strangers import (
    DEFAULT_BODY_WINDOW_MINUTES,
    BodyIndex,
    StrangerRegistry,
    body_box_for_face,
    resolve_or_rejoin,
)
from .track import DEFAULT_RECENT_LABEL_SECONDS, ContinuityTracker

# How often a live session re-checks accumulated strangers for a merge, on
# top of the one it always does at startup. Cheap even at a few hundred
# strangers (see merge_strangers.py), so this is about catching same-visitor
# drift soon after it happens, not about performance.
DEFAULT_MERGE_INTERVAL = 300.0

# Frames a brand-new face must persist for before the register will mint it an
# id of its own. Looking a face *up* still happens every frame -- this gates
# only creation, which is the irreversible half.
#
# Measured on this repo's own register: of the 200 ids minted before this
# existed, most held a single embedding, i.e. they were founded on one frame
# and never seen again. Those are the fragments that turned a two-person
# morning into eighteen "distinct people". A real visitor walking past a
# doorway camera is in frame for tens of frames, so 3 costs nothing real while
# removing the entire one-frame tail -- including faces on a television, which
# a doorway camera will happily detect and which never persist as a person
# does.
DEFAULT_MIN_TRACK_FRAMES = 3

# Frames an appearance must run for before a *name* is attached to it. The
# mirror of DEFAULT_MIN_TRACK_FRAMES above, and it exists for the same reason:
# an identity claimed off a single frame is claimed off a single noisy
# embedding. Measured here, the running average of even the six worst crops of
# one household member ranks him correctly by the second frame (0.518 vs 0.430
# for his look-alike) and decisively by the sixth (0.699 vs 0.368) -- while the
# worst single frame ranked the look-alike first. Matching the minting bar
# keeps the two consistent: below it, an appearance is nobody at all.
DEFAULT_MIN_NAME_FRAMES = 3

# Quality a crop needs before it may *found* a new stranger id, as opposed to
# merely being logged against one. Stricter than DEFAULT_MIN_QUALITY (0.20) on
# purpose, because the two decisions have very different consequences: a poor
# crop matched against an existing id costs one slightly noisy representative,
# while a poor crop that mints an id becomes the anchor every later sighting of
# that person is compared against, and a bad anchor is permanent.
#
# A degenerate embedding does not simply fail to match -- it lands near the
# middle of the space and weakly resembles *everybody*, which is worse than
# useless. This register already contains one: Unknown-005 scores 0.37-0.41
# against six unrelated ids, inside the band where real matches live.
#
# 0.35 sits above DEFAULT_MIN_QUALITY's "clearly broken" floor without
# reaching for the noisy middle band that eDifFIQA does not separate well (see
# pipeline.py). Minting is the irreversible half of this system; matching is
# free, and a visitor whose first crops are all poor is still counted -- they
# simply wait for a usable frame before getting an id of their own.
DEFAULT_MIN_MINT_QUALITY = 0.35


def add_arguments(parser: argparse.ArgumentParser) -> None:
    """The face flags. Shared by run.py's every preset, so `./start.sh`, `watch`,
    `count` and `run` accept exactly the same spelling of each one."""
    group = parser.add_argument_group(
        "Faces (with --identify, --strangers or --track-attendance)",
        "How faces are filtered, named and logged. See src/pipeline.py and MODELS.md.")
    group.add_argument("--threshold", type=float, default=DEFAULT_MATCH_THRESHOLD,
                       help=f"cosine similarity needed to claim a match (default {DEFAULT_MATCH_THRESHOLD})")
    group.add_argument("--min-margin", type=float, default=DEFAULT_MIN_MARGIN,
                       help=f"how far the best-matching person must beat the runner-up before "
                            f"the name is trusted (default {DEFAULT_MIN_MARGIN}) -- stops a "
                            f"degraded crop being named as whichever of two look-alike "
                            f"household members happens to edge ahead; 0 disables")
    group.add_argument("--min-name-frames", type=int, default=DEFAULT_MIN_NAME_FRAMES,
                       help=f"frames an appearance must run for before a name is put on it "
                            f"(default {DEFAULT_MIN_NAME_FRAMES}) -- the running average is "
                            f"strong evidence by its third frame and weak on its first; "
                            f"1 names from the first frame as before")
    group.add_argument("--body-reid", action="store_true",
                       help="with stranger ids: before registering a new person, compare their "
                            "whole-body appearance against recently-seen bodies and reuse that id "
                            "if the clothing matches -- covers the gaps where a face is turned "
                            "away, which is what splits one visitor into several. Runs only on "
                            "that path (a few times a day), not per frame, so the live preview "
                            "keeps its frame rate; see src/reid.py for the measurements")
    group.add_argument("--body-reid-threshold", type=float, default=DEFAULT_REID_THRESHOLD,
                       help=f"similarity at which two body crops are the same person "
                            f"(default {DEFAULT_REID_THRESHOLD}; measured in src/reid.py -- "
                            f"different people topped out at 0.482 over 36 real pairs)")
    group.add_argument("--body-reid-window", type=float, default=DEFAULT_BODY_WINDOW_MINUTES,
                       help=f"minutes a stored body appearance stays usable (default "
                            f"{DEFAULT_BODY_WINDOW_MINUTES:g}) -- body re-id is really clothing "
                            f"re-id, so it carries identity only until somebody changes")
    group.add_argument("--stranger-floor", type=float, default=DEFAULT_STRANGER_FLOOR,
                       help=f"best gallery score above which an unnamed face is assumed to be "
                            f"an enrolled person having a bad frame, not a new person (default "
                            f"{DEFAULT_STRANGER_FLOOR}) -- it is logged as a plain \"Unknown\" "
                            f"and never given its own id, which is what stops one housemate "
                            f"fragmenting into several; 0 registers everything as before")
    group.add_argument("--cooldown", type=int, default=30,
                       help="seconds before the same person is logged again")
    group.add_argument("--save-faces", action="store_true",
                       help="also save an audit copy of every *recognised* sighting to "
                            "data/faces/ (with stranger ids, unrecognised faces are saved either "
                            "way -- that's what puts a photo to each Unknown-NNN); gallery "
                            "untouched unless --grow-gallery is also given")
    group.add_argument("--save-unknown-only", action="store_true",
                       help="with --save-faces, drop the named audit copies again -- the "
                            "default already, if --save-faces isn't passed at all")
    group.add_argument("--save-min-confidence", type=float, default=DEFAULT_MIN_CONFIDENCE,
                       help=f"only file a recognised face if it scores at least this "
                            f"(default {DEFAULT_MIN_CONFIDENCE}) -- keeps borderline matches "
                            f"out of someone's enrolment set")
    group.add_argument("--max-per-person", type=int, default=DEFAULT_MAX_PER_PERSON,
                       help=f"stop collecting once a person has this many images "
                            f"(default {DEFAULT_MAX_PER_PERSON})")
    group.add_argument("--faces-dir", default="data/faces")
    group.add_argument("--no-stranger-ids", action="store_true",
                       help="log every unidentified face as plain \"Unknown\" instead of giving "
                            "each distinct person their own id (and capturing each only once)")
    group.add_argument("--unknown-threshold", type=float, default=DEFAULT_UNKNOWN_THRESHOLD,
                       help=f"similarity at which two unidentified faces count as the same "
                            f"person (default {DEFAULT_UNKNOWN_THRESHOLD}) -- deliberately looser "
                            f"than --threshold, since this only tells strangers apart rather "
                            f"than putting a name to anyone")
    group.add_argument("--merge-interval", type=float, default=DEFAULT_MERGE_INTERVAL,
                       help=f"seconds between automatic stranger-merge passes (default "
                            f"{DEFAULT_MERGE_INTERVAL:g}; 0 disables) -- folds Unknown-NNN ids "
                            f"whose accumulated embeddings now agree back into one, so the "
                            f"same visitor across separate sightings counts as one unique "
                            f"person without running merge_strangers.py by hand")
    group.add_argument("--min-face-px", type=int, default=DEFAULT_MIN_FACE_PX,
                       help=f"ignore faces shorter than this many pixels (default "
                            f"{DEFAULT_MIN_FACE_PX}) -- too coarse to identify or tell apart "
                            f"reliably, and they produce both wrong names and junk stranger ids")
    group.add_argument("--min-track-frames", type=int, default=DEFAULT_MIN_TRACK_FRAMES,
                       help=f"frames a new face must be seen in before it can be given its own "
                            f"Unknown-NNN (default {DEFAULT_MIN_TRACK_FRAMES}) -- a face caught "
                            f"in a single frame is one noisy embedding, and minting an identity "
                            f"off it is what turned a household of four into 200 stranger ids; "
                            f"1 restores the old per-frame behaviour")
    group.add_argument("--min-quality", type=float, default=DEFAULT_MIN_QUALITY,
                       help=f"ignore faces scoring below this on eDifFIQA (default "
                            f"{DEFAULT_MIN_QUALITY}) -- catches a face that's tall enough to "
                            f"pass --min-face-px but too blurred, angled, or badly lit to embed "
                            f"reliably; 0 disables")
    group.add_argument("--min-mint-quality", type=float, default=DEFAULT_MIN_MINT_QUALITY,
                       help=f"quality a face needs before it may found a *new* Unknown-NNN "
                            f"(default {DEFAULT_MIN_MINT_QUALITY}) -- deliberately stricter than "
                            f"--min-quality, because a poor crop is fine to log against an id "
                            f"that already exists and ruinous as the thing every later sighting "
                            f"is matched against; 0 disables")
    group.add_argument("--recent-label-seconds", type=float, default=DEFAULT_RECENT_LABEL_SECONDS,
                       help=f"how long an Unknown-NNN stays preferred after it was last on "
                            f"screen (default {DEFAULT_RECENT_LABEL_SECONDS:g}s) -- a face that "
                            f"turns away for longer than the continuity budget is re-matched "
                            f"against ids seen this recently before the whole register, which is "
                            f"what stops one visitor flipping between their own ids; 0 disables")
    group.add_argument("--grow-gallery", action="store_true",
                       help="with --save-faces, also file confidently recognised faces back "
                            "into known_faces/<Name>/ so matching improves over time. Off by "
                            "default: one wrong match puts a stranger in someone's folder and "
                            "poisons every later match against it.")
    group.add_argument("--strangers-db", default="data/strangers.db")
    group.add_argument("--landmarks", action="store_true", help="draw the 5 facial landmarks")
    group.add_argument("--rebuild", action="store_true",
                       help="re-embed known_faces/ instead of using the cache")
    group.add_argument("--known-faces", default="known_faces")
    group.add_argument("--cache", default="data/gallery.npz")


def _body_embedding(frame, face, person_detector, body_embedder):
    """A whole-body appearance vector for the person this face belongs to.

    Returns (embedding, box, estimated). `estimated` says the box came from
    proportions rather than the detector, which the preview marks differently
    because it is a much weaker claim about where the body is.

    Prefers a real person box from the detector -- the one containing this
    face's centre -- and falls back to proportions below the face when the
    detector finds nobody, which happens when the body is cut off by the frame
    edge or hidden behind furniture. The fallback can easily enclose more wall
    than person, so it is a last resort rather than the normal path.
    """
    x, y, w, h = face.box
    centre = (x + w / 2.0, y + h / 2.0)
    box = None
    for detection in person_detector.detect(frame):
        dx, dy, dw, dh = detection.box
        if dx <= centre[0] <= dx + dw and dy <= centre[1] <= dy + dh:
            box = detection.box
            break
    estimated = box is None
    if estimated:
        box = body_box_for_face(face.box, frame.shape)
    bx, by, bw, bh = box
    if bw <= 0 or bh <= 0:
        return None, box, estimated
    return body_embedder.embed(frame[by:by + bh, bx:bx + bw]), box, estimated


def _observe_body(frame, face, person_detector, body_embedder, overlays):
    """_body_embedding(), recording the box so the preview can show it.

    Appending to `overlays` is what makes an otherwise invisible stage
    visible: these are the only frames on which body re-id ran at all.
    """
    embedding, box, estimated = _body_embedding(
        frame, face, person_detector, body_embedder
    )
    overlays.append((box, "body (estimated)" if estimated else "body"))
    return embedding


@dataclass
class FaceFrame:
    """What one frame produced, for drawing and for crediting names to tracks."""

    faces: list[Face] = field(default_factory=list)
    # Detected but never identified -- too small or too low quality. Drawn so
    # you can see the camera found them; seeing them boxed and nameless is the
    # honest picture.
    dropped: list[Face] = field(default_factory=list)
    # Only ever non-empty on a frame where body re-id actually ran.
    body_overlays: list = field(default_factory=list)


class FaceStage:
    """Detects, gates, names and logs faces for one camera."""

    def __init__(
        self,
        args: argparse.Namespace,
        camera_id: str,
        *,
        events: bool,
        strangers: bool,
        log_unknown: bool,
        body_reid: bool,
        attendance=None,
        person_detector=None,
    ) -> None:
        self.args = args
        self.camera_id = camera_id
        self.log_unknown = log_unknown
        self.attendance = attendance

        self.pipeline = FacePipeline(
            args.models, match_threshold=args.threshold, min_margin=args.min_margin
        )
        self.gallery = Gallery.load_or_build(
            args.known_faces, args.cache, self.pipeline, force_rebuild=args.rebuild
        )
        if not len(self.gallery):
            print('\nNo known faces yet -- everyone will read as "Unknown".')
            print('Enroll yourself first:  python -m src.enroll --name "Your Name"\n')

        self.events = EventLog(args.db, cooldown_seconds=args.cooldown) if events else None
        self.strangers = (
            StrangerRegistry(args.strangers_db, args.unknown_threshold)
            if strangers and events else None
        )
        # Body appearance as a second key on the same stranger labels. Loaded only
        # when asked for: between them the two models are ~140MB of weights and
        # ~680ms per invocation, which is affordable precisely because this runs on
        # the mint path rather than per frame.
        self.body_index = self.body_embedder = self.person_detector = None
        if body_reid and self.strangers is not None:
            from .detect import PersonDetector
            from .reid import BodyEmbedder
            self.body_embedder = BodyEmbedder(args.models)
            # A camera that is also counting already has a person detector
            # loaded; reuse it rather than holding a second copy.
            self.person_detector = person_detector or PersonDetector(args.models)
            self.body_index = BodyIndex(
                self.strangers.connection, args.body_reid_threshold, args.body_reid_window
            )

        # Bridges the gap a single frame's embedding can fall into mid-appearance
        # (motion blur, a half-turned head, a dropped frame) -- see track.py. Always
        # built, not just when stranger ids are on: it also averages an appearance's
        # embeddings for the naming decision, which matters either way.
        self.tracker = ContinuityTracker(recent_label_seconds=args.recent_label_seconds)

        # Clean up what previous sessions left behind, before this one adds more:
        # first hand back any stranger the gallery can now name (the big one for
        # the distinct-person count -- see reclaim_named), then fold what's left
        # into near-duplicates. Order matters: reclaiming first means the merge
        # pass isn't wasting effort clustering people who already have names.
        if self.strangers is not None:
            self.tracker.forget(
                reclaim_named(self.strangers, self.gallery, Path(args.db), args.threshold)
            )
            self.tracker.relabel(apply_merges(self.strangers, Path(args.db)))
        # Crops of unrecognised faces are captured whenever those faces are
        # logged at all -- they're what puts a face to "Unknown-NNN" in
        # review/the dashboard. --save-faces additionally files an audit copy
        # of *named* matches (and, with --grow-gallery, feeds confident ones
        # back into known_faces/); neither happens unless explicitly asked for.
        self.archive = None
        if log_unknown or args.save_faces:
            self.archive = FaceArchive(
                faces_dir=args.faces_dir,
                known_faces_dir=args.known_faces,
                unknown_only=not args.save_faces or args.save_unknown_only,
                min_confidence=args.save_min_confidence,
                max_per_person=args.max_per_person,
                grow_gallery=args.grow_gallery,
            )
        # Opened unconditionally but touched almost never: reading two settings
        # once a minute. Whether anything happens is entirely config-driven
        # (site.unique_visitor_tracking), not a CLI flag -- this is meant to be
        # controlled from the console, not from how the service is launched.
        self.config_store = ConfigStore(args.config_db)

        self.saved_faces = 0
        self.saved_unknown = 0
        self.saved_to_gallery = 0
        self.unique_strangers = 0
        self.skipped_small = 0
        self.skipped_low_quality = 0
        self.skipped_brief = 0
        self.near_enrolled_count = 0
        self.body_rejoins = 0
        self.body_consulted = 0
        self.detect_ms = self.match_ms = 0.0
        self.last_merge = time.perf_counter()
        self.last_close_check = time.perf_counter()

    # -- per frame ----------------------------------------------------------

    def process(self, frame, loop_start: float) -> FaceFrame:
        """Detect, gate, name and log every face in one frame."""
        args = self.args
        events, strangers, tracker = self.events, self.strangers, self.tracker

        # --- Detection ---
        stage_start = time.perf_counter()
        faces = self.pipeline.detect(frame)
        self.detect_ms = (time.perf_counter() - stage_start) * 1000

        # A face too few pixels tall carries no reliable identity: aligning
        # it to 112x112 is mostly upscaling, and the resulting embedding
        # matches almost anything. Those are the ones that produce both
        # confident wrong names and a fresh stranger id per sighting, so
        # they are still drawn but never identified or logged.
        too_small = [f for f in faces if f.box[3] < args.min_face_px]
        faces = [f for f in faces if f.box[3] >= args.min_face_px]
        self.skipped_small += len(too_small)

        # A face tall enough to pass the size floor can still be a steep
        # angle, motion-blurred, or badly lit -- just as unreliable an
        # embedding, and invisible to a pixel check. See DEFAULT_MIN_QUALITY.
        too_low_quality: list[Face] = []
        if args.min_quality > 0:
            for face in faces:
                face.quality = self.pipeline.quality(frame, face)
            too_low_quality = [f for f in faces if f.quality < args.min_quality]
            faces = [f for f in faces if f.quality >= args.min_quality]
            self.skipped_low_quality += len(too_low_quality)

        # --- Embedding + Matching ---
        stage_start = time.perf_counter()
        self.pipeline.identify(
            frame, faces, self.gallery, tracker=tracker,
            min_name_frames=args.min_name_frames,
        )
        self.match_ms = (time.perf_counter() - stage_start) * 1000

        body_overlays: list[tuple[tuple[int, int, int, int], str]] = []

        # --- Event Storage ---
        # Crop here, before the boxes and labels are drawn on the frame, so
        # a saved face is the clean image rather than the annotated preview.
        for face in faces:
            if face.identified and self.attendance is not None:
                self.attendance.seen(face.name, self.camera_id)
            if not events:
                continue
            # A camera asked only to recognise enrolled people writes nothing
            # about anybody else -- see log_unknown in the module docstring.
            if not face.identified and not self.log_unknown:
                continue
            # Give each distinct stranger a stable id, so a repeat visit is
            # not mistaken for a new person. A brand-new label also has no
            # cooldown entry yet, so a new face is logged immediately rather
            # than waiting out the window.
            label, is_new = face.name, False
            # A face the gallery *nearly* recognised belongs to somebody
            # already enrolled, not to somebody new. Registering it would
            # create a phantom that every later bad frame of that person
            # then joins or duplicates -- the main way one housemate turns
            # into several. Log the sighting honestly as "Unknown" and
            # invent nobody.
            # `> 0` matters: a floor of 0 means "disabled", but every
            # similarity is >= 0, so testing it directly would suppress
            # every registration instead of none.
            near_enrolled = not face.identified and (
                face.ambiguous
                or (args.stranger_floor > 0 and face.similarity >= args.stranger_floor)
            )
            if near_enrolled:
                self.near_enrolled_count += 1
            if strangers is not None and not face.identified and not near_enrolled \
                    and face.embedding is not None:
                # A face in roughly the same spot as an unidentified face a
                # moment ago is almost certainly the same person, whatever
                # this one frame's embedding says -- try that before
                # asking the embedding to independently clear the bar.
                continued = tracker.continue_label(face.box, frame.shape, now=loop_start)
                # Every camera shares one register, so the id this tracker
                # is holding may have been merged or reclaimed away by a
                # *different* process, where tracker.relabel()/forget()
                # could not reach it. Continuity is only worth honouring
                # for an id that still exists; otherwise fall through and
                # let the embedding decide again.
                if continued is not None and not strangers.knows(continued):
                    continued = None
                if continued is not None:
                    label, is_new = continued, False
                    strangers.grow(continued, face.embedding)
                else:
                    # Match on the appearance's running average, which is
                    # far less noisy than this one frame, but hand the
                    # register the single frame to store -- see resolve().
                    probe = (
                        face.track_embedding
                        if face.track_embedding is not None
                        else face.embedding
                    )
                    # Two separate bars before a *new* id can be invented.
                    # Frames: a one-frame ghost is not a person. Quality:
                    # the founding crop becomes what every later sighting
                    # is matched against, so a blurred one does lasting
                    # damage -- this register already holds an id that
                    # scores 0.37-0.41 against six others, which is what a
                    # degenerate founding embedding looks like once it has
                    # settled near the middle of the space.
                    established = (
                        face.track_frames >= args.min_track_frames
                        and (face.quality is None or face.quality >= args.min_mint_quality)
                    )
                    label, is_new, rejoined = resolve_or_rejoin(
                        strangers,
                        self.body_index,
                        face_probe=probe,
                        grow_with=face.embedding,
                        prefer=tracker.recent_labels(now=loop_start),
                        body_embedding_fn=(
                            (lambda f=face: _observe_body(
                                frame, f, self.person_detector, self.body_embedder,
                                body_overlays,
                            ))
                            if self.body_index is not None
                            else None
                        ),
                        allow_mint=established,
                    )
                    if body_overlays:
                        self.body_consulted += 1
                    if rejoined:
                        self.body_rejoins += 1
                        print(f"  body appearance rejoins {label} "
                              f"-- no new id minted")
                    elif body_overlays and is_new:
                        print(f"  body appearance was unfamiliar too "
                              f"-- {label} is genuinely new")
                    if label is None:
                        # Seen in too few frames to be anybody yet. Not an
                        # error and not a miscount: the face is still drawn,
                        # it simply doesn't get an identity minted off one
                        # blurred glimpse. If it's a real visitor the next
                        # frames will establish it.
                        self.skipped_brief += 1
                        continue
                    if is_new:
                        self.unique_strangers += 1
                tracker.update(label, face.box, frame.shape, now=loop_start)

            # Capture a stranger only the first time we ever see them --
            # but always capture a near-miss, because those are the most
            # useful crops there are: each one is an enrolled person the
            # gallery could not quite place, and filing it under their
            # name is exactly what stops it happening again. Leaving them
            # picture-less made the review queue a list of anonymous rows
            # with nothing to act on.
            worth_saving = self.archive is not None and (
                face.identified or is_new or near_enrolled or strangers is None
            )

            # Bound to `f`/`l` so the callback files the face of this iteration.
            # It runs only if the cooldown lets the sighting through.
            save = (
                (lambda when, f=face, l=label: self.archive.file(frame, f, when, l))
                if worth_saving
                else None
            )

            event = events.record(
                label, face.similarity, self.camera_id, save,
                candidate=face.candidate if near_enrolled else None,
                expression=face.expression,
                expression_score=face.expression_confidence if face.expression else None,
            )
            if event:
                # Fire-and-forget, same reasoning as the counting stage's own
                # call: this never touches the network itself, and costs
                # nothing if no sync agent happens to be running.
                notify_new_data()
                expr_tag = f"  [{face.expression} {face.expression_confidence:.2f}]" if face.expression else ""
                line = f"  [{event.ts:%H:%M:%S}] {event.name}  (similarity {event.similarity:.2f}){expr_tag}"
                if is_new:
                    line += "  [NEW PERSON]"
                if near_enrolled and face.candidate:
                    line += (f"  [probably {face.candidate}"
                             f"{', too close to call' if face.ambiguous else ''}]")
                if event.image_path:
                    self.saved_faces += 1
                    if not face.identified:
                        self.saved_unknown += 1
                    elif Path(event.image_path).is_relative_to(args.known_faces):
                        self.saved_to_gallery += 1
                    line += f"  -> {event.image_path}"
                print(line)

        return FaceFrame(faces, too_small + too_low_quality, body_overlays)

    def housekeep(self, loop_start: float) -> None:
        """The periodic passes: stranger merge/reclaim and the day close."""
        args = self.args
        if (
            self.strangers is not None
            and args.merge_interval > 0
            and loop_start - self.last_merge >= args.merge_interval
        ):
            # A stranger id that has collected a few more sightings since
            # the last pass may now average out to somebody the gallery
            # knows -- check that before merging what's left.
            # Both passes rewrite labels out from under the tracker,
            # which holds its own position-keyed copy: hand it the
            # mappings or a visitor who was on screen through the pass
            # keeps being logged under an id the register just retired.
            self.tracker.forget(
                reclaim_named(self.strangers, self.gallery, Path(args.db), args.threshold)
            )
            self.tracker.relabel(apply_merges(self.strangers, Path(args.db)))
            self.last_merge = loop_start

        # Checked every 60s, not every frame -- a config read and a date
        # comparison, cheap enough to not bother gating behind a flag.
        # No-ops unless site.unique_visitor_tracking is on; see
        # daycloser.py for what "close" actually does. Several cameras at
        # one site all notice this independently and safely -- the
        # underlying close_day() is idempotent per operating period.
        if loop_start - self.last_close_check >= 60.0:
            closed = maybe_close_day(self.config_store, Path(args.db), Path(args.strangers_db))
            if closed:
                print(
                    f"\nClosed out {closed['period_date']}: "
                    f"{closed['unique_visitors']} unique visitor(s) -- "
                    f"anonymous face data for the day purged "
                    f"({closed['crops_removed']} crop(s))."
                )
            self.last_close_check = loop_start

    def reload_gallery(self) -> None:
        self.gallery = Gallery.load_or_build(
            self.args.known_faces, self.args.cache, self.pipeline, force_rebuild=True
        )

    # -- display ------------------------------------------------------------

    def draw(self, frame, result: FaceFrame | None) -> None:
        if result is None:
            return
        for face in result.faces + result.dropped:
            draw_face(frame, face, show_landmarks=self.args.landmarks)
        for box, caption in result.body_overlays:
            draw_body(frame, box, caption)

    def hud_lines(self, fps: float, faces_in_frame: int) -> list[str]:
        lines = [
            f"{fps:4.1f} fps   detect {self.detect_ms:5.1f} ms   "
            f"embed+match {self.match_ms:5.1f} ms",
            f"faces in frame: {faces_in_frame}   known: {len(self.gallery.people)} people "
            f"/ {len(self.gallery)} images",
            f"threshold: {self.args.threshold:.3f}",
        ]
        if self.body_index is not None:
            lines.append(f"body re-id: {self.body_consulted} consulted, "
                         f"{self.body_rejoins} rejoined")
        return lines

    def banner(self) -> list[str]:
        args = self.args
        gallery = self.gallery
        lines = [
            f"Known:  {', '.join(gallery.people) if gallery.people else 'nobody'}",
            f"Name a face at:  {args.threshold} similarity   (below that it stays Unknown)",
        ]
        if args.min_margin > 0:
            lines.append(f"  and only if it beats the runner-up by {args.min_margin} -- "
                         f"otherwise it's too close to call between two enrolled people")
        if args.min_name_frames > 1:
            lines.append(f"  and only after {args.min_name_frames} frames of the same appearance")
        if self.strangers is not None:
            lines.append(f"Same stranger at:{args.unknown_threshold:>6}              "
                         f"(only tells strangers apart)")
        lines.append(f"Ignoring faces under {args.min_face_px}px tall -- too coarse to trust")
        if self.strangers is not None and args.min_track_frames > 1:
            lines.append(f"New ids need {args.min_track_frames} frames of the same face -- "
                         f"a one-frame glimpse is logged as nobody")
        if args.min_quality > 0:
            lines.append(f"Ignoring faces under {args.min_quality} quality -- "
                         f"too angled/blurred/dark to trust")
        if self.strangers is not None:
            lines.append(f"Strangers:       {len(self.strangers)} distinct so far -- "
                         f"each new face captured once")
            if args.recent_label_seconds > 0:
                lines.append(f"Recent ids:      preferred for {args.recent_label_seconds:g}s "
                             f"after they were last seen -- a face that turns away keeps its id "
                             f"instead of flipping")
            if args.min_mint_quality > 0:
                lines.append(f"New ids need:    quality >= {args.min_mint_quality} -- a blurred "
                             f"crop is logged, never used to found an id")
            if self.body_index is not None:
                lines.append(f"Body re-id:      on -- a new id is only minted if the body is "
                             f"also unfamiliar (>{args.body_reid_threshold} within "
                             f"{args.body_reid_window:g} min)")
            if args.merge_interval > 0:
                lines.append(f"Auto-merging:    near-duplicate strangers re-checked every "
                             f"{args.merge_interval:g}s (and once now) -- ./start.sh "
                             f"merge-unknowns to run it by hand")
        elif self.events is not None and not self.log_unknown:
            lines.append("Unrecognised:    not logged, no crops kept -- only enrolled "
                         "people are written down")
        if self.archive is None:
            lines.append("Saving faces:    off")
        else:
            lines.append("Saving faces:    one per event, not per frame")
            if self.log_unknown:
                lines.append(f"  unrecognised   -> {args.faces_dir}/     then: ./start.sh review")
            if args.save_faces and not args.save_unknown_only:
                lines.append(f"  recognised     -> {args.faces_dir}/  (audit copy -- check a "
                             f"suspicious match here, gallery untouched)")
                if args.grow_gallery:
                    lines.append(f"                 -> also {args.known_faces}/<Name>/  "
                                 f"(above {args.save_min_confidence} similarity, max "
                                 f"{args.max_per_person} each)")
                    lines.append("  NOTE: --grow-gallery is on. A wrong match here poisons "
                                 "that person's")
                    lines.append("        folder permanently -- check it with "
                                 "./start.sh clean-gallery")
        return lines

    def summary(self) -> None:
        args = self.args
        if self.events:
            recent = self.events.recent(10)
            if recent:
                print("\nRecent events:")
                for ts, camera_id, name, similarity, image_path in recent:
                    saved = f"  {image_path}" if image_path else ""
                    print(f"  {ts}  {camera_id:<14} {name:<20} {similarity:.2f}{saved}")

        if self.strangers is not None:
            if self.skipped_small:
                print(f"\n{self.skipped_small} face sighting(s) ignored as too small "
                      f"(under {args.min_face_px}px) -- move the camera closer or "
                      f"lower --min-face-px if that's too aggressive.")
            if self.body_rejoins:
                print(f"\n{self.body_rejoins} sighting(s) rejoined an existing id by body "
                      f"appearance after the face alone failed to -- each one is a new "
                      f"Unknown-NNN that was not created.")
            if self.near_enrolled_count:
                print(f"\n{self.near_enrolled_count} sighting(s) looked like somebody already "
                      f"enrolled but weren't certain enough to name (score over "
                      f"{args.stranger_floor}, or too close between two look-alikes) -- logged "
                      f"as plain \"Unknown\" rather than registered as new people. More "
                      f"enrolment photos of those people is what turns these into names.")
            if self.skipped_brief:
                print(f"{self.skipped_brief} face sighting(s) seen too briefly to be given an "
                      f"id (under {args.min_track_frames} frames) -- one-frame glimpses, which "
                      f"is what a face on a TV screen or a detector blip looks like; "
                      f"--min-track-frames 1 restores the old behaviour.")
            if self.skipped_low_quality:
                print(f"{self.skipped_low_quality} face sighting(s) ignored as too low quality "
                      f"(under {args.min_quality}) -- a large-enough face that was still too "
                      f"angled, blurred, or dark to trust; lower --min-quality if that's too "
                      f"aggressive.")
            print(f"\n{self.unique_strangers} new distinct person(s) this run "
                  f"-- {len(self.strangers)} on file in total.")
        if self.saved_faces:
            print(f"\nSaved {self.saved_faces} face image(s).")
            if self.saved_unknown:
                print(f"  {self.saved_unknown} unrecognised in {args.faces_dir}/ "
                      f"-- name them with:  ./start.sh review")
            named_audit = self.saved_faces - self.saved_unknown - self.saved_to_gallery
            if named_audit:
                print(f"  {named_audit} named match(es) kept as an audit copy in "
                      f"{args.faces_dir}/ -- check a suspicious one there")
            if self.saved_to_gallery:
                print(f"  {self.saved_to_gallery} filed into {args.known_faces}/ (--grow-gallery)")

    def close(self) -> None:
        self.config_store.close()
        if self.events:
            self.events.close()
