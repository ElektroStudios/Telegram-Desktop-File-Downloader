# Testing and verification

## 1. Test the actual contract

- Use the existing test project, runner, fixtures and conventions. For new .NET tests prefer xUnit v3 when compatible with the selected target and toolchain; do not migrate a working test suite or force xUnit on another language. If tests or source are missing, report the limitation; do not invent missing production behavior.
- Mirror production namespaces and directory organization. Respect VB `RootNamespace` and test assembly visibility. Do not duplicate existing fixtures, helpers or test classes. Add explicit project inclusions for legacy projects where necessary.
- Write independent tests against expected behavior, not merely the implementation. Include normal cases, exact boundaries, invalid arguments and exception types/parameter names, null/empty values where meaningful, state transitions, culture, ordering, resource cleanup, cancellation, concurrency and relevant platform differences. Prioritize regression tests for every fixed defect; reproduce the failure before the fix when practical.
- Test public contracts first. Use existing supported access mechanisms for nonpublic functionality only when necessary. Use parameterized tests for genuine input variations. Avoid trivial coverage inflation, nondeterministic sleeps, test-order dependence and overly broad mocks. With xUnit v3, verify actual assertion overloads; use explicitly typed `IEnumerable(Of T)` comparisons when necessary to avoid ambiguous array overloads.
- Isolate tests with temporary files, deterministic seeds, independent state and explicit cleanup. Never use the user's personal files, production credentials or network services as ordinary test fixtures. Restore modified global state and prevent parallel interference. For GUI and native tests, respect STA, message pumping, architecture and platform requirements. Compare native behavior with standard controls when the contract requires parity.
- Do not delete, skip or relax a failing assertion just to pass. Diagnose the implementation or demonstrate why the expectation is wrong. Use the runner's supported skip mechanism for genuinely unavailable prerequisites, with a reason; never silently return from an unexecuted test and count it as passed. Distinguish tests from opt-in diagnostics and integration tests.

## 2. Establish the verification environment

- Respect static-only and review-only requests. If execution is forbidden, do not build, restore, run or install. Static verification still includes inspecting signatures, paths, references, project files, tests, and the diff.
- Detect actual tools (`dotnet --info`, available MSBuild, language interpreter, compiler and test runner as relevant). On Windows, use installed Visual Studio tooling or `vswhere` when needed. On Linux/macOS, check SDK and platform support; never assume a fixed installation path, installed package, network access or Windows GUI support.
- Determine target SDKs, reference assemblies, dependencies and build commands from the project and CI. Legacy .NET Framework desktop projects may require Windows MSBuild or reference assemblies; modern SDK builds do not prove compatibility with net48. Use existing packages and restore policy. Do not install SDKs, update packages, modify the system or run a release build pipeline without authorization where that would exceed scope.
- Build the real affected projects/configurations when permitted; do not treat stub compilation, separate snippets or another framework as full project verification. A compile probe may verify a narrowly scoped claim; document precisely what it proves. Check official documentation for target API or ABI claims that cannot be tested directly.

## 3. Run and record

Typical commands for SDK-style .NET projects, **after** resolving actual paths and confirming compatibility:

```text
dotnet build "<actual-solution-or-project>" -c Release
dotnet test "<actual-test-project>" -c Release --no-build
```

Use `--no-build` only after a successful build of that exact test project and configuration. If xUnit v3 uses Microsoft Testing Platform or another runner, use the actual supported invocation. For legacy projects, use the appropriate installed MSBuild/runner instead. For other languages, follow their project-defined commands.

- Capture the real exit status immediately (PowerShell `$LASTEXITCODE`, POSIX `$?`, CMD `%ERRORLEVEL%` in a suitable context) and retain enough output to diagnose failures. Do not pipe into filters that hide errors or successful-looking partial output. Never use stale binaries after a failed build.
- Run focused tests first, then the relevant suite and broader regression coverage when feasible. Verify every affected target and platform where supported. Compare warnings and errors with the actual baseline; aim for no new diagnostics and zero warnings where achievable within scope.
- Inspect the final diff, resource inclusion, encoding, API compatibility, and relevant tests even when builds run. Check documentation links, CI paths, YAML syntax, and package inventory if changed.
- Report separately: static checks; compiled projects and targets; executed test counts (passed, failed, skipped); tests added but not executed; GUI, installer, native or platform checks not run. Provide concrete manual verification steps for blocked runtime checks. Never claim that an unexecuted test passed or that a successful build proves GUI behavior.
