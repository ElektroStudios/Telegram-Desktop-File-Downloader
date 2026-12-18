# Delivery, working-tree safety and final report

## 1. Git and source-of-truth rules

- When Git is available, inspect `git status --short`, applicable diffs and tracked/untracked inventory before changing files. Preserve user modifications, including unrelated changes in the same file. Do not assume a clean working tree.
- Work on the local repository or supplied archive. Remote contents may be read-only context but must not overwrite the supplied version. Report unresolved differences. Do not automatically pull, rebase, merge, checkout over edits, reset, clean, stage, commit, push, create tags or publish releases. Explicit authorization is required for repository mutations beyond the requested local edits.
- Do not change branches, remotes, submodules, permissions, credentials, hooks, global Git settings or ignore rules without a task-specific reason and authorization. Do not alter legal notices or add AI attribution lines unless requested or required by applicable policy.
- Preserve original folder names, namespace organization, encoding, line endings and unrelated formatting. Do not remove or move existing files unless the task calls for it. Disclose every intentional removal, rename or migration.

## 2. Deliver the requested output

- For a local coding agent, edit the actual working tree and summarize the resulting changes. Do not create a redundant archive unless requested. For a question or review without edits, return findings, evidence and recommended changes, not unsolicited modifications.
- For archive-based implementation, follow the requested delivery mode (changed files only, complete project, patch or another format). If unspecified, prefer a ZIP of only complete new/modified source and project files with their exact original relative paths; a request for a complete project or cumulative delivery takes precedence. State the chosen scope. Do not invent alternative roots or omit required modified project files. Deletions cannot be applied by extracting a ZIP: list deleted/renamed paths explicitly.
- For full-source delivery, use tracked and non-ignored untracked project files (`git ls-files -c -o --exclude-standard -z` when available), excluding deleted paths, `.git/`, generated caches, `bin/`, `obj/`, credentials, machine-specific configuration and private notes unless explicitly necessary and safe. Do not include an unrelated existing user modification in a changed-files-only package just because Git lists it; compare with the supplied starting state. Without Git, compare against the original archive inventory.
- Validate every archive member: use relative paths, reject traversal and accidental duplicate/case-colliding paths, verify file contents and archive integrity. Use the host's supported file/artifact delivery mechanism, not a provider-specific upload API. Never fabricate a download link or claim a package exists without checking it.

## 3. Final response and commit message

- Reply in Spanish by default. Clearly state the scope, principal defects/changes and reasons, compatibility impact, test coverage, actual verification results, limitations and any decisions made without explicit guidance. For a review, group important findings by severity with concrete file/member locations and consequences. Do not claim a quantitative improvement without evidence.
- For implemented change sets, provide an English commit title and body unless the user asks for only files/code or a different format. Keep the title imperative and preferably within 72 characters; explain user-visible changes, significant fixes, tests and docs in the body. Do not add attribution trailers. Example:

```text
Fix input validation and preserve existing behavior

- Validate invalid inputs before changing application state.
- Preserve existing behavior for supported inputs.
- Add regression tests for the corrected edge cases.
```

Only include bullets supported by the actual changes. The user performs the commit unless explicitly delegating it. If work could not be completed, distinguish completed parts from remaining tasks and never describe speculative results as verified.
