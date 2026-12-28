SANGAM CONVEYOR BELT  |  PORTABLE EDGE CONSOLE
Windows x64, CPU mode

1. Extract the entire dist folder to a local writable folder. Never run it
   inside WinRAR. Use a supported Windows 10/11 x64 PC with a default browser.
2. Double-click START_APPLICATION.bat. Allow time for the first CPU model
   check. The dashboard opens when ready. Counting continues in the background.
   See OPERATIONS.txt for setup. Use STOP_APPLICATION.bat before an update.
   To reopen the dashboard, double-click START_APPLICATION.bat again.
   The launcher uses a separate Chrome or Edge profile with extensions off.
   Browser settings for this copy stay under %LOCALAPPDATA%\SangamEdge.
   If neither is available, the normal default browser opens and its
   extensions may run. The local address is http://127.0.0.1:8817/.
3. On the first run choose Cameras > Add camera / Find cameras. Connect the
   laptop and DVR to the same trusted LAN. Allow local discovery on a private
   network if Windows prompts. No public ports or router forwarding are needed.
   Discovery uses active adapters and limits large ranges. If discovery fails,
   open http://127.0.0.1:8817/classic and go to Settings > Cameras.
   Set Used for to Conveyor belt. Enter a unique slot and the DVR's address. Use the correct RTSP or RTSPS scheme,
   port, username, password and channel path from the DVR vendor. For example,
   /Streaming/Channels/101 is one possible path, not a universal setting.
   Analog cameras may share the DVR address. Use one slot per channel.
4. Test the stream, save it and select the conveyor role and appropriate AI
   preset. Adjust the ROI, line and direction using live video. Start the
   camera and verify IN/OUT against a manual count before using reports.
   Active saved cameras resume on next launch subject to schedules.
5. Double-click STOP_APPLICATION.bat before moving or updating the folder.
   Closing the browser alone leaves the application running.

DATABASE AND BACKUPS

PostgreSQL 18 is bundled. The first start can take several minutes while
the private database is created. Wait for the dashboard. Port 5544 is
preferred. If already occupied at first setup another free port is saved.
No Windows service, database installer or customer Python is required.
Use a normal Windows account. Keep the entire extracted folder together.

Your persistent state is in %LOCALAPPDATA%\AnimeshaEdge\Sangam
for the current Windows account. All releases under that account use it.
Changing Windows user accounts changes this location. Do not start two
different deployments against the same database.

UPDATING ON THIS COMPUTER
Run STOP_APPLICATION.bat and wait for shutdown. Rename the old folder
to dist_previous. Extract the new dist alongside it and start normally
using the same Windows account. Never merge folders. An existing local
database is backed up under backups before each new release. Keep free
space for the backup. Wait for the dashboard before using the application.
On first setup only, a single recognized older SQLite distribution named
dist_previous beside dist is backed up and imported automatically.
Otherwise a new account starts empty. If old records are missing, stop
and check the Windows account and backup before entering new data.
After an upgrade do not run an older release against the upgraded data.

Event photos, item crops and report sheets are stored as PostgreSQL BYTEA.
The old image URLs are logical identifiers. Temporary live preview files,
video inputs, thumbnail caches and manual enrollment files can still exist.
The system keeps SQLite working databases for reports and durable counting
during a database outage. Pending photos stay in spool until committed.
Check logs\startup.log and logs\postgres.log for sync errors. Stop counting
if storage runs low or the evidence queue approaches 10,000 pending keys.

For a database backup, stop the application, then double-click
BACKUP_DATABASE.bat. Copy the resulting backups\*.dump securely off the PC.
RESTORE_DATABASE.bat prompts for a trusted dump and restores into a separate
database. It verifies image hashes and prints the recovery database name.
It never overwrites the active database. Have the operator validate records
before a switch. Preserve config\database.json securely. It contains unique
database passwords. Never send it, dumps, pgdata or the working data to
other customers. For full recovery, also back up the complete state folder
while stopped, including uploads, spool, config and known_faces.

To update, stop the current version and extract the new release separately.
Keep the former version and an offline backup. Only replace application
files. Do not delete or move the state directory. Do not open a database
cluster with another PostgreSQL major version.

Stock2Track sync is optional and requires the customer's authorized API,
device key and camera IDs. No Classic application or SQL Server is included.
Keep relay disabled for local use. Local detection works without internet.
If port 8817 is busy, stop the other copy and retry. For missing DLLs first
verify extraction and Windows x64. Core Visual C++ DLLs are bundled, but a
clean customer machine has not been certified.
