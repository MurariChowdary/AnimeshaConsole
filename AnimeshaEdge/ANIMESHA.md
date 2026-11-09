# Animesha → Stock2Track

**Animesha** is this edge server: the cameras, the capture processes, the console and the
sync agent, running on one PC at a site. This page covers what it sends to Stock2Track and
how to switch each part on. The server-side contract is [Animesha_API.md](Animesha_API.md);
the footfall part is [Footfall_API.md](Footfall_API.md).

## What leaves the edge PC

| What Animesha records | Where it lives here | Sent to | Default |
|---|---|---|---|
| Person crossing the door line (in / out) | `events.db` → `crossings` | `/api/footfall/events` | on |
| Camera alive, queue depth, last event | built live | `/api/footfall/heartbeat` every 5 min | on |
| Goods counted into a delivery, per item, against expected | `events.db` → `deliveries`/`goods_counts` (dock counter), `belt_items.db` (belt counter) | `/api/animesha/goods-deliveries` | on |
| Distinct shoppers per day | `events.db` → `daily_visitor_counts` (written at closing by `daycloser.py`) | `/api/animesha/daily-visitors` | on |
| Enrolled staff first-in / last-out per day | `events.db` → `attendance` | `/api/animesha/attendance` | **off**; needs both switches |
| Face sightings with an anonymous `guestRef` | `events.db` → `events` | `/api/footfall/events` | off; Level 2, needs `AllowGuestRef` |

**Never sent:** images, face crops, embeddings, stranger labels (outside Level 2), or a
shopper's name. The wire formats have no field for any of them.

## How it is sent

There is one process for the whole site: `src.s2t_sync`, started from the console's Settings tab.

- **Crossings** follow Footfall_API.md exactly: a UUID per event, an outbox, and retirement only once the server answers.
- **Goods, visitors and attendance** are **snapshots** (`src/s2t_snapshots.py`). On each pass, which runs every "Poll every" seconds with 60 as the default, the agent:
  - rebuilds the current answer for recent deliveries (14 days) and recent days (7 for attendance, 60 for visitors);
  - hashes each one and sends only those that differ from what Stock2Track last acknowledged;
  - records each acknowledgement in `events.db` → `s2t_snapshots`.

  An outage loses nothing, because an unacknowledged snapshot is still different next pass. A resend double-counts nothing, because the server upserts.
- The belt database is opened **read-only**, so the sync agent cannot change a count.
- The snapshot streams have their own back-off, separate from crossings. A Stock2Track server that has not been upgraded yet (404 on `/api/animesha`) is asked again only every 30 minutes, and footfall keeps uploading as normal.

## The site console

`.\start.ps1 console` (or double-click `start.cmd`) runs the edge server's web app at
http://localhost:8800. The backend is the console process: it starts the capture service
for each camera, keeps cameras running to their schedules, and serves the API
(`src/site_api.py`). The capture services do the frame analysis, and the sync agent sends
the results to Stock2Track. The frontend is a single page in `src/web/`: plain HTML, CSS
and JavaScript, with no build step and no internet needed.

| Page | What it does |
|---|---|
| **Overview** | Today at a glance: people in/out and inside now, unique faces (visitors and staff), items counted, cameras running, Stock2Track sync state, hourly and 7-day charts, a setup checklist and recent activity. |
| **Live view** | Every camera's live picture, with Start/Stop and full screen. |
| **Cameras** | All cameras with purpose, address (found by MAC), schedule, Stock2Track ID and health. **Add camera** opens a 5-step wizard. |
| **People** | Unique faces (Today / 7 / 30 days, visitors and staff), with "Name as staff". Footfall by day, with CSV. Enrolled staff. |
| **Items & tags** | Item types the belt learnt, with pictures. **Tag** each type with your product name, **Read label** (OCR of the printed text), merge two types. Recent items, deliveries checked against what was expected, and a **tag-wise report** by day, delivery or tag (CSV). |
| **Reports** | 30-day footfall, items per tag, and CSV exports. |
| **Activity** | What the console did (starts, stops, schedules, tags), and every service's log. |
| **Settings** | Site name and hours; unique-visitor counting; Stock2Track connection with **Test connection** and per-stream switches; the console password; system notes. |

The **Add camera** wizard:
1. **Find:** scans the network with no password and rates each camera READY / NEEDS TLS / LOCKED / NO RTSP.
2. **Sign in:** User ID defaults to `admin`. **Connect & test** reads the camera's model and serial, works out its stream address over ONVIF (switching to `rtsps://` when it needs TLS), and shows a test picture.
3. **Purpose:** people counting, face recognition, or belt items.
4. **Line:** click two points on the picture. The arrow shows the IN side, and **Swap IN / OUT** flips it.
5. **Hours:** 24 hours, set hours on chosen days (overnight shifts allowed), or manual.

Cameras on a schedule are started and stopped by the console automatically. A camera that keeps failing is retried after 1, 2, 4 … up to 30 minutes, rather than every 30 seconds.

**Reading labels (OCR)** needs two extra models, downloaded once with `python -m src.download_models --ocr` (36 MB, Apache-2.0). It reads clean print well. On blurred phone-video sacks it only gets close ("MONOSODIUM GLUTAMALE"), so it *suggests* a tag rather than setting one. Sharper, closer pictures read much better.

**Console password.** Set one under Settings › Security. Every page, picture and API call then
needs a sign-in. The password is stored as a salted PBKDF2 hash. Camera passwords stay on this PC and are never shown back
in the browser.

The previous single-page console is still at http://localhost:8800/classic, for the detailed sightings review.

## Before you buy or install a camera

Check it first. The check takes about 30 seconds, needs no password, and changes nothing on the camera:

```powershell
.\start.ps1 probe --scan                        # every camera on this network
.\start.ps1 probe --host 192.168.0.50 --quick   # one camera
.\start.ps1 probe --host 192.168.0.50           # full check: asks for the password,
                                                # prints the stream URL, saves a test picture
```

| Verdict | Meaning | Next step |
|---|---|---|
| **READY** | RTSP asks for a password (401), or streams with none | Run the full probe with the password and copy its values into the console |
| **NEEDS TLS** | RTSP accepts the connection, then drops it without replying | Use `rtsps://` (CP Plus wired cameras ship with "RTSP over TLS" on) |
| **LOCKED** | RTSP refuses every request (403) and never asks for a login | No password will open it. Ask the vendor for firmware that enables it, or use another model |
| **NO RTSP** | Nothing answers RTSP on the usual ports | Enable RTSP/ONVIF in the camera's settings, or use another model |

**The key test is whether RTSP answers 401 or 403.** An open port, or a cheerful `OPTIONS 200 OK`, proves nothing. The CP Plus **CP-E25A** (a Wi-Fi app camera on Tuya, which shows as port 6668) passes both of those and is still **LOCKED**: its RTSP server refuses everything without asking for a login, and its app has no ONVIF/RTSP setting. Check one unit of any new model before buying more.

Two other things the check reports:
- **The camera's maker**, from its MAC address.
- **A stale ONVIF address.** Some cameras advertise an old IP, so reserve the real one for the camera in the router.

## Switching it on at a site

1. **Stock2Track side**, once per customer database:
   - Run `sql\112_Animesha.sql` (after 095).
   - Register the edge PC in Admin › Cameras & Device Keys, as for footfall. The same key covers everything.
   - Optionally, tick **Accept staff attendance** on that PC's camera row.
   - Grant **Camera Insights** to whoever should see the page. Admin roles get it automatically.
2. **Edge side**, in the console › Settings › Stock2Track:
   - Server URL, device id and key, exactly as for footfall. The Animesha URL is derived from the footfall one (`…/api/footfall` → `…/api/animesha`). Set `s2t.animesha_url` only if the two are hosted apart.
   - **Sync goods deliveries** and **Sync daily unique visitors** are on by default.
   - **Sync staff attendance (names)**: tick it only if the workers know they are enrolled for attendance. Names are sent only when this box **and** Stock2Track's switch are both on. The agent checks the server's permission before building anything, and prints a line when the local switch is on but the server's isn't.
   - Unique visitors also need **site.unique_visitor_tracking** on, and a closing time set (see README, "Counting distinct people").
   - The belt counter's database defaults to `data/belt_items.db`. Override it with `s2t.belt_db` or `--belt-db`.
3. Start the sync agent from the console. Ticking **Sync crossings to Stock2Track** and saving starts it, and unticking it stops it. Each request it makes is logged on one line, for example `S2T POST animesha/goods-deliveries -> http 200`.
4. **On a Windows edge PC**, run `.\start.cmd install-service` once from an Administrator PowerShell. Animesha then runs as the Windows service **Animesha Edge Server** (services.msc), at boot with nobody signed in. It restarts itself if it crashes, resumes the cameras that were running, and restarts sync. The console is just a page you open when you want it. To check the install, reboot the PC and wait a minute before signing in. Then open the Animesha desktop shortcut: Settings › System should show the service started at boot time, before you signed in. The console listens only on the PC itself, as before. See README › "On a Windows edge PC".

## Making the numbers useful in Stock2Track

- **Goods:** start each delivery with the supplier invoice or PO number as its reference, and give the expected counts (`--expected "white=40,red=25"`). Name belt groups (`python -m src.item_groups name 3 "Eppen MSG 25kg"`) to match the invoice lines. A renamed group simply updates the delivery in Stock2Track on the next pass.
- **Attendance:** enrol each worker under the **same name** as their Stock2Track employee record (Representative). The page then links the two, and shows "not linked" when the names don't match.
- **Conversion:** Stock2Track divides bills by distinct shoppers on days the edge counted them, and by door entries otherwise. A high "entries per visitor" figure usually means staff are not being recognised.

## Conveyor counting started from Stock2Track (Sangam Brothers)

The operator types a tag (a lorry or LR number) in Stock2Track, presses **Start**, runs the belt and presses **Stop**. The report shows bags and boxes per tag and item type, **up** and **down** the belt.

1. **Database** (once): run `095_Footfall.sql`, `112_Animesha.sql` and `113_AnimeshaBeltSession.sql`. On a Classic database, also run the app's own privilege script; for Sangam that is `2627\SQL\AnimeshaConveyor.sql`.
2. **Stock2Track API:** the edge PC needs one it can reach over HTTPS, on that database.
3. **Register the edge PC** in Classic › Conveyor › **Conveyor setup** (as an administrator). It issues the device key once.
4. **On the edge PC**, in Animesha Manager or the console, under Stock2Track:
   - enter the server URL, the Device ID and the key;
   - tick **Start and stop the conveyor from Stock2Track**;
   - give the belt camera the same **Stock2Track camera ID** as in Conveyor setup.
5. **Set the counting line** on the belt camera so its **IN arrow points up the belt**. With two-way counting, IN is "up". Then name the learnt item types as they appear (Items & tags).

How it works: `Animesha_API.md`, "Conveyor sessions". The counts are the goods stream (tag = delivery reference), so nothing else needs switching on beyond Stock2Track sync.

## Tests

```bash
./start.sh test                         # macOS/Linux: every suite
.\start.ps1 test                        # Windows: the same suites
python -m tests.test_s2t_snapshots      # just this integration (31 checks)
python -m tests.test_platform           # the Windows/macOS process, port and network paths
python -m tests.test_camera_check       # the no-password camera verdicts, against fake cameras
python -m tests.test_site_api          # schedules, items/tags reports, media, console login
python -m tests.test_item_text         # reading labels printed on items (OCR)
python -m tests.test_service           # the always-on supervisor: crash restart, one at a time, stop
python -m tests.test_relay             # remote access through the hosted console (cPanel)
```

All ten suites (517 checks) pass natively on Windows.

The snapshot tests run against a fake server. The real server half was exercised against the actual
`AnimeshaController` on a local SQL Server, using the real `s2t_sync` process. Each customer
deployment still needs the commissioning checks in Animesha_API.md.
