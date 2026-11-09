/*
  095_Footfall.sql — footfall capture from in-store cameras.

  DESIGN NOTE — read before changing anything here.

  This schema deliberately supports TWO levels, and ships with only the first enabled:

    Level 1  ANONYMOUS COUNTING.  A person crossed a line, in a direction, at a time.
             No identity, no face template, nobody is identifiable. This delivers
             footfall, conversion rate and hourly patterns — which is everything the
             "conversion fell from 31% to 24%" use case needs.

    Level 2  REPEAT-VISITOR IDENTITY.  GuestRef persists across visits so new-vs-repeat
             and visit frequency become possible. This requires the edge device to store
             a FACE TEMPLATE, which is biometric personal data under the DPDP Act 2023.
             It needs notice, a lawful basis, a retention policy and a processor contract
             before it is switched on for any customer.

  GuestRef is therefore NULLABLE, and FootfallDevice.AllowGuestRef defaults to 0.
  The API rejects a GuestRef from a device that is not authorised for it. Do not relax
  that default to "make testing easier" — it is the control that keeps Level 1 lawful.

  Idempotent. Run once per database.
*/

-- Filtered indexes (CREATE INDEX ... WHERE ...) require QUOTED_IDENTIFIER ON.
-- SSMS sets it ON; sqlcmd defaults it OFF, so without this the filtered indexes
-- fail with Msg 1934 while the rest of the script succeeds — leaving the table
-- created but missing a UNIQUE constraint nobody notices until data is wrong.
SET QUOTED_IDENTIFIER ON;
SET ANSI_NULLS ON;
GO

PRINT '=== 095_Footfall.sql starting ===';
GO

-- ---------------------------------------------------------------------------
-- 1) FootfallDevice — one row per edge PC/camera pair.
--
--    An edge PC authenticates with a device key rather than a user login: it runs
--    unattended, may be offline for hours, and must not hold a staff password.
--    Only the SHA-256 hash is stored, so a database leak does not yield working keys.
-- ---------------------------------------------------------------------------
IF OBJECT_ID('dbo.FootfallDevice', 'U') IS NULL
BEGIN
    CREATE TABLE dbo.FootfallDevice
    (
        DeviceRowID   INT IDENTITY(1,1) NOT NULL PRIMARY KEY,

        DeviceID      NVARCHAR(60)  NOT NULL,   -- e.g. 'VISION-PC-01', chosen at install
        CameraID      NVARCHAR(60)  NOT NULL,   -- e.g. 'CAM01'

        -- Which shop this camera watches. Locations.ID, not a free-text store code —
        -- a string code means a mapping nobody maintains.
        LocationID    INT           NOT NULL,

        DeviceKeyHash NVARCHAR(128) NOT NULL,   -- SHA-256 of the key, uppercase hex
        IsActive      BIT           NOT NULL CONSTRAINT DF_FootfallDevice_Active DEFAULT 1,

        -- Level 2 gate. 0 = this device may only send anonymous crossings.
        AllowGuestRef BIT           NOT NULL CONSTRAINT DF_FootfallDevice_Guest  DEFAULT 0,

        -- Set when counting geometry changes. Events carry the version they were
        -- counted under, so a camera re-aim does not silently invert In and Out.
        ConfigVersion NVARCHAR(40)  NULL,

        Notes         NVARCHAR(400) NULL,
        CreatedOn     DATETIME      NOT NULL CONSTRAINT DF_FootfallDevice_Created DEFAULT GETDATE(),
        CreatedBy     NVARCHAR(100) NULL
    );

    CREATE UNIQUE INDEX UX_FootfallDevice ON dbo.FootfallDevice (DeviceID, CameraID);
    PRINT 'Created table: FootfallDevice';
END
GO

-- ---------------------------------------------------------------------------
-- 2) FootfallEvent — one observed crossing.
--
--    EventID is generated ONCE by the edge device at capture and kept in its outbox.
--    Retries after a network failure resend the same EventID, and the unique index
--    turns the replay into a no-op. Without this, an offline period followed by a
--    retry would inflate footfall — and nobody would ever notice.
-- ---------------------------------------------------------------------------
IF OBJECT_ID('dbo.FootfallEvent', 'U') IS NULL
BEGIN
    CREATE TABLE dbo.FootfallEvent
    (
        FootfallEventID BIGINT IDENTITY(1,1) NOT NULL PRIMARY KEY,

        EventID       UNIQUEIDENTIFIER NOT NULL,
        LocationID    INT           NOT NULL,
        DeviceID      NVARCHAR(60)  NOT NULL,
        CameraID      NVARCHAR(60)  NOT NULL,

        -- What the device's clock said, converted to the server's time.
        CapturedOn    DATETIME2(0)  NOT NULL,
        -- The original offset, kept so a store in another timezone stays interpretable.
        CapturedOffsetMinutes INT   NULL,
        -- What the SERVER's clock said on arrival. Consumer PCs drift, lose their RTC
        -- battery, or reboot to 2001; keeping both lets bad clocks be spotted rather
        -- than silently filing footfall on the wrong day.
        ReceivedOn    DATETIME2(0)  NOT NULL CONSTRAINT DF_FootfallEvent_Recv DEFAULT SYSDATETIME(),
        ClockSkewSeconds INT        NULL,

        Direction     NVARCHAR(10)  NOT NULL,   -- In | Out | Unknown
        PersonType    NVARCHAR(20)  NOT NULL CONSTRAINT DF_FootfallEvent_Person DEFAULT N'Unknown',

        -- LEVEL 2 ONLY. Null for anonymous counting. See the header note.
        GuestRef      NVARCHAR(80)  NULL,
        GuestConfidence DECIMAL(5,4) NULL,

        -- Set by the server when IN/OUT events are paired into a visit. Never sent by
        -- the device: it cannot know whether an OUT will ever arrive, and with two
        -- cameras the OUT may be seen by a different one.
        VisitID       BIGINT        NULL,

        ConfigVersion NVARCHAR(40)  NULL,
        SequenceNumber BIGINT       NULL,

        -- 1 when this crossing should NOT be counted (staff, low confidence, a device
        -- flagged as a duplicate viewpoint). Kept rather than deleted so a counting
        -- rule can be revisited without losing the observation.
        Excluded      BIT           NOT NULL CONSTRAINT DF_FootfallEvent_Excl DEFAULT 0,
        ExcludeReason NVARCHAR(60)  NULL
    );

    CREATE UNIQUE INDEX UX_FootfallEvent_EventID ON dbo.FootfallEvent (EventID);
    CREATE INDEX IX_FootfallEvent_LocDate  ON dbo.FootfallEvent (LocationID, CapturedOn);
    CREATE INDEX IX_FootfallEvent_Device   ON dbo.FootfallEvent (DeviceID, CameraID, SequenceNumber);
    CREATE INDEX IX_FootfallEvent_Guest    ON dbo.FootfallEvent (GuestRef) WHERE GuestRef IS NOT NULL;

    PRINT 'Created table: FootfallEvent';
END
GO

-- ---------------------------------------------------------------------------
-- 3) FootfallVisit — a paired IN/OUT, derived server-side.
--
--    A visit is inferred, not observed. Deriving it here means the pairing rule can
--    be improved and re-run; a VisitID asserted by the device could never be corrected.
-- ---------------------------------------------------------------------------
IF OBJECT_ID('dbo.FootfallVisit', 'U') IS NULL
BEGIN
    CREATE TABLE dbo.FootfallVisit
    (
        VisitID       BIGINT IDENTITY(1,1) NOT NULL PRIMARY KEY,
        LocationID    INT           NOT NULL,
        GuestRef      NVARCHAR(80)  NULL,

        EnteredOn     DATETIME2(0)  NOT NULL,
        ExitedOn      DATETIME2(0)  NULL,
        DwellSeconds  INT           NULL,

        -- Open | Closed | Unmatched  (Unmatched = an IN whose OUT never arrived)
        Status        NVARCHAR(15)  NOT NULL CONSTRAINT DF_FootfallVisit_Status DEFAULT N'Open',
        CreatedOn     DATETIME2(0)  NOT NULL CONSTRAINT DF_FootfallVisit_Created DEFAULT SYSDATETIME()
    );

    CREATE INDEX IX_FootfallVisit_LocDate ON dbo.FootfallVisit (LocationID, EnteredOn);
    PRINT 'Created table: FootfallVisit';
END
GO

-- ---------------------------------------------------------------------------
-- 4) FootfallHeartbeat — proof the camera is alive.
--
--    The common failure is not bad data, it is SILENCE: a camera unplugged, a PC off,
--    a dirty lens. Zero events looks exactly like a quiet day, and conversion then
--    looks wonderful because invoices continued and footfall did not. A heartbeat is
--    the only way to tell "nobody came in" from "nobody was watching".
-- ---------------------------------------------------------------------------
IF OBJECT_ID('dbo.FootfallHeartbeat', 'U') IS NULL
BEGIN
    CREATE TABLE dbo.FootfallHeartbeat
    (
        HeartbeatID   BIGINT IDENTITY(1,1) NOT NULL PRIMARY KEY,
        LocationID    INT           NOT NULL,
        DeviceID      NVARCHAR(60)  NOT NULL,
        CameraID      NVARCHAR(60)  NOT NULL,

        ReportedOn    DATETIME2(0)  NOT NULL CONSTRAINT DF_FootfallHb_On DEFAULT SYSDATETIME(),
        Status        NVARCHAR(20)  NOT NULL,   -- Healthy | Degraded | CameraDown
        LastEventOn   DATETIME2(0)  NULL,
        FramesProcessed BIGINT      NULL,
        UptimeSeconds BIGINT        NULL,
        QueuedEvents  INT           NULL,       -- outbox depth: rising = upload failing
        AgentVersion  NVARCHAR(40)  NULL,
        Detail        NVARCHAR(400) NULL
    );

    CREATE INDEX IX_FootfallHb_Device ON dbo.FootfallHeartbeat (DeviceID, CameraID, ReportedOn DESC);
    PRINT 'Created table: FootfallHeartbeat';
END
GO

-- ---------------------------------------------------------------------------
-- 5) Settings
-- ---------------------------------------------------------------------------
IF NOT EXISTS (SELECT 1 FROM Settings WHERE LOWER(RTRIM(Name)) = 'mod_footfall')
    INSERT INTO Settings (Name, Value) VALUES ('mod_footfall', '0');

-- An IN with no OUT within this many minutes is closed as Unmatched rather than
-- left open forever. Shoppers who leave by an unwatched door are normal, not rare.
IF NOT EXISTS (SELECT 1 FROM Settings WHERE LOWER(RTRIM(Name)) = 'footfall_visit_timeout_min')
    INSERT INTO Settings (Name, Value) VALUES ('footfall_visit_timeout_min', '240');

-- Device clock skew beyond this is flagged. Events are still stored — dropping them
-- would lose data that can be corrected later — but they are marked.
IF NOT EXISTS (SELECT 1 FROM Settings WHERE LOWER(RTRIM(Name)) = 'footfall_max_clock_skew_sec')
    INSERT INTO Settings (Name, Value) VALUES ('footfall_max_clock_skew_sec', '300');

-- A camera silent for longer than this is treated as down.
IF NOT EXISTS (SELECT 1 FROM Settings WHERE LOWER(RTRIM(Name)) = 'footfall_silence_alert_min')
    INSERT INTO Settings (Name, Value) VALUES ('footfall_silence_alert_min', '120');

-- Identity matches below this confidence still count as FOOTFALL but are not trusted
-- for unique-visitor counting.
IF NOT EXISTS (SELECT 1 FROM Settings WHERE LOWER(RTRIM(Name)) = 'footfall_min_guest_confidence')
    INSERT INTO Settings (Name, Value) VALUES ('footfall_min_guest_confidence', '0.80');
GO

PRINT '=== 095_Footfall.sql complete ===';
PRINT '';
PRINT 'NEXT: run sql\Footfall_ProvisionDevice.sql once per camera.';
PRINT '      It registers the camera and prints the device key ONCE - only the';
PRINT '      SHA-256 hash is stored, so the key cannot be recovered afterwards.';
PRINT '';
PRINT 'The edge agent cannot post until its camera is registered.';
PRINT 'AllowGuestRef stays 0 until the DPDP notice and consent work is in place.';
GO
