-- =============================================================================
-- 113_AnimeshaBeltSession.sql
--
-- Conveyor sessions started and stopped from Stock2Track, counted by Animesha.
--
-- The operator types a TAG (a lorry number, an LR number, anything) and presses
-- Start in Stock2Track (the Classic desktop app writes this row directly). The
-- Animesha edge PC asks /api/animesha/belt-sessions every few seconds, starts its
-- belt camera counting into that tag, and moves the row to Running. Stop moves it
-- to Stopping; the edge stops the camera, sends the final counts, and moves it to
-- Stopped.
--
-- The counts themselves are not here. A tag IS the goods delivery reference, so
-- they arrive through the existing goods stream into AnimeshaGoodsDelivery /
-- AnimeshaGoodsLine (112): DeliveryRef = Tag, Received = up the belt, Returned =
-- down. A report joins the two on (DeviceID, CameraID, Tag).
--
--   Status      who sets it   meaning
--   Requested   Stock2Track   Start pressed; the camera is not counting yet
--   Running     edge          counting into Tag (StartedOn set)
--   Stopping    Stock2Track   Stop pressed; the camera is still counting
--   Stopped     edge          camera stopped, final counts sent (StoppedOn set)
--   Failed      edge          the camera could not start; Message says why
--   Cancelled   Stock2Track   withdrawn before the edge picked it up
--
-- Requires 095_Footfall.sql (FootfallDevice: the edge PC's key) and 112_Animesha.sql.
-- Safe to run more than once.
-- =============================================================================

-- The filtered index below needs these; sqlcmd starts with QUOTED_IDENTIFIER OFF.
SET ANSI_NULLS ON;
SET QUOTED_IDENTIFIER ON;
GO

IF OBJECT_ID('dbo.AnimeshaBeltSession', 'U') IS NULL
BEGIN
    CREATE TABLE dbo.AnimeshaBeltSession
    (
        SessionID        BIGINT IDENTITY(1,1) NOT NULL
            CONSTRAINT PK_AnimeshaBeltSession PRIMARY KEY,
        -- Which edge PC and which of its cameras watches this conveyor: a row of
        -- FootfallDevice (DeviceID, CameraID). Not a foreign key, because a device can
        -- be re-registered under a new key without losing its history.
        DeviceID         NVARCHAR(60)   NOT NULL,
        CameraID         NVARCHAR(60)   NOT NULL,
        LocationID       INT            NULL,
        Tag              NVARCHAR(100)  NOT NULL,
        Status           NVARCHAR(16)   NOT NULL
            CONSTRAINT DF_AnimeshaBeltSession_Status DEFAULT (N'Requested'),
        RequestedBy      INT            NULL,      -- Users.ID
        RequestedOn      DATETIME2(0)   NOT NULL
            CONSTRAINT DF_AnimeshaBeltSession_Requested DEFAULT (SYSDATETIME()),
        StartedOn        DATETIME2(0)   NULL,
        StopRequestedBy  INT            NULL,
        StopRequestedOn  DATETIME2(0)   NULL,
        StoppedOn        DATETIME2(0)   NULL,
        Message          NVARCHAR(400)  NULL,
        UpdatedOn        DATETIME2(0)   NOT NULL
            CONSTRAINT DF_AnimeshaBeltSession_Updated DEFAULT (SYSDATETIME()),
        CONSTRAINT CK_AnimeshaBeltSession_Status CHECK
            (Status IN (N'Requested', N'Running', N'Stopping', N'Stopped', N'Failed', N'Cancelled'))
    );

    -- One live session per conveyor: a second Start while one runs is refused here,
    -- whichever screen sent it.
    CREATE UNIQUE INDEX UX_AnimeshaBeltSession_Live
        ON dbo.AnimeshaBeltSession (DeviceID, CameraID)
        WHERE Status IN (N'Requested', N'Running', N'Stopping');
    CREATE INDEX IX_AnimeshaBeltSession_Tag ON dbo.AnimeshaBeltSession (Tag);
    CREATE INDEX IX_AnimeshaBeltSession_Requested ON dbo.AnimeshaBeltSession (RequestedOn);

    PRINT 'Created AnimeshaBeltSession';
END
GO

-- A table created by an earlier run that stopped before its index (QUOTED_IDENTIFIER
-- was off) gets the index now.
IF NOT EXISTS (SELECT 1 FROM sys.indexes
               WHERE object_id = OBJECT_ID('dbo.AnimeshaBeltSession') AND name = 'UX_AnimeshaBeltSession_Live')
BEGIN
    CREATE UNIQUE INDEX UX_AnimeshaBeltSession_Live
        ON dbo.AnimeshaBeltSession (DeviceID, CameraID)
        WHERE Status IN (N'Requested', N'Running', N'Stopping');
    PRINT 'Added the one-live-session-per-conveyor index';
END
GO
