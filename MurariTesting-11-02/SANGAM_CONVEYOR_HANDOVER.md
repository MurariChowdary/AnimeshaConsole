# Sangam Brothers — conveyor counting with Animesha: handover

The operator types a **tag** (lorry / LR number) in the Stock2Track Classic app, presses **Start**, runs the belt and presses **Stop**. Animesha's camera counts the bags and boxes going **up** and **down** the belt into that tag; the **Conveyor report** shows them per tag and item type.

```
Sangam laptops (Classic app) ──SQL──▶ Sangam2627DB ◀──SQL── Stock2Track API (IIS, new for Sangam)
                                                                   ▲  HTTPS, outbound from the site
                                              Animesha edge PC (Windows service) ──▶ belt camera (LAN)
```

---

## 1. What to install, and where it is

| # | What | Full path | Size | Goes to |
|---|---|---|---|---|
| 1 | **Edge server installer** | `C:\Production Copies\Demo Version\Cameras\facerecognition\dist\AnimeshaEdgeSetup-2026.11.02.a8e66f2.exe` | 327 MB | The edge PC at the conveyor |
| 2 | **Stock2Track API for Sangam** | `C:\Production Copies\Demo Version\SANGAM BROTHERS\Release\Stock2Track.Api-SangamBrothers-20261102-a0d77521.zip` | 43 MB | IIS on `sqldb.catchus.in` (new site) |
| 3 | **Classic app for the laptops** | `C:\Production Copies\Demo Version\SANGAM BROTHERS\Release\Stock2Track-SangamBrothers-2627-20261102-73815c6.zip` | 61 MB | Every Sangam laptop (replaces the old one) |
| 4 | **Database scripts** (run in this order) | `C:\Temp\Demo Version1\.claude\worktrees\animesha\Stock2Track.Maui\sql\095_Footfall.sql`<br>`C:\Temp\Demo Version1\.claude\worktrees\animesha\Stock2Track.Maui\sql\112_Animesha.sql`<br>`C:\Temp\Demo Version1\.claude\worktrees\animesha\Stock2Track.Maui\sql\113_AnimeshaBeltSession.sql`<br>`C:\Production Copies\Demo Version\SANGAM BROTHERS\Stock2Track-Winform\2627\SQL\AnimeshaConveyor.sql` | — | `SangamTestDB` first, then `Sangam2627DB` |
| 5 | Hosted console (optional, remote access) | `C:\Production Copies\Demo Version\Cameras\facerecognition\dist\animesha-cpanel.zip` | 0.1 MB | Already live at https://animesha.s2t.stock2trackserver.co.in |

**Order of work:** 4 (database) → 2 (API) → 1 (edge PC) → 3 (laptops). Installing 3 before 4 is harmless: the two new tiles stay hidden until `AnimeshaConveyor.sql` adds their privileges.

---

## 2. Database (once per database)

On `SangamTestDB` first, then on `Sangam2627DB`, run the four scripts in table row 4, in that order, as a user who can create tables (SSMS, or `sqlcmd -S sqldb.catchus.in -d <db> -U <user> -i <file>`).

- All four are safe to run again.
- `AnimeshaConveyor.sql` stops with a clear error if one of the first three was skipped.
- It grants **Conveyor Counting** and **Conveyor Report** to administrator roles; give them to other roles in Roles & Privileges.

---

## 3. Hosting: the Stock2Track API for Sangam (required)

The edge PC cannot talk to SQL Server directly (and should not). It talks to this API over HTTPS with a device key. It is the same API build as S2TV11, deployed as its own IIS site for Sangam's database, like the other tenants.

1. **IIS on `sqldb.catchus.in`:** create a site (or application) — for example **`SANGAMS2TAPI`** — with its own application pool set to **No Managed Code**. The server already runs .NET 9 APIs, so the ASP.NET Core 9 Hosting Bundle is in place.
2. **Extract** `Stock2Track.Api-SangamBrothers-20261102-a0d77521.zip` into the site folder.
3. **Settings:** rename `appsettings.Sangam.template.json` to `appsettings.json` and fill in its three `<...>` values:
   - the Sangam database user and password (start with `Initial Catalog=SangamTestDB` while testing);
   - a **new JWT key**: `powershell -c "[Convert]::ToBase64String((1..48|%{Get-Random -Max 256}))"`. The API refuses to start without a unique key.
4. **Binding / name:** give it HTTPS and a name, for example **`sangam-api.catchus.in`** (any name works; the edge PC just needs its URL).
5. **Recycle** the app pool. Check it from a browser: `https://<api-host>/api/animesha/capabilities` should answer **401** (unknown device). That means the API is running and the scripts were found. A **503** means the SQL scripts were not run on that database.

The package contains **no secrets**: the repository's `appsettings.json` (S2TV11's) was removed from it on purpose.

**Hosted Animesha console (optional).** For remote access to the edge PC from anywhere, add a site on https://animesha.s2t.stock2trackserver.co.in (Sites → Add site, e.g. ID `sangam`). Then enter its address, site ID and key on the edge PC in Animesha Manager → **Remote access**. It is not needed for conveyor counting.

---

## 4. The edge PC at the conveyor

**Needs:** Windows 10/11 64-bit, on the same network as the belt camera, with outgoing HTTPS. Python and all packages are inside the installer; no internet is needed to install.

1. **Run** `AnimeshaEdgeSetup-2026.11.02.a8e66f2.exe` as Administrator. Windows SmartScreen may warn "unknown publisher" (the installer is not code-signed): *More info → Run anyway*.
   - It installs to **`C:\Animesha`**.
   - It installs Python 3.12 for all users (if missing), sets up the Python environment, and installs the Windows service **Animesha Edge Server**.
   - It adds **Animesha Manager** and the **Animesha** console shortcut to the Start menu and desktop.
   - Setup takes a few minutes. Its log is **`C:\Animesha\data\logs\install.log`**.
2. **Register the edge PC in Stock2Track:** in the Classic app (as an administrator), open **Conveyor → Conveyor setup**.
   - Device ID: e.g. `SANGAM-EDGE-01`. Belt camera ID: e.g. `BELT1`.
   - **Register and issue key.** The key is shown **once**.
3. **Animesha Manager → Stock2Track tab** on the edge PC:
   - Server URL: `https://<api-host>/api/footfall`.
   - Device ID and Device key from step 2.
   - Tick **Sync to Stock2Track**.
4. **Console** (Animesha icon → http://localhost:8800):
   - **Cameras → Add camera**: find the belt camera, sign in, Purpose **Belt**. In its settings, set the **Stock2Track camera ID** to `BELT1`.
   - **Line** tab: draw the line across the belt, with the **IN arrow pointing up the belt**. With two-way counting, IN = up.
   - **Settings → Stock2Track**: tick **Start and stop the conveyor from Stock2Track**. The Conveyor card should show **Listening**.
5. **Upgrading later:** run a newer `AnimeshaEdgeSetup-*.exe` over it. Settings, counts and enrolled faces are kept.
6. **Uninstalling:** use Windows *Apps*. It removes the service; `C:\Animesha\data` (settings, counts) is kept.

**To build a new installer** (after code changes are committed): `powershell -ExecutionPolicy Bypass -File "C:\Production Copies\Demo Version\Cameras\facerecognition\installer\build.ps1"`. It needs Inno Setup 6, and writes to `...\facerecognition\dist\`.

---

## 5. Sangam laptops: replace the Classic app

The package is a **Release** build of `2627`. It connects to **`Sangam2627DB`**. Its licence date runs to 2099, and the hardware lock is not active in this version, so it runs on any of their laptops.

On each laptop:

1. Close Stock2Track.
2. Find the folder the current app runs from: right-click its shortcut → *Open file location*.
3. **Back it up**: rename the folder, e.g. `Stock2Track` → `Stock2Track.old-2026-11-02`.
4. Extract `Stock2Track-SangamBrothers-2627-20261102-73815c6.zip` to the same place. It contains a `Stock2Track` folder with `Stock2Track.exe` and 90 other files. Keep the same folder name, so the existing shortcuts keep working.
5. Start Stock2Track and sign in. After the database scripts (section 2), administrators see two new tiles:
   - **Conveyor** (operations): tag, Start, Stop, live counts, recent tags.
   - **Conveyor Report** (reports): per tag and item, Up / Down / Net, with Excel export.

**Needs:** .NET Framework 4.8 (built into Windows 10/11).

**To roll back:** delete the new folder and rename the backup back.

---

## 6. Source code (all committed locally, nothing pushed)

| Repository | Folder | Branch | Commit |
|---|---|---|---|
| Animesha (edge) | `C:\Production Copies\Demo Version\Cameras\facerecognition` | `animesha` | `4b8c2d7` (installer files; the installer .exe was built at `a8e66f2`) |
| Stock2Track API (V2) | `C:\Temp\Demo Version1\.claude\worktrees\animesha` | `feature/animesha-integration` | `a0d77521` |
| Sangam Classic | `C:\Production Copies\Demo Version\SANGAM BROTHERS\Stock2Track-Winform` | `feature/animesha-conveyor` (from `customer/sangam-brothers`) | `73815c6` |

Key files:

- **Edge:**
  - `C:\Production Copies\Demo Version\Cameras\facerecognition\src\belt_sessions.py` (the conveyor agent)
  - `...\facerecognition\src\runner.py` (two-way belt counting)
  - `...\facerecognition\src\web\app.js` (Settings → Stock2Track → Conveyor)
  - `...\facerecognition\tests\test_belt_sessions.py`
  - `...\facerecognition\installer\AnimeshaEdgeSetup.iss`, `...\installer\postinstall.ps1`, `...\installer\build.ps1`
  - Docs: `...\facerecognition\ANIMESHA.md` ("Conveyor counting started from Stock2Track") and `...\facerecognition\Animesha_API.md` ("Conveyor sessions")
- **API:**
  - `C:\Temp\Demo Version1\.claude\worktrees\animesha\RestAPI\Stock2Track.Api\Controllers\AnimeshaController.cs` (belt-sessions endpoints)
  - `...\RestAPI\Stock2Track.Api\Models\Requests\AnimeshaRequests.cs`
  - `...\Stock2Track.Maui\sql\113_AnimeshaBeltSession.sql`
- **Classic:**
  - `C:\Production Copies\Demo Version\SANGAM BROTHERS\Stock2Track-Winform\2627\Stock2Track\Conveyor.cs` (counting, report, setup, tiles)
  - `...\2627\Stock2Track\DashBoard.cs` (tile checks)
  - `...\2627\Stock2Track\SQLQuery.cs` (parameterized `SQLExec`)
  - `...\2627\SQL\AnimeshaConveyor.sql`

---

## 7. What has and has not been tested

**Tested on this PC:**

- The whole loop against a local SQL Server:
  - Classic **Start** → edge picks it up → **Counting**;
  - live counts while the real belt counter runs on a recorded Sangam conveyor video;
  - **Stop** → *final counts sent*;
  - **Conveyor report**.
- The API endpoints, the SQL scripts on a Classic-shaped database (and run twice), and 22 automated checks for the edge agent.
- Both installers and packages **built**.

**Not yet tested:**

- **The edge installer on a clean PC.** It could not be run here without replacing this PC's own Animesha service. Try it on the edge PC (or a spare PC) first.
- **Sangam's real databases and IIS.** The scripts and the API have not been run there.
- **The Classic app's dashboard tiles live.** The full app needs the real database to sign in; the screens themselves were tested.
- **The Backup screen in the laptop package.** It now uses SQL Server management libraries v17 (bundled), instead of the v13 that came from SQL Server 2016 on the original build PC. Every other screen is unaffected. Check Backup once.
- **Counting accuracy on their belt.** On the old video, all 8 sacks counted **up** once the line was set, but they were split into 5 types, and two touching sacks count as one. **Upload the new belt videos** (sacks and boxes, both directions) to measure counted against actual before go-live.
