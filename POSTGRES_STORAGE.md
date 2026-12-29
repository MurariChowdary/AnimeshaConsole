# Sangam database release

Follow [RELEASE.md](RELEASE.md) for automated packaging and startup upgrades.

Use the complete PostgreSQL dist folder. See dist/README.txt for site setup.
No production cutover was performed. Do not point the portable app at
production or start a copy of the migration lab as a live site.

## Storage design

This is a hybrid implementation. The application still queries and writes
SQLite working databases for existing reports and offline counting. PostgreSQL
contains typed copies of the tables and is the permanent image store. One
Windows user owns one deployment under %LOCALAPPDATA%\AnimeshaEdge\Sangam.
Run one writer per database. Edits made directly in PostgreSQL will not
refresh an existing SQLite working set.

* public.evidence stores exact JPEG bytes as BYTEA, a logical media path,
  capture time, MIME type, byte count and SHA-256. The database verifies
  length and digest. Existing image URLs resolve through the database.
  public.evidence_links associates paths with source rows, camera IDs and
  event timestamps where present. Reused paths represent the latest image.
* The spool/pending.sqlite outbox buffers encoded images until PostgreSQL
  commits. The console drains batches independently of the workers. Pending
  photos remain readable. The limit is 10,000 pending keys. At capacity the
  writer logs a critical error and raises an exception. Stop counting and
  restore connectivity before reaching that limit. Keep sufficient free disk.
* Each working database uses _pg_dirty triggers to record changed row IDs
  and generation tokens in the same transaction. New tables receive an
  initial sync. Retried batches reuse the same row IDs. Only acknowledged
  generations are cleared. Image and event commits are separate, so a crash
  between them can leave unlinked images. No automatic pruning is enabled.
* PostgreSQL schemas edge_config, edge_events, edge_belt_items, edge_strangers
  and edge_test_benchmarks are provisioned as needed. Primary keys and
  original IDs are retained. Source foreign keys are checked on import.
  PostgreSQL does not duplicate every secondary index or foreign key.
  Do not compact SQLite row IDs independently of replication.
* The pool is bounded to four connections per process. Sync failures retry.
  If shutdown cannot drain, keep the working files and spool for restart.
  Historical PostgreSQL reads may fail during an outage. Check logs/startup.log,
  logs/postgres.log and data/logs. Active previews, uploaded videos, manual
  enrollment, probe images and thumbnail caches can still use the filesystem.

## Operations

The bundled x64 PostgreSQL 18.3 server uses loopback, SCRAM and generated
credentials in the restricted state folder. Port 5544 is preferred. The
server selects another free port at initialization if needed. The web
console uses port 8817. The installer is not required. Protect the Windows
account and config/database.json. The admin and app roles are separate
but their credentials are readable by that same Windows user.

Stop the app before maintenance. BACKUP_DATABASE.bat creates a custom
pg_dump. Keep a protected offline copy of the whole stopped state folder
as well, for credentials, pending records, uploads and configuration.
RESTORE_DATABASE.bat accepts a trusted dump, creates a separate recovery
database, and checks image hashes. It never switches the live database.
Validate counts and mappings first. After approval, retain an offline copy,
select the verified recovery dbname in the protected configuration and
start with empty data and spool directories. Missing working databases
are reconstructed from PostgreSQL. Restore unrelated media separately.
For rollback restore the matching state backup and old application.
Never replace a major server version over an existing cluster.

External mode requires a dedicated pre-provisioned PostgreSQL database,
verified TLS certificate, application role and provisioning account.
Use config/database.example.json as the template for the private state
configuration before startup. The provisioning account needs DDL and grant
rights plus CREATEDB for recovery. No external service is started or stopped.
This mode has not been validated on a customer network.

## Development and migration

Run .\BUILD_DIST.ps1 in PowerShell. Use Python 3.12 x64, pinned dependencies
in portable/requirements-build.txt, -Models for the ONNX source, and
SANGAM_POSTGRES to override C:\Program Files\PostgreSQL\18. The local
PostgreSQL distribution includes its license. The installed server EXE
was unsigned. Version, architecture, copy comparison and SHA256SUMS.txt
do not establish independent publisher provenance. Review third-party
model rights before delivery.

Use an offline, trusted, unmodified snapshot with a data subdirectory.
In a separate PowerShell session in the project root run

    $env:SANGAM_STATE = "$PWD\.edge-work\new-migration-lab"
    $env:SANGAM_HOME = "$PWD\portable"
    $env:SANGAM_PGBIN = "C:\Program Files\PostgreSQL\18\bin"
    $env:PYTHONPATH = "$PWD\AnimeshaEdge"
    $env:SANGAM_TEST_RECOVERY = "1"
    .\.edge-build\Scripts\python -u portable\migrate.py _backups\pg-initial\installed

Use a new private lab directory. Retries against the same snapshot upsert
by key. Recovery mode creates a separate database each time. Review
migration-report.json. Run portable/check_storage.py with the build
interpreter for a disposable integration test. The original application
and local data checkpoint is _backups/pg-initial. The previous SQLite
release is _backups/dist-20261215-164653. No existing images were deleted.

## Validation on 15 December 2026

The isolated import verified all 7,703 rows in 27 tables, including 48
deliveries, 1,867 belt items (1,449 IN and 418 OUT), 334 crossings
(179 IN and 155 OUT), 190 test events, 2 cameras and 28 settings.
No source foreign key violations were reported. Legacy four-byte float
coordinates in four benchmark rows were converted to numeric values.
Original timestamps remain text. Imported file times use source modification
times. There were 4,649 matching image checksums, four undecodable test
captures and four missing references. See _backups/pg-migration-report.json.

Phase 2 and 8 tests passed before and after integration. The isolated test
covered offline image replay, hydration and separate recovery. The portable
copy persisted DVR settings, returned matching JPEG bytes and recovered ten
images through the backup and restore scripts. Both motion preset runs
reported 2 IN and 8 OUT. The last telemetry samples were 12.3 FPS and
59.4 ms detection latency for SQLite, 14.0 FPS and 43.3 ms for the new
build. The differing machine loads preclude a performance conclusion.
No live customer DVR, external sync, clean PC or extended outage was tested.

The full migration dump was restored separately. All 27 table counts
matched and all 4,649 stored image digests verified. The updated executable
also ran the normal conveyor worker on 150 sample frames outside Test Mode.
Five items joined to delivery records and matching image keys. The media
endpoint returned the stored bytes and there were zero JPEG files under
the test site's data directory. The isolated test services were stopped.
