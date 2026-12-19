"""Build a portable, windowed Windows x64 distribution with PyInstaller.

Run: py build.py (Python 3.11 or later, Windows x64)
Downloads and verifies uv automatically if it is not already available.
Builds a reduced OpenCV wheel from the compatible upstream release and caches it in TEMP.
Use --official-opencv to build with the ordinary PyPI wheel instead.
Only the build process installs dependencies; the application never does.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import sysconfig
import tempfile
import urllib.request
import zipfile

ROOT = Path(__file__).resolve().parent
SOURCE = ROOT / "Source"
# Avoid generating bytecode caches in the source checkout.
if __name__ == "__main__":
    sys.dont_write_bytecode = True
sys.path.insert(0, str(SOURCE))
from app_info import APP_NAME, APP_VERSION, COMPANY_NAME, EXECUTABLE_NAME, SMOKE_REPORT_FILENAME, version_text
import build_opencv

DIST = ROOT / "dist"
REPORTS = DIST / "reports"
EXE_STEM = Path(EXECUTABLE_NAME).stem

# Official Windows x64 uv release used only when uv is not already on PATH.
# Verify the archive before extracting any executable. Keep the tool in the
# system temporary directory, reusable until the temporary files are cleaned.
UV_VERSION = "0.10.0"
UV_ARCHIVE_URL = (f"https://github.com/astral-sh/uv/releases/download/{UV_VERSION}/"
                  "uv-x86_64-pc-windows-msvc.zip")
UV_ARCHIVE_SHA256 = "4037b444541f695cd2eb93188a9346de3e334af562381411deade0a31c7bf898"
UV_DOWNLOAD_TIMEOUT = 60  # Network operation timeout in seconds.


# Explicitly exclude optional frameworks and Qt bindings not used by this
# QWidget-only application, even if a reused build environment contains them.
EXCLUDED_MODULES = (
    "tkinter", "PyQt5", "PyQt6", "PySide2", "matplotlib", "scipy", "pandas",
    "sklearn", "tensorflow", "keras", "torch", "onnxruntime", "onnx", "numba",
    "IPython", "pytest", "_pytest", "PIL.ImageQt", "PIL.ImageTk",
    # Screenshot capture and settings use Pillow RGB pixels and PNG only.
    "PIL.AvifImagePlugin", "PIL.WebPImagePlugin", "PIL.ImageCms", "PIL.ImageMath",
    "PIL._avif", "PIL._webp", "PIL._imagingcms", "PIL._imagingmath",
    *(f"PySide6.{name}" for name in (
        "QtCharts", "QtDataVisualization", "QtGraphs", "QtQml", "QtQuick",
        "QtQuickWidgets", "QtQuick3D", "QtWebEngineCore", "QtWebEngineWidgets",
        "QtWebEngineQuick", "QtWebChannel", "QtMultimedia", "QtMultimediaWidgets",
        "QtPdf", "QtPdfWidgets", "Qt3DCore", "Qt3DRender", "QtSql", "QtDesigner",
        "QtBluetooth", "QtLocation", "QtPositioning", "QtOpenGL", "QtOpenGLWidgets",
        "QtNetwork", "QtTest", "QtHelp", "QtRemoteObjects", "QtSerialPort",
    )),
)


def optional_native_file(path: Path) -> bool:
    """Match only native components for features this application never uses."""
    parts = tuple(part.lower() for part in path.parts)
    name = path.name.lower()
    if "pyside6" in parts and "plugins" in parts and name.endswith(".dll"):
        # The application uses one Windows platform, PNG previews (built into
        # QtGui), an ICO application icon, and QWidget styles. It never opens
        # arbitrary image files through Qt or uses the alternate platforms.
        if "imageformats" in parts:
            return name in {"qgif.dll", "qicns.dll", "qjpeg.dll", "qsvg.dll", "qtga.dll",
                            "qtiff.dll", "qwbmp.dll", "qwebp.dll", "qpdf.dll"}
        if "platforms" in parts:
            return name in {"qdirect2d.dll", "qminimal.dll", "qoffscreen.dll"}
        if "iconengines" in parts:
            return name == "qsvgicon.dll"
        if "generic" in parts:
            return name == "qtuiotouchplugin.dll"
        return (name == "qtvirtualkeyboardplugin.dll" or
                ("platforminputcontexts" in parts and "virtualkeyboard" in name) or
                "qmltooling" in parts)
    if "pil" in parts and name.endswith(".pyd"):
        return name.split(".", 1)[0] in {"_avif", "_webp", "_imagingcms", "_imagingmath"}
    if name in {"qt6network.dll", "qt6svg.dll"}:
        # May still be required by another retained Qt binary. The PE graph
        # below, not the absence of a Python import, makes the final decision.
        return True
    if "pyside6" in parts and name == "opengl32sw.dll":
        # QWidget/QPainter raster UI; no OpenGL widgets or Qt Quick scenes.
        return True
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


def optional_translation(path: Path) -> bool:
    """The UI is English-only and never installs a QTranslator."""
    parts = tuple(part.lower() for part in path.parts)
    return (len(parts) >= 3 and parts[-3:-1] == ("pyside6", "translations")
            and path.suffix.lower() == ".qm")


def identical_files(first: Path, second: Path) -> bool:
    if first.stat().st_size != second.stat().st_size:
        return False
    with first.open("rb") as a, second.open("rb") as b:
        return hashlib.file_digest(a, "sha256").digest() == hashlib.file_digest(b, "sha256").digest()


def duplicate_numpy_dlls(bundle: Path, retained: set[Path], imports: dict[Path, set[str]]) -> set[Path]:
    """Drop only byte-identical root copies not needed outside NumPy.

    Keep NumPy's wheel-relative DLL directory intact. The frozen recognition
    loader explicitly registers it before importing NumPy. If another retained
    binary imports a duplicate, keep the root copy for that consumer.
    """
    internal = bundle / "_internal"
    libs = internal / "numpy.libs"
    if not libs.is_dir():
        return set()
    root_by_name = {path.name.lower(): path for path in retained
                    if path.parent == internal and path.suffix.lower() == ".dll"}
    duplicates = set()
    for canonical in libs.iterdir():
        if canonical not in retained or canonical.suffix.lower() != ".dll":
            continue
        root = root_by_name.get(canonical.name.lower())
        if root is not None and identical_files(root, canonical):
            duplicates.add(root)
    # A surviving root DLL may itself import another duplicate. Iterate until
    # all non-NumPy consumers (including transitive ones) keep their root copy.
    while True:
        outside_imports = set()
        for path in retained - duplicates:
            relative = path.relative_to(internal) if path.is_relative_to(internal) else None
            if relative is not None and relative.parts[0].lower() in {"numpy", "numpy.libs"}:
                continue
            outside_imports.update(imports[path])
        needed = {path for path in duplicates if path.name.lower() in outside_imports}
        if not needed:
            return duplicates
        duplicates.difference_update(needed)


def prune_optional_native_files(bundle: Path) -> dict:
    """Audit native dependencies, remove explicit unused features and duplicates."""
    try:
        files = [path for path in bundle.rglob("*") if path.is_file()]
        binaries = {path for path in files if path.suffix.lower() in (".dll", ".pyd", ".exe")}
        candidates = {path for path in binaries if optional_native_file(path.relative_to(bundle))}
        translations = {path for path in files if optional_translation(path.relative_to(bundle))}
        by_name = {}
        for path in candidates:
            by_name.setdefault(path.name.lower(), set()).add(path)
        # Complete the analysis before deleting any file; fail closed on invalid PE.
        required = set()
        imports = {}
        pending = list(binaries - candidates)
        while pending:
            path = pending.pop()
            imports[path] = native_imports(path)
            for name in imports[path]:
                for dependency in by_name.get(name, ()):
                    if dependency not in required:
                        required.add(dependency)
                        pending.append(dependency)
        retained = (binaries - candidates) | required
        duplicates = duplicate_numpy_dlls(bundle, retained, imports)
    except Exception as exc:
        # Optional size optimization must not reject an otherwise valid bundle.
        # No files have been removed yet; validate the intact bundle normally.
        reason = f"{type(exc).__name__}: {exc}"
        print(f"[WARN] Skipping optional native pruning: {reason}", flush=True)
        return {"removed": [], "retained": [], "bytes_saved": 0,
                "translations_removed": 0, "duplicate_dlls_removed": [],
                "skipped_reason": reason}
    removed = []
    saved = 0
    for path in sorted((candidates - required) | translations | duplicates):
        saved += path.stat().st_size
        removed.append(path.relative_to(bundle).as_posix())
        path.unlink()
    # Remove empty plugin/translation directories, but never arbitrary trees.
    qt = bundle / "_internal" / "PySide6"
    if qt.is_dir():
        for path in sorted((p for p in qt.rglob("*") if p.is_dir()), key=lambda p: len(p.parts), reverse=True):
            if not any(path.iterdir()):
                path.rmdir()
    result = {"removed": removed, "retained": [p.relative_to(bundle).as_posix() for p in sorted(required)],
              "bytes_saved": saved, "translations_removed": len(translations),
              "duplicate_dlls_removed": [p.relative_to(bundle).as_posix() for p in sorted(duplicates)]}
    print(f"Optional/duplicate files removed: {len(removed)} ({saved / 1024**2:.2f} MiB).", flush=True)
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


def run(*args: str | Path) -> None:
    print("\n> " + subprocess.list2cmdline([str(arg) for arg in args]), flush=True)
    subprocess.run([str(arg) for arg in args], cwd=ROOT, check=True)


def collect_notices(destination: Path) -> None:
    """Copy missing upstream notices; retain identical bundled metadata in place."""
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
                # PyInstaller can already collect wheel metadata and its licenses.
                # Keep those originals and copy only missing or different notices.
                bundled = (destination / item, destination / "_internal" / item)
                try:
                    already_bundled = any(path.is_file() and identical_files(source, path) for path in bundled)
                except OSError:
                    # If identity cannot be verified, keep the upstream notice.
                    already_bundled = False
                if already_bundled:
                    continue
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
    smoke_report = REPORTS / SMOKE_REPORT_FILENAME
    smoke_report.unlink(missing_ok=True)
    if source_report.exists() or source_report.is_symlink():
        raise FileExistsError(source_report)
    try:
        try:
            run(executable, "--smoke-test")
        finally:
            # Keep diagnostics on failure as well. Move the report outside the
            # bundle so the distribution never contains build diagnostics.
            if source_report.is_file():
                shutil.move(str(source_report), str(smoke_report))
    except subprocess.CalledProcessError:
        if smoke_report.is_file():
            print(smoke_report.read_text(encoding="utf-8"), flush=True)
        raise
    return json.loads(smoke_report.read_text(encoding="utf-8"))


def publish_archive(bundle: Path, archive: Path) -> None:
    """Validate the ZIP before atomically replacing the previous release archive.

    The temporary ZIP is on the destination volume, so publishing works even
    when Windows TEMP and the checkout are on different drives.
    """
    fd, filename = tempfile.mkstemp(prefix=".tdfd-", suffix=".tmp", dir=archive.parent)
    os.close(fd)
    candidate = Path(filename)
    try:
        with zipfile.ZipFile(candidate, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as output:
            for path in sorted(bundle.rglob("*")):
                if path.is_file():
                    output.write(path, path.relative_to(bundle))
        with zipfile.ZipFile(candidate) as output:
            if output.testzip() is not None or EXECUTABLE_NAME not in output.namelist():
                raise RuntimeError("The generated archive failed validation.")
        os.replace(candidate, archive)
    finally:
        candidate.unlink(missing_ok=True)


def build(opencv_info: dict | None = None) -> Path:
    """Run tests, freeze, validate startup and package only distributable files."""
    REPORTS.mkdir(parents=True, exist_ok=True)
    for name in (SMOKE_REPORT_FILENAME, "distribution-report.json"):
        (REPORTS / name).unlink(missing_ok=True)
    run(sys.executable, "-m", "unittest", "discover", "-s", "Tests", "-v")
    icon = SOURCE / "Assets" / "App.ico"
    archive = DIST / f"Telegram-Desktop-File-Downloader-{version_text(APP_VERSION, short=True)}-win-x64.zip"
    # Freeze in a fresh staging directory. Never let PyInstaller replace a
    # previously extracted portable application or any settings/downloads in it.
    with tempfile.TemporaryDirectory(prefix="tdfd-build-") as temporary:
        work = Path(temporary)
        staging = work / "bundle"
        resource = work / "version-resource.txt"
        resource.write_text(version_resource(), encoding="utf-8")
        run(sys.executable, "-m", "PyInstaller", "--noconfirm", "--onedir", "--windowed", "--noupx",
            "--name", EXE_STEM, "--distpath", staging, "--workpath", work / "pyinstaller", "--specpath", work,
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
        if opencv_info is not None:
            # Keep source provenance and build options beside the upstream notices.
            (bundle / "ThirdPartyLicenses" / "opencv-build.json").write_text(
                json.dumps(opencv_info, indent=2) + "\n", encoding="utf-8")
        inventory = bundle_inventory(bundle)
        report = {"inventory": inventory, "pruning": pruning, "runtime": runtime}
        if opencv_info is not None:
            report["opencv"] = opencv_info
        report_path = REPORTS / "distribution-report.json"
        report_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        print(f"Distribution: {inventory['bytes'] / 1024**2:.2f} MiB ({inventory['file_count']:,} files).")
        for sample, metrics in runtime["memory"].items():
            print(f"{sample}: working set {metrics['working_set_bytes'] / 1024**2:.2f} MiB; "
                  f"private bytes {metrics['private_bytes'] / 1024**2:.2f} MiB.")
        print(f"Detailed distribution and memory report: {report_path}")
        publish_archive(bundle, archive)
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


def temporary_build_cache_directory() -> Path:
    """Keep reusable build caches inside the system temporary directory."""
    return Path(tempfile.gettempdir()) / "TelegramDesktopFileDownloader"


def uv_cache_directory() -> Path:
    """Return the temporary, version-specific directory for the uv executable."""
    return temporary_build_cache_directory() / "uv" / UV_VERSION


def uv_dependency_cache_directory() -> Path:
    """Keep uv's downloaded packages and isolated environments out of AppData."""
    return temporary_build_cache_directory() / "uv" / "cache"


def pyinstaller_cache_directory() -> Path:
    """Return the temporary directory for PyInstaller's own cache."""
    return temporary_build_cache_directory() / "pyinstaller"


def ensure_uv() -> str:
    """Reuse installed/cached uv or fetch the pinned, verified official binary."""
    installed = shutil.which("uv")
    if installed is not None:
        return installed

    cache = uv_cache_directory()
    executable = cache / "uv.exe"
    if executable.is_file():
        return str(executable)

    cache.mkdir(parents=True, exist_ok=True)
    print(f"uv not found. Downloading uv {UV_VERSION} for Windows x64...", file=sys.stderr, flush=True)
    # Stage in the same filesystem for atomic publication. Never unpack arbitrary
    # archive paths, and never run an executable from an unverified download.
    with tempfile.TemporaryDirectory(prefix="download-", dir=cache) as directory:
        staging = Path(directory)
        archive = staging / "uv.zip"
        digest = hashlib.sha256()
        with urllib.request.urlopen(UV_ARCHIVE_URL, timeout=UV_DOWNLOAD_TIMEOUT) as response, archive.open("xb") as output:
            while chunk := response.read(1024 * 1024):
                digest.update(chunk)
                output.write(chunk)
        if digest.hexdigest() != UV_ARCHIVE_SHA256:
            raise RuntimeError("uv archive SHA-256 verification failed. No executable was installed.")
        candidate = staging / "uv.exe"
        with zipfile.ZipFile(archive) as source:
            members = [info for info in source.infolist()
                       if not info.is_dir() and info.filename.rsplit("/", 1)[-1] == "uv.exe"]
            if len(members) != 1:
                raise RuntimeError("The verified uv archive does not contain exactly one uv.exe.")
            with source.open(members[0]) as input_file, candidate.open("xb") as output:
                shutil.copyfileobj(input_file, output, length=1024 * 1024)
        # A concurrent build may have already published the same verified tool.
        try:
            os.replace(candidate, executable)
        except PermissionError:
            if not executable.is_file():
                raise
    print(f"uv ready: {executable}", file=sys.stderr, flush=True)
    return str(executable)


def uv_build_command(uv: str, interpreter: str, wheel: build_opencv.ReducedWheel | None = None) -> tuple[str | Path, ...]:
    """Use uv's cache-backed isolated environment, without creating a project venv."""
    command = (uv, "run", "--no-project", "--isolated", "--no-python-downloads",
               "--cache-dir", uv_dependency_cache_directory(),
               "--python", interpreter, "--with-requirements", ROOT / "requirements-build.txt")
    # The direct wheel requirement is resolved together with the existing
    # unpinned requirements, not installed into a separate overlay afterward.
    if wheel is not None:
        command += ("--with", wheel.path,)
    command += ("--", "python", "-B", Path(__file__).resolve(), "--_build-in-uv")
    if wheel is not None:
        command += ("--_opencv-manifest", wheel.manifest)
    return command


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--_build-in-uv", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--_opencv-manifest", type=Path, help=argparse.SUPPRESS)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--official-opencv", action="store_true", help="Use the official PyPI OpenCV package instead of compiling a reduced wheel.")
    modes.add_argument("--rebuild-opencv", action="store_true", help="Rebuild the reduced OpenCV wheel even if a verified cached wheel exists.")
    args = parser.parse_args()

    error = build_target_error(os.name, sysconfig.get_platform(),
                               sys.implementation.name, sys.version_info[:2])
    if error is not None:
        parser.error(error)

    # Inherited by tests and packaging subprocesses; do not generate .pyc files
    # in the checkout (PyInstaller still generates its own build artifacts).
    os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
    os.environ["PYINSTALLER_CONFIG_DIR"] = str(pyinstaller_cache_directory())
    if args._build_in_uv:
        if sys.prefix == sys.base_prefix:
            parser.error("The internal build stage requires an isolated Python environment.")
        if args._opencv_manifest is None:
            print("Using the official OpenCV package.", flush=True)
            build()
        else:
            build(build_opencv.verify_installed_wheel(args._opencv_manifest))
    else:
        uv = ensure_uv()
        wheel = None
        if not args.official_opencv:
            try:
                wheel = build_opencv.prepare_reduced_wheel(
                    uv, sys.executable, ROOT / "requirements-build.txt",
                    temporary_build_cache_directory(), uv_dependency_cache_directory(),
                    rebuild=args.rebuild_opencv)
            except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as exc:
                print(f"Reduced OpenCV build failed: {exc}\n"
                      "See the native build output above. To build with the official OpenCV package instead, "
                      "run: py build.py --official-opencv", file=sys.stderr, flush=True)
                return 1
        try:
            run(*uv_build_command(uv, sys.executable, wheel))
        except subprocess.CalledProcessError:
            print("Build failed. See the uv or build output above. "
                  "Check dependency compatibility with the selected Python interpreter.", file=sys.stderr)
            raise
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
