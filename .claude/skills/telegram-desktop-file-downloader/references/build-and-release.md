# Build and release

Use `py build.py` on supported Windows x64 CPython. Read the minimum version and dependency constraints from the actual builder and requirements files; the CI interpreter is not an additional local requirement. PyInstaller does not cross-compile Windows executables on Linux.

- Use the selected Python with isolated uv dependencies. Reuse uv on PATH or the verified official bootstrap in TEMP. Keep tool caches, work/spec files and staging under system TEMP; no project venv, persistent AppData build tools, global pip installation or global PATH edits. Preserve reusable caches and clean unique scratch workspaces. Runtime settings are unrelated to build caches.
- Resolve compatible package versions through uv. Do not introduce version pins, Python upper bounds, wheel-only policies or arbitrary build ceilings without explicit approval. Report size and memory as diagnostics only; never reject a functional build because of either metric.
- Keep the lightweight Qt Essentials/headless OpenCV dependency choices unless the requested feature needs something else. Inspect PyInstaller output in both root and package-local layouts. Follow native PE imports, including delay imports, before pruning. Remove only genuinely optional files; duplicate DLLs require byte identity and confirmation that other consumers do not need the removed copy. Retain files if analysis is inconclusive. Keep licenses intact.
- Run the frozen smoke test **after** pruning. Distinguish private bytes from resident working set and disk bytes; file count alone is not a size metric. Compare real inventories and measurements before claiming improvements. Keep diagnostics outside the distributed ZIP.
- Preserve the previous release archive until the new archive is validated. Keep atomic publication on the destination volume; TEMP may be on another drive. Never overwrite an extracted portable installation or its data. AppVeyor uses CMD because native uv stderr progress is not a failure; rely on exit codes. Read CI and artifact paths from their configuration.

## Documentation

Preserve useful build docstrings, README structure, badges, credits, legal text and exact existing URLs. Adapt only affected sections. Build instructions should remain concise: prerequisites, commands and output. Do not duplicate implementation details in README. Changelog entries describe user-facing changes, not internal build work or agent activity. The maintainer decides version bumps and releases; keep historical entries and actual version metadata consistent. No remote publication without authorization.
