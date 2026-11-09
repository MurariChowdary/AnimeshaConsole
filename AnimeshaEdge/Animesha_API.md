# Stock2Track Animesha API

**Version 1.0** · What the Animesha edge server posts beyond footfall

Base URL: `https://s2tv11.catchus.in/api/animesha` (same host as `/api/footfall`)

Requires `sql\112_Animesha.sql` on the customer database. Read [Footfall_API.md](Footfall_API.md)
first. This API reuses its device-key authentication, its privacy stance and its 200-with-per-item-results
shape, and does not repeat them.

---

## What it carries

| Stream | Endpoint | Identifies anyone? | Gate |
|---|---|---|---|
| Person crossings | `POST /api/footfall/events` | No | none (Level 1) |
| **Goods deliveries** | `POST /api/animesha/goods-deliveries` | No | none |
| **Unique visitors per day** | `POST /api/animesha/daily-visitors` | No (a number) | none |
| **Staff attendance** | `POST /api/animesha/attendance` | **Yes, enrolled workers by name** | `FootfallDevice.AllowAttendance` |
| What this device may send | `GET /api/animesha/capabilities` | | |

Images, video, face templates and shopper identities are never accepted. No endpoint has a field for them.

## Snapshots, not events

A crossing never changes after it happens, so `/api/footfall/events` is an immutable log keyed by
`eventId`. The three streams here are **running answers** that the edge keeps revising:

- a delivery's count grows while the truck is unloaded, and a belt item group can be renamed or merged afterwards;
- an attendance row's last-out time moves each time the worker leaves again;
- a day's unique-visitor figure is final only at closing.

So the edge sends its **current answer**, and the server **upserts** it on a natural key:

| Stream | Natural key (echoed back as `key`) | On a repeat |
|---|---|---|
| goods | `cameraId\|deliveryRef\|source` | Replaced. The lines are rewritten wholesale. An older `snapshotAt` gets `Stale` and changes nothing. |
| attendance | `workDate\|person` (per device) | Merged. The earliest first-seen/first-in and the latest last-seen/last-out win. |
| visitors | `periodDate` (per device) | Replaced |

Resending the same snapshot is harmless, which gives the same safety the footfall outbox gets from `eventId`.

## Authentication

Same headers as footfall: `X-Device-Id`, `X-Device-Key`, `Content-Type: application/json`. A PC that
already posts footfall needs no new key. All rows are filed against the `LocationID` of the device's
registration.

## Endpoints

### `GET capabilities`

```json
{ "success": true, "data": {
    "deviceId": "ANIMESHA-PC-01", "locationId": 10024, "locationName": "Main Store",
    "cameras": ["CAM01"], "allowGuestRef": false, "allowAttendance": false,
    "streams": ["footfall", "goods", "visitors"], "serverTime": "2026-10-26T11:46:14+05:30" } }
```

The edge reads this at start-up and every 30 minutes, and sends only the streams listed. That way staff names are
never put on the wire to a server that would refuse them.

### `POST goods-deliveries`

```json
{ "deliveries": [ {
    "cameraId": "belt-1", "deliveryRef": "INV-1042", "source": "belt",
    "startedAt": "2026-10-26T10:00:00+05:30", "endedAt": null,
    "snapshotAt": "2026-10-26T10:05:00+05:30",
    "lines": [
      { "item": "Eppen MSG 25kg", "expected": 40, "received": 38, "returned": 1, "provisional": 2 },
      { "item": "Type 3", "expected": null, "received": 4, "returned": 0, "provisional": 0 } ] } ] }
```

- `source`: `belt` means the auto-grouping belt counter, labelled by group name or "Type N". `goods` means the trained-detector dock counter, labelled by class.
- `cameraId` is the edge's own camera name. It does **not** need a footfall registration, because belt cameras count sacks, not people.
- `expected` is null when that item was counted but not expected. An item that was expected but not counted is sent with `received: 0`.
- Net is `received - returned`. `provisional` means the item was first seen already inside the band, so its direction was inferred.

### `POST attendance`

```json
{ "days": [ { "workDate": "2026-10-26", "person": "Arun",
    "firstSeen": "2026-10-26T09:02:00+05:30", "lastSeen": "2026-10-26T18:40:00+05:30",
    "firstIn":  "2026-10-26T09:01:30+05:30", "lastOut":  null, "cameras": "CAM01" } ] }
```

Every item is `Rejected` unless an active row of the device has `AllowAttendance = 1`. The edge treats
that refusal as "permission withdrawn": it stops sending names and keeps the rows for later. The server
matches `person` to `Representative.RepName` and fills `EmployeeID` when they match exactly.

### `POST daily-visitors`

```json
{ "periods": [ { "periodDate": "2026-10-25", "periodStart": "2026-10-25T09:00:00+05:30",
    "periodEnd": "2026-10-25T21:00:00+05:30", "uniqueVisitors": 143 } ] }
```

This is the edge's closing count of distinct shoppers, de-duplicated across all of that PC's cameras. The face data
behind it is purged on the edge at close, and only the number is sent.

### Response, all three POSTs

```json
{ "success": true, "message": "1 accepted, 0 stale, 1 rejected.",
  "data": { "received": 2, "accepted": 1, "stale": 0, "rejected": 1,
    "results": [
      { "key": "belt-1|INV-1042|belt", "status": "Accepted", "reason": null },
      { "key": "belt-1||belt", "status": "Rejected", "reason": "DeliveryRef is required, at most 100 characters." } ] } }
```

| `status` | Edge action |
|---|---|
| Accepted | Record as acknowledged. It is not resent until its content changes. |
| Stale | Same as Accepted. The server already holds something newer. |
| Rejected | Record it and do not resend until the content changes. **Exception:** an attendance refusal means the device lost `AllowAttendance`, so keep the row unacknowledged and stop sending names. |

HTTP status codes: `401` is an unknown key, `400` an empty batch or more than 500 items, and `503` means 112 has not been run. The edge
backs off from a `404`/`503` for 30 minutes without affecting footfall uploads.

## Conveyor sessions (sql\113_AnimeshaBeltSession.sql)

A conveyor session is started and stopped in Stock2Track and carried out by the edge PC. The operator types a **tag** (a lorry or
LR number) and presses Start. The tag **is** the goods delivery reference, so the counts travel on `goods-deliveries` as above:
up the belt arrives as `received`, down as `returned`.

| Method | Path | What |
|---|---|---|
| GET  | `/api/animesha/belt-sessions` | This device's live sessions: `Requested`, `Running`, `Stopping`. |
| POST | `/api/animesha/belt-sessions/{sessionId}/status` | `{"status": "Running" \| "Stopped" \| "Failed", "message": "..."}` |

- **Who moves a session where.** Stock2Track writes `Requested` (Start), `Stopping` (Stop) and `Cancelled` (Stop before the edge
  answered). The edge reports `Running`, `Stopped` or `Failed`. The API applies only the edge's legal moves
  (Requested → Running; Running/Stopping → Stopped; any live state → Failed) and always replies with the session's current state.
- **One live session per conveyor** is enforced by a unique filtered index on `(DeviceID, CameraID)`.
- **The edge** (`src/belt_sessions.py`, inside the console) polls every 3 s. It counts both ways into the tag, pushes goods every
  5 s while a session runs and once more at Stop, and restarts the camera into the same tag after a reboot (the belt counter
  continues the same delivery). Off until Settings › Stock2Track › "Start and stop the conveyor from Stock2Track".
- **Matching:** a session's `cameraId` is the belt camera's Stock2Track camera id (or its console id) on that edge PC.
- `503` means 113 has not been run.

## Where it shows up

- **Footfall › Camera Insights** (`/animesha`), gated by the `Camera Insights` privilege:
  - **Visitors and conversion:** entries, unique visitors and bills over 14 days. Conversion uses distinct shoppers when the edge counted them that day.
  - **Goods received:** each delivery against what was expected, with SHORT / OVER per line.
  - **Staff attendance:** arrival and departure per day, marked "door" (a crossing) or "seen" (a face in view).
  - **Camera health:** last heartbeat, with Silent when nothing has arrived within `footfall_silence_alert_min`.
- **Admin › Cameras & Device Keys** has a per-camera "Accept staff attendance" switch, which sets `AllowAttendance`.

## Commissioning additions (on top of Footfall_API.md §9)

| # | Check |
|---|---|
| A1 | `112_Animesha.sql` run; `verify\W0_MigrationState.sql` shows it applied and `Camera Insights` granted |
| A2 | `GET capabilities` returns the right location and streams |
| A3 | A test delivery counted on the belt appears under Goods received, with the right lines |
| A4 | The same delivery re-posted unchanged leaves the numbers unchanged |
| A5 | With `AllowAttendance` off, no attendance rows arrive even though the edge switch is on |
| A6 | After the edge's closing time, yesterday's unique-visitor figure appears |
