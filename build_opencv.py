"""Build and cache the official headless OpenCV source with only the required modules."""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from email.parser import BytesParser
import hashlib
import importlib.metadata
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import subprocess
import sys
import sysconfig
import tarfile
import tempfile
from urllib.parse import quote, urlsplit
import urllib.request
import zipfile

PACKAGE = "opencv-python-headless"
# Retain OpenCV's optimized CPU implementation and PNG compatibility. The
# wrapper still produces the ordinary cv2 package and upstream license files.
CMAKE_OPTIONS = (
    "-DBUILD_LIST=core,imgproc,imgcodecs,python3",
    "-DBUILD_SHARED_LIBS=OFF",
    "-DBUILD_opencv_world=OFF",
    "-DBUILD_TESTS=OFF", "-DBUILD_PERF_TESTS=OFF", "-DBUILD_EXAMPLES=OFF",
    "-DBUILD_opencv_apps=OFF", "-DBUILD_DOCS=OFF",
    "-DWITH_FFMPEG=OFF", "-DWITH_MSMF=OFF", "-DWITH_DSHOW=OFF",
    "-DWITH_QT=OFF", "-DWITH_WIN32UI=OFF", "-DWITH_GTK=OFF",
    "-DWITH_PNG=ON", "-DBUILD_PNG=ON", "-DBUILD_ZLIB=ON",
    "-DWITH_JPEG=OFF", "-DWITH_TIFF=OFF", "-DWITH_WEBP=OFF",
    "-DWITH_OPENEXR=OFF", "-DBUILD_OPENEXR=OFF", "-DWITH_OPENJPEG=OFF",
    "-DWITH_JASPER=OFF", "-DWITH_AVIF=OFF", "-DWITH_JPEGXL=OFF",
    "-DWITH_GDAL=OFF", "-DWITH_GDCM=OFF",
)


@dataclass(frozen=True)
class ReducedWheel:
    path: Path
    manifest: Path


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def resolved_version(uv: str, interpreter: str, requirements: Path, cache: Path) -> str:
    """Resolve against the full build requirements, without installing a wheel."""
    command = [uv, "pip", "compile", str(requirements), "--python", interpreter,
               "--no-python-downloads", "--cache-dir", str(cache), "--no-header", "--no-annotate"]
    print("\nResolving OpenCV against the application requirements...", flush=True)
    result = subprocess.run(command, cwd=requirements.parent, check=True, stdout=subprocess.PIPE,
                            encoding="utf-8")
    matches = re.findall(r"(?m)^opencv-python-headless==([^\s;]+)(?:\s*;[^\n]*)?\s*$", result.stdout)
    if len(matches) != 1:
        raise RuntimeError(f"Could not identify the resolved {PACKAGE} version.\n{result.stdout}")
    return matches[0]


def source_release(version: str) -> dict:
    """Select the source archive and its published digest from official PyPI."""
    url = f"https://pypi.org/pypi/{PACKAGE}/{quote(version, safe='')}/json"
    with urllib.request.urlopen(url, timeout=60) as response:
        release = json.load(response)
    sources = [item for item in release["urls"] if item["packagetype"] == "sdist"]
    if len(sources) != 1:
        raise RuntimeError(f"No unique official source distribution is available for {PACKAGE} {version}.")
    item = sources[0]
    filename = item["filename"]
    source_url = item["url"]
    digest = item["digests"]["sha256"]
    parsed = urlsplit(source_url)
    if (not re.fullmatch(r"[A-Za-z0-9_.+-]+\.(?:tar\.gz|zip)", filename)
            or parsed.scheme != "https" or parsed.hostname != "files.pythonhosted.org"
            or not re.fullmatch(r"[0-9a-f]{64}", digest)):
        raise RuntimeError("Invalid OpenCV source distribution metadata from PyPI.")
    return {"filename": filename, "url": source_url, "sha256": digest}


def download_source(source: dict, directory: Path) -> Path:
    archive = directory / source["filename"]
    print(f"Downloading official OpenCV source: {source['url']}", flush=True)
    with urllib.request.urlopen(source["url"], timeout=60) as response, archive.open("xb") as output:
        shutil.copyfileobj(response, output, length=1024 * 1024)
    if sha256_file(archive) != source["sha256"]:
        raise RuntimeError("OpenCV source SHA-256 verification failed.")
    return archive


@contextmanager
def native_workspace():
    """Use a short, unique source-build directory directly in system TEMP."""
    work = Path(tempfile.mkdtemp(prefix="cv-"))
    try:
        # TEMP may use an 8.3 alias while CMake resolves the long spelling.
        yield work.resolve(strict=True)
    finally:
        cleanup = str(work.absolute())
        if os.name == "nt" and not cleanup.startswith(("\\\\?\\", "\\\\.\\")):
            cleanup = ("\\\\?\\UNC\\" + cleanup[2:] if cleanup.startswith("\\\\")
                       else "\\\\?\\" + cleanup)
        try:
            shutil.rmtree(cleanup)
        except OSError as exc:
            # Never mask a native build error or invalidate a completed wheel.
            print(f"[WARN] Could not remove OpenCV temporary workspace {work}: {exc}", flush=True)


def unpack_source(archive: Path, destination: Path) -> Path:
    """Extract the verified sdist without its long top-level directory name."""
    destination.mkdir()
    root = None

    def member_path(name: str) -> Path:
        nonlocal root
        path = PurePosixPath(name)
        if (path.is_absolute() or not path.parts or ".." in path.parts
                or "\\" in name or ":" in name):
            raise RuntimeError(f"Unsafe OpenCV source archive path: {name!r}")
        if root is None:
            root = path.parts[0]
        if path.parts[0] != root:
            raise RuntimeError("The OpenCV source archive has multiple roots.")
        return destination.joinpath(*path.parts[1:])

    def copy_member(target: Path, source) -> None:
        if target == destination:
            raise RuntimeError("The OpenCV source archive root is not a directory.")
        target.parent.mkdir(parents=True, exist_ok=True)
        with source, target.open("xb") as output:
            shutil.copyfileobj(source, output, length=1024 * 1024)

    # Do not let archive entries create symlinks, device files or escape the
    # scratch directory. The downloaded archive is hash-verified beforehand.
    if archive.name.endswith(".zip"):
        with zipfile.ZipFile(archive) as source:
            for member in source.infolist():
                target = member_path(member.filename)
                kind = stat.S_IFMT(member.external_attr >> 16)
                if kind not in (0, stat.S_IFREG, stat.S_IFDIR):
                    raise RuntimeError(f"Unsupported OpenCV source archive member: {member.filename!r}")
                if member.is_dir():
                    target.mkdir(parents=True, exist_ok=True)
                else:
                    copy_member(target, source.open(member))
    else:
        with tarfile.open(archive, "r:gz") as source:
            for member in source:
                target = member_path(member.name)
                if member.isdir():
                    target.mkdir(parents=True, exist_ok=True)
                elif member.isfile():
                    copy_member(target, source.extractfile(member))
                else:
                    raise RuntimeError(f"Unsupported OpenCV source archive member: {member.name!r}")
    if not (destination / "setup.py").is_file() or not (destination / "opencv/CMakeLists.txt").is_file():
        raise RuntimeError("The OpenCV source archive does not contain the expected build sources.")
    return destination


def normalize_module_discovery(source: Path) -> bool:
    """Correct the upstream path comparison when the affected code is present.

    OpenCV's _glob_locations treats the main modules directory specially. A
    different spelling of that directory can make it recurse into its own
    CMakeLists.txt. Compare canonical paths, preserving the duplicate-load guard
    and the handling of genuinely separate module directories.
    """
    module_file = source / "opencv/cmake/OpenCVModule.cmake"
    if not module_file.is_file():
        return False
    original = module_file.read_bytes()
    start = original.find(b"function(_glob_locations ")
    if start < 0:
        return False
    end = original.find(b"endfunction()", start)
    if end < 0:
        return False
    function = original[start:end]
    old = b'if(NOT path STREQUAL "${OpenCV_SOURCE_DIR}/modules" AND EXISTS "${path}/CMakeLists.txt")'
    if function.count(old) != 1:
        # Upstream may already have fixed this or changed the implementation.
        return False
    new = (
        'get_filename_component(_tdfd_main_modules "${OpenCV_SOURCE_DIR}/modules" REALPATH)\n'
        '    get_filename_component(_tdfd_candidate "${path}" REALPATH)\n'
        '    if(WIN32)\n'
        '      string(TOLOWER "${_tdfd_main_modules}" _tdfd_main_modules)\n'
        '      string(TOLOWER "${_tdfd_candidate}" _tdfd_candidate)\n'
        '    endif()\n'
        '    if(NOT "${_tdfd_candidate}" STREQUAL "${_tdfd_main_modules}" AND EXISTS "${path}/CMakeLists.txt")'
    ).encode("ascii")
    if b"\r\n" in function:
        new = new.replace(b"\n", b"\r\n")
    module_file.write_bytes(original[:start] + function.replace(old, new) + original[end:])
    print("Applied OpenCV module discovery path normalization to the temporary sources.", flush=True)
    return True


def adjust_reduced_package_install(source: Path) -> bool:
    """Allow the upstream wheel installer to omit files from disabled modules.

    A reduced build may lack Feature2D and other types needed by the stub
    generator. Upstream removes py.typed on failure. Do not invent that marker
    or ship incomplete stubs; the native extension and loader remain required.
    Only adjust the known upstream install instructions in the scratch source.
    """
    install = source / "cmake/package/install_package.cmake"
    if not install.is_file():
        return False
    original = install.read_bytes()
    contents = original
    newline = b"\r\n" if b"\r\n" in original else b"\n"

    def replace(old: str, new: str) -> None:
        nonlocal contents
        before = old.encode("ascii").replace(b"\n", newline)
        after = new.encode("ascii").replace(b"\n", newline)
        if contents.count(before) == 1 and after not in contents:
            contents = contents.replace(before, after)

    replace('opencv_python_install("" GLOB "${_loader}/py.typed")',
            'opencv_python_install("" OPTIONAL GLOB "${_loader}/py.typed")')
    stub_glob = 'file(GLOB_RECURSE _stubs LIST_DIRECTORIES false RELATIVE "${_loader}" "${_loader}/*.pyi")'
    replace(stub_glob,
            'if(EXISTS "${_loader}/py.typed")\n  ' + stub_glob +
            '\nelse()\n  set(_stubs "")\nendif()')
    replace('foreach(_subpackage mat_wrapper misc utils typing)\n'
            '  opencv_python_install(${_subpackage} RECURSE GLOB "${_loader}/${_subpackage}/*.py")\n'
            'endforeach()',
            'foreach(_subpackage mat_wrapper misc utils)\n'
            '  opencv_python_install(${_subpackage} RECURSE GLOB "${_loader}/${_subpackage}/*.py")\n'
            'endforeach()\n'
            'if(EXISTS "${_loader}/py.typed")\n'
            '  opencv_python_install(typing RECURSE GLOB "${_loader}/typing/*.py")\n'
            'else()\n'
            '  message(STATUS "Skipping unavailable OpenCV typing stubs in reduced wheel")\n'
            'endif()')
    replace('opencv_python_install(data GLOB "${_prefix}/${OPENCV_PYTHON_OTHER_PATH}/haarcascades/*.xml")',
            'opencv_python_install(data OPTIONAL GLOB "${_prefix}/${OPENCV_PYTHON_OTHER_PATH}/haarcascades/*.xml")')
    replace('opencv_python_install("" GLOB "${_prefix}/${OPENCV_PYTHON_BIN_PATH}/opencv_videoio_ffmpeg*.dll")',
            'opencv_python_install("" OPTIONAL GLOB "${_prefix}/${OPENCV_PYTHON_BIN_PATH}/opencv_videoio_ffmpeg*.dll")')
    if contents == original:
        return False
    install.write_bytes(contents)
    print("Adjusted OpenCV wheel installation for optional typing and disabled-module assets.", flush=True)
    return True


def parse_environment(output: str) -> dict[str, str]:
    """Read cmd.exe SET output, omitting drive-local pseudo variables."""
    return {key.upper(): value for line in output.splitlines() if "=" in line and not line.startswith("=")
            for key, value in (line.split("=", 1),) if key}


def msvc_environment(work: Path) -> dict[str, str]:
    """Reuse an x64 developer prompt or activate installed MSVC via vswhere."""
    env = dict(os.environ)
    if (env.get("VSCMD_ARG_TGT_ARCH", "").lower() in ("x64", "amd64")
            and env.get("INCLUDE") and env.get("LIB") and shutil.which("cl.exe")):
        return env
    vswhere = shutil.which("vswhere.exe")
    if vswhere is None:
        candidate = Path(env.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)")) / "Microsoft Visual Studio/Installer/vswhere.exe"
        if candidate.is_file():
            vswhere = str(candidate)
    if vswhere is None:
        raise RuntimeError("MSVC not found. Install Visual Studio or Build Tools with Desktop development with C++ and a Windows SDK, or run from an x64 Developer Command Prompt.")
    result = subprocess.run([vswhere, "-latest", "-products", "*", "-prerelease",
                             "-requires", "Microsoft.VisualStudio.Component.VC.Tools.x86.x64",
                             "-property", "installationPath", "-utf8"], check=True,
                            stdout=subprocess.PIPE, encoding="utf-8")
    installation = result.stdout.strip()
    vcvars = Path(installation) / "VC/Auxiliary/Build/vcvars64.bat"
    if not installation or not vcvars.is_file():
        raise RuntimeError("No Visual Studio installation with x64 C++ tools was found.")
    # Use a short batch file instead of embedding a quoted command in /c.
    # The environment is captured only for the native build subprocess.
    script = work / "msvc-env.cmd"
    env["TDFD_VCVARS64"] = str(vcvars)
    script.write_bytes(b'@echo off\r\ncall "%TDFD_VCVARS64%" >nul\r\nif errorlevel 1 exit /b %errorlevel%\r\nset\r\n')
    result = subprocess.run([env.get("COMSPEC", "cmd.exe"), "/d", "/u", "/c", str(script)],
                            env=env, cwd=work, stdout=subprocess.PIPE, check=True)
    activated = parse_environment(result.stdout.decode("utf-16-le"))
    activated.pop("TDFD_VCVARS64", None)
    if (activated.get("VSCMD_ARG_TGT_ARCH", "").lower() not in ("x64", "amd64")
            or not activated.get("INCLUDE") or not activated.get("LIB")
            or not shutil.which("cl.exe", path=activated.get("PATH", ""))):
        raise RuntimeError("Visual Studio did not initialize an x64 MSVC build environment.")
    return activated


def native_build_environment(work: Path, downloads: Path) -> dict[str, str]:
    env = msvc_environment(work)
    # The upstream Windows wheel wrapper supplies CMAKE_GENERATOR_PLATFORM=x64.
    # It cannot be combined with Ninja, even with an activated MSVC environment.
    # Select a matching Visual Studio generator in build_wheel instead.
    for key in ("CMAKE_GENERATOR", "CMAKE_GENERATOR_PLATFORM", "CMAKE_GENERATOR_TOOLSET",
                "CMAKE_GENERATOR_INSTANCE", "SKBUILD_CONFIGURE_OPTIONS", "CI_BUILD",
                "OPENCV_PYTHON_PACKAGE_NAME"):
        env.pop(key, None)
    env.update({"CMAKE_GENERATOR_PLATFORM": "x64", "CMAKE_ARGS": " ".join(CMAKE_OPTIONS),
                "ENABLE_HEADLESS": "1", "ENABLE_CONTRIB": "0", "ENABLE_JAVA": "0",
                "ENABLE_ROLLING": "0", "OPENCV_PYTHON_SKIP_GIT_COMMANDS": "1",
                "OPENCV_DOWNLOAD_PATH": str(downloads.resolve())})
    # Preserve the caller's parallelism configuration; otherwise use the
    # native build tool's defaults. Do not impose CPU or memory ceilings.
    return env


def wheel_details(wheel: Path, version: str) -> dict:
    """Verify wheel identity and record the actual native extension's digest."""
    with zipfile.ZipFile(wheel) as archive:
        metadata = [name for name in archive.namelist() if name.endswith(".dist-info/METADATA")]
        native = [item for item in archive.infolist() if item.filename.startswith("cv2/")
                  and Path(item.filename).name.lower().startswith("cv2") and item.filename.lower().endswith(".pyd")]
        if len(metadata) != 1 or len(native) != 1:
            raise RuntimeError("The OpenCV wheel does not contain its expected metadata and Windows extension.")
        message = BytesParser().parsebytes(archive.read(metadata[0]))
        name = re.sub(r"[-_.]+", "-", message.get("Name", "")).lower()
        if name != PACKAGE or message.get("Version") != version or not wheel.name.endswith("-win_amd64.whl"):
            raise RuntimeError(f"Unexpected OpenCV wheel identity or architecture: {wheel.name}")
        digest = hashlib.sha256()
        with archive.open(native[0]) as stream:
            while chunk := stream.read(1024 * 1024):
                digest.update(chunk)
        return {"native_member": native[0].filename, "native_bytes": native[0].file_size,
                "native_sha256": digest.hexdigest(), "wheel_sha256": sha256_file(wheel),
                "wheel_bytes": wheel.stat().st_size}


def cache_key(version: str, interpreter: str) -> str:
    # Include the implementation of this recipe as well as its options, so a
    # future recipe or interpreter change cannot accidentally reuse a stale build.
    payload = json.dumps([version, str(Path(interpreter).resolve()), sys.version,
                          sysconfig.get_platform(), sha256_file(Path(__file__)), CMAKE_OPTIONS])
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:24]


def cached_wheel(directory: Path, version: str) -> ReducedWheel | None:
    manifest = directory / "build.json"
    try:
        data = json.loads(manifest.read_text(encoding="utf-8"))
        filename = data["wheel"]
        digest = data["wheel_sha256"]
        if (not isinstance(filename, str) or not re.fullmatch(r"[0-9a-f]{64}", digest)
                or data["version"] != version or data["cmake_options"] != list(CMAKE_OPTIONS)):
            return None
        parts = filename.split("/")
        if len(parts) != 2 or parts[0] != digest or not re.fullmatch(r"[A-Za-z0-9_.+-]+\.whl", parts[1]):
            return None
        wheel = directory / digest / parts[1]
        immutable_manifest = wheel.parent / "build.json"
        if sha256_file(wheel) != digest or json.loads(immutable_manifest.read_text(encoding="utf-8")) != data:
            return None
        return ReducedWheel(wheel, immutable_manifest)
    except (OSError, ValueError, KeyError, TypeError):
        return None


def visual_studio_generator(capabilities: dict, env: dict[str, str]) -> str:
    """Select the CMake generator matching the activated Visual Studio instance."""
    version = env.get("VISUALSTUDIOVERSION", "")
    major = version.split(".", 1)[0]
    if not major.isdecimal():
        raise RuntimeError("The activated MSVC environment did not report VisualStudioVersion.")
    for generator in capabilities.get("generators", []):
        name = generator.get("name", "")
        if (re.match(rf"^Visual Studio {major}(?: |$)", name)
                and generator.get("platformSupport")):
            return name
    raise RuntimeError(f"CMake does not provide a platform-capable generator for Visual Studio {version}.")


def build_wheel(uv: str, interpreter: str, archive: Path, output: Path, cache: Path,
                env: dict[str, str]) -> list[str]:
    # Query the CMake provided by uv rather than hardcoding a Visual Studio
    # release or using a generator incompatible with upstream's x64 platform.
    archive = archive.resolve(strict=True)
    output = output.resolve()
    cache = cache.resolve()
    prefix = [uv, "run", "--no-project", "--isolated", "--no-python-downloads",
              "--cache-dir", str(cache), "--python", interpreter, "--with", "cmake", "--"]
    probe = subprocess.run([*prefix, "cmake", "-E", "capabilities"], cwd=archive.parent,
                           env=env, check=True, stdout=subprocess.PIPE, encoding="utf-8")
    generator = visual_studio_generator(json.loads(probe.stdout), env)
    native_env = dict(env, CMAKE_GENERATOR=generator, CMAKE_GENERATOR_PLATFORM="x64")
    if env.get("VSINSTALLDIR"):
        native_env["CMAKE_GENERATOR_INSTANCE"] = str(Path(env["VSINSTALLDIR"]))
    # Building the archive directly makes uv extract it beneath the output
    # directory, adding both a random directory and the full sdist name.
    # MSBuild's compiler/PDB/FileTracker paths can then exceed MAX_PATH.
    source = unpack_source(archive, archive.parent / "s").resolve(strict=True)
    adjustments = []
    if normalize_module_discovery(source):
        adjustments.append("canonical-module-discovery-paths")
    if adjust_reduced_package_install(source):
        adjustments.append("optional-reduced-wheel-assets")
    scratch = archive.parent / "t"
    scratch.mkdir()
    native_env.update({key: str(scratch) for key in ("TEMP", "TMP", "TMPDIR")})
    command = [*prefix, uv, "build", "--wheel", "--no-create-gitignore", "--no-python-downloads",
               "--cache-dir", str(cache), "--python", interpreter, "--out-dir", str(output), str(source)]
    print(f"\nCompiling reduced OpenCV with {generator} (x64)...", flush=True)
    print(subprocess.list2cmdline(command), flush=True)
    subprocess.run(command, cwd=source, env=native_env, check=True)
    return adjustments


def prepare_reduced_wheel(uv: str, interpreter: str, requirements: Path, cache_root: Path,
                          uv_cache: Path, *, rebuild: bool = False) -> ReducedWheel:
    version = resolved_version(uv, interpreter, requirements, uv_cache)
    root = cache_root / "opencv"
    destination = root / "wheels" / cache_key(version, interpreter)
    if not rebuild:
        existing = cached_wheel(destination, version)
        if existing is not None:
            print(f"Reusing reduced OpenCV {version}: {existing.path}", flush=True)
            return existing
    root.mkdir(parents=True, exist_ok=True)
    downloads = root / "downloads"
    downloads.mkdir(exist_ok=True)
    # Keep the native source/build tree directly under TEMP, not inside the
    # persistent cache. Its directory depth matters to MSVC and MSBuild.
    with native_workspace() as work:
        env = native_build_environment(work, downloads)
        source = source_release(version)
        archive = download_source(source, work)
        output = work / "w"
        output.mkdir()
        adjustments = build_wheel(uv, interpreter, archive, output, uv_cache, env)
        wheels = list(output.glob("*.whl"))
        if len(wheels) != 1:
            raise RuntimeError("The OpenCV source build did not produce exactly one wheel.")
        wheel = wheels[0]
        details = wheel_details(wheel, version)
        data = {"mode": "reduced", "package": PACKAGE, "version": version,
                "source": source, "cmake_options": list(CMAKE_OPTIONS),
                "source_adjustments": adjustments,
                "python": sys.version.split()[0], "msvc": env.get("VCTOOLSVERSION", ""),
                "wheel": wheel.name, **details}
        # Publish immutable content under its hash, then the small manifest.
        # Readers never see a partially written wheel. Concurrent identical
        # builds can share it; different binaries get different filenames/dirs.
        destination.mkdir(parents=True, exist_ok=True)
        content_dir = destination / details["wheel_sha256"]
        content_dir.mkdir(exist_ok=True)
        target = content_dir / wheel.name
        if not target.is_file() or sha256_file(target) != details["wheel_sha256"]:
            try:
                os.replace(wheel, target)
            except PermissionError:
                if not target.is_file() or sha256_file(target) != details["wheel_sha256"]:
                    raise
        data["wheel"] = str(target.relative_to(destination).as_posix())
        pending = work / "build.json"
        pending.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        # A build keeps its own manifest even if a concurrent build updates
        # the cache pointer before PyInstaller starts.
        immutable_manifest = content_dir / "build.json"
        shutil.copyfile(pending, work / "wheel-build.json")
        os.replace(work / "wheel-build.json", immutable_manifest)
        os.replace(pending, destination / "build.json")
        print(f"Reduced OpenCV {version}: native extension {details['native_bytes'] / 1024**2:.2f} MiB; "
              f"wheel {details['wheel_bytes'] / 1024**2:.2f} MiB.", flush=True)
        return ReducedWheel(target, immutable_manifest)


def verify_installed_wheel(manifest: Path) -> dict:
    """Check that uv installed our native extension, not the official binary."""
    data = json.loads(manifest.read_text(encoding="utf-8"))
    dist = importlib.metadata.distribution(PACKAGE)
    if dist.version != data["version"]:
        raise RuntimeError("The installed OpenCV version differs from the selected source build.")
    member = data["native_member"]
    native = Path(dist.locate_file(member))
    if sha256_file(native) != data["native_sha256"]:
        raise RuntimeError("The installed OpenCV extension differs from the locally compiled wheel.")
    # Retain actual module/configuration information for size and performance
    # comparisons. This is the build process, not the application's lazy import.
    import cv2
    information = cv2.getBuildInformation()
    modules = re.search(r"(?m)^\s*To be built:\s*([^\r\n]+)", information)
    data["compiled_modules"] = modules.group(1).split() if modules else []
    # Do not publish host-specific paths from getBuildInformation().
    data["wheel"] = Path(data["wheel"]).name
    print(f"Using verified reduced OpenCV {dist.version}: {native.stat().st_size / 1024**2:.2f} MiB.", flush=True)
    if modules:
        print(f"OpenCV modules: {', '.join(data['compiled_modules'])}", flush=True)
        extras = set(data["compiled_modules"]) - {"core", "imgproc", "imgcodecs", "python3"}
        if extras:
            print(f"[WARN] Upstream included additional OpenCV modules: {', '.join(sorted(extras))}", flush=True)
    return data
