# Test Mode & AI Object Tracking System - Status & Engineering Summary

---

## 1. New Features Added

### Virtual Line Directional Counting
* **Bi-directional Tracking**: Implemented directional line-crossing tracking calculating normal vector displacement across a virtual line to distinguish **IN (Direction A → B)** from **OUT (Direction B → A)**.
* **Margin Band Traversal Logic (`MovableCrossingCounter`)**: Built a state-machine margin tracker requiring objects to firmly originate on one side, enter the margin band, and cross to the opposite side with a minimum displacement vector. This prevents idle workers, stationary boxes, and ambient movements from falsely incrementing counts.

### Automated Evidence Snapshot Capture
* **Instant Snapshot Storage**: Confirmed crossings automatically trigger an image snapshot saved to `data/snapshots/test/`.
* **Visual Evidence Annotations**: Stamp snapshots with:
  * Bright blue bounding box encircling the crossed object.
  * Yellow corner accent brackets.
  * Identification badge showing `Track #`, `Category`, `Direction`, and `Timestamp`.
  * Top status banner for immediate visual audit.

### Persistent Event Logging & SQLite Storage
* **SQLite Persistence**: Integrated the `test_events` table inside `data/events.db` to permanently record every crossing event.
* **Captured Fields**: `track_id`, `label` (category), `direction`, `score`, `box_json` (bounding box), `snapshot_path`, `camera_slot`, and `created_at`.
* Indexed on `created_at`, `label`, and `direction` for efficient querying.

### Paginated API & Filter System
* **Paginated Endpoints**:
  * `GET /api/test/events`: Returns paginated lists of crossings (`page`, `per_page`, `category`, `direction`, `search` by track ID).
  * `GET /api/test/items`: Aggregates activity counts, latest directions, and timestamps by unique item category.
* Minimizes API payload and client memory footprint.

### Dashboard Interface (Web UI)
* Real-time stream with active track HUD and live crossing counters.
* Integrated "Tracked Items & Activities" tab alongside "Recent Crossing Events".
* Modal image viewer with zoom/pan for full-screen inspection of crossing event snapshots.

---

## 2. Issues Faced (Observed During Real-World Testing)

### Door Top & Ceiling Frame False Triggers
* **Observation**: Opening the office glass door shifted overhead lighting and moved the top door lintel/frame.
* **Cause**: Background motion segmentation detected the moving lintel contour near the ceiling and, lacking a matching class, defaulted to logging a `box / package` crossing.

### Office Chair & Distant Background Interference
* **Observation**: The curved backrest of an empty office chair registered as `person`; pedestrians walking far away outside the glass door were also tracked.
* **Cause**: Standard YOLOX at low confidence thresholds ($< 0.25$) hallucinated curved chair edges as human shoulders/heads. Distant people in the hallway produced tiny bounding boxes ($< 120\text{ px}$) that crossed the background field of view.

### Desk Occlusion Misclassifying Walking People
* **Observation**: A person walking behind the front desk was identified as `box / package`.
* **Cause**: The black desk physically occluded the lower 50% of the worker’s body (legs and feet). Heuristic height-based desk rules mistook the visible upper torso for a small desk-level item and remapped the label.

### Worker and Carried Package Merging
* **Observation**: When a worker carried a cardboard box or package across the line, the box was not isolated, or the person was tracked instead of the box.
* **Cause**: The current model uses the generic 80-class COCO academic dataset. COCO lacks a dedicated `cardboard box`, `shipping carton`, or `package` class. When a worker holds a parcel, the human body and the parcel merge into a single 2D silhouette. The generic detector envelops both into a single `person` box.

### Stationary Desk Items Triggering on Moving Shadows
* **Observation**: A static cardboard box sitting on the desk was occasionally registered as crossing when a person walked behind it.
* **Cause**: Lighting changes, moving cast shadows, and camera auto-exposure triggered pixel shifts around the stationary box, creating transient motion contours.

---

## 3. Solutions Needed to Resolve These Issues

### Deploy a Fine-Tuned Logistics / Packaging Model (Primary AI Solution)
* **Action**: Replace the generic 80-class COCO YOLOX detector with a **YOLOv8 or YOLOv11 model fine-tuned on warehouse packaging/logistics datasets** (e.g., Roboflow Logistics, Amazon Carton Dataset).
* **Dedicated Classes**:
  * `carton_box` (corrugated cardboard, taped boxes)
  * `polybag` / `courier_flyer`
  * `envelope`
  * `tote`
  * `worker` / `person`
* **Benefit**: Explicitly trained on logistics environments where workers hold and carry boxes, allowing the neural network to isolate and segment packages in workers' hands.

### Optimize Camera Placement & Angle (Primary Operational Solution)
* **Top-Down (Overhead) Mount**: Mounting the camera directly above the conveyor belt or packing table looking straight down ($90^\circ$) eliminates workers' bodies from the 2D plane and completely removes background distractions (doors, chairs, walking pedestrians).
* **45° Downward Angle**: If top-down is mechanically infeasible, angling the camera down strictly onto the conveyor surface crops out background room activity.

### Define a Spatial Region of Interest (ROI)
* Restrict detection and crossing evaluations strictly to the active belt/table surface coordinates ($y \ge 0.25 \times \text{height}$), ignoring any motion or objects in the upper frame (ceiling, door top, background).

### Stationary Item Suppression & Displacement Thresholds
* Require a minimum net displacement (e.g., $\ge 60\text{ px}$) strictly across the line normal before evaluating a crossing, ensuring static items reacting to ambient shadows cannot register as movements.

