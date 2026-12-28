# Animesha Console · Sangam Conveyor Belt

Count sacks from live cameras or uploaded video. Each camera can have one active named delivery. Daily totals include crossings between deliveries. **Net bags = IN − OUT**.

## Install the Windows app

1. Sign in with access to this private repository. Download the [complete Windows ZIP](https://github.com/MurariChowdary/AnimeshaConsole/releases/download/v1.2.14/Sangam-v1.2.14.zip). This is the only file you need. GitHub's automatic source ZIP omits the runtime and models.
2. On Windows 10 or 11 x64, right-click the ZIP and choose **Extract All**. Use a writable local folder such as `C:\Sangam\1.2.14`. Keep the entire **dist** folder together. The ZIP includes Python, PostgreSQL and the models. Windows can extract it without WinRAR.
3. Open **dist → START_APPLICATION.bat** using the Windows account that will run the app. Wait for **Ready**. The first start can take several minutes.
4. Open [Overview](http://127.0.0.1:8817/#/overview) or the [delivery dashboard](http://127.0.0.1:8817/operations) on that PC. A fresh installation starts with its own data. Camera credentials are configured locally.

### Optional fallback for unreliable connections

Skip this section if you downloaded the complete ZIP. Otherwise open [release assets](https://github.com/MurariChowdary/AnimeshaConsole/releases/tag/v1.2.14). Download **MAKE_ZIP.bat** and **all 17 parts** of Sangam-v1.2.14.zip (.001 through .017) into one empty folder. Double-click **MAKE_ZIP.bat** and wait for **Verified**, then follow step 2 above.

If you have the GitHub CLI, sign in with `gh auth login` and run these PowerShell commands in a new folder instead of downloading each part manually.

```powershell
gh release download v1.2.14 --repo MurariChowdary/AnimeshaConsole --pattern 'Sangam-v1.2.14.zip.0*' --pattern 'MAKE_ZIP.bat'
.\MAKE_ZIP.bat
```

The verified ZIP has SHA-256 `12ed01039308e8fed1463ea3e9718ebc77e1e686a54284dcc96b1a3ece3b455f`. If verification fails, move the incomplete ZIP aside, download missing or damaged parts and run the script again.

## Configure and operate a conveyor

- On a new PC, connect to the camera network. Choose **Cameras → Add camera**, select the camera, enter its device credentials and choose **Belt items**. Test, save and start it. Check that the time advances in **Live view**.
- In **Live view → Camera Settings → AI Configuration**, choose the Printed Sacks preset for printed sacks on a dark belt. Fit the region of interest to the belt, check the line and direction arrows, then save and apply. The optional [IMOU setup](portable/imou/README.txt) changes the crop, counting line and schedule. Use it only for a matching installation.
- Before production, check the empty moving belt, one sack each way and a manually counted batch. Test actual colors and spacing. A fully hidden sack cannot reliably be counted from one camera.
- Choose **Start delivery**, enter a name and confirm. Choose **Stop delivery** after the last sack crosses. Use **History** for previous dates and deliveries.
- For recordings, use **Items & tags → Deliveries → Upload Conveyor Video**. **Stop video processing** keeps the results already recorded.

## Restart, share and update

Closing the browser leaves the app running. Reopen it with **START_APPLICATION.bat**. Use **SETUP_STARTUP.bat** for automatic startup. Power loss, sleep or camera outages leave gaps in counting.

For other laptops, follow [private network setup](portable/OPERATIONS.txt). Use the HTTPS address printed by **SETUP_LAN.bat**. The local links above work only on the host.

1. Finish active work, run **STOP_APPLICATION.bat** in the old folder and keep it. Use **BACKUP_DATABASE.bat** before upgrading.
2. Extract the new ZIP into a different folder. Run **START_APPLICATION.bat** under the same Windows account. Wait for database checks and migrations.
3. Verify recent history, the camera and counting direction. Skip **APPLY_IMOU.bat** on routine upgrades. Never transfer the office database or run two releases together.

Data stays under `%LOCALAPPDATA%\AnimeshaEdge\Sangam`. If cameras are missing, check the Windows account and data location before adding them again. For startup errors check `logs\background.log` and `logs\postgres.log`. If a port is busy, check whether an earlier copy is still running. Preserve the data directory. See [storage and recovery](POSTGRES_STORAGE.md).

## Build from source on Windows

Install Git, Python 3.12 x64 with the Python launcher, and PostgreSQL 18 x64. Copy the approved release's **dist\models** folder to **C:\Animesha\models** outside the checkout. Open PowerShell in a writable folder.

```powershell
git clone --branch feature/industrial-conveyor-detection https://github.com/MurariChowdary/AnimeshaConsole.git
Set-Location AnimeshaConsole
$env:SANGAM_POSTGRES = 'C:\Program Files\PostgreSQL\18'
.\BUILD_DIST.ps1 -Models 'C:\Animesha\models'
```

The script creates a local Python environment, installs [pinned dependencies](portable/requirements-build.txt) and builds **dist**. The first dependency install needs internet access. Start the folder using the installation steps above.

For a verified RAR, install WinRAR on the build PC and run **BUILD_RELEASE.bat**. Follow the [release procedure](RELEASE.md). Reserve **UPDATE_OFFICE_APP.bat** for the existing office Windows service on port 8800.
