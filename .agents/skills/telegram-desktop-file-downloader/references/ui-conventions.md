# UI and runtime performance

- Keep the original screenshot as the coordinate source. Paint zoomed images and overlays with QPainter rather than allocating a full enlarged pixmap. Keep cursor-anchored wheel zoom and center-anchored button zoom correct when scrollbars or image centering change. Zoom increments are additive, not multiplicative. Initial fit must not override subsequent manual zoom. Selection must reach the image edges.
- Retain the previous image if an explicit capture refresh fails. Keep the downloader visible and responsive; do not hide or flicker it to capture Telegram. Only the GUI thread updates widgets; use the existing worker/queue mechanism.
- Count verified downloads, not clicks. Active elapsed time excludes pauses and freezes with the final count when a run ends. Avoid duplicate polling messages and unchanged label updates.
- Keep recognition dependencies lazy: restoring settings and PNG patterns must not load NumPy/OpenCV merely to start the GUI. Apply existing native thread controls before importing those libraries. Avoid unnecessary pixel copies.
- Inspect affected widgets in the supported appearances and native DPI settings when feasible. Offscreen rendering is not a native Windows verification. Do not update documentation screenshots without an actual representative capture.
