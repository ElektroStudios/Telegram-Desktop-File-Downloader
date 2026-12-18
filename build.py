"""Build a portable, windowed Windows x64 distribution with PyInstaller.

Run: py -3.12 build.py
Only the build process installs dependencies; the application never does.
"""
from __future__ import annotations

import argparse
import importlib.metadata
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
from app_info import APP_NAME, APP_VERSION, COMPANY_NAME, EXECUTABLE_NAME, version_text

VENV = ROOT / ".venv-build"
DIST = ROOT / "dist"
BUILD = ROOT / "build"
EXE_STEM = Path(EXECUTABLE_NAME).stem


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
            SOURCE / "telegram_desktop_file_downloader.py")
        bundle = staging / EXE_STEM
        executable = bundle / EXECUTABLE_NAME
        if not executable.is_file():
            raise FileNotFoundError(executable)
        from app_info import read_windows_file_version
        if read_windows_file_version(executable) != APP_VERSION:
            raise RuntimeError("The executable's embedded version does not match APP_VERSION.")
        # The windowed executable must initialize its GUI and dependencies without
        # Telegram or user settings.
        run(executable, "--smoke-test", timeout=60)
        collect_notices(bundle)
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


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--_build-in-venv", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if os.name != "nt" or sysconfig.get_platform() != "win-amd64" or sys.version_info[:2] != (3, 12):
        parser.error("The supported build target requires Windows x64 and 64-bit CPython 3.12.")
    if args._build_in_venv:
        if Path(sys.prefix).resolve() != VENV.resolve():
            parser.error("Internal build stage must run inside .venv-build.")
        build()
    else:
        python = VENV / "Scripts" / "python.exe"
        if not python.is_file():
            venv.EnvBuilder(with_pip=True).create(VENV)
        run(python, "-m", "pip", "install", "--only-binary=:all:", "-r", ROOT / "requirements-build.txt")
        run(python, "-m", "pip", "check")
        run(python, Path(__file__).resolve(), "--_build-in-venv")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
