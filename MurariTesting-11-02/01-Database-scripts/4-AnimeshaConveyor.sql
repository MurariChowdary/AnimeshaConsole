-- =============================================================================
-- AnimeshaConveyor.sql -- conveyor counting (Animesha) for this Stock2Track Classic app.
--
-- Run, in order, on the company database (SangamTestDB first, then Sangam2627DB):
--   1. 095_Footfall.sql            the edge PC's device key (FootfallDevice)
--   2. 112_Animesha.sql            the counts: AnimeshaGoodsDelivery / AnimeshaGoodsLine
--   3. 113_AnimeshaBeltSession.sql the conveyor sessions (tag, Start, Stop)
--   4. this file                   the two dashboard privileges
-- 095 / 112 / 113 live with the Stock2Track API (Stock2Track.Maui\sql in the stock2track
-- repository). All four are safe to run more than once.
--
-- Then: Conveyor setup (Conveyor tile, as an administrator) registers the edge PC and
-- issues its key.
-- =============================================================================
SET NOCOUNT ON;
SET ANSI_NULLS ON;
SET QUOTED_IDENTIFIER ON;
GO

IF OBJECT_ID('dbo.FootfallDevice', 'U') IS NULL OR OBJECT_ID('dbo.AnimeshaGoodsLine', 'U') IS NULL
   OR OBJECT_ID('dbo.AnimeshaBeltSession', 'U') IS NULL
BEGIN
    RAISERROR('Run 095_Footfall.sql, 112_Animesha.sql and 113_AnimeshaBeltSession.sql first.', 16, 1);
    SET NOEXEC ON;
END
GO

IF NOT EXISTS (SELECT 1 FROM dbo.Previlages WHERE PrevilageName = N'Conveyor Counting')
BEGIN
    INSERT INTO dbo.Previlages (PrevilageName, bcolor) VALUES (N'Conveyor Counting', N'#1F4FD8');
    PRINT 'Added privilege: Conveyor Counting';
END
IF NOT EXISTS (SELECT 1 FROM dbo.Previlages WHERE PrevilageName = N'Conveyor Report')
BEGIN
    INSERT INTO dbo.Previlages (PrevilageName, bcolor) VALUES (N'Conveyor Report', N'#1F4FD8');
    PRINT 'Added privilege: Conveyor Report';
END
GO

-- Grant both to administrator-like roles (two or more of the admin privileges), never
-- "RoleId = 1". Other roles get them in Roles & Privileges, as usual.
DECLARE @admins TABLE (RoleId INT PRIMARY KEY);
INSERT INTO @admins (RoleId)
SELECT rp.RoleId
FROM   dbo.RolePrevilages rp
JOIN   dbo.Previlages p ON p.PrevilageId = rp.PrevilageId
WHERE  p.PrevilageName IN (N'Settings', N'Company Creation', N'User Create', N'Role Create', N'Backup')
GROUP  BY rp.RoleId
HAVING COUNT(DISTINCT p.PrevilageId) >= 2;

IF NOT EXISTS (SELECT 1 FROM @admins)
    PRINT '!! No administrator-like role found: grant the two Conveyor privileges in Roles & Privileges.';
ELSE
BEGIN
    INSERT INTO dbo.RolePrevilages (RoleId, PrevilageId)
    SELECT a.RoleId, p.PrevilageId
    FROM   @admins a
    CROSS JOIN dbo.Previlages p
    WHERE  p.PrevilageName IN (N'Conveyor Counting', N'Conveyor Report')
      AND  NOT EXISTS (SELECT 1 FROM dbo.RolePrevilages rp WHERE rp.RoleId = a.RoleId AND rp.PrevilageId = p.PrevilageId);
    PRINT 'Granted the Conveyor privileges to administrator roles.';
END
GO
SET NOEXEC OFF;
GO
PRINT '=== AnimeshaConveyor.sql complete ===';
