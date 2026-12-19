"""Offline regression tests for the reduced OpenCV build pipeline."""
from __future__ import annotations

import contextlib
import hashlib
import io
import json
from pathlib import Path
import subprocess
import shutil
import sys
import tarfile
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch
import zipfile

import build_opencv as opencv

VERSION = "99.1.2.3"  # Deliberately synthetic: these tests never fetch or build OpenCV.


# Reproduce the upstream packaging contract separately from the native compiler.
PACKAGE_INSTALL_FIXTURE = r'''cmake_minimum_required(VERSION 3.15)
get_filename_component(_prefix "${CMAKE_INSTALL_PREFIX}" ABSOLUTE)
set(_loader "${_prefix}/python/cv2")
set(_cv2 "${_prefix}/cv2")
set(OPENCV_PYTHON_OTHER_PATH "etc")
set(OPENCV_PYTHON_BIN_PATH "bin")
macro(opencv_python_install dest)
  cmake_parse_arguments(ARG "OPTIONAL;RECURSE" "GLOB" "" ${ARGN})
  if(ARG_RECURSE)
    file(GLOB_RECURSE _files LIST_DIRECTORIES false "${ARG_GLOB}")
  else()
    file(GLOB _files LIST_DIRECTORIES false "${ARG_GLOB}")
  endif()
  if(NOT _files)
    if(NOT ARG_OPTIONAL)
      message(FATAL_ERROR "Not found: ${ARG_GLOB}")
    endif()
  else()
    file(INSTALL ${_files} DESTINATION "${_cv2}/${dest}")
  endif()
endmacro()
opencv_python_install("" GLOB "${_loader}/python-3*/cv2*")
opencv_python_install("" GLOB "${_loader}/__init__.py")
opencv_python_install("" GLOB "${_loader}/py.typed")
opencv_python_install("" GLOB "${_loader}/*config*.py")
file(GLOB_RECURSE _stubs LIST_DIRECTORIES false RELATIVE "${_loader}" "${_loader}/*.pyi")
foreach(_stub IN LISTS _stubs)
  get_filename_component(_dir "${_stub}" DIRECTORY)
  file(INSTALL "${_loader}/${_stub}" DESTINATION "${_cv2}/${_dir}")
endforeach()
foreach(_subpackage mat_wrapper misc utils typing)
  opencv_python_install(${_subpackage} RECURSE GLOB "${_loader}/${_subpackage}/*.py")
endforeach()
opencv_python_install(data GLOB "${_prefix}/${OPENCV_PYTHON_OTHER_PATH}/haarcascades/*.xml")
opencv_python_install("" GLOB "${_prefix}/${OPENCV_PYTHON_BIN_PATH}/opencv_videoio_ffmpeg*.dll")
file(INSTALL "${CMAKE_CURRENT_LIST_DIR}/LICENSE.txt" DESTINATION "${_cv2}")
'''


def fake_source_archive(directory: Path, *, bad_member: str | None = None) -> Path:
    archive = directory / "source.tar.gz"
    with tarfile.open(archive, "w:gz") as source:
        for name, payload in (("opencv_python_headless-synthetic/setup.py", b"# setup"),
                              ("opencv_python_headless-synthetic/opencv/CMakeLists.txt", b"# CMake"),
                              ("opencv_python_headless-synthetic/pyproject.toml", b"[build-system]\n"),
                              ("opencv_python_headless-synthetic/cmake/package/install_package.cmake",
                               PACKAGE_INSTALL_FIXTURE.encode("ascii"))):
            member = tarfile.TarInfo(name)
            member.size = len(payload)
            source.addfile(member, io.BytesIO(payload))
        if bad_member:
            member = tarfile.TarInfo(bad_member)
            member.size = 1
            source.addfile(member, io.BytesIO(b"x"))
    return archive


def fake_wheel(directory: Path, version: str = VERSION, *, payload: bytes = b"synthetic native extension") -> Path:
    name = f"opencv_python_headless-{version}"
    wheel = directory / f"{name}-cp37-abi3-win_amd64.whl"
    with zipfile.ZipFile(wheel, "w") as archive:
        archive.writestr(f"{name}.dist-info/METADATA", f"Name: opencv-python-headless\nVersion: {version}\n")
        archive.writestr("cv2/cv2.pyd", payload)
    return wheel


class ReducedOpenCVTests(unittest.TestCase):
    def test_resolver_uses_selected_interpreter_and_unmodified_requirements(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            requirements = root / "requirements-build.txt"
            requirements.write_text("opencv-python-headless\n", encoding="utf-8")
            with patch.object(opencv.subprocess, "run", return_value=SimpleNamespace(
                    stdout=f"numpy==2.0.0\n{opencv.PACKAGE}=={VERSION}\npyinstaller==99.0\n")) as run:
                self.assertEqual(opencv.resolved_version("uv.exe", "python.exe", requirements, root / "cache"), VERSION)
            args = run.call_args.args[0]
            self.assertEqual(args[:4], ["uv.exe", "pip", "compile", str(requirements)])
            self.assertEqual(args[args.index("--python") + 1], "python.exe")
            self.assertEqual(requirements.read_text(encoding="utf-8"), "opencv-python-headless\n")
            self.assertNotIn("--no-build", args)

    def test_source_release_uses_official_sdist_and_digest_not_wheel(self):
        item = {"filename": f"opencv_python_headless-{VERSION}.tar.gz", "url": "https://files.pythonhosted.org/packages/synthetic.tar.gz",
                "digests": {"sha256": "a" * 64}, "packagetype": "sdist"}
        payload = json.dumps({"urls": [{"packagetype": "bdist_wheel"}, item]}).encode()
        with patch.object(opencv.urllib.request, "urlopen", return_value=io.BytesIO(payload)) as fetch:
            self.assertEqual(opencv.source_release(VERSION), {"filename": item["filename"], "url": item["url"], "sha256": "a" * 64})
        self.assertIn(f"/{opencv.PACKAGE}/{VERSION}/json", fetch.call_args.args[0])

    def test_source_download_checks_hash(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            payload = b"synthetic archive"
            source = {"filename": "source.tar.gz", "url": "https://files.pythonhosted.org/source.tar.gz",
                      "sha256": hashlib.sha256(payload).hexdigest()}
            with patch.object(opencv.urllib.request, "urlopen", return_value=io.BytesIO(payload)):
                self.assertEqual(opencv.download_source(source, root).read_bytes(), payload)
            (root / "source.tar.gz").unlink()
            with patch.object(opencv.urllib.request, "urlopen", return_value=io.BytesIO(b"corrupt")):
                with self.assertRaisesRegex(RuntimeError, "SHA-256"):
                    opencv.download_source(source, root)

    def test_native_build_preserves_cpu_optimizations_and_scopes_cmake_flags(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            original = {"PATH": "compiler", "CMAKE_GENERATOR": "Ninja",
                        "CMAKE_GENERATOR_PLATFORM": "Win32", "CI_BUILD": "1",
                        "VISUALSTUDIOVERSION": "18.0", "CMAKE_BUILD_PARALLEL_LEVEL": "12"}
            with patch.object(opencv, "msvc_environment", return_value=dict(original)):
                env = opencv.native_build_environment(root, root / "downloads")
            self.assertNotIn("CMAKE_GENERATOR", env)
            self.assertEqual(env["CMAKE_GENERATOR_PLATFORM"], "x64")
            self.assertEqual(env["ENABLE_HEADLESS"], "1")
            self.assertEqual(env["CMAKE_BUILD_PARALLEL_LEVEL"], "12")
            self.assertNotIn("CI_BUILD", env)
            self.assertNotIn("-DCMAKE_GENERATOR_PLATFORM=", env["CMAKE_ARGS"])
            self.assertIn("-DBUILD_LIST=core,imgproc,imgcodecs,python3", env["CMAKE_ARGS"])
            self.assertIn("-DWITH_PNG=ON", env["CMAKE_ARGS"])
            self.assertIn("-DWITH_FFMPEG=OFF", env["CMAKE_ARGS"])
            self.assertNotIn("-DCV_DISABLE_OPTIMIZATION=ON", env["CMAKE_ARGS"])
            self.assertNotIn("-DWITH_IPP=OFF", env["CMAKE_ARGS"])
            self.assertEqual(original["CMAKE_GENERATOR_PLATFORM"], "Win32")
            self.assertEqual(original["CMAKE_GENERATOR"], "Ninja")
            self.assertNotIn("CMAKE_ARGS", original)
            capabilities = {"generators": [
                {"name": "Ninja", "platformSupport": False},
                {"name": "Visual Studio 17 2022", "platformSupport": True},
                {"name": "Visual Studio 18 2026", "platformSupport": True},
            ]}
            archive = fake_source_archive(root)
            with patch.object(opencv.subprocess, "run", return_value=SimpleNamespace(
                    stdout=json.dumps(capabilities))) as run, contextlib.redirect_stdout(io.StringIO()):
                adjustments = opencv.build_wheel("uv.exe", "python.exe", archive, root / "out", root / "cache", env)
            self.assertEqual(adjustments, ["optional-reduced-wheel-assets"])
            self.assertIn('OPTIONAL GLOB "${_loader}/py.typed"',
                          (root / "s/cmake/package/install_package.cmake").read_text())
            self.assertEqual(run.call_count, 2)
            self.assertEqual(run.call_args_list[0].args[0][-3:], ["cmake", "-E", "capabilities"])
            args = run.call_args.args[0]
            self.assertIn("--wheel", args)
            self.assertIn("cmake", args)
            self.assertNotIn("ninja", args)
            self.assertEqual(args[-1], str((root / "s").resolve()))
            self.assertEqual(run.call_args.kwargs["cwd"], (root / "s").resolve())
            self.assertTrue((root / "s" / "opencv" / "CMakeLists.txt").is_file())
            self.assertNotIn(str(archive), args)
            actual_env = run.call_args.kwargs["env"]
            self.assertEqual(actual_env, dict(env, CMAKE_GENERATOR="Visual Studio 18 2026",
                                              TEMP=str((root / "t").resolve()), TMP=str((root / "t").resolve()), TMPDIR=str((root / "t").resolve())))
            self.assertTrue((root / "t").is_dir())
            self.assertNotIn("CMAKE_GENERATOR", env)

    def test_unpack_source_removes_long_archive_root(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source = opencv.unpack_source(fake_source_archive(root), root / "s")
            self.assertEqual(source, root / "s")
            self.assertEqual((source / "setup.py").read_bytes(), b"# setup")
            self.assertEqual((source / "opencv" / "CMakeLists.txt").read_bytes(), b"# CMake")
            self.assertFalse((source / "opencv_python_headless-synthetic").exists())

    def test_unpack_source_rejects_archive_path_traversal(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            with self.assertRaisesRegex(RuntimeError, "Unsafe OpenCV source archive path"):
                opencv.unpack_source(fake_source_archive(root, bad_member="opencv_python_headless-synthetic/../escape"), root / "s")
            self.assertFalse((root / "escape").exists())

    def test_unpack_source_supports_zip(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            archive = root / "source.zip"
            with zipfile.ZipFile(archive, "w") as source:
                source.writestr("opencv_python_headless-synthetic/setup.py", "# setup")
                source.writestr("opencv_python_headless-synthetic/opencv/CMakeLists.txt", "# CMake")
            destination = opencv.unpack_source(archive, root / "s")
            self.assertTrue((destination / "setup.py").is_file())

    def test_native_workspace_is_short_and_cleaned_on_success_and_failure(self):
        with opencv.native_workspace() as work:
            self.assertEqual(work.parent, Path(tempfile.gettempdir()).resolve())
            (work / "test.txt").write_text("synthetic", encoding="utf-8")
        self.assertFalse(work.exists())
        with self.assertRaisesRegex(RuntimeError, "original failure"):
            with opencv.native_workspace() as failed:
                (failed / "test.txt").write_text("synthetic", encoding="utf-8")
                raise RuntimeError("original failure")
        self.assertFalse(failed.exists())

    def test_module_discovery_adjustment_preserves_guard_and_is_idempotent(self):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder)
            cmake_file = source / "opencv/cmake/OpenCVModule.cmake"
            cmake_file.parent.mkdir(parents=True)
            original = (
                'function(_glob_locations out_paths out_names)\r\n'
                '    if(NOT path STREQUAL "${OpenCV_SOURCE_DIR}/modules" AND EXISTS "${path}/CMakeLists.txt")\r\n'
                '    endif()\r\nendfunction()\r\n'
                'macro(ocv_glob_modules)\r\n'
                '  if(DEFINED OPENCV_INITIAL_PASS)\r\n'
                '    message(FATAL_ERROR "Modules already loaded")\r\n'
                '  endif()\r\nendmacro()\r\n'
            ).encode("ascii")
            cmake_file.write_bytes(original)
            self.assertTrue(opencv.normalize_module_discovery(source))
            changed = cmake_file.read_bytes()
            self.assertIn(b'get_filename_component(_tdfd_main_modules', changed)
            self.assertIn(b'if(NOT "${_tdfd_candidate}" STREQUAL "${_tdfd_main_modules}"', changed)
            self.assertEqual(changed.split(b"macro(ocv_glob_modules)")[1],
                             original.split(b"macro(ocv_glob_modules)")[1])
            self.assertNotIn(b"\n", changed.replace(b"\r\n", b""))
            self.assertFalse(opencv.normalize_module_discovery(source))
            self.assertEqual(cmake_file.read_bytes(), changed)
            # Future implementations that no longer use the affected comparison
            # must not be modified.
            cmake_file.write_bytes(b"function(_glob_locations out_paths out_names)\nendfunction()\n")
            self.assertFalse(opencv.normalize_module_discovery(source))
            self.assertEqual(cmake_file.read_bytes(), b"function(_glob_locations out_paths out_names)\nendfunction()\n")

    @unittest.skipUnless(shutil.which("cmake"), "CMake not installed in the test environment")
    def test_module_discovery_handles_equivalent_paths_in_real_cmake(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            source = root / "opencv"
            module_file = source / "cmake/OpenCVModule.cmake"
            module_file.parent.mkdir(parents=True)
            modules = source / "modules"
            for path in (modules, modules / "core", modules / "imgproc", root / "extra"):
                path.mkdir(exist_ok=True)
                (path / "CMakeLists.txt").write_text("# synthetic module\n", encoding="utf-8")
            # Minimal reproduction of upstream's _glob_locations comparison.
            module_file.write_text('''function(_glob_locations out_paths out_names)
  foreach(path ${ARGN})
    get_filename_component(path "${path}" ABSOLUTE)
    if(NOT path STREQUAL "${OpenCV_SOURCE_DIR}/modules" AND EXISTS "${path}/CMakeLists.txt")
      get_filename_component(name "${path}" NAME)
      list(APPEND names "${name}")
    else()
      file(GLOB subdirs RELATIVE "${path}" "${path}/*")
      foreach(subdir ${subdirs})
        if(EXISTS "${path}/${subdir}/CMakeLists.txt")
          list(APPEND names "${subdir}")
        endif()
      endforeach()
    endif()
  endforeach()
  set(${out_names} ${names} PARENT_SCOPE)
endfunction()
''', encoding="utf-8")
            script = root / "check.cmake"
            # An alias via '..' reproduces the unequal strings without needing
            # 8.3 names or symlink privileges on the test host.
            (root / "alias").mkdir()
            script.write_text('''cmake_minimum_required(VERSION 3.15)
include("${CMAKE_CURRENT_LIST_DIR}/opencv/cmake/OpenCVModule.cmake")
set(OpenCV_SOURCE_DIR "${CMAKE_CURRENT_LIST_DIR}/alias/../opencv")
_glob_locations(paths names "${OpenCV_SOURCE_DIR}/modules" "${CMAKE_CURRENT_LIST_DIR}/extra")
if(NOT names STREQUAL "core;imgproc;extra")
  message(FATAL_ERROR "Incorrect module discovery: ${names}")
endif()
''', encoding="utf-8")
            command = [shutil.which("cmake"), "-P", str(script)]
            failed = subprocess.run(command, capture_output=True, text=True)
            self.assertNotEqual(failed.returncode, 0, failed.stdout + failed.stderr)
            self.assertIn("Incorrect module discovery: modules;extra", failed.stderr)
            self.assertTrue(opencv.normalize_module_discovery(root))
            fixed = subprocess.run(command, capture_output=True, text=True)
            self.assertEqual(fixed.returncode, 0, fixed.stdout + fixed.stderr)

    def test_package_install_adjustment_is_idempotent_and_preserves_required_files(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            self.assertFalse(opencv.adjust_reduced_package_install(root))
            script = root / "cmake/package/install_package.cmake"
            script.parent.mkdir(parents=True)
            script.write_bytes(PACKAGE_INSTALL_FIXTURE.replace("\n", "\r\n").encode("ascii"))
            self.assertTrue(opencv.adjust_reduced_package_install(root))
            adjusted = script.read_bytes()
            self.assertIn(b'OPTIONAL GLOB "${_loader}/py.typed"', adjusted)
            self.assertIn(b'opencv_python_install("" GLOB "${_loader}/python-3*/cv2*")', adjusted)
            self.assertIn(b'opencv_python_install("" GLOB "${_loader}/__init__.py")', adjusted)
            self.assertIn(b'opencv_python_install("" GLOB "${_loader}/*config*.py")', adjusted)
            self.assertFalse(opencv.adjust_reduced_package_install(root))
            self.assertEqual(script.read_bytes(), adjusted)
            self.assertNotIn(b"\n", adjusted.replace(b"\r\n", b""))
            script.write_text("# Different upstream implementation\n", encoding="utf-8")
            self.assertFalse(opencv.adjust_reduced_package_install(root))

    @unittest.skipUnless(shutil.which("cmake"), "CMake not installed")
    def test_cmake_reduced_install_with_missing_typing_cascades_and_ffmpeg(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            script = root / "cmake/package/install_package.cmake"
            script.parent.mkdir(parents=True)
            script.write_text(PACKAGE_INSTALL_FIXTURE, encoding="utf-8")
            (script.parent / "LICENSE.txt").write_text("license", encoding="utf-8")
            prefix = root / "install"
            loader = prefix / "python/cv2"
            for name in ("python-3/cv2.pyd", "__init__.py", "config.py",
                         "load_config_py3.py", "misc/__init__.py", "utils/__init__.py",
                         "mat_wrapper/__init__.py", "typing/__init__.py", "__init__.pyi"):
                file = loader / name
                file.parent.mkdir(parents=True, exist_ok=True)
                file.write_bytes(name.encode("ascii"))
            command = [shutil.which("cmake"), f"-DCMAKE_INSTALL_PREFIX={prefix.as_posix()}", "-P", str(script)]
            before = subprocess.run(command, capture_output=True, text=True)
            self.assertNotEqual(before.returncode, 0)
            self.assertIn("py.typed", before.stderr)
            shutil.rmtree(prefix / "cv2")
            self.assertTrue(opencv.adjust_reduced_package_install(root))
            after = subprocess.run(command, capture_output=True, text=True)
            self.assertEqual(after.returncode, 0, after.stdout + after.stderr)
            package = prefix / "cv2"
            for required in ("cv2.pyd", "__init__.py", "config.py", "load_config_py3.py",
                             "misc/__init__.py", "utils/__init__.py", "mat_wrapper/__init__.py", "LICENSE.txt"):
                self.assertTrue((package / required).is_file(), required)
            for absent in ("py.typed", "typing", "__init__.pyi", "data", "opencv_videoio_ffmpeg.dll"):
                self.assertFalse((package / absent).exists(), absent)
            # Keep genuinely generated stubs and resources when they are present.
            (loader / "py.typed").touch()
            for name in ("etc/haarcascades/cascade.xml", "bin/opencv_videoio_ffmpeg510.dll"):
                file = prefix / name
                file.parent.mkdir(parents=True, exist_ok=True)
                file.write_text("optional", encoding="utf-8")
            after = subprocess.run(command, capture_output=True, text=True)
            self.assertEqual(after.returncode, 0, after.stdout + after.stderr)
            for present in ("py.typed", "typing/__init__.py", "__init__.pyi",
                            "data/cascade.xml", "opencv_videoio_ffmpeg510.dll"):
                self.assertTrue((package / present).is_file(), present)
            # Optional files do not turn a broken native or loader install into success.
            for required in ("python-3/cv2.pyd", "__init__.py"):
                file = loader / required
                data = file.read_bytes()
                file.unlink()
                failed = subprocess.run(command, capture_output=True, text=True)
                self.assertNotEqual(failed.returncode, 0)
                self.assertIn("Not found:", failed.stderr)
                file.write_bytes(data)

    def test_selects_generator_for_active_visual_studio_version(self):
        capabilities = {"generators": [
            {"name": "Ninja", "platformSupport": False},
            {"name": "Visual Studio 17 2022", "platformSupport": True},
            {"name": "Visual Studio 18 2026", "platformSupport": True},
            {"name": "Visual Studio 19 Synthetic", "platformSupport": True},
        ]}
        for version, expected in (("17.0", "Visual Studio 17 2022"),
                                  ("18.0", "Visual Studio 18 2026"),
                                  ("19.1", "Visual Studio 19 Synthetic")):
            with self.subTest(version=version):
                self.assertEqual(opencv.visual_studio_generator(capabilities,
                    {"VISUALSTUDIOVERSION": version}), expected)
        with self.assertRaisesRegex(RuntimeError, "Visual Studio 20.0"):
            opencv.visual_studio_generator(capabilities, {"VISUALSTUDIOVERSION": "20.0"})
        with self.assertRaisesRegex(RuntimeError, "VisualStudioVersion"):
            opencv.visual_studio_generator(capabilities, {})

    def test_windows_environment_parser_preserves_unicode_and_equals(self):
        result = opencv.parse_environment("=C:=C:\\folder\r\nPath=C:\\Herramientas\\ñ\r\nVSCMD_ARG_TGT_ARCH=x64\r\nOther=a=b\r\n")
        self.assertEqual(result, {"PATH": "C:\\Herramientas\\ñ", "VSCMD_ARG_TGT_ARCH": "x64", "OTHER": "a=b"})

    def test_wheel_identity_and_native_hash(self):
        with tempfile.TemporaryDirectory() as folder:
            wheel = fake_wheel(Path(folder), payload=b"native")
            result = opencv.wheel_details(wheel, VERSION)
            self.assertEqual(result["native_bytes"], 6)
            self.assertEqual(result["native_sha256"], hashlib.sha256(b"native").hexdigest())
            with self.assertRaisesRegex(RuntimeError, "identity"):
                opencv.wheel_details(wheel, "0.0.0")

    def test_cache_reuses_wheel_rebuilds_corruption_and_new_version(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            requirements = root / "requirements-build.txt"
            source = {"filename": "source.tar.gz", "url": "https://files.pythonhosted.org/source.tar.gz", "sha256": "a" * 64}
            def compile_wheel(uv, interpreter, archive, output, cache, env):
                fake_wheel(output, resolve.return_value, payload=f"synthetic {compile.call_count}".encode())
                return ["canonical-module-discovery-paths", "optional-reduced-wheel-assets"]
            with patch.object(opencv, "resolved_version", return_value=VERSION) as resolve, \
                    patch.object(opencv, "native_build_environment", return_value={}) as native, \
                    patch.object(opencv, "source_release", return_value=source) as release, \
                    patch.object(opencv, "download_source", side_effect=lambda src, work: work / src["filename"]), \
                    patch.object(opencv, "build_wheel", side_effect=compile_wheel) as compile, \
                    contextlib.redirect_stdout(io.StringIO()):
                args = ("uv.exe", sys.executable, requirements, root, root / "uv")
                first = opencv.prepare_reduced_wheel(*args)
                cached = opencv.prepare_reduced_wheel(*args)
                self.assertEqual(first, cached)
                self.assertEqual(json.loads(first.manifest.read_text())["source_adjustments"],
                                 ["canonical-module-discovery-paths", "optional-reduced-wheel-assets"])
                self.assertEqual(compile.call_count, 1)
                self.assertEqual(native.call_count, 1)
                self.assertEqual(release.call_count, 1)
                first.path.write_bytes(b"corrupt")
                second = opencv.prepare_reduced_wheel(*args)
                self.assertNotEqual(first.path, second.path)
                self.assertEqual(compile.call_count, 2)
                rebuilt = opencv.prepare_reduced_wheel(*args, rebuild=True)
                self.assertNotEqual(rebuilt.path, second.path)
                self.assertEqual(compile.call_count, 3)
                resolve.return_value = "99.2.0.0"
                updated = opencv.prepare_reduced_wheel(*args)
                self.assertNotEqual(updated.path, rebuilt.path)
                self.assertEqual(compile.call_count, 4)
                self.assertEqual(opencv.prepare_reduced_wheel(*args), updated)
                self.assertEqual(compile.call_count, 4)
                for call in compile.call_args_list:
                    self.assertFalse(call.args[2].parent.exists())
                self.assertFalse(list((root / "opencv").glob("cv-*")))

    def test_failed_native_build_does_not_replace_valid_cache(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source = {"filename": "source.tar.gz", "url": "https://files.pythonhosted.org/source.tar.gz", "sha256": "a" * 64}
            def compile_wheel(uv, interpreter, archive, output, cache, env):
                fake_wheel(output)
                return []
            with patch.object(opencv, "resolved_version", return_value=VERSION), \
                    patch.object(opencv, "native_build_environment", return_value={}), \
                    patch.object(opencv, "source_release", return_value=source), \
                    patch.object(opencv, "download_source", side_effect=lambda src, work: work / src["filename"]), \
                    patch.object(opencv, "build_wheel", side_effect=compile_wheel) as compile, \
                    contextlib.redirect_stdout(io.StringIO()):
                args = ("uv.exe", sys.executable, root / "requirements.txt", root, root / "uv")
                valid = opencv.prepare_reduced_wheel(*args)
                compile.side_effect = subprocess.CalledProcessError(1, "native compiler")
                with self.assertRaises(subprocess.CalledProcessError):
                    opencv.prepare_reduced_wheel(*args, rebuild=True)
                self.assertEqual(opencv.prepare_reduced_wheel(*args), valid)
                self.assertTrue(valid.path.is_file())
                for call in compile.call_args_list:
                    self.assertFalse(call.args[2].parent.exists())
                self.assertFalse(list((root / "opencv").glob("cv-*")))

    def test_verified_installation_records_actual_modules_without_host_paths(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            native = root / "cv2.pyd"
            native.write_bytes(b"reduced binary")
            manifest = root / "build.json"
            manifest.write_text(json.dumps({"version": VERSION, "native_member": "cv2/cv2.pyd",
                                            "native_sha256": hashlib.sha256(b"reduced binary").hexdigest(),
                                            "wheel": "hash/compiled.whl"}), encoding="utf-8")
            dist = SimpleNamespace(version=VERSION, locate_file=lambda name: native)
            cv2 = SimpleNamespace(getBuildInformation=lambda: "  To be built: core imgcodecs imgproc python3\n  Build path: C:/private/path\n")
            with patch.object(opencv.importlib.metadata, "distribution", return_value=dist), \
                    patch.dict(sys.modules, {"cv2": cv2}), contextlib.redirect_stdout(io.StringIO()):
                result = opencv.verify_installed_wheel(manifest)
            self.assertEqual(result["compiled_modules"], ["core", "imgcodecs", "imgproc", "python3"])
            self.assertEqual(result["wheel"], "compiled.whl")
            self.assertNotIn("C:/private/path", json.dumps(result))

    def test_packaging_rejects_an_official_or_wrong_native_binary(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            native = root / "cv2.pyd"
            native.write_bytes(b"wrong binary")
            manifest = root / "build.json"
            manifest.write_text(json.dumps({"version": VERSION, "native_member": "cv2/cv2.pyd",
                                            "native_sha256": hashlib.sha256(b"reduced binary").hexdigest()}), encoding="utf-8")
            dist = SimpleNamespace(version=VERSION, locate_file=lambda name: native)
            with patch.object(opencv.importlib.metadata, "distribution", return_value=dist):
                with self.assertRaisesRegex(RuntimeError, "differs from the locally compiled wheel"):
                    opencv.verify_installed_wheel(manifest)


if __name__ == "__main__":
    unittest.main()
