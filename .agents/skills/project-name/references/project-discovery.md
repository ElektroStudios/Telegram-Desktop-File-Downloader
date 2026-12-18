# Project discovery and template initialization

## 1. Discover the actual project

- Locate the repository root and read applicable `AGENTS.md`, language-specific instructions, `.editorconfig`, project configuration and specialized skills. Respect their scope and explicit user constraints. Do not modify instruction files as a side effect of a coding task.
- Inspect `Source/` first if it exists. In the template it may contain only `.gitkeep`; this is not evidence that a solution, application or test project already exists. Other repositories may use `src/`, `tests/`, or another layout. Preserve the real structure.
- Detect languages and project types from files rather than the repository title: `.vbproj`, `.csproj`, `.fsproj`, `.sln`/`.slnx`, `pyproject.toml`, `package.json`, CMake and other manifests. Identify entry points, libraries, targets, RIDs, build configurations, dependencies, test frameworks, resource files, packaging and supported OS/architecture.
- For .NET, read project files, `Directory.Build.props`/`.targets`, `Directory.Packages.props`, `global.json`, `NuGet.config` and relevant build scripts when present. Resolve `TargetFramework`/`TargetFrameworks` or legacy `TargetFrameworkVersion`, project references, `RootNamespace`, `AssemblyName`, language version, nullable/Option statements, generated metadata and platform settings. Do not assume .NET Framework 4.8 or the newest SDK is required.
- Old-style VB/C# projects commonly require explicit `Compile Include` and resource entries. SDK-style projects usually include source files automatically; avoid duplicate entries. Check the actual item configuration, exclusions, linked files and build actions. Confirm manifests, resources, designer partial classes and app configuration are included as required.
- Read existing tests, README, `Docs/CHANGELOG.md`, CI files and recent relevant changes before implementing. Establish the baseline and distinguish inherited defects from new changes. If Git is available, follow [delivery-and-git.md](delivery-and-git.md).

## 2. Template-specific inventory

The supplied repository template contains these starter paths. They are conventions, not mandatory paths for all derived projects:

| Path | Purpose |
|---|---|
| `Source/` | Source, solution and projects; initially empty apart from `.gitkeep`. |
| `Docs/CHANGELOG.md` | Release history template. |
| `Images/` | Documentation images and DevCase banner. |
| `README.md` | Project description, badges, user documentation and support sections. |
| `.editorconfig` | Root configuration; four-space indentation for VB files. |
| `.gitattributes`, `.gitignore` | Repository line endings, file handling and ignore rules. |
| `.sonarcloud.properties` | Sonar exclusions template. |
| `.github/workflows/build.yml` | Windows .NET build and SonarQube Cloud workflow template. |
| `appveyor.yml` | Windows .NET build and artifact template. |
| `LICENSE`, `CONTRIBUTING.md`, `SECURITY.md`, `CODE_OF_CONDUCT.md` | Repository policies and attribution. |
| `.github/ISSUE_TEMPLATE/`, `.github/PULL_REQUEST_TEMPLATE.md`, `.github/FUNDING.yml` | GitHub community templates. |
| `.agents/skills/project-name/` | This generic skill; stable identifier across repositories. |

Do not create all these files in an established repo merely because they exist in the template. Do not impose .NET CI, Windows requirements, a GUI, tests or a license on an unrelated project without determining what is appropriate.

## 3. Initializing a new repository (only when requested)

- Establish the actual repository slug, application/product display name, solution name and extension, assembly name, namespace, language, target frameworks, license, author/organization and platform requirements. These values may differ; do not derive all of them by blindly replacing hyphens. Use actual supplied information and metadata. For unresolved values, retain explicitly marked placeholders and report them rather than inventing facts or credentials.
- Replace project-specific placeholders consistently where appropriate. In this template examples include `PROJECT_NAME`, `PROJECT_NAME_WITHOUT_DASHES`, `REPOSITORY NAME`, `PROJECT DESCRIPTION`, `INTRODUCTION TEXT`, `MOTIVATION TEXT`, `FEATURES TEXT`, `LIMITATIONS TEXT`, `REAL QUESTION TEXT`, and example video IDs, image references, or sample release entries. Do not treat example release history or requirements as real. Do not replace tokens that are intended to remain in template code, documentation examples or CI expressions.
- Validate actual solution paths in `appveyor.yml` (`APP_DIR_NAME`, `SOLUTION_EXT`) and `.github/workflows/build.yml` (`SOLUTION_NAME`, `SOLUTION_EXT`, `SONAR_PROJECT_KEY`, `SONAR_ORGANIZATION`). The template currently suggests `.slnx`; use `.sln` if that is what exists. Choose the supported build tool, runner, SDK/workload and packaging commands for the real project.
- For new .NET projects, prefer VB.NET when no language is specified, and choose a target supported by the requirements. Use .NET Framework 4.8 when required by compatibility; use a modern target when requested or justified. Do not change existing targets by default. Keep `Option Strict On`, `Option Explicit On`, `Option Infer Off` for new VB code.
- Set up a minimal coherent solution and appropriate tests only when the task calls for them. Do not invent a project just to satisfy a review of incomplete material.
- Check links, project references, CI paths, README badges, release artifacts and placeholders. Preserve existing ownership, funding, legal text and license unless expressly authorized to change them. A public release, GitHub repository creation, external service configuration or publishing requires authorization; local preparation does not imply it.
