# Sangam Brothers — Conveyor Counting System: Run Manual

This manual explains how to run, verify, and operate the entire system locally (Database, API, Classic App, and Animesha Edge Server) without touching production.

---

## 1. System Architecture

```text
[ Stock2Track Classic App ] (WinForms, Laptops / Desktop)
            │
            ▼  (SQL Connection: Integrated Security)
┌────────────────────────────────────────────────────────┐
│   Local SQL Server 2022 Instance (localhost / .)       │
│   Database: SangamTestDB                               │
└────────────────────────────────────────────────────────┘
            ▲
            │  (SQL Connection: Integrated Security)
[ Stock2Track.Api (.NET 9) ] (IIS on port 8088 or console on port 5000)
            ▲
            │  HTTPS / HTTP with Device Key
[ Animesha Edge PC Server ] (Windows Service + Manager at port 8800)
            │
            ▼  RTSP (LAN)
     [ Belt Camera ]
```
Device Key=**anm_o2jtcDdA5DFGlCEhT_kNmaGiTX8--1XJ**
---

## 2. Quick Start: Running Everything in 3 Steps

### Step 1: Ensure Local SQL Server is Running
The local database `SangamTestDB` is hosted in your default SQL Server instance (`.`).

To check or start SQL Server via PowerShell (Run as Administrator):
```powershell
Get-Service -Name "MSSQLSERVER" | Start-Service
```

Database files are located at:
`C:\src\Working now!\SangamConveyorBelt\SangamDB_Local\SangamTestDB.mdf`

---

### Step 2: Start the Stock2Track API

You have two ways to run the API:

#### Option A: Direct Console (Fastest for Testing)
Double-click:
`C:\src\Working now!\SangamConveyorBelt\Run_API_Locally.bat`

This starts the API at:
`http://localhost:5000`

#### Option B: In IIS (Recommended for Background Hosting)
1. Right-click:
   `C:\src\Working now!\SangamConveyorBelt\Setup_IIS_SangamAPI.bat`
   and choose **"Run as administrator"**.
2. This creates the `SANGAMS2TAPI` site and app pool on port **8088**.
3. URL: `http://localhost:8088`

#### Verification:
Open your browser and navigate to:
- If Option A: `http://localhost:5000/api/animesha/capabilities`
- If Option B: `http://localhost:8088/api/animesha/capabilities`

> **Expected response:** `HTTP 401 Unauthorized` (or JSON stating device unauthorized).
> - **401** means the API is running and successfully connected to `SangamTestDB` with all conveyor tables validated.
> - **503** would mean SQL scripts were missing.

---

### Step 3: Launch the Stock2Track Classic App

Launch the app using any of these:
1. **Desktop Shortcut:** Double-click **`Stock2Track Sangam`** on your Desktop.
2. **Batch Launcher:** Double-click `C:\src\Working now!\SangamConveyorBelt\Run_Classic_App.bat`.
3. **Direct Executable:** Open `C:\src\Working now!\SangamConveyorBelt\Sangam-S2T\` and double-click `Stock2Track.exe`.

#### Logging In:
- **Username:** `admin`
- Enter your password to sign in.
- On the dashboard, administrators have two conveyor tiles:
  - **Conveyor** (Operations: Tag entry, Start, Stop, live belt counts).
  - **Conveyor Report** (Reports: Breakdown by tag and item, Up/Down/Net counts, Excel export).

---

## 3. Connecting the Animesha Edge Server (Conveyor Camera)

If you are setting up the edge PC with the conveyor camera:

### 1. Install the Edge Software
Run the installer found at:
`C:\src\Working now!\SangamConveyorBelt\MurariTesting-11-02\03-Edge-PC-installer\AnimeshaEdgeSetup-2026.11.02.a8e66f2.exe`
- Install as Administrator. It installs Python 3.12 and the **Animesha Edge Server** Windows service to `C:\Animesha`.

### 2. Register Device in Classic App
1. Open Stock2Track Classic App &rarr; Tile **Conveyor** &rarr; **Conveyor Setup**.
2. Set:
   - **Device ID:** e.g., `SANGAM-EDGE-01`
   - **Belt Camera ID:** e.g., `BELT1`
3. Click **Register and issue key**.
4. **Copy the key** (it is shown only once).

### 3. Configure Animesha Manager
1. Open **Animesha Manager** from Desktop or Start Menu.
2. Go to the **Stock2Track** tab:
   - **Server URL:** `http://<your-machine-ip>:5000/api/footfall` (or port `8088` if using IIS)
   - **Device ID:** `SANGAM-EDGE-01`
   - **Device Key:** (the key issued in step 2)
   - Tick **Sync to Stock2Track**.

### 4. Configure Camera & Counting Line
1. Open web console at `http://localhost:8800`.
2. **Cameras &rarr; Add camera:**
   - Enter camera IP / credentials.
   - Purpose: **Belt**.
   - **Stock2Track camera ID:** `BELT1`.
3. **Line tab:** Draw the counting line across the conveyor belt with the **IN arrow pointing UP the belt** (Up = IN, Down = OUT).
4. **Settings &rarr; Stock2Track:** Tick **"Start and stop the conveyor from Stock2Track"**.
5. The card will show **Listening**.

---

## 4. Re-running Database Scripts (If Recreating Database)

If you ever need to recreate or reset `SangamTestDB`, run these 4 scripts in order using `sqlcmd`:

```powershell
$scripts = @(
    "MurariTesting-11-02\01-Database-scripts\1-095_Footfall.sql",
    "MurariTesting-11-02\01-Database-scripts\2-112_Animesha.sql",
    "MurariTesting-11-02\01-Database-scripts\3-113_AnimeshaBeltSession.sql",
    "MurariTesting-11-02\01-Database-scripts\4-AnimeshaConveyor.sql"
)
foreach ($s in $scripts) {
    sqlcmd -S "." -E -d "SangamTestDB" -i $s -b
}
```

---

## 5. Configuration Files Reference

| Component | File Path | Key Setting |
|---|---|---|
| **API** | `Sangam-API\appsettings.json` | `"DefaultConnection": "Server=.;Initial Catalog=SangamTestDB;Integrated Security=True;..."` |
| **Classic App** | `Sangam-S2T\Stock2Track.exe.config` | `connectionString="Data Source=.;Initial Catalog=SangamTestDB;Integrated Security=True;..."` |

---

## 6. Troubleshooting

- **App closes immediately without error:**
  Files downloaded from the web may have Windows Zone Identifier blocks. Run:
  ```powershell
  Get-ChildItem -Path "c:\src\Working now!\SangamConveyorBelt" -Recurse | Unblock-File
  ```

- **API returns 503:**
  The database is missing one of the 4 scripts. Re-run `1-095_Footfall.sql` through `4-AnimeshaConveyor.sql`.

- **SQL Server connection failed:**
  Verify SQL Server service is running:
  ```powershell
  Get-Service -Name "MSSQLSERVER"

  ```
