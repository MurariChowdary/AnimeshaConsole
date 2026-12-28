Sangam IMOU - Belt Sacks (fixed ROI)

For IPC-DK2-3H1W over the Sangam conveyor belt.
The app must already have this camera registered as Belt. Enter its MAC from Cameras when prompted on apply or restore.
The script connects only to the portable app on this PC, at 127.0.0.1:8817.

1. Extract all files together. Start Animesha normally. Wait for Ready.
2. Between deliveries, double-click APPLY_IMOU.bat. A running camera worker
   briefly restarts. If stopped, it stays stopped. No app reinstall needed.
3. Refresh Live View. Select the IMOU. Start if previously stopped.
   The green box should surround the belt and the yellow line cross its width.
   Up on screen = IN, down = OUT. Use Swap IN / OUT if needed.
4. Test the empty moving belt first. Check one sack, then a counted batch.
   If tracking drops before crossing, do not rely on the total.
5. RESTORE_IMOU.bat restores the original AI and line from this PC's first
   backup. Settings snapshots are in %LOCALAPPDATA%\Sangam-Belt-Loadouts\8817\<camera-mac>.
   No camera password or database is included.

Load Preset in the app recalls the detector and ROI. The app stores the
counting line separately. Reapply APPLY_IMOU.bat to reset both together.
The full preview is intentional. Inference uses only the green crop.
