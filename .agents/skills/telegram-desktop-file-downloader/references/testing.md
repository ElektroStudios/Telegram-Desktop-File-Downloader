# Testing and verification

Use `Tests/test_application.py` and its existing unittest fixtures. From the root, run `python -B -m unittest discover -s Tests -v` with the appropriate isolated interpreter. See README for the uv invocation. `py build.py` runs the suite and frozen smoke test on Windows.

Add a targeted regression for each behavioral fix. Test actual contracts, including failure paths, resource cleanup and platform-dependent branches. Use temporary files, synthetic captures and controlled clocks; avoid real user settings, Telegram chats and mouse input in unit tests. Do not weaken assertions, disable analyzer rules or add unrelated runtime restrictions to make a test pass. Use justified floating-point tolerances and restore modified global state.

Prioritize the following when affected: sparse notification tracking and ambiguous completion; focus loss and cancellation; saved-setting round trips and no-op writes; zoom anchoring and image-edge selection; uv bootstrap/checksum/cleanup; native dependency retention and failed archive publication. Inspect existing cases instead of duplicating them.

Preserve the fixed-name, exclusively created smoke report. Arbitrary output-path arguments and overwriting existing files (including hard links) are intentionally unsupported. Smoke uses isolated settings; the builder collects diagnostics even on failure. Native Windows tests and the freshly frozen executable are distinct from mocks or offscreen tests.

Report actual commands, platform, exit codes, passed/failed/skipped counts and checks not run. Do not claim native behavior from Linux or a successful GUI check from a static inspection. For docs-only edits, inspect Markdown references, diff and archive integrity; application execution is unnecessary.
