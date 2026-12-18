# Portable settings and identity

Keep settings beside the executable (or script in source mode), not PyInstaller's internal assets directory, AppData or the registry. `application_directory()` and `asset_path()` resolve different locations. Do not save full chat captures.

Preserve the existing JSON format, legacy-field compatibility and valid saved values when changing defaults. Keep the legacy splitter-width serialization compatible; inspect its conversion functions rather than changing the on-disk order. Validate nonfinite values, invalid types and ranges using the existing settings definitions. Cancel must not apply changes; restoring advanced defaults must not erase saved patterns or other configuration.

Keep atomic settings replacement and `SettingsWriter`'s suppression of unchanged writes. A missing or externally changed settings file invalidates its cached signature. Preserve Base64 PNG compatibility with earlier OpenCV-encoded patterns while using the lightweight Pillow path. Rebase stored capture regions only when their original geometry remains compatible.

`Source/app_info.py` owns identity/version metadata. The frozen display version comes from the actual PE resource, and displayed bitness from the running process, not the host OS. Use the existing icon resources. Change version metadata only when requested.
