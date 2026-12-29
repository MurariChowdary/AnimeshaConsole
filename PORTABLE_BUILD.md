# Portable Sangam Edge build

**Current workflow** — Double-click BUILD_RELEASE.bat and send the verified
RAR under releases. Follow [RELEASE.md](RELEASE.md) for updates. The manual
packaging commands below are historical.

The current build includes PostgreSQL. Follow [POSTGRES_STORAGE.md](POSTGRES_STORAGE.md)
for its dependencies, migration, persistent state and recovery. The release
notes below describe the earlier SQLite-only build retained for rollback.

## Release from the project root

Run these in PowerShell on the build machine. Stop any copy running directly
from dist before rebuilding. Keep the production service running.

    .\BUILD_DIST.ps1

For another model source, use the -Models argument with a directory containing
the named ONNX files and matching YOLO class sidecars in portable/build.py.
The default source is C:\Animesha\models. The build uses only selected files.
A model directory, Python 3.12 x64 and the pinned packages in
portable/requirements-build.txt are development requirements. The first build
creates .edge-build if missing. For a fresh build environment use a new
checkout or rename .edge-build first. No packages are installed at runtime.

The release uses PyInstaller 6.22.3 onedir with hooks-contrib 2026.11.
The original requirements list omits ONNX Runtime. The pinned environment
matches the local service for NumPy 2.5.4, SciPy 1.18.1, OpenCV 5.0.0.93 and
CPU ONNX Runtime 1.32.0. The complete dependency pins include build tools.
The runtime includes CPython 3.12.10, SQLite, OpenSSL, OpenCV's FFmpeg
backend, numerical libraries and Visual C++ runtime DLLs. No external
FFmpeg command-line tool is used.

Only archive a pristine dist. For example, use a new filename for each build.

    & 'C:\Program Files\WinRAR\Rar.exe' a -m1 Sangam-release-001.rar dist
    & 'C:\Program Files\WinRAR\Rar.exe' t Sangam-release-001.rar

The build script does not refresh an existing RAR. Avoid adding a new release
to an old archive, which can leave obsolete files in the archive.

## Implementation and rollback

AnimeshaEdge/start.ps1 console normally runs src.console on 8800. The portable
entry uses 127.0.0.1 on 8817, validates the CPU model and FFmpeg, checks the
dashboard and assets over HTTP, then opens the default browser. No service
registration or production database is used. Each folder owns its lock, logs
and subprocess handles. Stop requests interrupt the workers and allow cleanup,
with a 12-second fallback for stuck child processes. The runner retains active
camera records for resume. The legacy global Python cleanup is disabled.
The build stages Python path changes under .edge-work and adds a manual DVR
link and belt choice to the packaged UI. The scanner already uses interface
masks, with a /22 maximum per adapter and /24 fallback. The original counting
logic and thresholds remain unchanged.

The build swaps in the completed folder and preserves the previous dist in
_backups/dist-YYYYMMDD-HHMMSS. To restore, stop the portable app, rename
the current dist and copy a saved release back to dist. For customer data
migration follow dist/README.txt. The source checkpoint in
_backups/portable-initial contains src and the untracked assets. Existing
app.js edits and assets were left in place. Packaging files are separate
from the application. The development .gitignore has portable build exclusions.
The Classic Stock2Track Windows client, IIS/.NET API and SQL Server are
separate deployments. Optional sync uses a configured external API.
Do not distribute backups, test folders, development environments or .env.

## Validation on 15 December 2026

Windows x64 copies in Temp with spaces, exclamation mark and ampersand
started via the batch file. Chrome showed the site console. Root, CSS, JS,
bootstrap and model listing returned HTTP 200. Duplicate start and a second
copy competing for port 8817 left the first running. SQLite initialized.
A disabled sample DVR configuration with channel /Streaming/Channels/101,
belt role and Stock2Track ID persisted after STOP and START. Local discovery
completed with one candidate. A Test Mode request launched the packed YOLO
worker, which reported detections and Hungarian tracks. STOP closed that
worker and the server. The existing AnimeshaEdge service remained running.

All 14 ONNX files loaded in separate CPU session checks using the build
environment. The package inventory matched 241 files. The text files and
76 packaged application modules checked had no matches for the tested
development paths or known credentials. Only OpenCV bootstrap/support
modules ship as loose Python files. PyInstaller bytecode can be recovered,
and the browser assets and weights are readable. Check model and third-party
redistribution rights before delivery.

Packaged motion preset samples below show observed peak cumulative IN and OUT
from polling the worker. These are functional checks, not accuracy measures.

| Sample | IN | OUT |
| --- | ---: | ---: |
| Product counting on a high speed conveyor line | 2 | 8 |
| Smart Factory AI Using YOLO Detection | 11 | 11 |
| videoplayback (1) | 6 | 7 |
| videoplayback | 0 | 10 |
| WhatsApp Video 2026-11-13 | 17 | 11 |

The Smart Factory test reached the initial harness timeout and completed on
a longer rerun. No clean Windows VM, customer DVR login, authenticated RTSP
stream, real-time throughput guarantee, ground truth or external Stock2Track
sync test was available. Verify these on site before operational use.

## Dashboard browser isolation

The launcher now opens a dedicated Chrome or Edge app window, preferring
the registered default of those two. It requests disabled extensions and
keeps the separate profile under %LOCALAPPDATA%\SangamEdge, keyed by
the extraction directory and browser. The normal browser profile is unchanged.
Re-run START_APPLICATION.bat to reopen the window. When no supported browser
is found the default browser can still run extensions. Direct URL navigation
in a normal browser also uses that browser's extensions.

Chrome automation with extensions disabled loaded and reloaded the Cameras
page with no reported JS exceptions, console errors or HTTP errors. A separate
batch launch on test port 18817 verified the dedicated Chrome process flags
and HTTP readiness. The distribution defaults to 8817. RAR integrity passed.
