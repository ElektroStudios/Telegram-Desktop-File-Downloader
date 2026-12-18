---
name: telegram-desktop-file-downloader
description: Maintain the Python/PySide6 Windows application Telegram Desktop File Downloader. Use for automation, visual recognition, transfer tracking, settings, UI, testing, packaging and documentation.
---

# Maintenance guide

TDFD automates visible download controls in the official Telegram Desktop client. It tracks completed files in the configured download directory, not Telegram's private cache. It uses no Telegram API or credentials and cannot expose unavailable chat history.

Inspect `Source/telegram_desktop_file_downloader.py`, `Source/app_info.py`, `Tests/test_application.py`, `build.py` and the relevant configuration before editing. The actual checkout is authoritative. Read defaults, dimensions, package versions, test names and other implementation details from source rather than duplicating them here.

Load references only when relevant:

| Reference | Scope |
|---|---|
| [automation-and-files.md](references/automation-and-files.md) | Recognition, focus, input, transfers and scrolling |
| [ui-conventions.md](references/ui-conventions.md) | Preview, GUI behavior and runtime performance |
| [settings-and-identity.md](references/settings-and-identity.md) | Portable configuration, compatibility and versioning |
| [build-and-release.md](references/build-and-release.md) | uv, deployment, CI and release documentation |
| [testing.md](references/testing.md) | Regression tests and verification |
| [engineering-and-delivery.md](references/engineering-and-delivery.md) | Scope, code changes and delivery |
| [lessons-learned.md](references/lessons-learned.md) | Non-obvious mistakes to avoid; review before delivery |

Use English in repository files and commit messages; reply in Spanish. Explain the cause of reported failures before fixing them. Explanation-only requests do not authorize edits.

Before delivery, check the diff against the request, add relevant regression coverage, run applicable checks and report limitations. Keep both skill copies synchronized.
