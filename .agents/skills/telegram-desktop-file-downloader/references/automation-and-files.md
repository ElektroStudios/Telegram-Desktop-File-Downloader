# Automation and download tracking

- Identify the actual Telegram process and HWND, not just its window title. Keep Win32 signatures, physical capture coordinates and DPI handling correct. An explicit capture/start may activate Telegram; during automation, pause on focus loss without stealing focus. Discard frames captured across focus changes. Stop on invalid window geometry rather than clicking stale coordinates. Keep the GUI and global emergency stop responsive during waits, scans and focus pauses; balance native button presses/releases and release handles on cancellation.
- Detect multiple user-selected **color** templates, suppress overlapping detections and process controls in reading order. Stored preview positions are informational, not click targets. Reacquire from the live view before every click. Compare the normal template before hovering: Telegram may change link appearance on mouse-over. Do not add OCR or filename/message-ID heuristics.

## Transfer completion

One transfer at a time. Arm `ReadDirectoryChangesW` before the initial safety scan. `DownloadDirectoryIndex` checks existing files once and then tracks only notified paths and active candidates. Drain notifications during preflight and establish a sparse baseline immediately before each click. Never rescan the whole directory or copy its index per click/poll. Notification overflow or ambiguous attribution requires stopping, not a blind rescan fallback.

Completion requires a new or changed non-empty final file attributable to the click, no active temporary file, an unchanged file that remains exclusively openable throughout the configured confirmation interval, and disappearance of the original control. Recheck metadata after the probe; reset confirmation on mutations, locks or focus loss. `CreateFileW` with no sharing detects conflicting handles; ordinary Python `open()` and unchanged size do not prove completion. Close the probe immediately. Unknown errors are not success.

Telegram owns filenames, including collision suffixes. Do not rename files or assume expected names. Empty extension filters accept extensionless files too. Zero download timeouts mean unlimited; a stalled transfer may have no file yet. A configured timeout stops automation, never counts completion or starts the next transfer.

Rearm overlapped notifications promptly and cancel/wait before releasing their buffers and handles. Use the existing tile-based stationary-scroll detection to tolerate localized animation; keep consecutive views overlapping. Scroll when no live controls match. Reaching the visible history boundary does not prove that no older messages exist on the server.
