---
name: project-name
description: Develop, review, debug, refactor, test, document, initialize, or release a software repository created from this template. Use for general software engineering, especially VB.NET and .NET desktop applications and libraries, while adapting to the actual language, frameworks, tooling, and repository conventions.
---

# General Project Workflow

## Scope and activation

Use this skill for software development and maintenance in the repository containing it. The directory and skill name `project-name` are a stable template identifier, not the application name; discover the real name from the repository and project metadata. VB.NET is the preferred language for new .NET code when the user has not selected another language. Existing projects retain their actual language and architecture. Never assume a project is a Roslyn analyzer, a DevCase library, a WinForms application, or a .NET Framework project just because this template is present.

This skill is provider-neutral and does not require a particular assistant, shell, sandbox path, upload API or installed plugin. Use the capabilities actually available. Explicit user constraints and applicable repository-specific instructions override these defaults. If a more specialized skill applies, use it for the specialized task without loading duplicate provider-specific copies of the same skill.

## Reference documents

Read the following references as applicable, resolving paths relative to this SKILL.md:

- [project-discovery.md](references/project-discovery.md): repository inventory, initialization, naming, frameworks, build configuration and template placeholders. Read before every implementation task.
- [coding-standards.md](references/coding-standards.md): mandatory general engineering, VB.NET, XML documentation, .NET compatibility, WinForms, interop, scripts, console tools and known language pitfalls. Read before writing or modifying any code, tests, scripts or UI.
- [testing-and-verification.md](references/testing-and-verification.md): regression coverage, test integration, builds, platform limitations and truthful results. Read before implementing or verifying changes.
- [documentation-and-release.md](references/documentation-and-release.md): README, changelog, versioning, CI, packaging and release preparation. Read when changing public behavior, docs, versions or pipelines.
- [delivery-and-git.md](references/delivery-and-git.md): working-tree safety, file delivery, change summaries and commit text. Read before editing and before delivery.

For substantial changes and new projects, read all five references. Generalist means project-independent, not a relaxation of the owner's standing engineering conventions. Apply the relevant sections of coding-standards.md to each task; ignore only rules genuinely inapplicable to the actual language, platform or contract. If an applicable reference is unavailable, state the limitation; do not claim compliance with unread instructions.

## Mandatory principles

1. Inspect the supplied source and actual project configuration before proposing or implementing a change. Treat the local working tree or supplied archive as authoritative unless the user requests otherwise.
2. Respect the requested scope. Answer questions directly; do not edit files merely because the user asks for an explanation. For implementation tasks, carry through the necessary source, test, project and documentation changes instead of merely proposing them.
3. Preserve existing behavior, public contracts, project layout, user modifications and unrelated formatting. No unrequested redesign, dependency migration, version bump or broad cleanup.
4. Verify material claims about language, compiler, framework, platform and dependency APIs against the actual target or authoritative documentation. Do not copy modern APIs into older frameworks without verifying compatibility.
5. Enforce the applicable conventions in coding-standards.md, including the detailed formatting, XML documentation, compatibility, UI and automation rules. Prefer deterministic, maintainable, fail-fast code with explicit contracts, resource ownership and appropriate concurrency. Do not hide defects with silent returns, empty exception handlers or analyzer suppressions.
6. Use English for identifiers, code comments, XML documentation, UI strings, exceptions, repository documentation and commit messages, unless the project or user explicitly requires another language. Explain findings and delivery in Spanish by default.
7. Use the existing test project and framework; add meaningful regression cases. For a new VB.NET/.NET test project, prefer xUnit v3 where compatible with the target and toolchain. Never fabricate results or weaken tests to hide defects.
8. Aim for zero build errors and warnings on affected targets. Compare against the actual baseline; do not repair unrelated warnings or change analyzer severity just to obtain a clean result.
9. Respect static-only, review-only, platform and dependency restrictions. Check available tools before using them. Never claim a build, test, GUI check or deployment was performed if it was not.
10. Never commit, push, publish, tag, reset, clean, overwrite unrelated files, change secrets or synchronize destructively without explicit authorization.

## Workflow

1. Identify the task type (question, review, fix, feature, new project, documentation or release) and the scope. Inspect repository instructions, configuration, source, tests and relevant history/diff if available.
2. Establish the language, frameworks, architecture and platform constraints. Identify related code, call sites, subclasses, tests and user-visible behavior affected. For a new repository, distinguish real values from template placeholders.
3. Implement the smallest coherent change that meets the contract. Reuse shared abstractions only where justified; keep target-specific behavior behind appropriate boundaries. Update project inclusions, resources and dependencies when actually needed.
4. Add or update tests, including negative cases and regressions where relevant. Check documentation and release implications; avoid making an unrequested release.
5. Verify the diff, changed paths, encoding, references, applicable builds and tests. Follow the actual environment and requested verification level.
6. Deliver in the requested format. Include actual changes, verification results and remaining limitations; provide an English commit title and body for implemented change sets unless the user requests a different output.

## Definition of Done

- [ ] Scope and real repository configuration identified; no template assumptions used as facts.
- [ ] Existing functionality and user changes preserved; public/API/format changes are intentional and disclosed.
- [ ] Changed code respects language, target, architecture, project conventions and security requirements; applicable standing coding, XML documentation, UI, interop and automation rules are checked, and justified exceptions are disclosed.
- [ ] Project inclusions, dependencies and resources are correct; no accidental generated files, secrets or unrelated edits.
- [ ] Relevant positive, negative and regression tests added or updated, or their omission justified.
- [ ] Applicable builds, tests and static checks performed where permitted; real outcomes and blocked checks distinguished.
- [ ] README, changelog, version metadata and CI agree where the task affects them; no invented claims or unnecessary release.
- [ ] Final diff or ZIP validated; correct relative paths, requested content, and no unauthorized Git actions.
