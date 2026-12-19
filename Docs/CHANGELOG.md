# Telegram Desktop File Downloader Change Log 📋

## v1.0.2 *(current)* 🆕

#### ✨ Improvements:

 - Added separate, confirmation-protected factory reset buttons for the current Advanced settings tab or all tabs. Changes are applied only after clicking OK.
 - Added configurable global stop and pause/resume hotkeys in Advanced settings, with persistent configuration, conflict validation and factory defaults.
 - Added manual pause/resume without changing Telegram's focus; the interface displays both shortcuts and the current pause state. Pending transfers remain tracked, and automation delays and download timeouts exclude paused time.

 - Added an independent download direction setting to process visible download controls from top to bottom or bottom to top.
 - Added keyboard accelerators and improved the tab order of the user interface.
 - Simplified repetitive Activity log messages.
 - Reduced deployment size by building OpenCV with only the required modules and their dependencies.

#### 🛠️ Fixes:

 - Existing downloading files from manual downloads in progress no longer block automation.

## v1.0.1

#### 🛠️ Fixes:

 - Closing the application during automation now asks for confirmation, stops automation safely and exits if confirmed.
 - Removed redundant copies of third-party license files from the portable distribution.

## v1.0

Initial Release.