/*
  112_Animesha.sql — everything else the Animesha edge server sees, beyond footfall.

  095 gave Stock2Track one stream from the camera: a person crossed the counting line.
  The edge server (the "Animesha" camera app) records three more things a shop owner
  wants to see next to their sales, and until now they never left the edge PC:

    1. GOODS RECEIVED on a belt or at a dock, counted per delivery and checked against
       what was expected ("the truck for INV-1042 brought 38 white, invoice said 40").
    2. STAFF ATTENDANCE — when each enrolled worker first arrived and last left, per day.
    3. UNIQUE VISITORS — how many distinct shoppers came in a day, as opposed to how many
       times the door line was crossed.

  DESIGN NOTE — these are SNAPSHOTS, not event logs.
  -------------------------------------------------
  A crossing is a fact that never changes, so 095 stores one immutable row per event.
  These three are running answers that the edge keeps revising: a delivery's count grows
  until the truck is unloaded (and a belt item group can be renamed or merged afterwards),
  an attendance row's last-out moves every time the worker leaves again, and a day's
  unique-visitor figure is only final at closing. So the edge sends its CURRENT answer and
  the server UPSERTS on a natural key. A resend of the same snapshot is harmless; a newer
  one replaces the older. That is the same idempotency guarantee 095 gets from EventID,
  reached the way that suits data that is allowed to change.

  PRIVACY
  -------
  Goods and unique-visitor counts identify nobody. Attendance names an enrolled worker,
  which is personal data — processed for employment, with the worker's knowledge (they
  were enrolled deliberately; strangers never appear in attendance by construction). It
  is still refused unless the device registration carries AllowAttendance = 1, the same
  per-device opt-in shape as AllowGuestRef. Shoppers are never named anywhere here.

  Idempotent. Run once per database, after 095 (and 099/100/101 if not already run).
*/

SET QUOTED_IDENTIFIER ON;
SET ANSI_NULLS ON;
GO

PRINT '=== 112_Animesha.sql starting ===';
GO

IF OBJECT_ID('dbo.FootfallDevice', 'U') IS NULL
BEGIN
    RAISERROR('FootfallDevice does not exist. Run sql\095_Footfall.sql first.', 16, 1);
    RETURN;
END
GO

-- ---------------------------------------------------------------------------
-- 1) FootfallDevice.AllowAttendance — the per-device opt-in for staff names.
--
--    Granted per camera row like AllowGuestRef, and honoured if ANY active row of the
--    device holds it: attendance is a site-wide table on the edge PC, not a property of
--    one camera, and asking the admin to tick it on every camera of a PC would only
--    produce PCs where it is half on.
-- ---------------------------------------------------------------------------
IF NOT EXISTS (SELECT 1 FROM sys.columns
               WHERE object_id = OBJECT_ID('dbo.FootfallDevice') AND name = 'AllowAttendance')
BEGIN
    ALTER TABLE dbo.FootfallDevice
        ADD AllowAttendance BIT NOT NULL
            CONSTRAINT DF_FootfallDevice_AllowAttendance DEFAULT (0);
    PRINT 'Added FootfallDevice.AllowAttendance';
END
GO

-- ---------------------------------------------------------------------------
-- 2) AnimeshaGoodsDelivery / AnimeshaGoodsLine — one delivery, its per-item counts.
--
--    Keyed by (DeviceID, CameraID, DeliveryRef, Source). Two belts feeding one invoice
--    are two rows, exactly as on the edge; reports add them up by DeliveryRef.
--    CameraID here is the edge's own camera name and is NOT required to be registered
--    in FootfallDevice — a belt camera counts sacks, not people, and has no business
--    holding a footfall registration. The device key still decides the shop.
--
--    Lines are replaced wholesale on each snapshot: a group renamed or merged on the
--    edge must not leave its old label behind as a phantom line.
-- ---------------------------------------------------------------------------
IF OBJECT_ID('dbo.AnimeshaGoodsDelivery', 'U') IS NULL
BEGIN
    CREATE TABLE dbo.AnimeshaGoodsDelivery
    (
        DeliveryRowID    BIGINT IDENTITY(1,1) NOT NULL
            CONSTRAINT PK_AnimeshaGoodsDelivery PRIMARY KEY,
        LocationID       INT            NOT NULL,
        DeviceID         NVARCHAR(60)   NOT NULL,
        CameraID         NVARCHAR(60)   NOT NULL,
        DeliveryRef      NVARCHAR(100)  NOT NULL,
        -- 'belt'  = auto-grouped belt counter (item_groups.py), labels are learnt groups
        -- 'goods' = trained-detector counter (goods.py), labels are the model's classes
        Source           NVARCHAR(20)   NOT NULL
            CONSTRAINT DF_AnimeshaGoodsDelivery_Source DEFAULT (N'belt'),
        StartedOn        DATETIME2(0)   NOT NULL,
        EndedOn          DATETIME2(0)   NULL,
        ExpectedTotal    INT            NULL,
        ReceivedTotal    INT            NOT NULL
            CONSTRAINT DF_AnimeshaGoodsDelivery_Received DEFAULT (0),
        ReturnedTotal    INT            NOT NULL
            CONSTRAINT DF_AnimeshaGoodsDelivery_Returned DEFAULT (0),
        ProvisionalTotal INT            NOT NULL
            CONSTRAINT DF_AnimeshaGoodsDelivery_Provisional DEFAULT (0),
        NetTotal         AS (ReceivedTotal - ReturnedTotal) PERSISTED,
        -- What the edge's clock said when it took this snapshot. Lets a late-arriving
        -- older snapshot be recognised and ignored rather than rolling a count back.
        SnapshotOn       DATETIME2(0)   NULL,
        FirstReceivedOn  DATETIME2(0)   NOT NULL
            CONSTRAINT DF_AnimeshaGoodsDelivery_First DEFAULT (SYSDATETIME()),
        UpdatedOn        DATETIME2(0)   NOT NULL
            CONSTRAINT DF_AnimeshaGoodsDelivery_Updated DEFAULT (SYSDATETIME())
    );

    CREATE UNIQUE INDEX UX_AnimeshaGoodsDelivery_Key
        ON dbo.AnimeshaGoodsDelivery (DeviceID, CameraID, DeliveryRef, Source);
    CREATE INDEX IX_AnimeshaGoodsDelivery_Location
        ON dbo.AnimeshaGoodsDelivery (LocationID, StartedOn);

    PRINT 'Created AnimeshaGoodsDelivery';
END
GO

IF OBJECT_ID('dbo.AnimeshaGoodsLine', 'U') IS NULL
BEGIN
    CREATE TABLE dbo.AnimeshaGoodsLine
    (
        LineID         BIGINT IDENTITY(1,1) NOT NULL
            CONSTRAINT PK_AnimeshaGoodsLine PRIMARY KEY,
        DeliveryRowID  BIGINT         NOT NULL
            CONSTRAINT FK_AnimeshaGoodsLine_Delivery
            REFERENCES dbo.AnimeshaGoodsDelivery (DeliveryRowID) ON DELETE CASCADE,
        ItemLabel      NVARCHAR(120)  NOT NULL,
        Expected       INT            NULL,      -- NULL: counted, but nobody said to expect it
        Received       INT            NOT NULL CONSTRAINT DF_AnimeshaGoodsLine_Received DEFAULT (0),
        Returned       INT            NOT NULL CONSTRAINT DF_AnimeshaGoodsLine_Returned DEFAULT (0),
        Provisional    INT            NOT NULL CONSTRAINT DF_AnimeshaGoodsLine_Provisional DEFAULT (0),
        Net            AS (Received - Returned) PERSISTED
    );

    CREATE INDEX IX_AnimeshaGoodsLine_Delivery ON dbo.AnimeshaGoodsLine (DeliveryRowID);
    PRINT 'Created AnimeshaGoodsLine';
END
GO

-- ---------------------------------------------------------------------------
-- 3) AnimeshaAttendance — one row per (device, day, enrolled person).
--
--    First/last SEEN is a face anywhere in view; first IN / last OUT is that person
--    crossing a counting line, the stronger claim about arriving and leaving. Both are
--    kept because they fail differently (see the edge's attendance.py); the report
--    prefers the crossing.
--
--    EmployeeID is a best-effort match of PersonName to Representative.RepName, filled
--    by the API on upsert. NULL just means "enrolled on the camera under a name that is
--    not an employee record" — shown, never dropped.
-- ---------------------------------------------------------------------------
IF OBJECT_ID('dbo.AnimeshaAttendance', 'U') IS NULL
BEGIN
    CREATE TABLE dbo.AnimeshaAttendance
    (
        AttendanceID   BIGINT IDENTITY(1,1) NOT NULL
            CONSTRAINT PK_AnimeshaAttendance PRIMARY KEY,
        LocationID     INT            NOT NULL,
        DeviceID       NVARCHAR(60)   NOT NULL,
        WorkDate       DATE           NOT NULL,
        PersonName     NVARCHAR(120)  NOT NULL,
        EmployeeID     INT            NULL,
        FirstSeenOn    DATETIME2(0)   NULL,
        LastSeenOn     DATETIME2(0)   NULL,
        FirstInOn      DATETIME2(0)   NULL,
        LastOutOn      DATETIME2(0)   NULL,
        Cameras        NVARCHAR(400)  NULL,
        UpdatedOn      DATETIME2(0)   NOT NULL
            CONSTRAINT DF_AnimeshaAttendance_Updated DEFAULT (SYSDATETIME())
    );

    CREATE UNIQUE INDEX UX_AnimeshaAttendance_Key
        ON dbo.AnimeshaAttendance (DeviceID, WorkDate, PersonName);
    CREATE INDEX IX_AnimeshaAttendance_Location
        ON dbo.AnimeshaAttendance (LocationID, WorkDate);

    PRINT 'Created AnimeshaAttendance';
END
GO

-- ---------------------------------------------------------------------------
-- 4) AnimeshaDailyVisitors — distinct shoppers per operating day, per edge PC.
--
--    Computed on the edge at closing (daycloser.py), after which the face data behind
--    it is purged there. Only the number travels. The edge de-duplicates across all of
--    its own cameras, so one row per (device, day) is the right grain; a shop with two
--    edge PCs gets two rows, summed by the report.
-- ---------------------------------------------------------------------------
IF OBJECT_ID('dbo.AnimeshaDailyVisitors', 'U') IS NULL
BEGIN
    CREATE TABLE dbo.AnimeshaDailyVisitors
    (
        RowID          BIGINT IDENTITY(1,1) NOT NULL
            CONSTRAINT PK_AnimeshaDailyVisitors PRIMARY KEY,
        LocationID     INT            NOT NULL,
        DeviceID       NVARCHAR(60)   NOT NULL,
        PeriodDate     DATE           NOT NULL,
        PeriodStart    DATETIME2(0)   NULL,
        PeriodEnd      DATETIME2(0)   NULL,
        UniqueVisitors INT            NOT NULL,
        UpdatedOn      DATETIME2(0)   NOT NULL
            CONSTRAINT DF_AnimeshaDailyVisitors_Updated DEFAULT (SYSDATETIME())
    );

    CREATE UNIQUE INDEX UX_AnimeshaDailyVisitors_Key
        ON dbo.AnimeshaDailyVisitors (DeviceID, PeriodDate);
    CREATE INDEX IX_AnimeshaDailyVisitors_Location
        ON dbo.AnimeshaDailyVisitors (LocationID, PeriodDate);

    PRINT 'Created AnimeshaDailyVisitors';
END
GO

-- ---------------------------------------------------------------------------
-- 5) "Camera Insights" privilege — gates the /animesha page.
--
--    Separate from "Footfall Reports" because the page shows staff attendance, which
--    is HR data a counter manager who reads footfall should not automatically get.
-- ---------------------------------------------------------------------------
IF NOT EXISTS (SELECT 1 FROM dbo.Previlages
               WHERE LOWER(LTRIM(RTRIM(PrevilageName))) = 'camera insights')
BEGIN
    -- The Classic desktop app's databases have no isDashboardItem / Cat columns, and this
    -- script also runs there (conveyor counting, 113), so insert only what the table has.
    IF COL_LENGTH('dbo.Previlages', 'isDashboardItem') IS NOT NULL AND COL_LENGTH('dbo.Previlages', 'Cat') IS NOT NULL
        EXEC (N'INSERT INTO dbo.Previlages (PrevilageName, bColor, isDashboardItem, Cat)
                VALUES (N''Camera Insights'', N''#00796B'', 0, N''Footfall'')');
    ELSE
        INSERT INTO dbo.Previlages (PrevilageName, bColor) VALUES (N'Camera Insights', N'#00796B');
    PRINT 'Added privilege: Camera Insights';
END
ELSE
    PRINT 'Privilege already present: Camera Insights';
GO

-- Dynamic admin-role detection, same as 099: never "RoleId = 1".
DECLARE @rolesAn TABLE (RoleId INT PRIMARY KEY);

INSERT INTO @rolesAn (RoleId)
SELECT  rp.RoleId
FROM    dbo.RolePrevilages rp
INNER JOIN dbo.Previlages p ON p.PrevilageId = rp.PrevilageId
WHERE   p.PrevilageName IN (N'Settings', N'Company Creation', N'User Create',
                            N'Role Create', N'Backup')
GROUP BY rp.RoleId
HAVING   COUNT(DISTINCT p.PrevilageId) >= 2;

IF NOT EXISTS (SELECT 1 FROM @rolesAn)
    PRINT '!! No admin-like role found - grant "Camera Insights" by hand in Admin -> Roles.';
ELSE
    INSERT INTO dbo.RolePrevilages (RoleId, PrevilageId)
    SELECT  r.RoleId, p.PrevilageId
    FROM    @rolesAn r
    CROSS JOIN dbo.Previlages p
    WHERE   p.PrevilageName = N'Camera Insights'
      AND   NOT EXISTS (SELECT 1 FROM dbo.RolePrevilages rp
                        WHERE rp.RoleId = r.RoleId AND rp.PrevilageId = p.PrevilageId);
GO

PRINT '=== 112_Animesha.sql complete ===';
PRINT '';
PRINT 'Next: Admin > Cameras & Device Keys - tick "Staff attendance" on the edge PC';
PRINT 'only if its workers should be reported by name. Goods and unique-visitor counts';
PRINT 'need no switch. Insights appear under Footfall > Camera Insights.';
