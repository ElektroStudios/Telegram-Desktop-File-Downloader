"""Build a portable, windowed Windows x64 distribution with PyInstaller.

Run: py build.py (Python 3.11 or later, Windows x64)
Only the build process installs dependencies; the application never does.
"""
from __future__ import annotations

import argparse
import importlib.metadata
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import sysconfig
import tempfile
import venv
import zipfile

ROOT = Path(__file__).resolve().parent
SOURCE = ROOT / "Source"
sys.path.insert(0, str(SOURCE))
from app_info import APP_NAME, APP_VERSION, COMPANY_NAME, EXECUTABLE_NAME, SMOKE_REPORT_FILENAME, version_text

VENV = ROOT / ".venv-build"
DIST = ROOT / "dist"
BUILD = ROOT / "build"
EXE_STEM = Path(EXECUTABLE_NAME).stem

# Explicitly exclude optional frameworks and Qt bindings not used by this
# QWidget-only application, even if a reused build environment contains them.
EXCLUDED_MODULES = (
    "tkinter", "PyQt5", "PyQt6", "PySide2", "matplotlib", "scipy", "pandas",
    "sklearn", "tensorflow", "keras", "torch", "onnxruntime", "onnx", "numba",
    "IPython", "pytest", "_pytest", "PIL.ImageQt", "PIL.ImageTk",
    *(f"PySide6.{name}" for name in (
        "QtCharts", "QtDataVisualization", "QtGraphs", "QtQml", "QtQuick",
        "QtQuickWidgets", "QtQuick3D", "QtWebEngineCore", "QtWebEngineWidgets",
        "QtWebEngineQuick", "QtWebChannel", "QtMultimedia", "QtMultimediaWidgets",
        "QtPdf", "QtPdfWidgets", "Qt3DCore", "Qt3DRender", "QtSql", "QtDesigner",
        "QtBluetooth", "QtLocation", "QtPositioning", "QtOpenGL", "QtOpenGLWidgets",
        "QtNetwork", "QtTest", "QtHelp", "QtRemoteObjects", "QtSerialPort",
    )),
)
# A generous regression ceiling, not a measured size or RAM claim. Adjust only
# after inspecting the generated inventory and documenting the reason.
MAX_BUNDLE_BYTES = 300 * 1024**2
# Private-memory ceiling for the defined synthetic GUI workload, not a limit
# on normal operation. Set either ceiling to 0 to disable that build check.
MAX_SMOKE_PRIVATE_BYTES = 512 * 1024**2


def optional_native_file(path: Path) -> bool:
    """Match only native components for features this application never uses."""
    parts = tuple(part.lower() for part in path.parts)
    name = path.name.lower()
    if "pyside6" in parts and "plugins" in parts:
        return (name == "qtvirtualkeyboardplugin.dll" or
                ("platforminputcontexts" in parts and "virtualkeyboard" in name) or
                ("imageformats" in parts and name == "qpdf.dll") or
                ("qmltooling" in parts and name.endswith(".dll")))
    if name.endswith(".dll") and name.startswith((
        "qt6qml", "qt6quick", "qt6virtualkeyboard", "qt6pdf", "qt6charts",
        "qt6datavisualization", "qt6graphs", "qt6webengine", "qt6multimedia",
    )):
        return True
    # OpenCV dynamically loads this optional backend for video I/O, which is
    # not used by template matching, PNG encoding or decoding.
    return "cv2" in parts and name.startswith("opencv_videoio_ffmpeg") and name.endswith(".dll")


def native_imports(path: Path) -> set[str]:
    """Inspect normal and delay-load PE imports; fail closed on invalid binaries."""
    import pefile  # Windows PyInstaller dependency; build time only.

    pe = pefile.PE(str(path), fast_load=True)
    try:
        pe.parse_data_directories(directories=[
            pefile.DIRECTORY_ENTRY["IMAGE_DIRECTORY_ENTRY_IMPORT"],
            pefile.DIRECTORY_ENTRY["IMAGE_DIRECTORY_ENTRY_DELAY_IMPORT"],
        ])
        return {entry.dll.decode("ascii").lower()
                for attr in ("DIRECTORY_ENTRY_IMPORT", "DIRECTORY_ENTRY_DELAY_IMPORT")
                for entry in getattr(pe, attr, ())}
    finally:
        pe.close()


def prune_optional_native_files(bundle: Path) -> dict:
    """Remove only known optional binaries not needed by any retained PE file."""
    binaries = [path for path in bundle.rglob("*") if path.is_file()
                and path.suffix.lower() in (".dll", ".pyd", ".exe")]
    candidates = {path for path in binaries if optional_native_file(path.relative_to(bundle))}
    if not candidates:
        return {"removed": [], "retained": [], "bytes_saved": 0}
    by_name = {}
    for path in candidates:
        by_name.setdefault(path.name.lower(), set()).add(path)
    required = set()
    pending = list(set(binaries) - candidates)
    while pending:
        for name in native_imports(pending.pop()):
            for dependency in by_name.get(name, ()):
                if dependency not in required:
                    required.add(dependency)
                    pending.append(dependency)
    removed = []
    saved = 0
    for path in sorted(candidates - required):
        saved += path.stat().st_size
        removed.append(path.relative_to(bundle).as_posix())
        path.unlink()
    result = {"removed": removed, "retained": [p.relative_to(bundle).as_posix() for p in sorted(required)],
              "bytes_saved": saved}
    print(f"Optional native files removed: {len(removed)} ({saved / 1024**2:.2f} MiB).", flush=True)
    if required:
        print("Kept optional candidates referenced by retained binaries: " + ", ".join(result["retained"]))
    return result


def bundle_inventory(bundle: Path) -> dict:
    """Measure the actual staged distribution, not installed wheel sizes."""
    files = [(path.relative_to(bundle).as_posix(), path.stat().st_size)
             for path in bundle.rglob("*") if path.is_file()]
    groups = {}
    for name, size in files:
        parts = name.split("/")
        group = "/".join(parts[:2]) if parts[0] == "_internal" and len(parts) > 2 else parts[0]
        groups[group] = groups.get(group, 0) + size
    total = sum(size for _, size in files)
    return {"bytes": total, "file_count": len(files),
            "groups": dict(sorted(groups.items(), key=lambda item: -item[1])),
            "largest_files": [{"path": name, "bytes": size} for name, size in sorted(files, key=lambda item: -item[1])[:30]]}


def version_resource() -> str:
    """Produce PyInstaller's Windows version resource from the source version."""
    if len(APP_VERSION) != 4 or any(type(n) is not int or not 0 <= n <= 65535 for n in APP_VERSION):
        raise ValueError("APP_VERSION must contain four integers from 0 to 65535.")
    strings = {
        "CompanyName": COMPANY_NAME,
        "FileDescription": APP_NAME,
        "FileVersion": version_text(APP_VERSION),
        "InternalName": EXE_STEM,
        "OriginalFilename": EXECUTABLE_NAME,
        "ProductName": APP_NAME,
        "ProductVersion": version_text(APP_VERSION),
        "LegalCopyright": f"Copyright {COMPANY_NAME}",
    }
    entries = ",\n            ".join(f"StringStruct({key!r}, {value!r})" for key, value in strings.items())
    return f'''VSVersionInfo(
    ffi=FixedFileInfo(filevers={APP_VERSION!r}, prodvers={APP_VERSION!r},
        mask=0x3f, flags=0x0, OS=0x40004, fileType=0x1, subtype=0x0, date=(0, 0)),
    kids=[StringFileInfo([StringTable('040904b0', [
            {entries}
    ])]), VarFileInfo([VarStruct('Translation', [1033, 1200])])]
)
'''


def run(*args: str | Path, timeout: int | None = None) -> None:
    print("\n> " + subprocess.list2cmdline([str(arg) for arg in args]), flush=True)
    subprocess.run([str(arg) for arg in args], cwd=ROOT, check=True, timeout=timeout)


def collect_notices(destination: Path) -> None:
    """Copy available upstream license/notice files without modifying DLLs."""
    notices = destination / "ThirdPartyLicenses"
    notices.mkdir(exist_ok=True)
    package_names = ("PySide6-Essentials", "shiboken6", "numpy", "opencv-python-headless", "Pillow", "PyInstaller")
    versions = []
    for name in package_names:
        distribution = importlib.metadata.distribution(name)
        versions.append(f"{name}=={distribution.version}")
        for item in distribution.files or ():
            parts = item.parts
            filename = item.name.lower()
            if not (filename.startswith(("license", "licence", "copying", "notice", "third-party", "third_party")) or any(part.lower() == "licenses" for part in parts[:-1])):
                continue
            if item.suffix.lower() in (".dll", ".pyd", ".pyc", ".so", ".exe") or any(part == ".." for part in parts) or item.is_absolute():
                continue
            source = Path(distribution.locate_file(item))
            if source.is_file():
                target = notices / name / Path(*parts)
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(source, target)
    python_license = Path(sys.base_prefix) / "LICENSE.txt"
    if python_license.is_file():
        shutil.copyfile(python_license, notices / "Python-LICENSE.txt")
    (notices / "versions.txt").write_text(f"Python {sys.version.split()[0]}\n" + "\n".join(versions) + "\n", encoding="utf-8")
    shutil.copyfile(ROOT / "LICENSE", destination / "LICENSE.txt")
    shutil.copyfile(ROOT / "Docs" / "THIRD_PARTY_NOTICES.md", destination / "THIRD_PARTY_NOTICES.md")


def run_frozen_smoke_test(executable: Path) -> dict:
    """Collect the fixed-name report from the fresh bundle before packaging."""
    source_report = executable.parent / SMOKE_REPORT_FILENAME
    smoke_report = BUILD / SMOKE_REPORT_FILENAME
    smoke_report.unlink(missing_ok=True)
    if source_report.exists() or source_report.is_symlink():
        raise FileExistsError(source_report)
    try:
        try:
            run(executable, "--smoke-test", timeout=90)
        finally:
            # Keep diagnostics on failure as well. Move the report outside the
            # bundle so the distribution never contains build diagnostics.
            if source_report.is_file():
                os.replace(source_report, smoke_report)
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
        if smoke_report.is_file():
            print(smoke_report.read_text(encoding="utf-8"), flush=True)
        raise
    return json.loads(smoke_report.read_text(encoding="utf-8"))


def build() -> Path:
    """Run tests, freeze, validate startup and package only distributable files."""
    BUILD.mkdir(exist_ok=True)
    DIST.mkdir(exist_ok=True)
    resource = BUILD / "version-resource.txt"
    resource.write_text(version_resource(), encoding="utf-8")
    run(sys.executable, "-m", "unittest", "discover", "-s", "Tests", "-v")
    icon = SOURCE / "Assets" / "App.ico"
    archive = DIST / f"Telegram-Desktop-File-Downloader-{version_text(APP_VERSION, short=True)}-win-x64.zip"
    # Freeze in a fresh staging directory. Never let PyInstaller replace a
    # previously extracted portable application or any settings/downloads in it.
    with tempfile.TemporaryDirectory(prefix="freeze-", dir=BUILD) as temporary:
        staging = Path(temporary)
        run(sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", "--onedir", "--windowed", "--noupx",
            "--name", EXE_STEM, "--distpath", staging, "--workpath", BUILD / "pyinstaller", "--specpath", BUILD,
            "--icon", icon, "--add-data", f"{icon}:Assets", "--version-file", resource,
            *(arg for module in EXCLUDED_MODULES for arg in ("--exclude-module", module)),
            SOURCE / "telegram_desktop_file_downloader.py")
        bundle = staging / EXE_STEM
        executable = bundle / EXECUTABLE_NAME
        if not executable.is_file():
            raise FileNotFoundError(executable)
        from app_info import read_windows_file_version
        if read_windows_file_version(executable) != APP_VERSION:
            raise RuntimeError("The executable's embedded version does not match APP_VERSION.")
        # Prune only explicit optional components, keeping native dependencies.
        pruning = prune_optional_native_files(bundle)
        # Test AFTER pruning. The native Windows platform plugin is exercised
        # without Telegram, real downloads or the user's portable settings.
        runtime = run_frozen_smoke_test(executable)
        collect_notices(bundle)
        inventory = bundle_inventory(bundle)
        report = {"inventory": inventory, "pruning": pruning, "runtime": runtime}
        report_path = BUILD / "distribution-report.json"
        report_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        print(f"Distribution: {inventory['bytes'] / 1024**2:.2f} MiB ({inventory['file_count']:,} files).")
        for sample, metrics in runtime["memory"].items():
            print(f"{sample}: working set {metrics['working_set_bytes'] / 1024**2:.2f} MiB; "
                  f"private bytes {metrics['private_bytes'] / 1024**2:.2f} MiB.")
        print(f"Detailed distribution and memory report: {report_path}")
        if MAX_BUNDLE_BYTES and inventory["bytes"] > MAX_BUNDLE_BYTES:
            raise RuntimeError("Distribution exceeds the configured size ceiling; inspect the inventory before publishing.")
        if MAX_SMOKE_PRIVATE_BYTES and max(sample["private_bytes"] for sample in runtime["memory"].values()) > MAX_SMOKE_PRIVATE_BYTES:
            raise RuntimeError("Smoke-test private memory exceeds the configured ceiling; inspect the memory report.")
        candidate = staging / archive.name
        with zipfile.ZipFile(candidate, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as output:
            for path in sorted(bundle.rglob("*")):
                if path.is_file():
                    output.write(path, path.relative_to(bundle))
        with zipfile.ZipFile(candidate) as output:
            if output.testzip() is not None or EXECUTABLE_NAME not in output.namelist():
                raise RuntimeError("The generated archive failed validation.")
        os.replace(candidate, archive)
    print(f"\nBuild completed: {archive}", flush=True)
    return archive


def build_target_error(os_name: str, platform: str, implementation: str,
                       version: tuple[int, int]) -> str | None:
    """Validate the platform and minimum Python version, without an upper bound."""
    if os_name != "nt" or platform != "win-amd64":
        return "Building requires Windows x64 and a 64-bit x86-64 Python installation."
    if implementation != "cpython":
        return "Building requires the official Python distribution from python.org (CPython)."
    if version < (3, 11):
        return "Python 3.11 or later (64-bit) is required."
    return None


def ensure_build_environment() -> Path:
    """Reuse a compatible environment; recreate only a recognized stale build venv."""
    python = VENV / "Scripts" / "python.exe"
    config = VENV / "pyvenv.cfg"
    expected = [sys.implementation.name, sysconfig.get_platform(), list(sys.version_info[:2])]
    if python.is_file():
        if not config.is_file():
            raise RuntimeError(f"Not a recognized Python virtual environment: {VENV}")
        try:
            actual = json.loads(subprocess.check_output(
                [str(python), "-c", "import json, sys, sysconfig; print(json.dumps("
                 "[sys.implementation.name, sysconfig.get_platform(), list(sys.version_info[:2])]))"],
                text=True, timeout=30))
        except (OSError, subprocess.SubprocessError, ValueError) as error:
            print(f"Existing build environment is unusable: {error}", flush=True)
        else:
            if actual == expected:
                return python
    if config.is_file():
        print("Recreating the incompatible or incomplete build environment.", flush=True)
        venv.EnvBuilder(with_pip=True, clear=True).create(VENV)
    else:
        if VENV.exists() and any(VENV.iterdir()):
            raise RuntimeError(f"Refusing to replace an unrecognized build directory: {VENV}")
        venv.EnvBuilder(with_pip=True).create(VENV)
    return python


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--_build-in-venv", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()

    error = build_target_error(os.name, sysconfig.get_platform(),
                               sys.implementation.name, sys.version_info[:2])
    if error is not None:
        parser.error(error)

    if args._build_in_venv:
        if Path(sys.prefix).resolve() != VENV.resolve():
            parser.error("Internal build stage must run inside .venv-build.")
        build()
    else:
        python = ensure_build_environment()
        # The pinned dependencies and binary-wheel availability determine whether
        # a newer Python release can actually build the application.
        try:
            run(python, "-m", "pip", "install", "--only-binary=:all:", "-r", ROOT / "requirements-build.txt")
        except subprocess.CalledProcessError:
            print("Dependency installation failed. Check the pip output above. "
                  "If a binary wheel is unavailable for this Python version, "
                  "use a compatible 64-bit Python release (3.11 or later).", file=sys.stderr)
            raise
        run(python, "-m", "pip", "check")
        run(python, Path(__file__).resolve(), "--_build-in-venv")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
