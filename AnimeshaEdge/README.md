# Face Recognition — Phase 1 (external camera)

A local, CPU-only prototype of the pipeline described in
[person-detection-system-journey.md](person-detection-system-journey.md).
It connects to an external camera (or reads a video file), finds faces, and
identifies them against a folder of known people — no cloud, no GPU needed.
There is no local-webcam fallback: this build only ever talks to an
RTSP/RTSPS/RTMP/HTTP camera or a file.

This answers open question #2 in the architecture doc (*"test locally ... with
a sample video file"*) — `--source clip.mp4` reads a file instead of a live
camera, using the exact same code path.

There are two ways to drive it. Everything here works from the command line
with `--source`, which is what the rest of this document mostly shows. There is
also **[a web console](#the-site-console)** — `./start.sh console` — where
cameras are configured, started and stopped, and sightings are reviewed,
without a shell. The console is the customer-facing half of the three-process
shape the architecture doc describes: capture writes the database, the console
reads it and owns everything a person changes, and a sync agent
([`src/s2t_sync.py`](src/s2t_sync.py)) forwards counts to Stock2Track — see
[Syncing to Stock2Track](#syncing-to-stock2track).

There is also a phone-only version — an Android app that does recognition and
Stock2Track sync without an edge PC or IP camera. See
[Android app (StoreFace)](#android-app-storeface).

---

## Quickstart

```bash
./start.sh count  --source rtsps://user:pass@192.168.1.45:554/video/live?channel=1
./start.sh line   --source rtsps://...                   # place the counting line by clicking
./start.sh check  --source rtsps://...                   # can this mount be counted from?
./start.sh        --source rtsps://...                   # face identification instead
./start.sh run    --camera door --count --track-attendance  # one camera, any mix of jobs
./store.sh --line 0.74,0.69,0.25,0.69                    # the whole store on one camera, found by MAC
./start.sh attendance                                    # workers' arrival and departure today
./start.sh goods --source rtsp://... --delivery INV-1 --expected white=40,red=25   # sacks off the belt, by type
./start.sh enroll "Phani Adiraju" --source rtsps://...   # register a face first
./start.sh events                                        # recent sightings from the event log
./start.sh console                                       # the web console: cameras, sightings, settings
```

**Two questions, one camera if you like.** Counting answers *how many people
came in and went out* by tracking bodies across a line — no identity needed,
and it sees people who never face a camera. Identification answers *who is
this* from faces. `count` and the default mode each do one; `./start.sh run`
gives a camera any mix of jobs by flags, so one camera can count the door,
name the workers and keep their attendance on the same frames. See
[Giving a camera its jobs](#giving-a-camera-its-jobs) and
[Counting people in and out](#counting-people-in-and-out).

`start.sh` creates the virtualenv, installs dependencies, and downloads the
models on first run — about 11 seconds from a clean clone — then skips all of
that on every run after. Extra flags pass straight through:

```bash
./start.sh --source rtsps://... --threshold 0.30      # looser matching
./start.sh --source clip.mp4                          # a video file instead of a live camera
```

In the live window: `q` quit · `s` snapshot · `r` reload known faces.

Running without enrolling anyone is fine — you get live detection with every
face boxed amber as `Unknown`, which is the quickest way to confirm the camera
and pipeline work.

<details>
<summary>Equivalent commands without the script</summary>

```bash
python3.12 -m venv .venv
./.venv/bin/python -m pip install -r requirements.txt
./.venv/bin/python -m src.download_models
./.venv/bin/python -m src.enroll --name "Phani Adiraju" --source rtsps://...
./.venv/bin/python -m src.app --source rtsps://...
```
</details>

### On a Windows edge PC

Every mode above works as `.\start.ps1 <mode>` in PowerShell, or `start.cmd <mode>`
from anywhere (it bypasses the execution policy for that one run, without
changing the machine's setting). Double-clicking `start.cmd` opens the console.

```powershell
.\start.ps1 console                          # the site console, http://localhost:8800
.\start.ps1 manager                          # Animesha Manager: the Windows app to install, control, set up
.\start.ps1 install-service                  # Windows service (services.msc): at boot, no sign-in (Admin)
.\start.ps1 service-status                   # is it up? how many restarts?
.\start.ps1 test                             # every test suite
.\start.ps1 store --camera entrance          # one camera, the whole store preset
.\start.ps1 probe --scan                     # which cameras here will work? (no password)
```

Before buying or installing a camera, run `probe`. It says READY, NEEDS TLS, LOCKED or
NO RTSP without a password; see ANIMESHA.md, "Before you buy or install a camera".

- **Python:** install 3.12 from python.org and tick "Add python.exe to PATH". On an
  edge PC also tick "Install for all users", so the service (which runs as SYSTEM)
  uses a Python outside any one person's profile. The script prefers the `py`
  launcher. It never uses the Microsoft Store `python` stub, which opens the
  Store instead of running anything.
- **Animesha Manager:** the easiest way. Run `.\start.cmd manager` once. It
  builds the app with Windows' own compiler, adds it to the Start menu and the
  desktop, and opens it. From then on, open **Animesha Manager** to:
  - see whether the service is running, and since when;
  - Install, Start, Stop, Restart or Uninstall it (Windows asks for Administrator);
  - set the site name and hours, the console password, Stock2Track, and remote access (cPanel);
  - open the console, the logs folder or the service log.

  The app's source is [`service/AnimeshaManager.cs`](service/AnimeshaManager.cs).
  Settings saved there reach a running service by themselves.
- **Unattended (recommended):** from Animesha Manager, or from an Administrator
  PowerShell, run `.\start.cmd install-service` once. Animesha then runs as a Windows service:
  - It is **Animesha Edge Server** in services.msc: automatic start, Local System,
    no window. It starts at boot with nobody signed in.
  - **Stop** and **Restart** in services.msc stop everything Animesha runs,
    cameras included. The cameras that were running come back when the service
    starts again, and so does Stock2Track sync if it is switched on.
  - A small supervisor (`src.service`) checks every 30 seconds that the console
    answers, and restarts it if it has exited or stopped answering.
  - The service host starts the supervisor again if it ever dies, and Windows
    restarts the service itself if it fails (after 5 s, 10 s, then every 30 s).
  - The service host is [`service/AnimeshaService.cs`](service/AnimeshaService.cs).
    install-service compiles it with the C# compiler every Windows already has,
    so nothing is downloaded.
  - A PC set up with the older scheduled task is switched over by running
    install-service again.

  The console is then just a page. Open it with the **Animesha** desktop
  shortcut, `start.cmd`, or http://localhost:8800/, and close it whenever you like.
  Settings › System shows whether the service is up and how often it has
  restarted. Logs: `data\logs\service.log` (the service) and `data\logs\console.log`.
  - `.\start.cmd service-status` reports whether the service is up.
  - `.\start.cmd uninstall-service` (Administrator) stops everything and removes it.
- **From anywhere (cPanel):** to use a site's console away from the site, host
  the Animesha console on any cPanel plan. Build it with `python -m src.hosted_package`
  and follow [`hosted/cpanel/README.md`](hosted/cpanel/README.md). Then paste the
  site key into the edge PC's Settings › Remote access. The edge PC only connects
  out, over HTTPS; nothing is opened on the shop's router.
- **Without Administrator:** `.\start.ps1 autostart` is the older option. It
  starts the console when someone signs in, so the PC must be set to sign in
  automatically, and nothing restarts the console if it crashes.
- **Camera discovery** by MAC works the same: Windows `arp -a` output is parsed,
  and the subnet sweep uses Windows `ping`.
- **The bash scripts** (`belt.sh`, `store.sh`, …) also run under Git Bash. On
  Windows the belt counter is `.\start.ps1 belt …` (runs `src.item_groups`).
- What is different under the hood is all in
  [`src/platform_compat.py`](src/platform_compat.py): process start and stop,
  exclusive ports, the LAN address, and ping.

---

## Giving a camera its jobs

```bash
./start.sh run --camera door --count --visits --track-attendance
```

A camera's responsibilities are flags, not a choice of program. Any
combination works, each job loads only the models it needs, and the older
commands are presets of this one (`./start.sh` / `watch` = `--identify
--strangers`, `./start.sh count` = `--count`), so they accept these flags too.

| Flag | Job |
|---|---|
| `--count` | Count people crossing the line, IN and OUT, from their bodies. No face needed. |
| `--direction in\|out\|both` | With `--count`: record only entries, only exits, or both (default). For a store with one camera per direction. |
| `--visits` (alias `--reid`) | With `--count`: group a person's re-entries within 30 minutes into one visit, by body appearance. |
| `--identify` | Recognise people enrolled in `known_faces/` — workers. Names go on crossings and are logged as sightings. Unrecognised faces are not written anywhere. |
| `--strangers` | Give each unrecognised face a stable `Unknown-NNN`, log it and keep one crop — face-based unique visitors. |
| `--body-reid` | With `--strangers`: check body appearance before minting a new id. |
| `--track-attendance` | Record each enrolled person's arrival and departure per day. Turns on `--identify`. |
| `--save-faces` | Also keep an audit crop of each recognised sighting. |

A flag that would do nothing is refused with the reason (`--visits` without
`--count`, `--body-reid` without `--strangers`, and so on), rather than
silently ignored.

### The whole store on one camera: `store.sh`

```bash
./start.sh enroll "Worker Name" --source "$(./store.sh --print-url)"   # once per worker, with consent
./start.sh line   --source "$(./store.sh --print-url)"                 # once: place the line, press s
./store.sh --line x1,y1,x2,y2 --roi x,y,w,h                            # run everything
./start.sh attendance                                                  # arrivals and departures
```

`store.sh` finds the camera by the `CAMERA_MAC` in `.env` (re-finding it after
the router moves it), builds the full stream URL from `CAMERA_USER` /
`CAMERA_PASS`, and starts `./start.sh store` — `--count --visits
--track-attendance` — on it. `CAMERA=2 ./store.sh …` picks the second camera
in `.env`; `--print-url` prints the URL and nothing else (it contains the
password, so keep it out of anything shared). Anything after it is passed
through and wins, so `--strangers --body-reid --save-faces` adds the face
camera's unique-visitor ids, `--direction in` makes it half of a pair, and
`--no-preview --stream` runs it as a background service. It defaults to the
main stream (faces need the resolution) and `--input-size 320`; if the
`detect` figure on the preview drops below about 12 fps, set
`CAMERA_SUBTYPE=1` in `.env`. If it says no device with that MAC was found,
the camera is off, on another network, or the MAC in `.env` is wrong — check
with `arp -a`.

### Placing the line for a camera inside the store

A camera looking back at the door sees people come *towards* it, so the line
should run **across the floor in front of the door**, not up and down the
picture: a vertical line only catches sideways movement and would miss
someone walking straight in. Put it just below the door's base (about 30 px
of floor, so a track exists before the line) and make IN point towards the
camera: in `./start.sh line`, click right-to-left, or press `f`, until the
arrow says IN and points down. A typical result is
`--line 0.74,0.69,0.25,0.69 --band 0.02`. The default band is wide enough to
swallow the floor between the door and the line; narrow it (`--band 0.02`)
when the line is close to the door.

**A line has a direction, not a length.** Distance is measured from the whole
line, so trimming its ends does not stop anyone elsewhere in the picture from
"crossing" it. Furniture is the usual cause of phantom counts: a person
sitting on a sofa can be detected twice (a tight upper-body box and a taller
one down to the floor), and the second box's feet can sit on the line. Keep
that part of the picture out of detection with `--roi x,y,w,h` (fractions;
e.g. `--roi 0,0,0.74,1` for the left 74%) rather than moving the line. Check
a placement before trusting it: stand still for a minute (counts must stay
at 0), then walk in and out (one IN, one OUT per trip).

### Three ways to set up a store

**One camera does everything.** Mount it inside, about 2.4 m up, tilted down
15–20° and looking back at the door, so people coming in are lit by the store
rather than silhouetted against daylight
([footfall-counting-approaches.md](footfall-counting-approaches.md), Tier 1):

```bash
./start.sh line --camera door                 # place the line across the threshold
./start.sh run  --camera door --count --visits --track-attendance --line x1,y1,x2,y2
```

**One camera per direction** — separate entry and exit doors, or two cameras
on one door facing opposite ways. Each records one direction, so no transit is
counted twice, and the exit camera sees faces as people leave, which is what
turns a worker's departure into a real crossing time:

```bash
./start.sh run --camera entrance --count --direction in  --track-attendance
./start.sh run --camera exit     --count --direction out --track-attendance
```

**Add a face camera inside** (e.g. at billing) for stranger ids, without it
touching the count:

```bash
./start.sh run --camera billing --identify --strangers --body-reid --save-faces
```

All cameras write to the same `data/events.db`, so counts, visits and
attendance are site-wide however the jobs are split.

### Workers are never counted

Every footfall, visit, occupancy and conversion figure leaves out recognised
workers: the dashboard's IN / OUT / INSIDE / VISITS tiles, `/v1/counts`,
`/v1/daily`, `/v1/footfall`, the conversion rate and the daily closure check.
Face-based unique visitors count each distinct `Unknown-NNN` once and never an
enrolled person. What was left out is reported apart (`workers_excluded` on
`/v1/counts`, `workers` on `/v1/daily` and `/v1/footfall`, a note on the
dashboard), so the raw total can still be audited.

A crossing is a worker's when a name was put on it. With `--visits` on, a
visit containing *any* named crossing is a worker's, so a worker's unnamed
crossings (face turned away, arms full) are linked to a named one by body
appearance and leave the figures too. **What it cannot catch** is a worker
crossing whose face was never seen and whose body matched none of their named
ones — that one is still counted. The figures are "not recognised as staff";
enrolling every worker with 3–5 photos is what keeps the gap small. Stock2Track
is sent every crossing, with recognised workers marked `Employee` and never
named, as its integration guide specifies.

"Unique" here means visits: re-entries inside the window are one visit, and a
customer who comes back three hours later is a second one. Telling the same
anonymous person apart across a whole day is an estimate at best — see
[Counting distinct people](#counting-distinct-people).

### Worker attendance

```bash
./start.sh attendance                    # today
./start.sh attendance --days 7 --csv     # the last week, for a spreadsheet
curl -H 'X-API-Key: <key>' 'http://127.0.0.1:8780/v1/attendance?from=2026-10-01&to=2026-10-09'
```

```
Day         Person        Arrived how       Left    how       On site
2026-10-09  Asha          09:00   crossing  18:00   crossing     9.0h
2026-10-09  Ravi          10:02   crossing  17:41   sighting     7.7h
```

One row per enrolled person per day, from every camera run with
`--track-attendance`. **Arrival** is their first IN crossing, **departure**
their last OUT crossing, unless their face was seen more than five minutes
beyond it — then the sighting wins, because a worker seen at 17:00 after
crossing out at 13:00 was on a break, not gone. `how` says which evidence was
used. With a single camera facing the door, workers leave with their backs to
it, so departure is usually a *sighting*: the last time the camera saw their
face. That is close to when they left only if the camera also sees where they
work; a second camera with `--direction out` makes it a crossing.

Only enrolled people appear, and enrolment is the consent gate — enrol
workers with their agreement. A customer is never enrolled, so never has
attendance, a name, or (without `--strangers`) any record of their face at
all. The day is the local calendar date, so a shift crossing midnight shows
as two rows.

---

## Adding known faces

Two ways, and they produce the same thing:

```bash
# From a camera stream — take a few at different angles
./.venv/bin/python -m src.enroll --name "Phani Adiraju" --source rtsps://... --samples 5

# From photos you already have
./.venv/bin/python -m src.enroll --name "Alice" --images ~/Pictures/alice*.jpg
```

`known_faces/` is the source of truth and is meant to be edited by hand:

```
known_faces/
  Phani Adiraju/      <- a folder per person, several angles
    001.jpg
    002.jpg
  Alice.jpg           <- or one loose photo, filename = name
```

`data/gallery.npz` just caches the embeddings. It rebuilds itself automatically
whenever `known_faces/` changes, so dropping a photo in by hand is enough.

**3–5 images per person** matters more than anything else for accuracy. One
frontal shot under one lighting condition is the usual reason a known person
reads as `Unknown`.

---

## How this maps to the architecture doc

| Doc stage (§2) | Phase 1 (this repo) | Target edge product |
|---|---|---|
| Camera stream | IP camera over RTSP/RTSPS | IP camera over RTSP |
| Frame Capture | `cv2.VideoCapture(rtsp_url)` | `cv2.VideoCapture(rtsp_url)` — *same call* |
| Preprocessing | handled inside YuNet | resize 640×640, BGR→RGB |
| Person Detection | **skipped** — see below | YOLOX-s on TensorRT (GPU) |
| Face Extraction | YuNet finds faces directly in the frame | crop from the person box |
| Face Embedding | SFace, 128-d, CPU | 512-d embedding on GPU |
| Face Matching | numpy cosine similarity vs. gallery | same — plain math, not AI |
| Event Storage | SQLite at `data/events.db` | local DB → cloud sync |

**Why person detection is skipped here.** The doc's pipeline runs YOLOX first and
crops faces out of each person box. On a CPU-only laptop that costs 150–400 ms
per frame (doc §6) and buys nothing at this stage, so Phase 1 detects faces
directly. YOLOX slots in ahead of `pipeline.detect()` later without changing
anything downstream — that is why the stages are separate methods.

**Why YuNet + SFace.** Same licensing rule that picked YOLOX over YOLOv8 (§6):
both ship inside OpenCV itself, weights come from OpenCV Zoo (YuNet MIT, SFace
Apache 2.0), $0, no AGPL obligation, no sales call. It also avoids `dlib` /
`face_recognition`, which needs a source build on Apple Silicon. Worth
re-confirming both licenses in the [OpenCV Zoo](https://github.com/opencv/opencv_zoo)
repo before anything ships commercially.

---

## Tuning

| Flag | Default | What it does |
|---|---|---|
| `--threshold` | `0.40` | Similarity needed to put a **name** to a face. Below it, the face stays `Unknown`. |
| `--min-margin` | `0.10` | How far the best match must beat the runner-up. Stops a bad crop being named as whichever of two look-alike people edges ahead. `0` disables. |
| `--min-name-frames` | `3` | Frames an appearance must run for before a name is attached to it. `1` names from the first frame. |
| `--stranger-floor` | `0.30` | Best gallery score above which an unnamed face is assumed to be an enrolled person having a bad frame, not a new person. `0` registers everything. |
| `--body-reid` | off | Before registering a new person, check their whole-body appearance against recently-seen bodies and reuse that id if the clothing matches. |
| `--body-reid-threshold` | `0.55` | Similarity at which two body crops are the same person. |
| `--body-reid-window` | `60` | Minutes a stored body appearance stays usable. |
| `--unknown-threshold` | `0.45` | Similarity at which two *unidentified* faces count as the same visitor — see *Counting distinct people*. |
| `--min-face-px` | `70` | Ignore faces shorter than this. Smaller ones can't be identified reliably. |
| `--min-quality` | `0.20` | Ignore faces scoring below this on eDifFIQA — catches an angled/blurred/dark face too small a `--min-face-px` alone can't. `0` disables. |
| `--min-track-frames` | `3` | Frames a new face must persist for before it can be minted its own `Unknown-NNN`. `1` restores per-frame minting. |
| `--min-mint-quality` | `0.35` | Quality a face needs before it may create a *new* `Unknown-NNN`. Stricter than `--min-quality` on purpose: a poor crop can still be logged against an existing id, but never founds one. `0` disables. |
| `--recent-label-seconds` | `90` | How long an `Unknown-NNN` stays preferred after it was last on screen. A face that turns away and back is checked against these ids first, before the whole register. `0` disables. |
| `--merge-interval` | `300` | Seconds between automatic passes that merge near-duplicate stranger ids and hand back strangers the gallery can now name. Also runs once at startup. `0` disables. |
| `--grow-gallery` | off | Let confident matches be filed back into `known_faces/`. Off by default — see below. |
| `--cooldown` | `30` | Seconds before the same person is logged again. |
| `--source` | *(required)* | An RTSP/RTSPS/RTMP/HTTP camera URL, or a video file. A bare number (`0`) opens a local camera device — testing only, see *Multiple cameras*. |
| `--landmarks` | off | Draw the 5 facial landmarks used for alignment. |
| `--stream` | off | Serve the annotated video as MJPEG so another device (e.g. your phone) can watch it. |
| `--stream-host` | `0.0.0.0` | Bind address for `--stream` — reachable from your whole Wi-Fi by default. |
| `--stream-port` | `8778` | Port for `--stream`. |
| `--stream-quality` | `80` | JPEG quality (1–100) for `--stream`; lower is faster, less bandwidth. |
| `--save-faces` | off | Also save an audit copy of every *named* sighting into `data/faces/` — strangers are saved either way. |
| `--save-unknown-only` | off | With `--save-faces`, drop the named audit copies again. |
| `--save-min-confidence` | `0.6` | Minimum score before a recognised face is filed (needs `--grow-gallery`). |
| `--max-per-person` | `25` | Stop collecting once someone has this many images. |
| `--no-events` | off | Don't write to the event DB. |
| `--rebuild` | off | Force re-embedding of `known_faces/`. |

**Why `--threshold` defaults to 0.40, and why that is not a loosening.** The
old default was 0.50, chosen against a *best-of-N* comparison: score a face
against every enrolled photo and take the highest. That comparison flatters
itself. Taking a maximum over N photos rewards a lucky outlier, and the
luckiest outlier is just as often somebody else's photo — measured over this
gallery's 42 images, the worst pair of *different* people scored **0.516**
under best-of-N, above the 0.50 bar that was supposed to exclude them.

Matching now scores against each person's **centroid** — the average of every
photo enrolled for them. A bad photo then pulls a person's anchor by 1/N
instead of becoming a trapdoor into their name. The same 42 images:

| | genuine median | worst impostor pair |
|---|---|---|
| best-of-N *(old)* | 0.594 | **0.516** |
| centroid *(now)* | **0.616** | **0.473** |

That is what makes a lower bar safe. Measured against 30 hand-labelled doorway
crops of two household members:

| `--threshold` | names a real sighting | wrong names |
|---|---|---|
| 0.50 *(old default, best-of-N)* | **53%** | 0 |
| 0.50 *(centroid)* | 67% | 0 |
| 0.44 | 80% | 0 |
| **0.40 _(default here)_** | **83%** | **0** |
| 0.34 | 90% | 0, but below the 0.473 impostor ceiling |

The old setup left **nearly half of every sighting of an enrolled housemate
unnamed**, and each of those misses minted or fed an `Unknown-NNN`. That is how
one morning with two people in the house was logged as eighteen distinct
visitors. Below ~0.38 the margin to the impostor ceiling stops being
comfortable, so 0.40 is where this sits.

**Why a high score is not a confident one (`--min-margin`).** Clearing the
threshold says *"this looks like Anil"*. It does not say *"and it doesn't look
equally like Vikram"*. When two enrolled people genuinely resemble each other —
this household has two adult men with dark-rimmed glasses and beards, and
separately two women who look alike — a degraded crop of one lands near **both**
centroids, and which one wins is close to arbitrary.

That is not hypothetical. One crop scored **0.309 against the wrong man and
0.240 against himself**; every other crop of him that day scored 0.483–0.728.
Its eDifFIQA quality was 0.203, the lowest in the set. The wrong man won by
0.069, the running average carried it over the bar, and it was logged as a
confident wrong name.

Measured over 40 ground-truthed crops off this camera, the gap is clean:

| | margin (top-1 − top-2) |
|---|---|
| correct matches | never below **0.127** (median 0.261) |
| the wrong match | **0.069** |

`--min-margin 0.10` sits in that gap: it rejected the wrong name and cost none
of the 39 correct ones. Unlike raising `--threshold`, it costs nothing on a
face the gallery is genuinely sure about however low its absolute score — it
only refuses to guess between two people who look alike. It does occasionally
turn a correct-but-ambiguous frame into `Unknown`; that is the intended trade.

`--min-name-frames` is the same idea in time: the running average of even the
six worst crops of one person ranks him correctly by the second frame (0.518
vs 0.430) and decisively by the sixth (0.699 vs 0.368), while his worst single
frame ranked the look-alike first. A name is a claim about a person, so an
appearance has to last long enough to be one.

**When two enrolled people keep being confused**, more enrolment photos of
*both* is the real fix — the margin guard only declines to guess, it cannot
tell them apart for you. Check `./start.sh clean-gallery` first in case one of
them has the other's face in their folder.

**When one person becomes several (`--body-reid`).** A face carries identity
only while it is pointed at the camera. Someone moving about near a doorway
presents a usable face in bursts, and two bursts of the same person routinely
score *below* the stranger bar against each other — in this repo's own capture
log, two crops of the same man scored **0.301** against a 0.45 bar. Face alone
therefore invents a second person, then a third.

Two things now prevent that, in order of how much they do:

1. **A face the gallery nearly recognised is never registered as new**
   (`--stranger-floor`). Most fragmentation was housemates, not strangers — 35
   of 59 ids in the old register sat between 0.40 and 0.50 against somebody
   enrolled. These are now logged as a plain `Unknown` with no id invented.
2. **Body appearance covers the gaps the face leaves** (`--body-reid`). Before
   minting, the whole-body crop is compared against recently-seen bodies and
   the id reused if they match. `src/reid.py` measured this on this repo's own
   photos: 96.8% of same-person pairs merge at 0.55, with different people
   topping out at 0.482 across 36 real pairs.

**This does not slow the live preview.** Body re-id is consulted only on the
path that would otherwise create a person — not per frame. Measured on this
machine: YuNet face detection 120 ms/frame, but YOLOX person detection 367 ms
and the body embedder 312 ms per crop. Running those every frame would drop
roughly 8 fps to about 2; running them a handful of times a day costs nothing
you can see. `resolve_or_rejoin()` only calls the body model when the face has
already failed *and* minting is actually on the table.

Body re-id is **really clothing re-id**, which is why `--body-reid-window`
exists and defaults to an hour: it carries identity until somebody changes
clothes, and no further. It is also never allowed to put a *name* on anyone —
it only decides whether a new anonymous id is warranted.

**The review queue is the biggest remaining lever.** A sighting the gallery
*nearly* placed is logged as `Unidentified` — but the crop is saved and the
event records who it nearly was, so the dashboard shows "probably Akshaya" and
`./start.sh review` can file it under her name in one keystroke. That is not
housekeeping; it is the single most effective tuning available. Measured by
holding crops out of the gallery and testing on the rest:

| camera crops added per person | named correctly | wrong names |
|---|---|---|
| 0 *(enrolment photos only)* | 89% | 0 |
| 4 | 92% | 0 |
| 10 | **94%** | **0** |

Photos taken *by the camera that has to do the recognising* are worth far more
than better photos from elsewhere, because they carry that camera's angle,
lighting and sensor. Note the wrong-name column stays at zero throughout —
this buys recall without spending accuracy.

**Do not prune small enrolment photos.** It is tempting, since live matching
ignores faces under 70px. Measured over 122 labelled crops it makes things
worse, because centroid matching already absorbs a weak photo at 1/N while
still using what signal it has:

| gallery | named correctly |
|---|---|
| all 42 images | **89%** |
| only >= 70px (29 images) | 87% |
| only >= 100px (23 images) | 80% |

More photos is almost always the answer; better photos is the answer after
that; fewer photos never is.

**Faces that aren't visitors.** A doorway camera pointed anywhere near a
television will detect the faces on it, and before `--min-track-frames` existed
each one could mint a visitor. In this repo's own capture log, one `Unknown-NNN`
was a *cartoon character* and two more were a man on a broadcast. A face on a
screen doesn't persist across frames the way a person walking past does, which
is what the frame floor keys on; if a screen is permanently in view, the real
fix is to move the camera or mask that region.

- Known person reads as **Unknown** → enroll 3–5 more photos of them, at the
  angle and distance the camera actually sees. This is still the highest-value
  fix by some way: centroid matching means extra photos improve a person's
  anchor rather than just adding another lottery ticket. Lower `--threshold`
  only as a last resort, and know what it costs from the table above.
- Wrong person gets matched → raise `--threshold`, then run
  `./start.sh clean-gallery` to check nobody else's face is in their folder.

---

## Event log

Every sighting is written to SQLite — timestamp, camera ID, identity,
confidence, exactly as §2 of the doc specifies. This is the data that would sync
to the cloud in the real product; raw video never leaves the machine.

```bash
./start.sh who                    # who was seen in the last 5 minutes
./start.sh who 60                 # ...in the last hour
./start.sh events                 # the raw log, most recent first
sqlite3 data/events.db "SELECT * FROM events ORDER BY id DESC LIMIT 20;"
```

`who` groups the window by person — sightings, first seen, last seen, best
score. Unidentified rows are counted separately and deliberately not treated as
one person: nothing links a face in one frame to a face in the next, so three
`Unknown` sightings may be one stranger or three.

## Saving detected faces

**Unrecognised faces are always saved** — every new stranger gets one photo the
moment they're first seen, with no flag needed. That's what puts a picture to
each `Unknown-NNN` in `./start.sh review` and the dashboard; without it there'd
be an id and a similarity score but nothing to actually look at.

Named matches are the opt-in part. Add `--save-faces` and every capture is
filed by what the pipeline made of it:

```
new stranger ->  data/faces/2026-09-11/185647_Unknown-004.jpg   waits for review  (always)
recognised   ->  data/faces/2026-09-11/185647_phani.jpg         audit copy only   (--save-faces)
                    (--grow-gallery also files it into known_faces/phani/)
```

```bash
./start.sh                                    # strangers only (default)
./start.sh --save-faces                       # + an audit copy of every named match
./start.sh --save-faces --grow-gallery        # also feed named matches back into the gallery
```

The audit copy exists so a suspicious match ("why did it say Pranav?") can
actually be checked afterwards — open `data/faces/<date>/HHMMSS_<Name>.jpg`
for that sighting and look at it. It never feeds back into matching and
`./start.sh review` ignores it (only files with `_Unknown` in the name are
treated as reviewable strangers), so it carries none of the risk described
below.

The path is stored in the event row, so a sighting and its image stay linked.

**Why recognised faces are _not_ filed back into `known_faces/` by default.**
It's tempting: keep collecting new angles of people you already know and
matching improves over time without re-enrolling. But it's a feedback loop,
and it runs in reverse just as easily. One wrong match puts a stranger's face
in someone's folder; because `Gallery.match()` takes the best score across
*every* image, the next stranger who resembles *them* now matches that name
too. It compounds silently.

This is not hypothetical — it happened in this repo. 96 images were
auto-collected this way, and **66 of them turned out to be unusable**: faces
too small to re-detect at all, or simply the wrong person (one folder had 12
images scoring as low as 0.07 against that person's own enrolled photo). By
then recognition was naming ~43% of strangers. `./start.sh clean-gallery`
exists because of it — and `--grow-gallery` is opt-in for the same reason.

If you do turn it on, two guards sit on it:

| Guard | Default | Why |
|---|---|---|
| `--save-min-confidence` | `0.6` | A borderline match is never filed. Without this, one wrong identification becomes a permanent part of that person's enrolment set and makes the same mistake more likely next time. |
| `--max-per-person` | `25` | Every image in `known_faces/` is re-embedded whenever the gallery rebuilds, so unbounded growth is a real startup cost — and the 30th photo of someone adds little the first five did not. |

Both are deliberately conservative. Raise them if you want the system to collect
more aggressively, but understand what each one is protecting.

Two more things worth knowing:

- **One image per *event*, not per frame.** The `--cooldown` window (30 s by
  default) governs both, so a person in view produces one capture, not hundreds.
- **The crop is the clean frame**, taken before the boxes and labels are drawn,
  and padded enough that it re-detects as a face — which is what lets a saved
  image be used as enrolment data at all.

## IP camera (RTSP)

This is the only way to get video into this build. `cv2.VideoCapture()` takes
the RTSP URL directly, exactly as section 3 of the architecture doc describes
— there's no local-webcam code path to fall back to.

```bash
./start.sh --source rtsp://user:pass@192.168.1.45:554/stream1
./start.sh watch --source rtsp://192.168.1.45:554/stream1 --camera-id entrance
```

**Same local network only.** An RTSP camera answers its own private IP
(`192.168.1.45`) and is invisible from anywhere else — this machine has to be
on the same LAN as the camera, exactly as doc section 3 describes. Find the
camera's RTSP URL in its own app or web UI; the path after the host is
camera-specific (`/stream1`, `/live`, `/h264`, `/cam/realmonitor`, ...).

**If it connects then immediately drops with no reply, the camera wants TLS.**
Many cameras (CP Plus among them) ship with **RTSP over TLS** enabled, which
means plain `rtsp://` is refused at the TLS layer before any RTSP conversation
happens. The symptom is distinctive: `ping` works, port 554 accepts a TCP
connection, and then `Connection reset by peer` with no RTSP response at all —
and changing the path, the channel, or the transport makes no difference,
because none of it is ever read. Two fixes:

```bash
# use the TLS scheme (nothing to change on the camera)
./start.sh --source "rtsps://admin:pw@192.168.29.143:554/video/live?channel=1&subtype=0"

# ...or turn it off: Setting > System > Safety > System Service > RTSP over TLS
```

On `rtsps://` the pipeline disables certificate verification by default, because
a camera on your LAN has a self-signed certificate that can never validate.
That trades away MITM protection *on your own network* for a stream that works
at all; `--tls-verify` turns it back on if your camera has a real certificate.

**Transport defaults to TCP.** `--rtsp-transport udp` is available, but UDP
media is routinely dropped by home routers, and the failure looks like a camera
that connects and then never delivers a frame.

**Reconnects on its own, forever, by default.** A dropped packet, a camera
reboot, or the laptop itself sleeping and waking is routine and never ends
the run — a failed read retries with a short delay that doubles after each
consecutive failure (`--reconnect-delay`, default 2s, up to `--reconnect-max-delay`,
default 30s), resetting back to 2s as soon as a read succeeds again.
`--reconnect-attempts` defaults to `0`, meaning never give up on its own;
pass a positive number if you want it to give up after that many failures
instead (handy for a quick test). A video file still stops immediately on
failure, since for that it's real: actually the end of the file.

**The password never gets logged.** `user:pass@` in the URL is masked to `***@`
everywhere the source gets printed. It is still sitting in your shell history
and this machine's process list in plain text, the way any command-line
credential is — fine for testing on your own network, worth keeping in mind
before this becomes a shared or long-running deployment.

**Set `--camera-id`** to something meaningful once it's a real camera —
`entrance`, `billing`, `inventory` — it's what tells sightings apart in
`data/events.db` and the dashboard once there's more than one.

**Watch the live feed on your phone with `--stream`.** This is the actual
annotated video — boxes, names, scores — not the analytics dashboard below:

```bash
./start.sh watch --source "rtsps://admin:pw@192.168.29.143:554/video/live?channel=1&subtype=0" --stream
```

It prints a URL for your phone, e.g. `http://192.168.29.240:8778/` — open it
in a browser on any device on the same Wi-Fi. Like the dashboard, there's no
login on it: anyone on your network who has the URL can watch. `--stream-port`
changes the port if 8778 is taken; `--stream-quality` trades image quality for
less bandwidth on a slow Wi-Fi link.

**If the phone URL doesn't load at all**, the most common cause isn't the
network — it's that the `watch` process actually running right now was
started *without* `--stream` (easy to do if you restarted it from an old
terminal, or tuned a flag and forgot to re-add it). Nothing will be listening
on the port in that case. Confirm with `ps aux | grep src.app` and check the
full command line it's actually running with; if `--stream` isn't in it,
stop that process (`Ctrl-C`) and start it again with `--stream` included.

**Watching from off the LAN (not just your phone on the same Wi-Fi):**
`./stream_tunnel.sh` wraps the same `--stream` flow in one command and hands
back a public URL over ngrok, for when the viewer isn't on the camera's
network at all:

```bash
./stream_tunnel.sh
```

It finds the camera by `CAMERA_MAC` (so it survives the router reassigning
its IP), (re)starts `src.app --stream` against it, then runs `ngrok http`
against that port and prints the public URL. Ctrl-C stops both the camera
process and the tunnel. One-time setup in `.env` (see `.env.example`):
`CAMERA_MAC`, `CAMERA_USER`, `CAMERA_PASS` (URL-encoded, e.g. `@` → `%40`),
and `NGROK_AUTHTOKEN` — the script applies the authtoken itself on every run.
Set `STREAM_BASIC_AUTH=user:pass` in `.env` to gate the tunnel URL with a
login; without it the script warns loudly that the link is fully public to
anyone who gets it.

**If the video itself looks delayed — anywhere from 2 to 30+ seconds, and
getting worse the longer it runs** — detection can't keep up with the
camera's frame rate, and RTSP over TCP never drops frames on its own, so the
backlog just keeps growing.

**This is now drained in software, and the reason it had to be is worth
knowing.** `camera.py` sets `CAP_PROP_BUFFERSIZE = 1`, which reads like a
capped buffer and is not one: **the FFMPEG backend ignores it**, and FFMPEG is
the backend every RTSP URL uses. `set()` returns `False` and the property
reads back `-1`. A comment used to call that "harmless where ignored", which
is exactly how it came to be relied on. It is not harmless — believing the
buffer is capped is what lets an unbounded backlog go unnoticed.

So `_LatestFrameReader` does the job instead: a reader thread that decodes
continuously and keeps only the newest frame, so `read()` always hands back
the freshest picture and the backlog is discarded. It runs for live sources
only — a video file wants every frame and has no real-time constraint to
trade against, and `./start.sh test` checks both halves of that.

**The damage was never just latency.** Frames arriving 1/30 s apart in
content while the caller stamps them ~1/10 s apart by the clock means picture
time stops tracking wall-clock time. That ratio isn't even stable — it holds
while the backlog drains evenly and breaks whenever the decoder catches up in
a burst, which is what a phone on Wi-Fi does constantly. The tracker
extrapolates over the elapsed *wall-clock* gap; when a burst advances the
picture 0.3 s while the clock advances 0.1 s, the person has moved three times
further than predicted, the IoU gate rejects the match, and the track shatters
mid-transit. **A track lost mid-transit is a missed count**, and nothing
downstream recovers it.

Measured with a 30 fps source against a 10 fps consumer: without draining the
backlog grows without bound; with it the newest frame stays ~3 frames behind
live and content advances evenly, 2–5 frames per read.

Draining bounds the latency but does not make detection faster. If the picture
is still behind, the camera is streaming more pixels than you need — most IP
cameras expose a second, lower-resolution **sub-stream** made exactly for
this. Try `subtype=1` instead of `subtype=0`:

```bash
./start.sh watch --source "rtsps://admin:pw@192.168.29.143:554/video/live?channel=1&subtype=1" --stream
```

For counting specifically, `--input-size` is the more direct lever — see
[Detection rate is the whole game](#detection-rate-is-the-whole-game).

**Verified against a real camera** (CP Plus CP-UNC-TA21L3B-LQ, 2MP PoE
bullet): `rtsps://` + TCP transport + certificate verification off pulls a
1920x1080 H.265 stream. The FFmpeg options reach OpenCV through
`OPENCV_FFMPEG_CAPTURE_OPTIONS`, which `camera.py` sets for you.

## Multiple cameras

One `watch` process per camera, all writing to the same two databases. Each
needs its own `--camera-id`, and its own `--stream-port` if you use
`--stream`:

```bash
./start.sh watch --camera-id entrance --source "rtsps://.../channel=1&subtype=1"
./start.sh watch --camera-id billing  --stream-port 8779 \
                 --source "rtsps://.../channel=1&subtype=1"
```

Cameras configured in [the console](#the-site-console) are named instead of
spelled out, and their address is looked up by MAC at start:

```bash
./start.sh watch --camera entrance          # --source and --camera-id both come from the console
./start.sh count --camera back-door
```

**Identity is shared, deliberately.** A customer who walks from the entrance
camera to the billing camera comes back as the *same* `Unknown-NNN`, because
every camera reads and writes one stranger register (`data/strangers.db`).
That is the whole point of the second camera: one visitor on two cameras,
not two visitors. Footfall counts them once, and the dashboard shows the
cameras they appeared on so you can see the movement.

**Do not give each camera its own register.** Splitting them (`--strangers-db`
per camera) is supported but breaks exactly the property above: the two
registers number independently, so entrance's `Unknown-005` and billing's
`Unknown-005` become two unrelated people sharing one label in the event log,
and the same visitor is counted twice.

**Why SQLite and not the old flat file.** `data/strangers.npz` held the whole
register in memory and rewrote the entire file on save, so two cameras would
both mint `Unknown-005` from their own stale copy and then overwrite each
other — guaranteed corruption, not a rare race. The SQLite register mints
labels inside a `BEGIN IMMEDIATE` transaction, so a second camera waits for
the lock and then reads a number that already includes the first one's row.
Verified with two processes minting 50 strangers simultaneously: no duplicate
labels, no lost rows. An existing `data/strangers.npz` is imported
automatically the first time the new code runs, and then left alone.

**A caveat worth measuring.** The `--unknown-threshold` default was tuned on
*same-camera* pairs. A customer at the entrance and the same customer at
billing is a different sensor, angle and lighting, which is a harder match —
so cross-camera recognition may need its own threshold, or may not be
reliable at small face sizes regardless. Check it against real footage from
both cameras before trusting the numbers (see *Tuning*).

**Testing with one IP camera.** `--source 0` opens a local camera device (a
laptop's built-in webcam) as a stand-in second camera, purely to exercise the
shared-register code path without buying a second IP camera:

```bash
./start.sh watch --camera-id entrance --source "rtsps://..."
./start.sh watch --camera-id billing --stream-port 8779 --source 0
```

This proves the plumbing (one register, two processes, no corruption, a
match carries across) — it does not prove real cross-camera matching, since
a laptop webcam's range and lighting look nothing like a second IP camera.
Treat a match here as "the mechanism works," not "the threshold is right."

## Footfall API

For another system to pull the numbers on a schedule, rather than a person
reading the dashboard:

```bash
./start.sh api --api-key <key>            # 127.0.0.1:8780
./start.sh api --api-key <key> --host 0.0.0.0    # reachable from the network
```

### `/v1/counts` — integrate against this one

Entries, exits and occupancy from the counting chain. No identity involved, so
it counts people who never faced a camera, and every figure has a direction.
Recognised workers are left out of every figure here and reported apart
under `workers_excluded` (null when nobody was recognised) — see
[Workers are never counted](#workers-are-never-counted).
`/v1/attendance?from=…&to=…` serves the
[attendance](#worker-attendance) table.

```bash
curl -H 'X-API-Key: <key>' \
  'http://127.0.0.1:8780/v1/counts?from=2026-09-15&to=2026-09-15'
```

```json
{
  "from": "2026-09-15T00:00:00",
  "to": "2026-09-15T23:59:59",
  "entries": 84,
  "exits": 84,
  "occupancy": 0,
  "provisional": 0,
  "provisional_rate": 0.0,
  "cameras": ["door-overhead"],
  "hourly": [{ "hour": "2026-09-15T09:00", "entries": 12, "exits": 4 }]
}
```

Add `&camera=door-overhead` to scope it to one door. A database with no
crossings yet returns zeroes plus a `detail` field rather than a 500.
`visits` is null unless Stage 2 is running — null
rather than zero, so a caller can tell "the stage is off" from "the stage ran
and found nobody".

Two more routes come with the later stages:

```bash
curl -H 'X-API-Key: <key>' 'http://127.0.0.1:8780/v1/conversion?days=14'
curl -H 'X-API-Key: <key>' 'http://127.0.0.1:8780/v1/validation'
```

`/v1/conversion` gives entries, visits, transactions and both conversion rates
per day. `/v1/validation` gives the measured gross and net error against
whatever ground truth has been recorded, and says whether the sample is big
enough to mean anything.

### `/v1/footfall` — who came through, not how many

This one serves the face pipeline. **`unique_visitors` counts identities
resolved, and is not a footfall figure** — it misses everyone whose face was
never usable and inflates when one visitor fragments across several ids
(measured here: 24 unique visitors in a house of four). It is kept because the
per-visitor detail and photographs are what some callers actually want, and
when crossing data exists for the same window the response carries a
`counting` block beside it so the gap is visible rather than invisible.

```bash
curl -H 'X-API-Key: <key>' \
  'http://127.0.0.1:8780/v1/footfall?from=2026-09-15&to=2026-09-15'
```

```json
{
  "from": "2026-09-15T00:00:00",
  "to": "2026-09-15T23:59:59",
  "unique_visitors": 18,
  "strangers": 18,
  "workers": 8,
  "unattributed_sightings": 0,
  "counting": { "entries": 84, "exits": 84, "occupancy": 0, "provisional": 0 },
  "page": 1,
  "page_size": 10,
  "total_pages": 3,
  "pages_remaining": 2,
  "visitors": [
    {
      "id": "phani",
      "type": "named",
      "sightings": 302,
      "first_seen": "2026-09-15T07:33:15",
      "last_seen": "2026-09-15T22:08:33",
      "best_score": 0.6936,
      "cameras": ["front-door", "billing"],
      "image_url": "http://127.0.0.1:8780/v1/image?path=known_faces/phani/001.jpg&key=<key>"
    }
  ]
}
```

| Route | Params | Returns |
|---|---|---|
| `/v1/footfall` | `from`, `to`, `type=all\|named\|stranger`, `page` (default 1), `page_size` (default 10, max 100) | A page of the distinct people in the window, each with a photo link |
| `/v1/daily` | `days` (default 14) | Distinct people per calendar day |
| `/v1/image` | `path` (from a response) | The JPEG itself |
| `/v1/health` | — | Liveness, no key needed |

`from`/`to` take `YYYY-MM-DD` or `YYYY-MM-DDTHH:MM:SS`. A bare `to` date means
the end of that day, so `from=X&to=X` is the whole of day X rather than one
instant. `image_url` is absolute, already carries the key (so it drops
straight into `<img src>`), and is built from the request's `Host`, so it
works as-is from wherever the caller reached the API.

**`/v1/footfall` is paginated.** `unique_visitors`/`strangers`/`workers` are
totals for the whole time window, but `visitors` only holds one page of them
(`page_size`, default 10, capped at 100). Keep requesting `page + 1` while
`pages_remaining > 0`; an out-of-range `page` clamps to the last page rather
than erroring or returning empty.

**A key is required on everything except `/v1/health`** — `X-API-Key:` header
or `?key=`. Omit `--api-key` and one is generated and printed, but it changes
on every restart, so pass your own for anything real.

**Before exposing it beyond this machine.** The response names the people in
your home and links to their faces, and the server speaks plain HTTP — the key
is the only thing in front of that, and anyone who can watch the traffic can
read both. Put it behind TLS (a reverse proxy) before it crosses a network you
don't control, and prefer giving a partner a narrow, rotatable key over the
one you use yourself.

**Counting matches the dashboard's footfall**, for the reasons in *Counting
distinct people*: a named person counts once however many cameras saw them,
each distinct `Unknown-NNN` counts once, and plain `Unknown` rows are reported
separately as `unattributed_sightings` rather than folded in — nothing tells
them apart, so counting them as people would invent visitors.

## Dashboard

```bash
./start.sh dashboard          # opens http://127.0.0.1:8777
```

A local web UI over both logs. It reads `data/events.db` while the cameras are
running, so leave it open in a second terminal alongside `./start.sh count` (or
`./start.sh`) and it updates every three seconds. It renders whichever halves
exist: a counting-only install shows entries and exits and hides the
identity sections, and a face-only install does the reverse. A **Worker
attendance** table (one row per enrolled person per day, last 14 days, newest
first) appears once any camera has been run with `--track-attendance`; it is
the same data as `./start.sh attendance` and `/v1/attendance`, and marks a
time "seen" when only their face was in view rather than a door crossing.

**On your phone:**

```bash
./start.sh dashboard --host 0.0.0.0
```

This prints a second URL, e.g. `http://192.168.29.240:8777/` — open that on
your phone's browser (same Wi-Fi as the laptop). The default (`127.0.0.1`)
only answers the laptop itself; `--host 0.0.0.0` is what makes it reachable
from anywhere on the network. There's no login on it either way — with
`--host 0.0.0.0`, anyone on your Wi-Fi with the URL can open it and see the
saved face crops, so it's fine on a trusted home network but not a shared or
public one. The laptop's LAN address can change later (router reassigns it);
if the phone URL stops working, just re-run the command and use whatever it
prints that time.

What it shows, summary first:

- **People in and out** — the measured numbers from `./start.sh count`: today's
  entries, exits and how many are inside now, with a 14-day chart of entries
  against exits (hover a bar for the day's breakdown). The section is hidden
  entirely when the counting chain has never run, rather than showing a row of
  zeroes that reads as a quiet day. Two warnings surface here when they apply:
  crossings left unclosed at the end of a day, and a provisional rate over 5%,
  which means the camera is mounted too close to the line. Two more tiles
  appear when the optional stages are running: **visits** (Stage 2) and
  **conversion** (Stage 4), the latter labelled with which denominator it used.
- **Footfall** — today's distinct-people count as a big number, and a 14-day
  bar chart next to it (hover a bar for the breakdown). Unlike the other
  sections, this one ignores the 5m/15m/1h/24h window picker — it's always
  grouped by calendar day, counting a named person or a distinct
  `Unknown-NNN` once per day no matter how many times they were logged.
  Plain `Unknown` rows (logged before stranger ids existed, or with
  `--no-stranger-ids`) can't be told apart from each other, so they're left
  out of this count and only show up in the per-day "sighting(s)" tooltip.
  See [Counting distinct people](#counting-distinct-people) for what
  "distinct" means here and its limits.
- **Visible now** — anyone logged in the last 90 seconds, with their enrolment
  photo, last score, and how long ago.
- **Presence** — one lane per person across the window, a tick per sighting.
  Tick colour encodes confidence against the match threshold.
- **Everyone seen** — sightings, first seen, last seen, best score.
- **Event log** — every sighting, with its saved face crop where one exists.

**Everyone seen** and **Event log** are paginated, 10 rows per page — both
can grow into the hundreds once a camera's been running a while. Switching
the 5m/15m/1h/24h window resets both back to page 1; the live auto-refresh
every three seconds does not, so you can read page 3 while new events keep
arriving underneath.

Every score is drawn as a bar with the **0.363 threshold marked on it**, because
that line is what separates a name from `Unknown`. A bar that stops just short of
the tick is a near miss — usually a known person the matcher failed, not a
stranger. The footer counts those explicitly.

Will only ever read images out of `known_faces/` and `data/faces/`. Standard
library only — no web framework, nothing added to `requirements.txt`.

## The site console

```bash
./start.sh console            # opens http://127.0.0.1:8800
```

The dashboard above answers *what happened*. The console is for *running the
site*: it configures the cameras, starts and stops them, and is where somebody
names the faces the gallery could not place. It is the only part of this repo
that assumes its user has no shell.

It loads **no models, deliberately.** The capture service already holds ~180 MB
of weights and the cameras' RTSP sessions; a second process doing the same on
one box would halve the frame rate the counting chain depends on. So naming
somebody here is a file copy into `known_faces/`, not an embedding — which is
also why it takes effect when capture next reloads its gallery, rather than
instantly.

### Cameras are configured by MAC, not by IP

The Settings tab writes to `data/config.db`, and the field that matters is the
**MAC address**, not the IP. DHCP moves a camera whenever it reconnects; the
MAC does not. That is the same rule `lib_camera_source.sh` has always followed
for `.env` — the console just brings it into the UI:

- **Import from .env** reads every `CAMERA*_` block across, MAC, credentials
  and brand-specific stream path included, so an existing install does not get
  retyped into a web form.
- **Find on network** checks the ARP cache first (instant) and only then sweeps
  the subnet (~20s, 254 pings). Each camera card shows where it is right now,
  or says it is not on the network.
- The IP field stays optional, for a camera you have given a static address.
  When set, it wins.

Passwords are masked on the way out and the mask means *unchanged* on the way
back in, so the browser can edit a camera it was never shown the password for.

> **`.env` stores passwords already percent-encoded** — `camera_config.py` drops
> them into the URL verbatim, which is what `.env.example`'s "URL-encode it
> (`@` → `%40`)" note is about. The console stores the *real* password and
> encodes when it builds a URL, so **Import from .env** decodes on the way in.
> Without that every `%` becomes `%25` and the camera answers `401`.

### Starting and stopping capture

Each camera card on the Live tab has Start/Stop. Which service runs comes from
the camera's **Used for** setting — `src.app` for recognising people,
`src.count` for counting in and out. Both accept `--camera <slot>`, so the
child resolves its own address by MAC at the moment it starts, and a restart
after the router moved the camera just works.

**The services outlive the console, deliberately.** They are started in their
own session, so closing the browser, restarting the console, or the console
crashing does not stop the thing that is counting people. The pid is kept in
`data/config.db`, which is how a restarted console finds its children again.
Stopping is therefore explicit; there is no cleanup on exit that would take the
cameras down with the UI.

When a service dies on its own — a camera that went away, stale credentials —
the card says so and shows the tail of its log inline. Logs are per camera
under `data/logs/`, opened append-mode, because the reason a service died is in
the *previous* run's output and a restart is exactly when somebody wants it.

**This is a stopgap for a supervisor, not a replacement for one.** On a real
edge box the capture service wants to be a systemd unit: restart-on-failure,
start-on-boot, log rotation. What is here covers the customer-with-no-shell
case and deliberately reimplements none of that.

### Live view comes from the capture service, not from the camera

A camera has a small number of RTSP sessions to give — **some cheap units have
exactly one** — and the capture service is already using one. A console that
opened its own session to show you a picture would be competing with the thing
doing the actual work, and on a single-session camera it fails outright: the
Live tab shows "no signal" for a camera that is recognising people perfectly.
That happened on this repo's own front-door camera.

So a service started from the console also serves its annotated frames on
loopback (`--stream --stream-host 127.0.0.1`, see [src/stream.py](src/stream.py)),
and the console reads from there. Three consequences worth knowing:

- **Watching a camera costs the camera nothing.** No second session, no
  competition with detection.
- **You see what the system sees** — the boxes, names and HUD it is acting on,
  not raw video you have to take on trust.
- **Encoding is gated on someone watching.** JPEG-encoding every frame of a
  1080p stream is real CPU on an edge box, and most of the day nobody has the
  tab open, so `update()` returns without touching the frame until a request
  marks interest.

When *no* service is running for a camera, the console falls back to opening
its own `subtype=1` connection — safe precisely because nothing else holds one,
and necessary so a camera can be previewed while being set up. That session is
dropped 20 seconds after the last viewer looks away.

The page fetches one JPEG per second rather than holding an MJPEG stream open.
A stream per camera is a *browser connection* per camera held open forever, and
browsers allow about six to one origin — after a few redraws the stale ones
saturate the pool and every `/api` call queues behind them, which presents as
the whole console hanging rather than as a video problem. Polling costs one
short request a second and shares the same decoded frame server-side.

### Sightings: who is here, not what happened

The tab leads with **Seen in the last 5 minutes / 15 minutes / hour** — one card
per person, most recently seen first, with how many times and on which cameras.
The raw event stream is the wrong shape for "who is here": the cooldown still
lets one person in a doorway produce an entry every thirty seconds, so a busy
quarter hour is dozens of cards of the same four faces. The full stream is still
below, under *Every sighting*.

Each card shows that person's **best-scoring** crop from the window rather than
their latest, because the last frame before somebody walks out of shot is
usually the worst one of the visit.

**`Unknown` is not shown as a person.** Every face the gallery could not place
shares that one label, so a card reading "Unknown, 21×" would claim one visitor
stood there for fifteen minutes when it was twenty-one different people. It gets
a separate tile with a **Review them** button that filters the list below.

The whole tab refreshes every ten seconds while it is on screen, and stops when
it is not.

### Naming people from a sighting

**Name…** on any sighting copies that crop into `known_faces/<Name>/` as the
next numbered sample. The crop the event log kept is already padded by
`crop_face`, which is the shape enrolment wants, so this copies rather than
re-detecting — that is what keeps the console free of models. It needs capture
to be running with `--save-faces`, which is what the console starts it with.

### S2T settings

Server URL, device id and key, batch size and interval, plus a switch to stop
forwarding without stopping capture. The key is masked the same way camera
passwords are. Each camera card also has a **Stock2Track camera id** — a camera
without one is never synced. The sync agent itself is started and stopped from
here; see [Syncing to Stock2Track](#syncing-to-stock2track).

### Two things to know before this reaches a customer

**There is no login.** Bound to `127.0.0.1` by default; `--host 0.0.0.0` makes
it reachable from the LAN and anyone there can then configure cameras and see
face crops.

**`data/config.db` holds camera passwords in plaintext.** It is gitignored, but
that is a weaker position than a `.env` file on a box somebody had to SSH into,
and it is the open question to settle before this ships.

---

## Syncing to Stock2Track

```bash
./.venv/bin/python -m src.s2t_sync     # or Start under S2T settings in the console
```

> **Animesha streams.** The same agent also sends goods deliveries, daily unique
> visitors and (with both switches on) staff attendance to `/api/animesha` — see
> [ANIMESHA.md](ANIMESHA.md) for what is sent, how, and how to switch each on.

This is the third of the three processes: capture writes the database, the
console configures the site, and this forwards crossings to Stock2Track. Its
shape comes from Stock2Track's own integration guide (`Footfall_API.md`) — where
the two disagree, the guide is right.

**One agent per site, not per camera.** A device key authorises a PC, not a
camera, and the heartbeat has to keep running when one camera's capture is
down. The console runs it as its own service (log in
`data/logs/__s2t_sync__.log`).

**Setup:**
1. On the Stock2Track database, run
   [`Cameraregistration.sql`](Cameraregistration.sql) once per camera, with the
   PC's device id, that camera's id and the shop's location id filled in. It
   prints `X-Device-Id` and `X-Device-Key` **once** — only the key's hash is
   stored, and re-running it for the same device and camera issues a new key
   and kills the old one. Leave `@AllowGuestRef` at 0 (see Level 2 below).
2. In the console's S2T settings, enter the device id and key.
3. On each camera card, set its **Stock2Track camera id** to the camera id used
   in step 1. Cameras without one are skipped, not guessed.

**What is sent, and what never is.** By default only `crossings` rows are sent:
camera, direction, time, and whether the person was enrolled (as `personType`
Employee or Unknown — never a name). No face, image or embedding has a field in
the payload. Face sightings are sent only once `s2t.level2_authorized` is on,
which must wait until Stock2Track has authorised this device for Level 2. Even
then a stranger goes as `Guest` with their `Unknown-NNN` as `guestRef`, and an
enrolled person still goes as `Employee` with no name.

**Outages.** The `crossings` table is the outbox. Every crossing gets an
`event_uuid` when it is recorded, and keeps it across retries, so a resend comes
back `Duplicate` rather than as a second person. A row leaves the outbox only
when Stock2Track answers Accepted, Duplicate or Rejected — never on a network
failure. 5xx responses and timeouts back off 30s → 1m → 5m → 15m; a `401` stops
the agent rather than retrying something that cannot succeed. A heartbeat goes
every 5 minutes regardless of uploads. Timestamps carry a UTC offset, and each
camera's `sequence_no` counts up so a gap is visible.

> `s2t_sync.py`'s docstring says `./start.sh s2t-sync`, but `start.sh` has no
> such mode yet — use the command above or the console.

---

## When recognition goes wrong: cleaning the gallery

If the camera starts confidently naming the wrong people, the threshold is
usually not the real problem — the gallery is. Check it:

```bash
./start.sh clean-gallery              # dry run -- a report, nothing moved
./start.sh clean-gallery --apply      # move the bad images out
```

It compares every image in `known_faces/<Name>/` against that person's
hand-enrolled `known_faces/<Name>.jpg` and flags three kinds of problem:

| Flagged | Why it matters |
|---|---|
| **no face found** | Too blurry or too small for the detector. It contributes nothing but still gets embedded on every rebuild. |
| **face under `--min-face-px`** | Aligning a 40px face to 112×112 is mostly upscaling. The embedding it produces matches almost anything — these are what generate confident wrong names. |
| **scores below `--min-similarity`** | It isn't that person. Almost always the `--grow-gallery` feedback loop having filed a stranger. |

Flagged files are **moved to `data/quarantine/<Name>/`, not deleted** — look
through them and move anything back that the check got wrong. Your original
`known_faces/<Name>.jpg` is never touched; it's the trusted anchor everything
else is judged against, so keep one good photo per person there.

Rebuild afterwards so the change takes effect:

```bash
./start.sh --rebuild --source ...     # or just delete data/gallery.npz
```

## Counting people in and out

```bash
./start.sh check --source rtsps://...   # 1. can this mount be counted from at all?
./start.sh line  --source rtsps://...   # 2. click two points to place the line
./start.sh count --source rtsps://... --line 0.4,0.9,0.9,0.8 --input-size 320
./start.sh test                    # 66 checks over the counting chain
```

```
Camera A  ->  capture  ->  person detect  ->  track  ->  line crossing  ->  entries / exits
              drain to     YOLOX-s          predict +    + hysteresis
              newest                        IoU +        band
              frame                         Hungarian
```

**Run `check` and `line` before the first real count.** Between them they
settle the two questions that decide whether any number off this camera means
anything: is the detection rate high enough for tracks to survive a transit,
and is the line where people's feet actually cross. Neither is visible by
looking at the picture, and getting either wrong produces a quietly wrong
count rather than an error.

**Why the face pipeline cannot answer this.** Three separate failures, and only
the third is a threshold:

- **There is no direction anywhere in it.** `events.py` records a *sighting*.
  A face at the door looks identical whether the person is walking in or out.
- **A face is optional; a body is not.** The 70px floor and the quality floor
  are both correct for identity and fatal for counting — people walk in looking
  at the door handle, at a phone, at a shelf.
- **Anonymous re-identification does not separate**, as measured here: stranger
  pairs that *should* merge score a median 0.349, pairs that must not reach
  0.353 at the 90th percentile.

So counting stopped being derived from identity. A body crossing a line has a
direction by construction, and needs no face at all.

### The line and the band

A bare line double-counts anyone who pauses on it, and people pause constantly —
holding the door, checking a phone, letting a trolley through. Each wobble
across a zero-width line is another entry. The line is therefore fattened into a
**hysteresis band**, and a crossing is committed only when a track leaves the
band on the far side from where it entered.

That one detail is worth more accuracy than any model upgrade in this pipeline,
and two of the tests exist for it: `hesitating in the band counts nothing` and
`jitter on the line is one entry`. A bare line fails both.

| Flag | Default | Effect |
|---|---|---|
| `--line` | `0.5,0,0.5,1` | Counting line as `x1,y1,x2,y2`, in fractions of the frame |
| `--band` | `0.06` | Hysteresis half-width, as a fraction of frame width |
| `--flip` | off | Swap which side counts as inside |
| `--anchor` | `feet` | Where on the body the crossing is measured — `centroid` for a true overhead mount, `feet` for a tilted one |
| `--min-hits` | `5` | Observations before a track may **emit** a crossing — see [What a crossing actually requires](#what-a-crossing-actually-requires) |
| `--min-side-dwell` | `3` | Consecutive observations before a side counts as settled |
| `--input-size` | `416` | Detector input resolution; smaller is faster. **The most important flag here** — see [Detection rate is the whole game](#detection-rate-is-the-whole-game) |
| `--roi` | off | Restrict detection to `x,y,w,h`. **Not** a speed optimisation — see below |

With the endpoints given top-to-bottom, left-to-right counts as *in*. The
preview draws the resulting normal as an arrow labelled `IN`, so which way is
which is settled by looking rather than by reasoning about winding order.

### Placing the line by clicking

Four fractions are the right thing to store — they survive a resolution
change — and a hopeless thing to arrive at by arithmetic. So don't:

```bash
./start.sh line --source rtsp://user:pass@192.168.1.45:554/stream1
```

Click two points, walk someone through, press `s`. It prints the `--line`
flag to paste into `./start.sh count`. `f` flips which side is IN, `[` and `]`
resize the band, `r` starts over, `q` quits without printing. It writes
nothing and counts nothing, so it is safe against a live camera.

**Draw it on the floor, not across the door.** The count measures a track's
anchor point, which with the default `--anchor feet` is the bottom-centre of
the body box — a point that travels across the *floor*. A line drawn over the
door frame or the wall above it lives in a different plane, and under
perspective the floor threshold is somewhere else in the image entirely. The
picker marks each detected person's anchor with a yellow dot for exactly this
reason: **put the line where those dots cross it.**

**The segment is a sight-line; the infinite line is the boundary.** The
crossing test is a signed distance to the infinite line through your two
points, not to the segment you drew. Two consequences, and they surprise in
opposite directions:

- Sliding both endpoints along the line, or shortening the segment, changes
  **nothing**. Only the line's position *across* the traffic, and its angle,
  are arithmetic.
- A short segment neatly spanning the doorway still counts someone walking
  past well off to one side, because they are still on the far side of the
  infinite line. `--roi x,y,w,h` is the only thing that actually bounds this:
  it stops the detector looking outside a box.

Both previews shade the band right across the frame for this reason, with the
configured segment brighter between its endpoints. An earlier version drew the
band ending at the segment, which made stray counts look impossible.

### What a crossing actually requires

Two guards keep detector noise out of the count, and knowing exactly what they
ask for tells you why a real person sometimes isn't counted:

- **`--min-side-dwell`** (default 3) — a side has to hold for this many
  *consecutive* observations before the track is treated as having settled
  there. One jittery box on the band edge is not a side.
- **`--min-hits`** (default 5) — a track must have been seen this many times
  before it can **emit** a crossing. A two-frame flicker on a floor pattern
  cannot become a visitor.

So the shortest transit that can possibly count is **7 observations**: three
settled outside, one in the band, three settled inside. At 15 fps that is
under half a second and nothing to worry about. At 6 fps it is more than a
second, and people cross a doorway faster than that. Which is one half of why
[detection rate](#detection-rate-is-the-whole-game) dominates everything else
here; the next section is the other half.

> **Note the word *emit*.** `--min-hits` gates emitting a crossing, not
> *recording* which side a track has settled on. That distinction is the whole
> correctness of the thing. When it gated both, the first five observations of
> every track could not establish a side — so anyone the detector picked up
> fewer than five observations before the band arrived at the line with no
> origin at all. Their far side became the "first settled side", which emits
> nothing and wasn't even flagged provisional: a real person walked through
> and the count silently did not move. A doorway camera picks people up a few
> frames before the line constantly, so that was not an edge case.

### Detection rate is the whole game

Every other knob is second-order next to this one. The tracker associates a
detection with where it predicted the track would be, and a track's **first
two observations have no velocity to predict with** — they are matched on raw
box overlap. Once a walker moves further than their own box between ticks
there is no overlap left, and IoU is not merely small there, it is exactly
zero with no gradient to rank candidates by.

Measured on this deployment's geometry (711 px/m, a 128 px head box), for a
1.4 m/s walk:

| detect fps | moves | IoU vs last box | track forms, IoU gate alone | with the travel budget |
|---|---|---|---|---|
| 15 | 66 px | 0.324 | yes | yes |
| 12 | 83 px | 0.221 | yes | yes |
| 10 | 100 px | 0.133 | **no** | yes |
| 8 | 124 px | 0.022 | no | yes |
| 6 | 166 px | 0.000 | no | yes |
| 5 | 199 px | 0.000 | no | yes |
| 3 | 332 px | 0.000 | no | no — past the cap |

The nasty part was that this is **speed-dependent**, so it read as randomness
rather than as a rate problem: at 10 fps someone strolling formed a track and
was counted, someone walking normally never got past their second observation
— never confirmed, never drew a box, never counted.

Newborn association therefore also allows a plain **travel budget**: a
detection within 12 box-widths per second of where the track was last seen is
a candidate even when the boxes no longer overlap at all. At a doorway mount
the box is roughly a head (~0.18 m), so that is about 2.2 m/s — a brisk walk,
and a fair ceiling on how fast anyone crosses a doorway. It only ever *adds*
candidates that IoU rejected, so it cannot break an association that already
worked, and it is capped at 2 box-widths however long the gap. Past the cap
association fails honestly rather than guessing.

**That is a floor, not a target.** It keeps a walking person trackable down to
about 6 fps, but a crossing still needs [7 observations to
commit](#what-a-crossing-actually-requires), and at 6 fps a doorway transit
may not supply them. Raise the rate; don't lean on the budget.

**So watch the `detect` figure in the preview HUD, and buy frames with
`--input-size`.** Measured on an M-series CPU at 1280×720:

| `--input-size` | ms/frame | detect fps | walking px/tick |
|---|---|---|---|
| 256 | 55 | 18.2 | 55 |
| 320 | 68 | 14.8 | 67 |
| 352 | 81 | 12.3 | 81 |
| **416** (default) | 100 | 10.0 | 100 |
| 512 | 153 | 6.5 | 153 |

`--input-size 320` is the sweet spot on a CPU: it clears the cliff with margin
and still resolves a person at doorway distance. Adding `--identify` costs
another ~51 ms/frame, which on its own can drop you back under the line — run
counting without it if the count matters more than the names.

### Three things measurement changed

**The ROI crop does not make inference cheaper.** The natural assumption, and
wrong: the network input is a fixed square, so a crop is letterboxed up to
exactly the same tensor as the whole frame. Measured at **125 ms for a
half-area ROI against 111 ms for the full frame** — the extra resize makes it
marginally worse. `--roi` is for excluding a window, a mirror or a poster of a
person from the frame, not for speed. Input size is the dial that changes cost.

**The int8 weights in OpenCV Zoo are silently broken through `cv2.dnn`.** They
load, they run, and they are fast (64 ms against 117 ms) — and the objectness
head comes back *identically zero* across all 8400 anchors, one unique value,
while the box head still produces plausible numbers. No error, no warning, a
detector that never detects. Only the fp32 weights are downloaded. Measured
alternatives:

| | Latency | Rate | Against the 640 fp32 baseline |
|---|---|---|---|
| fp32 @640 | 117 ms | 8.6 fps | baseline |
| **fp32 @416** | **33 ms** | **30.1 fps** | 10/10 people found, mean IoU 0.934 |
| fp32 @320 | 22 ms | 44.5 fps | 10/10 found, 1 spurious, mean IoU 0.918 |
| int8 @640 | 64 ms | 15.7 fps | **0/10 — detects nothing** |

**The tracker needs motion prediction, not just IoU.** Comparing each detection
against the track's *last* box fails at realistic frame rates — at a 3 m
ceiling with a 128 px head, a walking person moves further than their own body
between ticks:

| Detection rate | Walking 1.4 m/s | Hurrying 2.0 m/s |
|---|---|---|
| 10 fps | IoU 0.125 ✗ | 0.000 ✗ |
| 15 fps | 0.317 | 0.149 ✗ |
| 30 fps | 0.588 | 0.460 |

Against the usual 0.3 gate a walking person is unmatchable below 15 fps.
Lowering the gate matches anything to anything; comparing against the
*predicted* box is the fix, because then only the prediction residual displaces
it (5 cm residual → IoU 0.565). **Watch the detection rate in the preview HUD** —
below about 10 fps the symptom is not an error but a slowly wrong count.

### Provisional crossings, and what they mean

A track that settles on a side it was never established on has no origin to
compare against. Two ways that happens, and they are the same claim:

- **First seen inside the band** — the detector missed the approach entirely.
- **Seen on the far side, but never for `--min-side-dwell` consecutive
  observations** — so no origin was ever committed.

Discarding either undercounts; inferring the direction from where the track
exits is usually right and sometimes badly wrong (someone who turned around in
the doorway looks identical). The inference is made and the result flagged
`provisional`, reported separately in the API, the dashboard and the run
summary, so the guess never silently becomes the headline number.

The second case used to be dropped with no trace at all, which is strictly
worse than flagging it: it is the same person walking through the same door as
the first case.

**A provisional rate above a few percent is not a threshold to tune.** It means
the camera cannot see enough floor either side of the line for tracks to
establish, and the fix is a wider lens or a higher mount.

### Occupancy closes the day, and that is a weak check

`occupancy = entries − exits`. Errors cancel inside `entries` and accumulate
here, which makes it the most fragile number the system produces — and gives it
a free daily test: at closing it should return to zero.

Be honest about what that proves. It measures **net** error only. A missed entry
and a missed exit cancel exactly, and the same failure modes produce both, so
they tend to. A non-zero residual proves something is wrong; a zero residual
proves very little. Real validation means hand-counting recorded video and
reporting misses and phantoms separately — expect gross error to run two to
four times net.

---

## Visits, names and conversion

Three optional stages sit on top of the count. **None of them changes an entry
or an exit by one** — switch all three off and the footfall number is
identical. That is what makes them optional rather than load-bearing, and it is
why the consent-gated one can be refused by a customer without breaking
anything.

```bash
./start.sh count --source rtsp://... --reid                # Stage 2: visits
./start.sh count --source rtsp://... --reid --identify     # + Stage 3: names
./start.sh pos import tills.csv                            # Stage 4: conversion
./start.sh pos conversion --days 14
```

### Stage 2 — visits, not just entries

A customer who steps out for a phone call and comes back is two entries and one
visit. `--reid` groups them, using a whole-body appearance embedding
(YoutuReID, 768-d) taken once per crossing rather than per frame.

**Body re-identification is really clothing re-identification.** Two people in
black jackets collide; the same person who takes a coat off does not match. So
it is scoped to what the signal can carry — matching is bounded to a
`--dedup-window` (default 30 minutes), which is not an optimisation but the
*definition*: a visit is a continuous presence, and re-entry inside the window
rejoins it. Someone returning six hours later is a second visit, which is both
defensible and the only claim the evidence supports. The window also keeps the
problem linear; all-pairs matching over a day needs a pairwise error rate below
0.02% at 500 visitors to hold false merges under 5%.

The threshold was measured, not guessed — 9 people, real detector crops, with
same-person pairs degraded the way a second sighting degrades them (flip,
dimming, blown exposure, upper-body framing, distance blur, rotation, crop
shift):

| Threshold | Same person merged | Different people wrongly merged |
|---|---|---|
| 0.45 | 100.0% | **11.1%** |
| 0.50 | 98.4% | 0.0% |
| **0.55** | **96.8%** | **0.0%** |
| 0.60 | 92.1% | 0.0% |
| 0.70 | 84.1% | 0.0% |

Different people topped out at 0.482 over 36 real pairs, so 0.55 keeps 0.068 of
margin while merging almost everything. **What this does not prove:** the
different-person figure is real evidence, the same-person figure is a proxy —
a degraded copy of one photo, not two independent sightings. Upper-body-only
framing (min 0.533) and blown exposure (min 0.491) already brush the threshold,
so the visit count is a **floor** on re-entries, not an exact figure.

### Stage 3 — names, and the consent gate

`--identify` runs the existing face stack as an *annotation* layer. A face
inside a track's box is a vote for that track; votes accumulate and one
decision is made when the track crosses. The faces are the face job's own
(`face_stage.py`): the same 70 px floor, quality floor, lead over the
runner-up and 3-frame naming bar as `./start.sh`, run once per frame and then
credited to tracks — and only on frames where somebody is being tracked.
Recognised workers are also logged as sightings, which is what
[attendance](#worker-attendance) is built from.

**This is where "the track is the unit of identity" gets implemented**, and it
is the fix for the 24-visitors-in-a-house-of-4 problem. Per-frame naming is
close to a coin flip on a doorway camera, and every frame that missed the bar
used to mint another `Unknown-NNN`. Here no single frame can name a track.

**It never invents an identity.** A face matching nobody enrolled leaves the
track anonymous, is not logged and leaves no crop, and an anonymous track
counts exactly the same. Stranger ids exist on a counting camera only if it is
explicitly given `--strangers` as well. **Enrolment is the consent gate** —
recognising a customer who has not opted in is consent-gated biometric
processing under GDPR Art. 9, Illinois BIPA, Texas CUBI and India's DPDP Act
2023; counting anonymous bodies is not.

Single camera only. Correlating a face on one camera with a body on another is
a genuinely hard problem this does not attempt — run it on the camera that can
see faces, which is the tilted one.

### Stage 4 — conversion, the number that pays for the rest

What a store owner usually wants from "unique visitors" is **conversion**: of
the people who came in, how many bought. That needs an accurate entry count
joined to the till and **no identity whatsoever**, which makes it the cheapest
thing here and the one that sidesteps the biometric question entirely.

```bash
./start.sh pos import tills.csv        # re-running is safe; refs de-duplicate
./start.sh pos conversion --days 14
```

The CSV needs a timestamp column (`ts`, `time`, `timestamp`, `datetime`,
`date`, `transaction_time` all work) plus optional `amount` and `ref`. Nothing
else is imported — no basket contents, no card numbers, no customer
identifiers, because nothing downstream would use them and holding them would
drag this system into a compliance regime it is otherwise outside of.

The denominator is stated rather than assumed: dividing by *entries* counts a
customer who stepped out twice; dividing by *visits* counts them once. Both are
reported when Stage 2 is running, and the gap between them tells you how much
re-entry your door sees.

---

## Is any of this true? Measuring it

```bash
./start.sh validate record --from "2026-09-18T09:00" --to "2026-09-18T11:00" \
    --entries 214 --exits 198 --note "busy Saturday, counted from video"
./start.sh validate report
```

Every accuracy figure in this README is an engineering estimate from how the
errors are structured. This is how they become measurements for *your* door.

**The daily occupancy closure check is not validation**, despite being free.
It measures **net** error, and a missed entry and a missed exit cancel exactly
— which they tend to, because the same failure modes produce both. A worked
example from the test suite: a system that sees 90 in and 90 out when the truth
was 96 and 96 has a **gross error of 6.25% and a net error of 0.0%**. Closure
would call it perfect.

```
gross error = (missed + phantom) / true      the honest figure
net error   = |missed - phantom| / true      what closure shows
```

`validate report` prints both, and expect gross to run two to four times net.

**How much counting:** pinning a ~5% error rate to ±2 points takes roughly
**450–500 hand-counted crossings** — about nine hours at 50/hour. Split it
across one busy day and one quiet one, because the failure modes differ: busy
hours fail through occlusion, quiet hours through tracks that never establish.
Count from recorded video, not live. The report says when your sample is still
too small to mean much rather than quoting a confident number from forty
crossings.

---

## Counting distinct people

**The count is dominated by one problem, and it isn't stranger clustering.** A
household member who is recognised all day *also* accumulates `Unknown-NNN`
ids, one for every appearance where the naming bar was missed — and footfall
counted each of those on top of their name. Measured here: a day reporting
**24 unique visitors** in a house of 4 was 4 named people plus 20 stranger
ids, 22 of 26 of which were those same enrolled people. Two things fix it:

- **Name on an appearance, not a frame.** A single frame off this camera is
  noisy: same-person similarity sits near the 0.50 bar, so naming is close to
  a coin flip per frame. Averaging the frames of one appearance (`track.py`'s
  `observe()`) cancels most of that. Measured on this repo's own captures, the
  correct name is applied **77–92% of the time from one frame, 100% from an
  average of three**. Fewer misses means fewer stranger ids minted at all.
- **Hand a stranger back their name when the evidence arrives**
  (`reclaim_named()`). A cluster that has collected a few sightings has a
  centroid far less noisy than the frame that created it; when that centroid
  clears the naming bar, the id is retired and its rows are relabelled. This
  runs automatically at startup and on the same interval as the merge pass.

**What still doesn't work, honestly:** merging one stranger into another.
Measured on ids with a confident identity, pairs that *should* merge score a
median 0.349 while pairs that must *not* merge reach 0.353 at the 90th
percentile — the distributions overlap almost entirely, and no threshold
separates them. Lowering `--unknown-threshold` to catch more fragments starts
fusing different people together instead. The reason is structural: a stranger
comparison is two degraded camera crops, while a gallery comparison has a
clean enrolled photo on one side. So genuine strangers will still fragment
somewhat — enrolling the people you actually care about is what fixes their
count, not tuning.

Every unidentified face used to be logged as plain `Unknown`, which meant ten
crops of one visitor were indistinguishable from ten different people. The
camera now tells strangers apart and gives each one a stable id:

```
[13:59:03] Unknown-001  [NEW PERSON]  -> data/faces/2026-09-12/135903_Unknown-001.jpg
[13:59:04] Unknown-001                    (same person again -- nothing saved)
[13:59:04] Unknown-002  [NEW PERSON]  -> data/faces/2026-09-12/135904_Unknown-002.jpg
```

**A crop is saved the first time a person appears and not again.** The pipeline
keeps the face embedding it already computed for matching, and compares each
unidentified face against the strangers on file; anything scoring above the
threshold is someone already captured.

Two useful properties fall out of it:

- **A new face is logged instantly.** The cooldown is keyed per identity, and a
  brand-new id has no cooldown entry, so a genuinely new person never waits out
  the window — while a familiar stranger still does.
- **The register persists** (`data/strangers.db`), so restarting doesn't
  rediscover the same visitors as new. It is also shared by every camera —
  see [Multiple cameras](#multiple-cameras).

`./start.sh who` then answers the question directly:

```
who                      sightings   first     last      best score
Unknown-001                      8   13:59:03  13:59:16        0.00
Unknown-002                      4   13:59:04  13:59:15        0.00

0 named · 2 unnamed but distinct   =>  2 distinct people seen
```

Naming someone in `./start.sh review` also retires their `Unknown-NNN` id, so
the distinct count doesn't double-count a person you've since enrolled.

| Flag | Default | Effect |
|---|---|---|
| `--unknown-threshold` | `0.45` | Similarity at which two unidentified faces count as the same person — this only tells strangers apart, it never puts a name to anyone. |
| `--min-face-px` | `70` | Ignore faces shorter than this — too coarse to tell apart reliably. |
| `--min-quality` | `0.20` | Ignore faces scoring below this on eDifFIQA — catches angled/blurred/dark faces a size check can't. |
| `--min-mint-quality` | `0.35` | Quality needed to create a *new* id, as opposed to being logged against an existing one. |
| `--recent-label-seconds` | `90` | Ids seen this recently are checked first when a face comes back into view. |
| `--merge-interval` | `300` | Seconds between automatic merge-and-reclaim passes. |
| `--no-stranger-ids` | off | Revert to logging every unidentified face as plain `Unknown`. |

**Two things keep one visitor from fragmenting into several ids** as they move
through the frame, turn their head, or the connection hiccups mid-appearance:

- **Each stranger can hold several representative embeddings, not just one**
  (up to 5, `strangers.py`) — the same fix that mattered for named people (see
  *Cleaning the gallery* above) applies here too. A single founding photo is
  fragile: one angle, one moment. Matching against several is far more
  forgiving. Growing a cluster carries the same poisoning risk growing the
  known gallery does, so a match only gets to teach the cluster a new look if
  it clears the threshold by a healthy margin (`DEFAULT_GROW_MARGIN`, 0.08) —
  a match that barely scraped by is exactly the kind that, if wrong, would
  drag the cluster off target.
- **A lightweight continuity tracker** (`track.py`) bridges the gap a single
  frame's embedding can fall into mid-appearance — motion blur, a half-turned
  head, a dropped RTSP frame. A face in roughly the same screen position as a
  moment ago is almost certainly the same physical person, independent of
  what that one frame's embedding says; the tracker proposes that label
  directly rather than making every single frame independently re-clear the
  matching threshold. It never overrides a *named* match, and a gap longer
  than 1.5 seconds falls back to an embedding decision — which checks
  recently seen ids first, see below.

Two more guards target the case where a visitor's *first* capture is poor:

- **A bad first capture cannot create an id** (`--min-mint-quality`). The crop
  that creates an `Unknown-NNN` is what every later sighting of that person is
  compared against, so a blurred or side-on one does lasting damage. A poor
  embedding doesn't just fail to match — it sits near the middle of the space
  and weakly resembles *everybody*; one id in this repo's register scored
  0.37–0.41 against six unrelated people. Creating an id now needs quality
  ≥ 0.35, stricter than the 0.20 needed just to be logged. A visitor whose
  first frames are all poor is still logged; they wait for a usable frame
  before getting an id of their own.
- **A face that turns away keeps its id** (`--recent-label-seconds`). Past the
  1.5-second continuity window, a face used to go back through a search of the
  whole register. With one visitor split across two ids, the label then
  flipped between them frame by frame — measured here, the two ids sat 0.370
  apart, below the 0.45 merge bar, so neither merging nor the threshold fixed
  it. Now ids seen on this camera in the last 90 seconds are checked first, at
  a bar 0.10 lower (0.35 — where different people reach their 90th
  percentile), before the rest of the register. When a merge or reclaim
  renames or retires an id, the tracker follows the change, so somebody on
  screen during the pass isn't logged under an id that no longer exists.

Verified on real photos, not just synthetic ones: replaying a shuffled
sequence of real enrolled people's photos, the old single-embedding design
fragmented one person across 2 ids while the new one correctly kept them as
1 — with zero cross-contamination between different people either way.

**Where this can still be wrong**, and it's worth knowing: this remains
single-linkage matching, not real clustering, and the continuity tracker is a
cheap position+time heuristic, not a real multi-object tracker — with more
than a couple of people crossing paths close together, it can hand a face to
the wrong nearby track. One person in very different lighting or at a sharply
different angle can still register twice (inflating the count), and two
genuinely similar-looking people can still merge into one (deflating it).
Lower `--unknown-threshold` to merge more aggressively, raise it to split more
readily.

Three limits of the merge pass worth knowing before relying on it:

- **It compares faces only.** Body appearance is used only at the moment a new
  id would be created, and only against bodies seen in the last
  `--body-reid-window` minutes. Two ids of one person created two hours apart
  are never compared by body, however similar their clothes.
- **Body appearance alone can't settle it in a small room.** Measured on this
  repo's own register, the same man's two ids scored 0.77 on body, but a woman
  and a man in the same room scored 0.65 — also above the 0.55 bar — because
  people seated behind furniture give body crops that are mostly sofa and
  table.
- **A merged id keeps only its 5 oldest face samples** (`relabel()` in
  `strangers.py`). Merging a later, front-facing id into an earlier, side-on
  one discards the better samples.

On the same register, the man's two ids scored 0.42 on face — just under the
0.45 merge bar — while a *different* man and a girl scored 0.45. No threshold
separates cases like that, which is why enrolling the people who matter beats
tuning the merge. For real crowd-scale accuracy (tens of people crossing paths at
once), the next step up is a proper multi-object tracker (IoU + Hungarian
assignment) — real complexity, not something to reach for until the simple
version actually falls short.

### Grouping "Unknown" rows logged before stranger ids existed

Rows logged before this feature existed (or with `--no-stranger-ids`) are all
just plain `Unknown` — indistinguishable from each other, and left out of the
footfall count for exactly that reason. `./start.sh group-unknowns` re-embeds
their saved face crops and gives each one the same `Unknown-NNN` id the live
pipeline would have assigned, after the fact:

```bash
./start.sh group-unknowns                # dry run -- just a preview, writes nothing
./start.sh group-unknowns --apply        # actually write it
```

The dry run is a genuine no-op — it doesn't touch `data/strangers.db` or
`data/events.db` at all, so running it twice in a row gives the identical
preview both times. `--apply` backs up `data/events.db` to `data/events.db.bak`
first, then updates the matching rows in place; `who`, the dashboard, and the
footfall count all pick the change up immediately since it's the same label
format the live pipeline already writes.

**Only rows with a saved crop can be grouped** — that means `--save-faces` was
on when they were logged. A row with no image has no face to re-embed, so it
stays plain `Unknown` forever; that's an honest limit, not a bug. The command
tells you exactly how many rows it skipped and why (missing image file, or no
face re-detected in a saved crop) alongside how many it grouped.

### Starting over with an empty register

There is no command for this, so do it by hand, in this order:

```bash
# 1. Stop every capture service first (Ctrl-C, or Stop in the console).
#    src.app holds the register in memory and would write it straight back.

# 2. Back up.
A=data/archive-pre-clean-$(date +%Y%m%d-%H%M%S); mkdir -p "$A"
sqlite3 data/events.db    ".backup $A/events.db"
sqlite3 data/strangers.db ".backup $A/strangers.db"
mv data/faces "$A/faces" && mkdir data/faces

# 3. Empty the tables. Their schema and indexes stay.
sqlite3 data/events.db    "DELETE FROM events; DELETE FROM crossings; DELETE FROM review_actions; VACUUM;"
sqlite3 data/strangers.db "DELETE FROM strangers; DELETE FROM stranger_bodies; VACUUM;"
```

This keeps `data/config.db` (cameras, settings, Stock2Track keys),
`known_faces/` and any `daily_visitor_counts`. New strangers start again at
`Unknown-001`, because numbering counts up from the highest id on file.

Check `SELECT sync_status, count(*) FROM crossings GROUP BY 1` first. If any
crossings have already gone to Stock2Track, leave `crossings` alone: each
camera's `sequence_no` restarts at 1 once the table is empty, and Stock2Track
has already seen those numbers.

## Naming the people it didn't recognise

The point of saving unknown faces is to act on them. Collection needs no flag
any more — unrecognised faces are always saved — so the loop is two commands:

```bash
./start.sh faces                              # 1. where are they? (opens the folder)
./start.sh review                             # 2. name them, or throw them away
```

`review` shows each saved face and waits:

```
[1/3] data/faces/2026-09-11/185647_Unknown.jpg   seen Fri 11 Sep, 18:56:47
    name / ENTER / d / q >
```

| You type | What happens |
|---|---|
| a name | Moves the image into `known_faces/<Name>/` and enrols them |
| ENTER | Leaves it alone — it'll come up again next time |
| `d` | Deletes it |
| `q` | Stops, leaving everything else untouched |

When you've named anyone, the gallery rebuilds automatically, so the very next
run identifies them. Verified end to end: a face saved as `Unknown`, named in
`review`, then matched from the live camera at **0.95** similarity on the next
run.

`./start.sh faces` is the answer to "where did they go" — it prints the full
path, counts what's there, and opens the folder in Finder.

This is a genuine change to the privacy posture, not just a flag. Without it the
system stores no images of anyone. With it, you are storing faces of people who
have not consented — which is a product and legal decision (§8's point about
customer-facing expectations applies here too), not a technical one.

---

## Android app (StoreFace)

A phone-only version for a shop with no edge PC or IP camera: an Android phone
does the recognition and talks to Stock2Track directly. The code is in
[`android-app/`](android-app/); the design, scope and open questions are in
[mobile-app-v1-plan.md](mobile-app-v1-plan.md).

- **The same face models and thresholds** as `src/pipeline.py` (YuNet, SFace,
  eDifFIQA), run on the phone with ONNX Runtime.
- **Enrolment of staff and of customers who have consented.** Every other face
  is discarded as soon as it has been checked.
- **A greeting flow:** an enrolled customer is recognised and staff confirm the
  match.
- **Stock2Track sync** with the same outbox, backoff and heartbeat rules as
  the [edge sync agent](#syncing-to-stock2track), so Stock2Track can't tell
  which setup sent an event.

```bash
./.venv/bin/python -m src.download_models     # the build copies the models from ../models
cd android-app && ./gradlew assembleDebug     # or open android-app/ in Android Studio
```

Version 0.1.0, Android 8.0 or later (minSdk 26). Not in V1: In/Out door
counting, and more than one phone per store.

---

## Layout

```
start.sh              one command to set up and run
src/
  detect.py            person detection (YOLOX-s) — the counting chain
  tracker.py           predict -> IoU -> Hungarian, with ByteTrack's 2nd pass
                       and a travel budget so newborns survive a low frame rate
  crossing.py          the OUT/BAND/IN state machine that emits entries+exits
  store.sh             one camera, everything: finds it by MAC, then ./start.sh store
  run.py               CLI: one camera, any mix of jobs by flag; app.py and
                       count.py are presets of it
  count_stage.py       the counting job: track -> cross -> crossings, --direction
  face_stage.py        the face job: gates -> name -> strangers -> sightings
  attendance.py        workers' arrival/departure per day, and its report CLI
  count.py             CLI: count people in and out (preset of run.py)
  reid.py              Stage 2: body appearance -> visit de-duplication
  identify.py          Stage 3: face votes -> a name on a track (opt-in only)
  pos.py               Stage 4: till import + conversion rate
  validate.py          ground truth, and gross-vs-net error
  pipeline.py          detect -> embed -> match  (the AI stages)
  archive.py           decides where a captured face gets filed
  gallery.py           known-face DB + cosine matching  (plain math)
  camera.py            frame capture — RTSP/RTSPS/HTTP camera or video file,
                       draining the backlog to the newest frame when live
  events.py            SQLite storage: sightings (EventLog) + crossings (CrossingLog)
  draw.py              preview overlays
  stream.py            MJPEG preview server for --stream (view on another device)
  enroll.py            CLI: register a person
  review.py            CLI: name or discard the saved unknown faces
  show_events.py       CLI: print the event log
  who.py               CLI: who was seen in the last N minutes
  strangers.py         tells unidentified people apart, one id each
  track.py             keeps a face's id across frames and brief turn-aways
  merge_strangers.py   folds near-duplicate stranger ids; reclaims ones the gallery can name
  daycloser.py         turns a day's strangers into one unique-visitor count, then purges them
  s2t_sync.py          the Stock2Track sync agent: crossings outbox, backoff, heartbeat
  dashboard.py         local web server over the event log
  api.py               key-authenticated footfall API for an outside caller
  dashboard.html       the dashboard page (also publishable as a snapshot)
  console.py           the site console: live view, sighting review, configuration
  console.html         the console page
  config_store.py      cameras + S2T settings the console writes and the
                       services read; resolves a camera's MAC to its IP
  camera_config.py     the .env half of the same job, shared with the shell scripts
  runner.py            starts/stops a capture service per camera, tracked by pid
  app.py               CLI: live identification (preset of run.py)
  line.py              CLI: place the counting line by clicking on the picture
  goods.py             CLI: count sacks off the conveyor belt, by type (see GOODS.md)
  goods_stage.py       the belt job: detect -> track -> cross -> a typed count
  goods_detect.py      YOLOX decoder for a detector you train on your own stock
  goods_colour.py      a sack's colour, by area, voted over its transit
  goods_log.py         deliveries, the goods counted into them, counted vs expected
  download_models.py   fetch the ONNX models
tests/test_counting.py 80 checks over capture, detect, track, cross and the stages above
tests/test_goods.py    57 checks over the belt counter's colour, vote, stage, log and decoder
android-app/           StoreFace, the phone-only Android app (Kotlin)
Cameraregistration.sql registers a camera with Stock2Track and issues its device key
models/                YuNet + SFace + YOLOX-s + YoutuReID (102 MB), gitignored
known_faces/           your photos — gitignored, never leaves the machine
data/faces/            saved face crops, filed by date — gitignored
data/logs/             one log per camera, written by the console's runner
data/config.db         cameras + S2T settings written by the console — gitignored,
                       and holds camera passwords in the clear
data/                  gallery cache, event DB, snapshots — gitignored
```

---

## Troubleshooting

| Symptom | Cause |
|---|---|
| `Pass --source, or --camera ...` | Give an RTSP/RTSPS/HTTP URL, a video file, a local device index like `0` — or `--camera <slot>` to use one configured in [the console](#the-site-console). |
| `Could not open stream: ...` | See [IP camera (RTSP)](#ip-camera-rtsp) above — wrong network, credentials, path, or TLS. |
| `Model not found` | Run `./.venv/bin/python -m src.download_models`. |
| Everyone is `Unknown` | Nobody enrolled yet — run `src.enroll`. |
| Dashboard says nobody is in front of the camera, but someone is | Their face isn't getting past the filters, so nothing is logged. A face needs a detector score of 0.90, at least `--min-face-px` (70) tall and `--min-quality` 0.20. Seen here: someone 4–5 m from a wide-angle camera at 1280×720 gave 42 px faces scoring 0.86–0.89 — zero frames passed. Move the camera or the person closer, or raise the stream resolution. Lowering the filters gets faces logged but not reliably identified. |
| Camera gives a lower resolution than it should | An IMOU camera served only 1280×720 on its main stream (`subtype=0`) until it was power-cycled, then 2304×1296. That alone took faces from 42 px to 75–82 px. Check the `Source: … (WIDTHxHEIGHT @ N fps)` line `src.app` prints at startup before tuning anything. |
| `No device with MAC ... found on 192.168.x.0/24` | The camera is not on this network. If the camera's own app shows it online, that is through the vendor's cloud and proves nothing about the LAN. Power-cycle the camera and give it a minute or two to rejoin Wi-Fi; the script then finds it again by MAC wherever DHCP put it. |
| `Port 8800 is already in use` when starting the console | A console is already running, probably in another terminal. Open http://localhost:8800, find it with `lsof -nP -iTCP:8800 -sTCP:LISTEN`, or start on another port with `./start.sh console --port 8801`. Cameras already started keep running either way — they're separate processes. |
| `WARN ... Targets are not supported by the new graph engine` | Harmless OpenCV 5.0 notice about GPU targets; it runs on CPU. |
| `--stream` phone URL doesn't load | The running process wasn't actually started with `--stream`. Check with `ps aux \| grep src.app`, then restart it with `--stream` included. |
| Video is several seconds (or more) delayed | Detection can't keep up with the camera's frame rate at full resolution. Try the camera's lower-res sub-stream, e.g. `subtype=1` instead of `subtype=0`. See [IP camera (RTSP)](#ip-camera-rtsp). |
| Counting misses people who clearly walked through | Almost always detection rate, not the line. Below ~11 fps a normally-paced walker's boxes stop overlapping between ticks and the track barely forms, while someone strolling through the same door is counted — so it looks random. Check the `detect` figure in the preview HUD and drop `--input-size` until it clears 12. See [Detection rate is the whole game](#detection-rate-is-the-whole-game). |
| Blue boxes appear but the count doesn't move | A box appears at 3 observations; a crossing needs [7](#what-a-crossing-actually-requires) — three settled each side of the band, plus one in it. Either the transit is too short at your frame rate, or the line is placed where people don't get three settled observations on both sides of it. |
| A high `provisional` rate in the run summary | Tracks are reaching the line with no established origin, so direction is being inferred. Above a few percent it means the camera sees too little floor either side of the line — a wider lens or higher mount, not a threshold to tune. See [Provisional crossings](#provisional-crossings-and-what-they-mean). |
| Everyone went `Unknown` after a restart, and `known_faces/` is empty | `Gallery.load_or_build` fingerprints `known_faces/`; when it does not match it rebuilds **and saves**, so starting capture with an empty folder overwrites `data/gallery.npz` with an empty cache. Restore the folder *before* starting anything, and keep a copy of the cache — it is the only record of who was enrolled if the photos go. |
| The console hangs, or a tab never loads its data | Something is holding browser connections open. Live view polls snapshots for exactly this reason; if you have pointed an `<img>` at `/live` yourself, that is one connection per camera held forever against a per-origin limit of about six. |
| `/api/bootstrap` takes seconds | `arp -a` reverse-resolves every entry on the LAN and blocks on the ones with no PTR record — measured here at 5.0s against 0.009s for `arp -an`. `camera_config.arp_table()` uses `-n`; anything else shelling out to `arp` should too. |
| A service's log is empty but the process is running | Python block-buffers stdout when it is a file rather than a terminal, so `print()` output sits in an 8 KB buffer while OpenCV's C-level messages arrive immediately. The runner passes `-u`; anything launching these by hand should too. |
| Live tab says "no signal" but the log shows faces being named | The camera is fine — this was the old behaviour, where the console opened its own second RTSP session. Cameras that allow only one session fail that. Preview now reads from the capture service instead; restart the camera from the Live tab so it comes up with a loopback stream port. |
| A camera imported from `.env` answers `401` | Double-encoded password — see the note under [Cameras are configured by MAC](#cameras-are-configured-by-mac-not-by-ip). |
| `database is locked` | More than one process on `events.db` without WAL. `EventLog` and the console both set `PRAGMA journal_mode=WAL`, which is a property of the file, so it sticks once either has opened it. |
| The counting line looks like it's on the door, not the floor | The drawn segment is a sight-line; counting uses the infinite line through its two points, so its length is cosmetic. But the *plane* matters — with `--anchor feet` the measured point travels across the floor. Place it with `./start.sh line` and put it where the yellow anchor dots cross. |
| Counts arrive late, or in bursts, from a phone camera | The backlog is drained automatically now (see [IP camera (RTSP)](#ip-camera-rtsp)); if it persists, the detector is slower than the camera. Lower `--input-size`, or use the camera's sub-stream. |
