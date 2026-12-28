# Sangam releases on Windows

## Build on the development PC

1. Test your changes in the project. Stop any application running directly
   from the project's dist folder. Leave the installed Windows service alone.
2. Double-click **BUILD_RELEASE.bat** in the project root. Wait for
   **Verified release ready to share**. If it fails, read the console.
   Startup test output is in .edge-work\release\smoke.log.
3. Send only the named **releases\Sangam-vX.Y.Z.rar**. Keep releases and
   dist on the build machine so the next patch number advances. Use one
   build checkout. Never reuse a published number for different code.
   Earlier dist folders accumulate in _backups. Review disk space periodically.

The build machine uses Windows x64, Python 3.12, portable/requirements-build.txt,
C:\Animesha\models, PostgreSQL 18 x64 and WinRAR (Rar.exe). For custom paths
use BUILD_DIST.ps1 -Release -Models <directory> and set SANGAM_POSTGRES
to the PostgreSQL installation directory. Without -Release this script builds
a folder only. The script tests the packaged dashboard and local PostgreSQL
in a temporary location, tests the archive with WinRAR and compares its file
list against the manifest. It does not deploy to a site or test physical cameras.
Check model redistribution rights before shipping.

## Install or update at a site

Use the **same ordinary Windows account** every time on that PC.

1. Double-click STOP_APPLICATION.bat in the current folder and wait for exit.
   On a new PC skip this step and the rename.
2. Rename the old dist folder to dist_previous or a unique name such as
   dist_1.0.0. Extract the new RAR in its parent directory. It contains
   its own dist folder. Avoid extracting over the old files.
3. Double-click dist\START_APPLICATION.bat. Allow time for backup and
   migration. Verify cameras and recent reports before resuming operations.

Each Windows profile has its own %LOCALAPPDATA%\AnimeshaEdge\Sangam.
That is where the database, configuration, working files and backups live.
A new profile starts empty unless a legacy portable installation is found.
Different releases on that profile share the same data even in different
folders. Never send the profile directory or a backup with an update.
For development tests use a separate account or set SANGAM_STATE to an
isolated absolute folder in a test shell for both start and stop.

The first move from a SQLite-only portable build requires one stopped,
recognized sibling folder whose name begins with dist or Sangam, with its
original runtime, manifest, logs and data\config.db. Keep only the intended
one alongside the new dist. The launcher backs it up under backups\legacy-*
and imports the working databases and supported evidence images. The old
folder stays in place. Existing local PostgreSQL takes precedence. A separate
installed service, source checkout or unrelated database needs an explicit
migration. There is no discovery across Windows users or arbitrary drives.

## How upgrades work

The app bundles PostgreSQL 18 and Python. The local database configuration
selects the cluster and credentials. The first launch of each newer version
takes a backup even when only application code changed. Reopening the same
release skips it. Keep enough free disk space for the uncompressed database
dump and working copies. Backups are retained until you remove them.

Before applying pending SQL, the launcher writes backups\before-*\database.dump,
checks its PostgreSQL inventory, snapshots local working databases and the
pending image queue, and copies configuration. A complete file marks a
finished backup. Protect those files like passwords. A failed backup blocks
migration. SQL and release history commit together. If SQL fails, fix the
cause and restart. A failed later application startup does not undo committed
SQL. Do not launch an older package on upgraded data. Use a corrected newer
release or a controlled restore. RESTORE_DATABASE.bat restores a trusted dump
into a separate database for validation. Switching and restoring matching
working files require operator intervention. Keep an independent off-machine
backup of the full stopped state including uploads and enrollment files.

## Developing schema changes

Add the next contiguous NNN_description.sql to portable\migrations and keep
earlier files unchanged. PostgreSQL runs the scripts as the database admin
inside one transaction. Omit transaction control and grant the app role any
new permissions it needs. Keep SQLite working schema changes compatible in
the application code and test both a fresh setup and an upgrade with data.
The launcher cannot infer schema changes from Python edits. PostgreSQL major
version changes require a separate dump and restore plan.

Run .\.edge-build\Scripts\python.exe portable\check_upgrade.py to exercise
legacy import, upgrade, backup restoration, rollback, retry and downgrade
protection on isolated databases. See POSTGRES_STORAGE.md for storage details.
