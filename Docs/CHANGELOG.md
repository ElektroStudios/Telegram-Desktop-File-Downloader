# Telegram Desktop File Downloader Change Log 📋

## v1.0.0 *(current development version)* 🆕

#### 🚀 New Features:

- Initial public-release preparation for Windows x64.
- Visual recognition of Telegram Desktop download buttons using user-defined patterns.
- Sequential download processing with native directory notifications and exclusive file-handle checks.
- Dark Qt interface, zoomable capture dialogs, configurable scrolling and persistent settings.
- Global emergency stop and automatic pause/resume when Telegram loses/regains focus.
- Portable executable build, application icon and Windows version metadata.
- Runtime dependencies are packaged at build time; no automatic installation at application startup.

#### 🌟 Improvements:

- Exclude unused Python frameworks and Qt modules, and prune optional native libraries only when retained binaries do not import them.
- Validate the frozen Windows executable after pruning, including recognition, PNG codecs, maximum preview zoom and repeated dialog disposal.
- Report actual distribution size, loaded native modules and process memory; guard against unexpected deployment or memory growth during builds.
- Release closed selection/settings dialogs and avoid redundant RGB array copies.
- Restrict executable smoke-test reports to a fixed filename and prevent overwriting existing files.
- Use uv for isolated, cache-backed builds and keep temporary PyInstaller files outside the repository. Retain only the release ZIP and build diagnostics in `dist/`.

- Bootstrap the official uv binary automatically with SHA-256 verification and a reusable per-user cache.
- Adjust the smoke-test private-memory ceiling using the observed Windows baseline while retaining regression checks.

- Move the workflow controls to the left and the capture preview to the right, with an adjustable splitter, preview-first resizing and backward-compatible saved panel widths.

- Defer NumPy and OpenCV initialization until visual recognition is needed, including when restoring saved patterns. Limit OpenBLAS to one thread and OpenCV to four workers.
- Remove unused Qt translation catalogs, alternative platform and image plugins, optional graphics/network libraries where native dependencies permit, and unused Pillow codec extensions.
- Eliminate verified identical NumPy DLL duplicates when no other retained binary needs the root copy; retain the wheel-relative DLL directory.
- Expand frozen memory diagnostics to isolate startup, saved pattern rendering and numerical library initialization.

- Remove the redundant main-window title and subtitle.
- Simplify the selection-dialog zoom controls, preserve the viewport center during button zoom and the cursor position during wheel zoom, and remove the resize grip that overlaps confirmation buttons.

- Move the GitHub repository link to a fixed application status bar, alongside automation state, confirmed file count (en-US formatting) and active elapsed time excluding pauses.

- Increase the default consecutive unchanged-scroll limit from five to ten while preserving saved user overrides.
- Add a Unicode globe symbol to the GitHub status-bar link.

- Change selection-dialog zoom increments from 50 to 10 percentage points for buttons and mouse-wheel input.

This entry describes the initial version being prepared. It is not a record of a published release.
