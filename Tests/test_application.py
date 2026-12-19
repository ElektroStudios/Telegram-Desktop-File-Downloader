"""Regression checks for application metadata, portable settings and download tracking."""
from pathlib import Path
import contextlib
import io
import json
import subprocess
import os
import struct
import sys
import tempfile
import time
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, call, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "Source"))
sys.path.insert(0, str(ROOT))
import app_info
import build
import telegram_desktop_file_downloader as app


class ApplicationInfoTests(unittest.TestCase):
    def test_version_formats(self):
        self.assertEqual(app_info.version_text((1, 2, 3, 42)), "1.2.3.42")
        self.assertEqual(app_info.version_text((1, 2, 3, 42), short=True), "1.2.3")

    def test_title_uses_runtime_version_and_process_bitness(self):
        with patch.object(app_info, "application_version", return_value=(2, 8, 1, 123)):
            self.assertEqual(app_info.window_title_text(), f"{app_info.APP_NAME} 2.8.1 ({struct.calcsize('P') * 8}-bit)")

    def test_source_application_directory(self):
        with patch.object(sys, "frozen", False, create=True):
            self.assertEqual(app_info.application_directory(), ROOT / "Source")
            self.assertEqual(app_info.application_version(), app_info.APP_VERSION)

    def test_frozen_settings_are_not_in_internal_bundle(self):
        with tempfile.TemporaryDirectory() as folder:
            executable = Path(folder) / app_info.EXECUTABLE_NAME
            with patch.object(sys, "frozen", True, create=True), patch.object(sys, "executable", str(executable)):
                self.assertEqual(app_info.application_directory(), Path(folder).resolve())

    def test_resource_uses_same_version(self):
        resource = build.version_resource()
        self.assertIn(f"filevers={app_info.APP_VERSION!r}", resource)
        self.assertIn(f"prodvers={app_info.APP_VERSION!r}", resource)
        self.assertIn(f"'FileVersion', '{app_info.version_text(app_info.APP_VERSION)}'", resource)

    def test_icon_contains_small_and_large_windows_sizes(self):
        from PIL import Image

        with Image.open(app_info.asset_path("App.ico")) as image:
            self.assertEqual(image.format, "ICO")
            self.assertTrue({(16, 16), (32, 32), (48, 48), (256, 256)}.issubset(image.ico.sizes()))


class SmokeReportSecurityTests(unittest.TestCase):
    def test_removed_command_line_path_is_rejected(self):
        with tempfile.TemporaryDirectory() as folder:
            victim = Path(folder) / 'existing.json'
            victim.write_text('preserve me', encoding='utf-8')
            for args in (['--smoke-test', '--smoke-report', str(victim)],
                         ['--smoke-test', '--smoke-report=' + str(victim)],
                         ['--smoke-test', '../outside.json'],
                         ['--smoke-report', str(victim)]):
                with self.subTest(args=args), patch.object(sys, 'argv', ['app', *args]), \
                        patch.object(app, 'run_smoke_test') as smoke, contextlib.redirect_stderr(io.StringIO()):
                    self.assertEqual(app.entrypoint(), 2)
                    smoke.assert_not_called()
                self.assertEqual(victim.read_text(encoding='utf-8'), 'preserve me')

    def test_successful_report_uses_fixed_name_and_isolated_settings(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            user_settings = root / app.SETTINGS_FILENAME
            user_settings.write_text('preserve me', encoding='utf-8')
            result = {'memory': {'startup': {'private_bytes': 123}}}
            with patch.object(app, 'application_directory', return_value=root), \
                    patch.object(app, 'run_gui', return_value=result) as gui, patch.dict(os.environ):
                self.assertEqual(app.run_smoke_test(), 0)
            args, kwargs = gui.call_args
            self.assertEqual(args[0].name, app.SETTINGS_FILENAME)
            self.assertNotEqual(args[0].parent, root)
            self.assertFalse(args[0].parent.exists())
            self.assertEqual(kwargs, {'smoke_test': True})
            self.assertEqual(json.loads((root / app_info.SMOKE_REPORT_FILENAME).read_text(encoding='utf-8')), result)
            self.assertEqual(user_settings.read_text(encoding='utf-8'), 'preserve me')

    def test_existing_report_is_never_overwritten(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            report = root / app_info.SMOKE_REPORT_FILENAME
            report.write_text('preserve me', encoding='utf-8')
            with patch.object(app, 'application_directory', return_value=root), patch.object(app, 'run_gui') as gui:
                with self.assertRaises(FileExistsError):
                    app.run_smoke_test()
                gui.assert_not_called()
            self.assertEqual(report.read_text(encoding='utf-8'), 'preserve me')

    def test_report_hard_link_does_not_overwrite_target(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            target = root / 'existing.json'
            target.write_text('preserve me', encoding='utf-8')
            os.link(target, root / app_info.SMOKE_REPORT_FILENAME)
            with patch.object(app, 'application_directory', return_value=root), patch.object(app, 'run_gui') as gui:
                with self.assertRaises(FileExistsError):
                    app.run_smoke_test()
                gui.assert_not_called()
            self.assertEqual(target.read_text(encoding='utf-8'), 'preserve me')

    def test_failed_smoke_test_writes_diagnostic_to_fixed_report(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            with patch.object(app, 'application_directory', return_value=root), \
                    patch.object(app, 'run_gui', side_effect=RuntimeError('test failure')), \
                    patch.dict(os.environ), contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(app.run_smoke_test(), 1)
            report = json.loads((root / app_info.SMOKE_REPORT_FILENAME).read_text(encoding='utf-8'))
            self.assertIn('RuntimeError: test failure', report['error'])

    def test_builder_moves_report_out_of_bundle_on_success_or_failure(self):
        for fail in (False, True):
            with self.subTest(fail=fail), tempfile.TemporaryDirectory() as folder:
                root = Path(folder)
                bundle = root / 'bundle'
                bundle.mkdir()
                executable = bundle / app_info.EXECUTABLE_NAME
                report = bundle / app_info.SMOKE_REPORT_FILENAME
                payload = {'error': 'failure'} if fail else {'memory': {}}

                def simulate(*args, **kwargs):
                    self.assertEqual(args, (executable, '--smoke-test'))
                    self.assertEqual(kwargs, {})
                    report.write_text(json.dumps(payload), encoding='utf-8')
                    if fail:
                        raise subprocess.CalledProcessError(1, args)

                with patch.object(build, 'REPORTS', root), patch.object(build, 'run', side_effect=simulate):
                    if fail:
                        with contextlib.redirect_stdout(io.StringIO()), self.assertRaises(subprocess.CalledProcessError):
                            build.run_frozen_smoke_test(executable)
                    else:
                        self.assertEqual(build.run_frozen_smoke_test(executable), payload)
                self.assertFalse(report.exists())
                self.assertEqual(json.loads((root / app_info.SMOKE_REPORT_FILENAME).read_text(encoding='utf-8')), payload)


class BuildCompatibilityTests(unittest.TestCase):
    def test_accepts_minimum_and_newer_python_versions(self):
        for version in ((3, 11), (3, 12), (3, 13), (3, 14), (3, 15)):
            with self.subTest(version=version):
                self.assertIsNone(build.build_target_error("nt", "win-amd64", "cpython", version))

    def test_rejects_unsupported_python_and_platforms(self):
        for target in (("nt", "win-amd64", "cpython", (3, 10)),
                       ("nt", "win32", "cpython", (3, 11)),
                       ("nt", "win-arm64", "cpython", (3, 12)),
                       ("posix", "linux-x86_64", "cpython", (3, 12)),
                       ("nt", "win-amd64", "pypy", (3, 11))):
            with self.subTest(target=target):
                self.assertIsNotNone(build.build_target_error(*target))

    def test_uv_uses_isolated_environment_and_selected_python(self):
        command = build.uv_build_command("uv.exe", "C:/Python311/python.exe")
        self.assertEqual(command[:2], ("uv.exe", "run"))
        for flag in ("--no-project", "--isolated", "--no-python-downloads"):
            self.assertIn(flag, command)
        self.assertNotIn("--no-build", command)
        self.assertEqual(command[command.index("--cache-dir") + 1], build.uv_dependency_cache_directory())
        self.assertEqual(command[command.index("--python") + 1], "C:/Python311/python.exe")
        self.assertEqual(command[command.index("--with-requirements") + 1], ROOT / "requirements-build.txt")
        self.assertEqual(command[-3:], ("-B", ROOT / "build.py", "--_build-in-uv"))

    def test_build_caches_are_inside_system_temp(self):
        with tempfile.TemporaryDirectory(prefix="tdfd temp ") as folder:
            temporary = Path(folder)
            with patch.object(build.tempfile, "gettempdir", return_value=folder), \
                    patch.dict(os.environ, {"LOCALAPPDATA": str(temporary / "legacy"),
                                            "UV_CACHE_DIR": str(temporary / "external-uv"),
                                            "PYINSTALLER_CONFIG_DIR": str(temporary / "external-pyinstaller")}):
                root = temporary / "TelegramDesktopFileDownloader"
                self.assertEqual(build.uv_cache_directory(), root / "uv" / build.UV_VERSION)
                self.assertEqual(build.uv_dependency_cache_directory(), root / "uv" / "cache")
                self.assertEqual(build.pyinstaller_cache_directory(), root / "pyinstaller")
                command = build.uv_build_command("uv.exe", sys.executable)
                self.assertEqual(command[command.index("--cache-dir") + 1], root / "uv" / "cache")
                self.assertFalse(root.exists())  # Resolving paths must not create files.

    def test_uv_on_path_skips_bootstrap(self):
        with patch.object(build.shutil, "which", return_value="C:/Tools/uv.exe"), \
                patch.object(build, "uv_cache_directory") as cache, \
                patch.object(build.urllib.request, "urlopen") as download:
            self.assertEqual(build.ensure_uv(), "C:/Tools/uv.exe")
            cache.assert_not_called()
            download.assert_not_called()

    def test_cached_uv_skips_network(self):
        with tempfile.TemporaryDirectory() as folder:
            cache = Path(folder)
            executable = cache / "uv.exe"
            executable.write_bytes(b"cached")
            with patch.object(build.shutil, "which", return_value=None), \
                    patch.object(build, "uv_cache_directory", return_value=cache), \
                    patch.object(build.urllib.request, "urlopen") as download:
                self.assertEqual(build.ensure_uv(), str(executable))
                download.assert_not_called()

    def test_missing_uv_is_downloaded_verified_and_reused(self):
        import hashlib
        import zipfile

        payload = io.BytesIO()
        with zipfile.ZipFile(payload, "w") as archive:
            archive.writestr("uv-x86_64-pc-windows-msvc/uv.exe", b"verified uv")
            archive.writestr("../unrelated.txt", b"not extracted")
        data = payload.getvalue()
        with tempfile.TemporaryDirectory() as folder:
            cache = Path(folder) / "cache"
            with patch.object(build.shutil, "which", return_value=None), \
                    patch.object(build, "uv_cache_directory", return_value=cache), \
                    patch.object(build, "UV_ARCHIVE_SHA256", hashlib.sha256(data).hexdigest()), \
                    patch.object(build.urllib.request, "urlopen", return_value=io.BytesIO(data)) as download, \
                    contextlib.redirect_stderr(io.StringIO()):
                executable = Path(build.ensure_uv())
                self.assertEqual(executable.read_bytes(), b"verified uv")
                self.assertEqual(list(cache.iterdir()), [executable])
                self.assertEqual(build.ensure_uv(), str(executable))
                download.assert_called_once_with(build.UV_ARCHIVE_URL, timeout=build.UV_DOWNLOAD_TIMEOUT)
                self.assertFalse((Path(folder) / "unrelated.txt").exists())

    def test_uv_checksum_mismatch_never_publishes_executable(self):
        with tempfile.TemporaryDirectory() as folder:
            cache = Path(folder)
            with patch.object(build.shutil, "which", return_value=None), \
                    patch.object(build, "uv_cache_directory", return_value=cache), \
                    patch.object(build.urllib.request, "urlopen", return_value=io.BytesIO(b"invalid")), \
                    contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaisesRegex(RuntimeError, "SHA-256"):
                    build.ensure_uv()
            self.assertEqual(list(cache.iterdir()), [])

    def test_main_bootstraps_uv_and_runs_isolated_build(self):
        wheel = build.build_opencv.ReducedWheel(Path("opencv_python_headless-99.1.2.3-cp37-abi3-win_amd64.whl"), Path("build.json"))
        with patch.object(build, "build_target_error", return_value=None), \
                patch.object(build, "ensure_uv", return_value="cached-uv.exe") as ensure, \
                patch.object(build.build_opencv, "prepare_reduced_wheel", return_value=wheel) as prepare, \
                patch.object(build, "run") as run, \
                patch.object(sys, "argv", ["build.py"]), patch.dict(os.environ):
            self.assertEqual(build.main(), 0)
            self.assertEqual(os.environ["PYINSTALLER_CONFIG_DIR"], str(build.pyinstaller_cache_directory()))
        ensure.assert_called_once_with()
        prepare.assert_called_once_with("cached-uv.exe", sys.executable, ROOT / "requirements-build.txt",
                                        build.temporary_build_cache_directory(), build.uv_dependency_cache_directory(), rebuild=False)
        run.assert_called_once_with(*build.uv_build_command("cached-uv.exe", sys.executable, wheel))

    def test_official_opencv_option_does_not_build_native_wheel(self):
        with patch.object(build, "build_target_error", return_value=None), \
                patch.object(build, "ensure_uv", return_value="cached-uv.exe"), \
                patch.object(build.build_opencv, "prepare_reduced_wheel") as prepare, \
                patch.object(build, "run") as run, \
                patch.object(sys, "argv", ["build.py", "--official-opencv"]), patch.dict(os.environ):
            self.assertEqual(build.main(), 0)
        prepare.assert_not_called()
        run.assert_called_once_with(*build.uv_build_command("cached-uv.exe", sys.executable))

    def test_reduced_opencv_failure_is_reported_without_publishing_official_build(self):
        with patch.object(build, "build_target_error", return_value=None), \
                patch.object(build, "ensure_uv", return_value="cached-uv.exe"), \
                patch.object(build.build_opencv, "prepare_reduced_wheel", side_effect=RuntimeError("compiler failed")), \
                patch.object(build, "run") as run, \
                patch.object(sys, "argv", ["build.py"]), patch.dict(os.environ), contextlib.redirect_stderr(io.StringIO()) as output:
            self.assertEqual(build.main(), 1)
        run.assert_not_called()
        self.assertIn("compiler failed", output.getvalue())
        self.assertIn("--official-opencv", output.getvalue())

    def test_publish_archive_keeps_only_final_file(self):
        import zipfile

        with tempfile.TemporaryDirectory() as work, tempfile.TemporaryDirectory() as output:
            bundle, destination = Path(work), Path(output) / "release.zip"
            (bundle / app_info.EXECUTABLE_NAME).write_bytes(b"executable")
            build.publish_archive(bundle, destination)
            self.assertEqual(list(Path(output).iterdir()), [destination])
            with zipfile.ZipFile(destination) as archive:
                self.assertEqual(archive.read(app_info.EXECUTABLE_NAME), b"executable")

    def test_failed_archive_preserves_existing_release_and_cleans_temporary_file(self):
        with tempfile.TemporaryDirectory() as work, tempfile.TemporaryDirectory() as output:
            destination = Path(output) / "release.zip"
            destination.write_bytes(b"previous release")
            with self.assertRaises(RuntimeError):
                build.publish_archive(Path(work), destination)
            self.assertEqual(destination.read_bytes(), b"previous release")
            self.assertEqual(list(Path(output).iterdir()), [destination])

    def test_build_keeps_work_files_outside_checkout_and_cleans_on_failure(self):
        for fail in (False, True):
            with self.subTest(fail=fail), tempfile.TemporaryDirectory() as folder:
                root = Path(folder)
                dist = root / "dist"
                work_paths = []

                def simulate(*args, **kwargs):
                    if "PyInstaller" not in args:
                        return
                    staging = args[args.index("--distpath") + 1]
                    work = args[args.index("--specpath") + 1]
                    self.assertFalse(work.is_relative_to(root))
                    self.assertEqual(staging.parent, work)
                    self.assertEqual(args[args.index("--workpath") + 1].parent, work)
                    self.assertTrue(args[args.index("--version-file") + 1].is_file())
                    work_paths.append(work)
                    if fail:
                        raise subprocess.CalledProcessError(1, args)
                    bundle = staging / build.EXE_STEM
                    bundle.mkdir(parents=True)
                    (bundle / app_info.EXECUTABLE_NAME).write_bytes(b"executable")

                runtime = {"memory": {"startup": {"working_set_bytes": 1, "private_bytes": 1}}}
                with patch.object(build, "ROOT", root), patch.object(build, "DIST", dist), \
                        patch.object(build, "REPORTS", dist / "reports"), \
                        patch.object(build, "run", side_effect=simulate), \
                        patch.object(app_info, "read_windows_file_version", return_value=app_info.APP_VERSION), \
                        patch.object(build, "prune_optional_native_files", return_value={}), \
                        patch.object(build, "run_frozen_smoke_test", return_value=runtime), \
                        patch.object(build, "collect_notices"), contextlib.redirect_stdout(io.StringIO()):
                    if fail:
                        with self.assertRaises(subprocess.CalledProcessError):
                            build.build()
                    else:
                        self.assertTrue(build.build().is_file())
                self.assertEqual(len(work_paths), 1)
                self.assertFalse(work_paths[0].exists())
                self.assertEqual(list(root.iterdir()), [dist])
                self.assertEqual(len(list(dist.glob("*.zip"))), 0 if fail else 1)


    def test_large_distribution_and_memory_measurements_do_not_block_publication(self):
        # Synthetic measurements deliberately exceed the former build ceilings.
        # The physical test archive remains tiny and contains no real user data.
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            dist = root / "dist"
            inventory = {"bytes": 350 * 1024**2, "file_count": 1}
            runtime = {"memory": {"synthetic": {"working_set_bytes": 200 * 1024**2,
                                                  "private_bytes": 1024**3}}}

            def simulate(*args, **kwargs):
                if "PyInstaller" in args:
                    staging = args[args.index("--distpath") + 1]
                    bundle = staging / build.EXE_STEM
                    bundle.mkdir(parents=True)
                    (bundle / app_info.EXECUTABLE_NAME).write_bytes(b"executable")

            with patch.object(build, "ROOT", root), patch.object(build, "DIST", dist), \
                    patch.object(build, "REPORTS", dist / "reports"), \
                    patch.object(build, "run", side_effect=simulate), \
                    patch.object(app_info, "read_windows_file_version", return_value=app_info.APP_VERSION), \
                    patch.object(build, "prune_optional_native_files", return_value={"skipped_reason": "test"}), \
                    patch.object(build, "run_frozen_smoke_test", return_value=runtime), \
                    patch.object(build, "collect_notices"), \
                    patch.object(build, "bundle_inventory", return_value=inventory), \
                    contextlib.redirect_stdout(io.StringIO()) as output:
                archive = build.build()
            self.assertTrue(archive.is_file())
            report = json.loads((dist / "reports" / "distribution-report.json").read_text(encoding="utf-8"))
            self.assertEqual(report["inventory"], inventory)
            self.assertEqual(report["runtime"], runtime)
            self.assertIn("350.00 MiB", output.getvalue())
            self.assertIn("1024.00 MiB", output.getvalue())


class PackagingTests(unittest.TestCase):
    def test_notice_collection_skips_identical_bundled_files_only(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            installed, bundle = root / 'installed', root / 'bundle'
            bundle.mkdir()
            relative = Path('numpy-1.0.dist-info/licenses/numpy')
            same = relative / 'core/LICENSE.txt'
            legacy = relative / 'fft/LICENSE.txt'
            different = relative / 'random/LICENSE.txt'
            missing = relative / 'linalg/LICENSE.txt'
            for item in (same, legacy, different, missing):
                source = installed / item
                source.parent.mkdir(parents=True, exist_ok=True)
                source.write_bytes(b'upstream ' + item.parent.name.encode())
            for item, prefix, content in ((same, bundle / '_internal', (installed / same).read_bytes()),
                                          (legacy, bundle, (installed / legacy).read_bytes()),
                                          (different, bundle / '_internal', b'different license')):
                target = prefix / item
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(content)

            def distribution(name):
                return SimpleNamespace(version='1.0', files=[same, legacy, different, missing] if name == 'numpy' else [],
                                       locate_file=lambda item: installed / item)

            with patch.object(build.importlib.metadata, 'distribution', side_effect=distribution):
                build.collect_notices(bundle)
            notices = bundle / 'ThirdPartyLicenses' / 'numpy'
            self.assertFalse((notices / same).exists())
            self.assertFalse((notices / legacy).exists())
            for item in (different, missing):
                self.assertEqual((notices / item).read_bytes(), (installed / item).read_bytes())
            self.assertEqual((bundle / '_internal' / same).read_bytes(), (installed / same).read_bytes())
            self.assertEqual((bundle / legacy).read_bytes(), (installed / legacy).read_bytes())
            self.assertEqual((bundle / '_internal' / different).read_bytes(), b'different license')
            self.assertIn('numpy==1.0', (bundle / 'ThirdPartyLicenses/versions.txt').read_text(encoding='utf-8'))
            self.assertTrue((bundle / 'THIRD_PARTY_NOTICES.md').is_file())

    def test_exclusions_preserve_required_qt_modules(self):
        for name in ('PySide6.QtCore', 'PySide6.QtGui', 'PySide6.QtWidgets', 'cv2', 'numpy', 'PIL'):
            self.assertNotIn(name, build.EXCLUDED_MODULES)
        for name in ('PySide6.QtCharts', 'PySide6.QtQuick', 'tensorflow', 'scipy', 'PyQt6'):
            self.assertIn(name, build.EXCLUDED_MODULES)

    def test_pruning_preserves_required_binaries_and_targets_unused_plugins(self):
        for name in ('PySide6/Qt6Core.dll', 'PySide6/Qt6Gui.dll', 'PySide6/Qt6Widgets.dll',
                     'PySide6/plugins/platforms/qwindows.dll', 'PySide6/plugins/imageformats/qico.dll',
                     'PySide6/plugins/styles/qmodernwindowsstyle.dll', 'cv2/cv2.pyd', 'numpy.libs/openblas.dll',
                     'Qt6Widgets.dll', 'shiboken6.abi3.dll', 'PIL/_imaging.cp311-win_amd64.pyd'):
            self.assertFalse(build.optional_native_file(Path(name)), name)
        for name in ('PySide6/Qt6Qml.dll', 'PySide6/Qt6Quick.dll', 'PySide6/Qt6Pdf.dll',
                     'PySide6/plugins/platforminputcontexts/qtvirtualkeyboardplugin.dll',
                     'PySide6/plugins/imageformats/qpdf.dll', 'cv2/opencv_videoio_ffmpeg4130_64.dll',
                     'PySide6/opengl32sw.dll', 'Qt6Network.dll', 'Qt6Svg.dll',
                     'PySide6/plugins/platforms/qoffscreen.dll', 'PySide6/plugins/platforms/qminimal.dll',
                     'PySide6/plugins/iconengines/qsvgicon.dll', 'PySide6/plugins/generic/qtuiotouchplugin.dll',
                     'PySide6/plugins/platforms/qdirect2d.dll',
                     *('PIL/'+name+'.cp311-win_amd64.pyd' for name in ('_avif','_webp','_imagingcms','_imagingmath')),
                     *('PySide6/plugins/imageformats/'+name+'.dll' for name in
                       ('qgif','qicns','qjpeg','qsvg','qtga','qtiff','qwbmp','qwebp'))):
            self.assertTrue(build.optional_native_file(Path(name)), name)

    def test_pruning_follows_native_dependency_chains(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            paths = ['app.exe', '_internal/PySide6/Qt6Quick.dll', '_internal/PySide6/Qt6Qml.dll',
                     '_internal/PySide6/Qt6Pdf.dll', '_internal/PySide6/plugins/imageformats/qpdf.dll',
                     '_internal/cv2/opencv_videoio_ffmpeg4130_64.dll']
            for name in paths:
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b'test')
            imports = {'app.exe': {'qt6quick.dll'}, 'qt6quick.dll': {'qt6qml.dll'}, 'qpdf.dll': {'qt6pdf.dll'}}
            with patch.object(build, 'native_imports', side_effect=lambda path: imports.get(path.name.lower(), set())):
                result = build.prune_optional_native_files(root)
            self.assertEqual(result['bytes_saved'], 12)
            self.assertEqual(len(result['retained']), 2)
            self.assertTrue((root / paths[1]).exists())
            self.assertTrue((root / paths[2]).exists())
            self.assertFalse((root / paths[3]).exists())
            self.assertFalse((root / paths[4]).exists())
            self.assertFalse((root / paths[5]).exists())
            inventory = build.bundle_inventory(root)
            self.assertEqual(inventory['bytes'], 12)
            self.assertEqual(inventory['file_count'], 3)

    def test_pruning_leaves_files_untouched_when_native_analysis_fails(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / 'app.exe').write_bytes(b'test')
            candidate = root / 'PySide6' / 'Qt6Qml.dll'
            candidate.parent.mkdir()
            candidate.write_bytes(b'test')
            with patch.object(build, 'native_imports', side_effect=ValueError('bad PE')), \
                    contextlib.redirect_stdout(io.StringIO()) as output:
                result = build.prune_optional_native_files(root)
            self.assertEqual(result['removed'], [])
            self.assertEqual(result['bytes_saved'], 0)
            self.assertIn('bad PE', result['skipped_reason'])
            self.assertIn('Skipping optional native pruning', output.getvalue())
            self.assertTrue(candidate.exists())
            self.assertEqual((root / 'app.exe').read_bytes(), b'test')

    def test_pruning_removes_only_qt_translation_catalogs(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            translation = root / '_internal/PySide6/translations/qtbase_en.qm'
            other = root / '_internal/Other/translations/custom.qm'
            for path in (translation, other):
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b'catalog')
            with patch.object(build, 'native_imports', return_value=set()):
                result = build.prune_optional_native_files(root)
            self.assertEqual(result['translations_removed'], 1)
            self.assertFalse(translation.exists())
            self.assertTrue(other.exists())
            self.assertEqual(result['bytes_saved'], 7)

    def test_numpy_duplicates_are_removed_only_when_identical_and_unneeded_outside_numpy(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            internal = root / '_internal'
            libs = internal / 'numpy.libs'
            core = internal / 'numpy/_core'
            libs.mkdir(parents=True); core.mkdir(parents=True)
            openblas = 'libscipy_openblas64_test.dll'
            runtime = 'msvcp140-hash.dll'
            different = 'different.dll'
            for name in (openblas, runtime, different):
                (libs/name).write_bytes(b'canonical')
                (internal/name).write_bytes(b'canonical' if name != different else b'different')
            numpy_core = core / '_multiarray_umath.pyd'; numpy_core.touch()
            external = internal / 'external.pyd'; external.touch()
            def imports(path):
                if path == numpy_core: return {openblas}
                if path.name == openblas: return {runtime}
                return set()
            with patch.object(build, 'native_imports', side_effect=imports):
                result = build.prune_optional_native_files(root)
            self.assertEqual(set(result['duplicate_dlls_removed']), {'_internal/'+openblas, '_internal/'+runtime})
            self.assertTrue((libs/openblas).exists() and (libs/runtime).exists())
            self.assertTrue((internal/different).exists())
            # External consumer forces the root DLL and its transitive dependency to remain.
            for name in (openblas, runtime):
                (internal/name).write_bytes(b'canonical')
            with patch.object(build, 'native_imports', side_effect=lambda path: {openblas} if path == external else imports(path)):
                result = build.prune_optional_native_files(root)
            self.assertEqual(result['duplicate_dlls_removed'], [])
            self.assertTrue((internal/openblas).exists() and (internal/runtime).exists())

    def test_network_and_svg_retained_when_native_imports_require_them(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            for name in ('app.exe','Qt6Widgets.dll','Qt6Network.dll','Qt6Svg.dll'):
                (root/name).touch()
            imports = {'Qt6Widgets.dll': {'qt6network.dll'}}
            with patch.object(build, 'native_imports', side_effect=lambda path: imports.get(path.name,set())):
                result = build.prune_optional_native_files(root)
            self.assertTrue((root/'Qt6Network.dll').exists())
            self.assertFalse((root/'Qt6Svg.dll').exists())
            self.assertEqual(result['retained'], ['Qt6Network.dll'])

    def run_without_site_hooks(self, code, timeout):
        # Some development environments preload NumPy in sitecustomize. Disable
        # site hooks while preserving the active interpreter's package paths.
        package_paths = [path for path in sys.path if path and Path(path).name == 'site-packages']
        prefix = 'import sys; sys.path.extend(' + repr(package_paths) + ')\n'
        subprocess.run([sys.executable, '-B', '-S', '-c', prefix+code], cwd=ROOT/'Source', check=True, timeout=timeout)

    def test_png_settings_round_trip_does_not_import_numerical_libraries(self):
        code = """
import sys
from PIL import Image, ImageGrab, ImageStat
import telegram_desktop_file_downloader as app
assert 'numpy' not in sys.modules and 'cv2' not in sys.modules
image=Image.new('RGB',(16,12),(15,29,100))
encoded=app.encode_pattern(image)
restored=app.decode_pattern(encoded)
assert restored.tobytes()==image.tobytes()
assert max(ImageStat.Stat(restored).stddev)==0
assert 'numpy' not in sys.modules and 'cv2' not in sys.modules
"""
        self.run_without_site_hooks(code, timeout=30)

    def test_pattern_compatibility_with_existing_opencv_png(self):
        import cv2
        import numpy as np
        import base64
        pattern=np.arange(12*16*3,dtype=np.uint8).reshape((12,16,3))
        ok, png=cv2.imencode('.png', cv2.cvtColor(pattern,cv2.COLOR_RGB2BGR))
        self.assertTrue(ok)
        decoded=app.decode_pattern(base64.b64encode(png.tobytes()).decode('ascii'))
        self.assertTrue(np.array_equal(app.rgb_array(decoded,np),pattern))
        ok=np.array_equal(cv2.cvtColor(cv2.imdecode(np.frombuffer(base64.b64decode(app.encode_pattern(decoded)),dtype=np.uint8),cv2.IMREAD_COLOR),cv2.COLOR_BGR2RGB),pattern)
        self.assertTrue(ok)

    def test_backend_sets_thread_limits_before_import(self):
        code = """
import os, sys
import telegram_desktop_file_downloader as app
assert 'numpy' not in sys.modules and 'cv2' not in sys.modules
os.environ['OPENBLAS_NUM_THREADS']='16'
cv2,np=app.recognition_backend()
assert os.environ['OPENBLAS_NUM_THREADS']=='1'
assert os.environ['OPENBLAS_DEFAULT_NUM_THREADS']=='1'
assert cv2.getNumThreads() <= 4
assert app.recognition_backend() == (cv2,np)
"""
        self.run_without_site_hooks(code, timeout=60)

    def test_rgb_array_preserves_pixels_without_mutable_copy(self):
        from PIL import Image
        import numpy as np

        image = Image.new('RGB', (12, 8), (9, 42, 127))
        result = app.rgb_array(image, np)
        self.assertEqual(result.shape, (8, 12, 3))
        self.assertEqual(result[0, 0].tolist(), [9, 42, 127])
        self.assertFalse(result.flags.writeable)
        self.assertTrue(np.array_equal(result, app.rgb_array(image.convert('RGBA'), np)))


class SplitterLayoutTests(unittest.TestCase):
    def test_default_layout_prioritizes_controls(self):
        self.assertEqual(app.restored_splitter_sizes({}), [600, 400])

    def test_legacy_widths_follow_their_original_panels(self):
        self.assertEqual(app.restored_splitter_sizes({'splitter_sizes': [560, 440]}), [440, 560])

    def test_layout_round_trip_preserves_settings_format(self):
        for widths in ([600, 400], [350, 900], [100, 100]):
            with self.subTest(widths=widths):
                stored = app.stored_splitter_sizes(widths)
                self.assertEqual(stored, widths[::-1])
                self.assertEqual(app.restored_splitter_sizes({'splitter_sizes': stored}), widths)

    def test_invalid_widths_fall_back_to_defaults(self):
        for sizes in (None, [], [1], [1, 2, 3], ['invalid', 400], [None, 400], [float('inf'), 400]):
            with self.subTest(sizes=sizes):
                self.assertEqual(app.restored_splitter_sizes({'splitter_sizes': sizes}), [600, 400])
        self.assertEqual(app.restored_splitter_sizes({'splitter_sizes': [10, 0]}), [100, 100])


class AutomationStatsTests(unittest.TestCase):
    def test_initial_and_reset_statistics(self):
        stats = app.AutomationStats()
        self.assertEqual(stats.labels(100), ('Downloaded: 0', 'Active: 00:00:00'))
        stats.begin(100)
        stats.confirm(1234)
        stats.finish(105)
        self.assertEqual(stats.labels(200), ('Downloaded: 1,234', 'Active: 00:00:05'))
        stats.begin(250)
        self.assertEqual(stats.labels(250), ('Downloaded: 0', 'Active: 00:00:00'))

    def test_elapsed_excludes_pauses_and_freezes_at_finish(self):
        stats = app.AutomationStats()
        stats.begin(10)
        stats.pause(20)
        stats.pause(25)
        self.assertEqual(stats.labels(80), ('Downloaded: 0', 'Active: 00:00:10'))
        stats.resume(90)
        stats.resume(92)
        self.assertEqual(stats.elapsed_seconds(95), 15)
        stats.finish(100)
        stats.finish(120)
        stats.resume(150)
        self.assertEqual(stats.elapsed_seconds(200), 20)

    def test_count_is_monotonic_and_uses_english_grouping(self):
        stats = app.AutomationStats()
        stats.begin(0)
        stats.confirm(1234567)
        stats.confirm(1234566)
        stats.confirm(1234567)
        self.assertEqual(stats.labels(100*3600+61), ('Downloaded: 1,234,567', 'Active: 100:01:01'))
        stats.finish(100*3600+61)
        stats.confirm(1234568)
        self.assertEqual(stats.completed, 1234567)

    def test_stopping_while_paused_keeps_active_time(self):
        stats = app.AutomationStats()
        stats.begin(10)
        stats.pause(15)
        stats.finish(100)
        self.assertEqual(stats.labels(500), ('Downloaded: 0', 'Active: 00:00:05'))


class RegressionTests(unittest.TestCase):
    def test_unchanged_scrolls_factory_default_is_ten(self):
        self.assertEqual(app.ADVANCED_DEFAULTS["MAX_UNCHANGED_SCROLLS"], 10)
        self.assertEqual(app.validated_advanced_settings({})["MAX_UNCHANGED_SCROLLS"], 10)

    def test_saved_unchanged_scrolls_setting_is_preserved(self):
        for value in (5, 15, 100):
            with self.subTest(value=value):
                settings = {"advanced_settings": {"MAX_UNCHANGED_SCROLLS": value}}
                self.assertEqual(app.validated_advanced_settings(settings)["MAX_UNCHANGED_SCROLLS"], value)

    def test_settings_writer_does_not_rewrite_unchanged_data(self):
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / app.SETTINGS_FILENAME
            writer = app.SettingsWriter(target)
            data = {"version": 1, "download_directory": "D:/Telegram", "patterns": []}
            self.assertTrue(writer.save(data))
            self.assertFalse(writer.save(data))
            self.assertEqual(app.load_settings(target), (data, None))
            target.unlink()
            self.assertTrue(writer.save(data))

    def test_legacy_settings_are_preserved(self):
        values = app.validated_advanced_settings({"file_unlock_confirm_seconds": 4, "download_delay": 0.5})
        self.assertEqual(values["FILE_UNLOCK_CONFIRM_SECONDS"], 4)
        self.assertEqual(values["DOWNLOAD_DELAY"], 0.5)

    def test_notification_parser_rejects_overflow(self):
        with self.assertRaises(RuntimeError):
            app.notification_events(b"", Path("downloads"))

    def test_notification_parser_handles_unicode_names(self):
        name = "Wallpaper (1) ñ.jpg"
        encoded = name.encode("utf-16-le")
        data = struct.pack("<III", 0, 1, len(encoded)) + encoded
        self.assertEqual(app.notification_events(data, Path("downloads")), [(app.FILE_ACTION_ADDED, Path("downloads") / name)])

    def test_idle_polling_never_scans_the_directory(self):
        class Watcher:
            k = None
            def drain(self, check_abort):
                return []
        with tempfile.TemporaryDirectory() as folder:
            directory = Path(folder)
            (directory / "existing.jpg").write_bytes(b"old")
            index = app.DownloadDirectoryIndex(directory, Watcher(), lambda: None, lambda _: None)
            with patch.object(app, "exclusive_file_status", side_effect=AssertionError("Existing files must not be opened")):
                index.initialize()
            with patch.object(app.os, "scandir", side_effect=AssertionError("Unexpected rescan")), patch.object(app, "file_state", side_effect=AssertionError("Unexpected metadata lookup")):
                for _ in range(100):
                    index.begin()
                    self.assertEqual(index.poll(), ({}, False))

    def test_opencv_detects_two_distinct_patterns_in_reading_order(self):
        import cv2
        import numpy as np

        rng = np.random.default_rng(42)
        frame = np.zeros((160, 180, 3), dtype=np.uint8)
        text = rng.integers(0, 256, size=(12, 42, 3), dtype=np.uint8)
        circular = rng.integers(0, 256, size=(30, 30, 3), dtype=np.uint8)
        frame[90:102, 10:52] = text
        frame[20:50, 80:110] = circular
        matches = app.all_matches(frame, (text, circular), cv2, np)
        self.assertEqual([match[1:] for match in matches], [(80, 20, 30, 30), (10, 90, 42, 12)])

    def test_selection_reaches_image_edges(self):
        self.assertEqual(app.preview_selection_bounds((0, 0), (100, 80), 100, 80), (0, 0, 100, 80))
        self.assertEqual(app.preview_selection_bounds((101, 81), (98.2, 78.4), 100, 80), (98, 78, 100, 80))

    def test_zoom_scroll_preserves_original_image_coordinate(self):
        # The old image point was x=240. At 2x it lies at 480+8 within
        # the canvas. With a scroll offset of 100, its viewport x is 388.
        self.assertEqual(app.preview_zoom_scroll_value(100, 8 - 100, 240, 2, 388), 100)
        # Zooming to 3x must scroll an extra 240 pixels to keep it fixed.
        self.assertEqual(app.preview_zoom_scroll_value(100, 8 - 100, 240, 3, 388), 340)
        # Zooming back out returns to the previous scroll position.
        self.assertEqual(app.preview_zoom_scroll_value(340, 8 - 340, 240, 2, 388), 100)

    def test_zoom_scroll_accounts_for_centered_image_and_changed_viewport(self):
        self.assertEqual(app.preview_zoom_scroll_value(0, 50, 100, 3, 300), 50)
        self.assertEqual(app.preview_zoom_scroll_value(100, -92, 100, 3, 292), 16)
        # A negative result is intentional: the scrollbar clamps it to zero.
        self.assertEqual(app.preview_zoom_scroll_value(0, 20, 10, 1, 100), -70)

    def test_zoom_step_is_ten_percentage_points(self):
        self.assertAlmostEqual(app.PREVIEW_ZOOM_STEP, 0.1)
        self.assertAlmostEqual(app.clamp_preview_zoom(1.0 + app.PREVIEW_ZOOM_STEP), 1.1)
        self.assertAlmostEqual(app.clamp_preview_zoom(1.0 - app.PREVIEW_ZOOM_STEP), 0.9)

    def test_zoom_limits(self):
        self.assertEqual(app.clamp_preview_zoom(0), 0.5)
        self.assertEqual(app.clamp_preview_zoom(9), 8.0)


class DownloadDirectionTests(unittest.TestCase):
    def test_selects_live_control_by_vertical_direction(self):
        top_left = (0.95, 10, 10, 8, 8)
        top_right = (0.99, 40, 10, 8, 8)
        bottom_left = (0.94, 15, 70, 8, 8)
        bottom_right = (1.0, 40, 70, 8, 8)
        matches = [bottom_right, top_right, bottom_left, top_left]
        self.assertEqual(app.next_download_control(matches), top_left)
        self.assertEqual(app.next_download_control(matches, 'down'), top_left)
        self.assertEqual(app.next_download_control(matches, 'up'), bottom_left)
        self.assertEqual(app.next_download_control([bottom_right, top_right], 'up'), bottom_right)
        self.assertIsNone(app.next_download_control([], 'up'))

    def test_automation_uses_download_order_independently_of_scroll(self):
        import numpy as np

        frame = np.zeros((100, 100, 3), dtype=np.uint8)
        matches = [(0.96, 10, 10, 8, 8), (0.98, 20, 70, 8, 8)]
        for scroll_direction in ('older', 'newer'):
            for download_direction, expected in (('down', (14, 14, 1)), ('up', (24, 74, 1))):
                with self.subTest(scroll=scroll_direction, download=download_direction):
                    user32 = MagicMock()
                    user32.RegisterHotKey.return_value = True
                    user32.PeekMessageW.return_value = False
                    user32.GetForegroundWindow.return_value = 1
                    user32.IsIconic.return_value = False
                    gui = MagicMock()
                    gui.click.side_effect = app.UserAbort('End after the first click')
                    watcher = MagicMock()
                    watcher.__enter__.return_value = watcher
                    index = MagicMock()
                    with patch.object(app, 'WindowsDirectoryWatcher', return_value=watcher), \
                            patch.object(app, 'DownloadDirectoryIndex', return_value=index), \
                            patch.object(app, 'window_bounds', return_value=(0, 0, 100, 100)), \
                            patch.object(app, 'pointer_parking_position', return_value=None), \
                            patch.object(app, 'rgb_array', return_value=frame), \
                            patch.object(app, 'live_preview_matches', return_value=(2, 2, 2)), \
                            patch.object(app, 'all_matches', side_effect=[[], matches]), \
                            patch.object(app, 'target_similarity', return_value=1.0), \
                            patch.object(app, 'stationary_frame', return_value=False), \
                            patch.object(app, 'SCROLL_DELAY', 0), \
                            patch.object(app, 'CLICK_DELAY', 0):
                        with self.assertRaises(app.UserAbort):
                            app.automate(gui, None, np, user32, 1, (0, 0, 100, 100),
                                         (0, 0, 100, 100), (), None, Path('.'), lambda _: None,
                                         direction=scroll_direction, download_direction=download_direction)
                    gui.scroll_in_window.assert_called_once_with(app.scroll_parameters(scroll_direction)[0], 1)
                    gui.click.assert_called_once_with(*expected)
                    self.assertEqual(user32.UnregisterHotKey.call_args_list, [call(None, 2), call(None, 1)])


class ConcurrentDownloadTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.events = []
        self.watcher = MagicMock()
        self.watcher.drain.side_effect = self.drain
        self.index = app.DownloadDirectoryIndex(self.directory, self.watcher, lambda: None, lambda _: None)

    def drain(self, check_abort):
        check_abort()
        events, self.events = self.events, []
        return events

    def path(self, name):
        return self.directory / name

    def record(self, action, path):
        self.events.append((action, path))

    def create(self, name, data=b'file'):
        path = self.path(name)
        path.write_bytes(data)
        self.record(app.FILE_ACTION_ADDED, path)
        return path

    def rename(self, old, new):
        old.rename(new)
        self.record(app.FILE_ACTION_RENAMED_OLD_NAME, old)
        self.record(app.FILE_ACTION_RENAMED_NEW_NAME, new)

    def test_existing_manual_downloads_do_not_block_or_count(self):
        manual = self.path('manual.mp4')
        partial = self.path('manual2.part')
        manual.write_bytes(b'old')
        partial.write_bytes(b'partial')
        with patch.object(app, 'exclusive_file_status', side_effect=AssertionError('Do not probe background files')):
            with manual.open('ab') as transfer:
                self.index.initialize()
                self.index.begin()
                transfer.write(b'more data')
                transfer.flush()
                self.record(app.FILE_ACTION_MODIFIED, manual)
                partial.write_bytes(b'longer partial')
                self.record(app.FILE_ACTION_MODIFIED, partial)
                self.assertEqual(self.index.poll(), ({}, False))
                auto = self.create('automatic.part')
                changed, pending = self.index.poll()
                self.assertEqual(set(changed), {auto})
                self.assertTrue(pending)
                self.rename(partial, self.path('manual2.mp4'))
                final = self.path('automatic.jpg')
                self.rename(auto, final)
                changed, pending = self.index.poll()
                self.assertEqual(set(changed), {final})
                self.assertFalse(pending)

    def test_automation_confirms_only_its_file_during_manual_transfers(self):
        import itertools
        import numpy as np

        manual = self.path('manual.mp4')
        partial = self.path('manual2.part')
        manual.write_bytes(b'manual')
        partial.write_bytes(b'partial')
        automated = self.path('automatic.jpg')
        self.watcher.__enter__.return_value = self.watcher
        gui = MagicMock()
        user32 = MagicMock()
        user32.RegisterHotKey.return_value = True
        user32.PeekMessageW.return_value = False
        user32.GetForegroundWindow.return_value = 1
        user32.IsIconic.return_value = False
        stop = threading.Event()
        confirmed = []
        frame = np.zeros((100, 100, 3), dtype=np.uint8)
        clock = itertools.count(0.0, 0.5)

        def click(*args):
            manual.write_bytes(b'manual still downloading')
            partial.write_bytes(b'partial still downloading')
            self.record(app.FILE_ACTION_MODIFIED, manual)
            self.record(app.FILE_ACTION_MODIFIED, partial)
            self.create(automated.name)

        def progress(kind, value, now):
            if kind == 'downloaded':
                confirmed.append(value)
                stop.set()

        def exclusive(path, kernel32):
            self.assertEqual(path, automated)
            return True, 'exclusive open succeeded'

        gui.click.side_effect = click
        with patch.object(app, 'WindowsDirectoryWatcher', return_value=self.watcher), \
                patch.object(app, 'window_bounds', return_value=(0, 0, 100, 100)), \
                patch.object(app, 'pointer_parking_position', return_value=(95, 95)), \
                patch.object(app, 'rgb_array', return_value=frame), \
                patch.object(app, 'live_preview_matches', return_value=(1, 1, 1)), \
                patch.object(app, 'all_matches', return_value=[(1.0, 10, 10, 8, 8)]), \
                patch.object(app, 'target_similarity', side_effect=lambda *args: 0.0 if gui.click.called else 1.0), \
                patch.object(app, 'exclusive_file_status', side_effect=exclusive), \
                patch.object(app.time, 'monotonic', side_effect=lambda: next(clock)), \
                patch.object(app.time, 'sleep'):
            with self.assertRaises(app.UserAbort):
                app.automate(gui, None, np, user32, 1, (0, 0, 100, 100),
                             (0, 0, 100, 100), (), None, self.directory, lambda _: None,
                             stop_event=stop, on_progress=progress)
        self.assertEqual(confirmed, [1])
        gui.click.assert_called_once()
        self.assertTrue(partial.is_file())
        self.assertEqual(user32.UnregisterHotKey.call_args_list, [call(None, 2), call(None, 1)])


    def test_manual_pause_preserves_inflight_transfer_and_suspends_timeouts(self):
        import numpy as np

        user32 = MagicMock()
        user32.GetForegroundWindow.return_value = 1
        user32.IsIconic.return_value = False
        messages = []
        GlobalHotkeyTests.enqueue_messages(user32, messages)
        self.watcher.__enter__.return_value = self.watcher
        gui = MagicMock()
        frame = np.zeros((100, 100, 3), dtype=np.uint8)
        stop = threading.Event()
        events = []
        logs = []
        clock = [0.0]
        final = self.path('automatic.jpg')
        manual = self.path('background.part')
        manual.write_bytes(b'background')
        partial = self.path('automatic.part')
        pause_at = [None]
        resumed_at = [None]
        confirmation_probes = []
        def click(*_):
            self.create(partial.name)
        def sleep(seconds):
            clock[0] += max(seconds, 0.000001)
            self.assertLess(clock[0], 10, 'Automation did not complete in simulated time')
            if pause_at[0] is not None and resumed_at[0] is None:
                gui.click.assert_called_once()
                gui.scroll_in_window.assert_not_called()
                self.assertNotIn(('downloaded', 1), events)
                # Both the background transfer and the automatic transfer may
                # rename while paused. Only the latter belongs to this click.
                if partial.exists():
                    self.rename(partial, final)
                    self.rename(manual, self.path('background.mp4'))
                if clock[0] - pause_at[0] >= 5:
                    messages.append(2)
            elif gui.click.called and pause_at[0] is None:
                messages.append(2)
        def report(kind, value, now):
            events.append((kind, value))
            if kind == 'paused':
                pause_at[0] = now
            elif kind == 'running' and pause_at[0] is not None:
                resumed_at[0] = now
            elif kind == 'downloaded':
                stop.set()
        def exclusive(path, _):
            self.assertEqual(path, final)
            self.assertIsNotNone(resumed_at[0])
            confirmation_probes.append(clock[0])
            return True, 'exclusive open succeeded'
        gui.click.side_effect = click
        with patch.object(app, 'WindowsDirectoryWatcher', return_value=self.watcher), \
                patch.object(app, 'window_bounds', return_value=(0, 0, 100, 100)), \
                patch.object(app, 'pointer_parking_position', return_value=None), \
                patch.object(app, 'rgb_array', return_value=frame), \
                patch.object(app, 'live_preview_matches', return_value=(1, 1, 1)), \
                patch.object(app, 'all_matches', return_value=[(1.0, 10, 10, 8, 8)]), \
                patch.object(app, 'target_similarity', side_effect=lambda *args: 0.0 if gui.click.called else 1.0), \
                patch.object(app, 'exclusive_file_status', side_effect=exclusive), \
                patch.multiple(app, CLICK_DELAY=0, FOCUS_RESUME_DELAY=0, FILE_POLL_INTERVAL=0.05,
                               FILE_UNLOCK_CONFIRM_SECONDS=0.1, DOWNLOAD_MAX_TIMEOUT=0.5,
                               DOWNLOAD_IDLE_TIMEOUT=0.5), \
                patch.object(app.time, 'monotonic', side_effect=lambda: clock[0]), \
                patch.object(app.time, 'sleep', side_effect=sleep):
            with self.assertRaises(app.UserAbort):
                app.automate(gui, None, np, user32, 1, (0, 0, 100, 100),
                             (0, 0, 100, 100), (), None, self.directory, logs.append,
                             stop_event=stop, on_progress=report)
        self.assertEqual(events, [('running', None), ('paused', 'manual'), ('running', None), ('downloaded', 1)])
        self.assertGreaterEqual(resumed_at[0] - pause_at[0], 5)
        self.assertGreaterEqual(confirmation_probes[-1] - confirmation_probes[0], 0.099)
        self.assertEqual(sum(log == '[1] automatic.jpg' for log in logs), 1)
        gui.click.assert_called_once()
        gui.scroll_in_window.assert_not_called()

    def test_background_rename_split_across_click_boundary(self):
        old = self.path('manual.part')
        old.write_bytes(b'manual transfer')
        self.index.initialize()
        new = self.path('manual.mp4')
        old.rename(new)
        self.record(app.FILE_ACTION_RENAMED_OLD_NAME, old)
        self.index.begin()
        self.record(app.FILE_ACTION_RENAMED_NEW_NAME, new)
        auto = self.create('automatic.jpg')
        changed, pending = self.index.poll()
        self.assertEqual(set(changed), {auto})
        self.assertFalse(pending)

    def test_automatic_rename_split_across_polls(self):
        self.index.begin()
        partial = self.create('automatic.part')
        self.assertTrue(self.index.poll()[1])
        final = self.path('automatic.jpg')
        partial.rename(final)
        self.record(app.FILE_ACTION_RENAMED_OLD_NAME, partial)
        self.assertEqual(self.index.poll(), ({}, True))
        self.record(app.FILE_ACTION_RENAMED_NEW_NAME, final)
        changed, pending = self.index.poll()
        self.assertEqual(set(changed), {final})
        self.assertFalse(pending)

    def test_preclick_file_and_previous_automatic_file_are_background(self):
        self.index.initialize()
        manual = self.create('manual.mp4')
        self.index.begin()
        manual.write_bytes(b'manual growth')
        self.record(app.FILE_ACTION_MODIFIED, manual)
        first = self.create('automatic1.jpg')
        self.assertEqual(set(self.index.poll()[0]), {first})
        self.index.begin()
        first.write_bytes(b'changed after completion')
        self.record(app.FILE_ACTION_MODIFIED, first)
        second = self.create('automatic2.jpg')
        self.assertEqual(set(self.index.poll()[0]), {second})

    def test_removed_name_can_be_used_by_new_download(self):
        existing = self.path('reused.jpg')
        existing.write_bytes(b'old')
        self.index.begin()
        existing.unlink()
        self.record(app.FILE_ACTION_REMOVED, existing)
        self.create(existing.name)
        self.assertEqual(set(self.index.poll()[0]), {existing})

    def test_unmatched_new_rename_and_unknown_modification_are_not_candidates(self):
        self.index.begin()
        manual = self.path('manual.mp4')
        manual.write_bytes(b'manual')
        self.record(app.FILE_ACTION_RENAMED_NEW_NAME, manual)
        other = self.path('other.mp4')
        other.write_bytes(b'other')
        self.record(app.FILE_ACTION_MODIFIED, other)
        self.assertEqual(self.index.poll(), ({}, False))

    def test_parser_preserves_order_and_repeated_path_events(self):
        records = [(app.FILE_ACTION_ADDED, 'automatic.part'),
                   (app.FILE_ACTION_MODIFIED, 'automatic.part'),
                   (app.FILE_ACTION_RENAMED_OLD_NAME, 'automatic.part'),
                   (app.FILE_ACTION_RENAMED_NEW_NAME, 'automatic.jpg')]
        buffer = bytearray()
        for number, (action, name) in enumerate(records):
            encoded = name.encode('utf-16-le')
            size = 12 + len(encoded)
            offset = (size + 3) & ~3 if number < len(records) - 1 else 0
            buffer += struct.pack('<III', offset, action, len(encoded)) + encoded
            if offset:
                buffer += b'\0' * (offset - size)
        self.assertEqual(app.notification_events(bytes(buffer), self.directory),
                         [(action, self.path(name)) for action, name in records])

    def test_two_new_files_remain_distinct_candidates(self):
        self.index.begin()
        first = self.create('automatic.jpg')
        second = self.create('unidentified.jpg')
        self.assertEqual(set(self.index.poll()[0]), {first, second})

    def test_old_rename_does_not_get_attributed_to_new_automatic_file(self):
        self.index.begin()
        manual = self.path('existing.part')
        # An unobserved background file must not become a candidate on rename.
        manual.write_bytes(b'manual')
        self.record(app.FILE_ACTION_MODIFIED, manual)
        auto = self.create('automatic.part')
        self.index.poll()
        self.record(app.FILE_ACTION_RENAMED_OLD_NAME, manual)
        self.record(app.FILE_ACTION_RENAMED_OLD_NAME, auto)
        with self.assertRaisesRegex(RuntimeError, 'Overlapping rename'):
            self.index.poll()


class GlobalHotkeyTests(unittest.TestCase):
    @staticmethod
    def enqueue_messages(user32, messages):
        def peek(pointer, *_):
            if not messages:
                return False
            pointer._obj.wParam = messages.pop(0)
            return True
        user32.PeekMessageW.side_effect = peek

    def test_defaults_and_legacy_settings(self):
        self.assertEqual(app.restored_hotkeys({'version': 1}), app.DEFAULT_HOTKEYS)
        self.assertEqual(app.check_hotkey_settings(app.DEFAULT_HOTKEYS),
                         {'stop': (3, 0x79), 'pause': (3, 0x78)})

    def test_custom_hotkeys_round_trip(self):
        custom = {'stop': 'Ctrl+Shift+F8', 'pause': 'Meta+Alt+P'}
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / app.SETTINGS_FILENAME
            app.save_settings({'version': 1, 'hotkeys': custom}, path)
            loaded, error = app.load_settings(path)
            self.assertIsNone(error)
            self.assertEqual(app.restored_hotkeys(loaded), custom)
        self.assertEqual(app.check_hotkey_settings(custom),
                         {'stop': (6, 0x77), 'pause': (9, ord('P'))})
        self.assertIn('Win+Alt+P', app.hotkey_summary(custom))

    def test_invalid_or_duplicate_hotkeys_recover(self):
        for invalid in (None, '', 'Ctrl', 'Ctrl+F1, Ctrl+F2', 'Ctrl+Ctrl+F1',
                        'Alt+Unknown', 'Num+1', 'Ctrl++', 123):
            with self.subTest(invalid=invalid):
                with self.assertRaises(ValueError):
                    app.hotkey_binding(invalid)
                self.assertEqual(app.restored_hotkeys({'hotkeys': {'stop': invalid}}),
                                 app.DEFAULT_HOTKEYS)
        duplicate = {'stop': 'Ctrl+Alt+F9', 'pause': 'Alt+Ctrl+F9'}
        with self.assertRaisesRegex(ValueError, 'different'):
            app.check_hotkey_settings(duplicate)
        self.assertEqual(app.restored_hotkeys({'hotkeys': duplicate}), app.DEFAULT_HOTKEYS)

    def test_register_toggle_stop_and_release_both_keys(self):
        user32 = MagicMock()
        messages = []
        self.enqueue_messages(user32, messages)
        custom = {'stop': 'Ctrl+Shift+F8', 'pause': 'Meta+Alt+P'}
        with app.global_hotkeys(user32, custom) as check:
            self.assertEqual(user32.RegisterHotKey.call_args_list,
                             [call(None, 1, 0x4006, 0x77), call(None, 2, 0x4009, ord('P'))])
            self.assertFalse(check())
            messages.append(2)
            self.assertTrue(check())
            self.assertTrue(check())
            messages.append(2)
            self.assertFalse(check())
            messages.extend([2, 1, 2])
            with self.assertRaises(app.UserAbort):
                check()
        self.assertEqual(user32.UnregisterHotKey.call_args_list, [call(None, 2), call(None, 1)])

    def test_registration_conflict_cleans_up_partial_registration(self):
        for outcomes, expected, action in (([False], [], 'stop'),
                                            ([True, False], [call(None, 1)], 'pause')):
            with self.subTest(action=action):
                user32 = MagicMock()
                user32.RegisterHotKey.side_effect = outcomes
                with self.assertRaisesRegex(RuntimeError, f'global {action} hotkey'):
                    with app.global_hotkeys(user32):
                        self.fail('Automation started without both hotkeys')
                self.assertEqual(user32.UnregisterHotKey.call_args_list, expected)

    def test_manual_pause_requires_explicit_resume_and_foreground(self):
        user32 = MagicMock()
        user32.GetForegroundWindow.return_value = 1
        user32.IsIconic.return_value = False
        messages = [2]
        self.enqueue_messages(user32, messages)
        gui = MagicMock()
        watcher = MagicMock()
        watcher.__enter__.return_value = watcher
        events = []
        waits = []
        def sleep(_):
            self.assertFalse(gui.click.called)
            self.assertFalse(gui.scroll_in_window.called)
            waits.append(1)
            if len(waits) == 1:
                # Losing and regaining focus must not release a manual pause.
                user32.GetForegroundWindow.return_value = 2
            elif len(waits) == 2:
                user32.GetForegroundWindow.return_value = 1
            elif len(waits) == 3:
                user32.GetForegroundWindow.return_value = 2
                messages.append(2)  # Resume while Telegram is not foreground.
            elif len(waits) == 4:
                user32.GetForegroundWindow.return_value = 1
            else:
                self.fail('Pause did not resume')
        def report(kind, value, now):
            events.append((kind, value))
            if kind == 'running':
                messages.append(1)
        with patch.object(app, 'WindowsDirectoryWatcher', return_value=watcher), \
                patch.object(app, 'window_bounds', return_value=(0, 0, 100, 100)), \
                patch.object(app, 'FOCUS_RESUME_DELAY', 0), \
                patch.object(app.time, 'sleep', side_effect=sleep):
            with self.assertRaises(app.UserAbort):
                app.automate(gui, None, None, user32, 1, (0, 0, 100, 100),
                             (0, 0, 100, 100), (), None, Path('.'), lambda _: None,
                             on_progress=report)
        self.assertEqual(events, [('paused', 'manual'), ('paused', None), ('running', None)])
        self.assertEqual(len(waits), 4)
        self.assertEqual(user32.UnregisterHotKey.call_args_list, [call(None, 2), call(None, 1)])
        watcher.__exit__.assert_called_once()
        gui.click.assert_not_called()
        gui.scroll_in_window.assert_not_called()

    def test_global_stop_during_manual_pause_releases_resources(self):
        user32 = MagicMock()
        user32.GetForegroundWindow.return_value = 1
        user32.IsIconic.return_value = False
        messages = [2]
        self.enqueue_messages(user32, messages)
        watcher = MagicMock()
        watcher.__enter__.return_value = watcher
        gui = MagicMock()
        def progress(kind, value, now):
            self.assertEqual((kind, value), ('paused', 'manual'))
            messages.append(1)
        with patch.object(app, 'WindowsDirectoryWatcher', return_value=watcher), \
                patch.object(app.time, 'sleep'):
            with self.assertRaises(app.UserAbort):
                app.automate(gui, None, None, user32, 1, (0, 0, 100, 100),
                             (0, 0, 100, 100), (), None, Path('.'), lambda _: None,
                             on_progress=progress)
        self.assertEqual(user32.UnregisterHotKey.call_args_list, [call(None, 2), call(None, 1)])
        watcher.__exit__.assert_called_once()
        gui.click.assert_not_called()
        gui.scroll_in_window.assert_not_called()


class AutomationShutdownTests(unittest.TestCase):
    def test_focus_pause_cancellation_releases_hotkey_and_watcher(self):
        user32 = MagicMock()
        user32.RegisterHotKey.return_value = True
        user32.PeekMessageW.return_value = False
        user32.GetForegroundWindow.return_value = 2  # Telegram is not foreground.
        gui = MagicMock()
        stop = threading.Event()
        watcher = MagicMock()
        watcher.__enter__.return_value = watcher
        progress = []

        def on_progress(kind, value, now):
            progress.append(kind)
            if kind == 'paused':
                stop.set()

        with patch.object(app, 'WindowsDirectoryWatcher', return_value=watcher), \
                patch.object(app.time, 'sleep'):
            with self.assertRaises(app.UserAbort):
                app.automate(gui, None, None, user32, 1, (0, 0, 100, 100),
                             (0, 0, 100, 100), (), None, Path('.'), lambda _: None,
                             stop_event=stop, on_progress=on_progress)
        self.assertEqual(progress, ['paused'])
        watcher.__exit__.assert_called_once()
        self.assertEqual(user32.RegisterHotKey.call_count, 2)
        self.assertEqual(user32.UnregisterHotKey.call_args_list, [call(None, 2), call(None, 1)])
        gui.click.assert_not_called()
        gui.scroll.assert_not_called()

    def test_hotkey_released_if_watcher_cannot_start(self):
        user32 = MagicMock()
        user32.RegisterHotKey.return_value = True
        watcher = MagicMock()
        watcher.__enter__.side_effect = OSError('watcher unavailable')
        with patch.object(app, 'WindowsDirectoryWatcher', return_value=watcher):
            with self.assertRaisesRegex(OSError, 'watcher unavailable'):
                app.automate(MagicMock(), None, None, user32, 1, (0, 0, 100, 100),
                             (0, 0, 100, 100), (), None, Path('.'), lambda _: None)
        self.assertEqual(user32.UnregisterHotKey.call_args_list, [call(None, 2), call(None, 1)])

    def test_window_close_confirms_and_waits_for_worker_cleanup(self):
        try:
            from PySide6 import QtWidgets as W
        except ModuleNotFoundError as exc:
            if exc.name == 'PySide6':
                self.skipTest('PySide6 is unavailable in this test environment')
            raise

        user32 = MagicMock()
        user32.RegisterHotKey.return_value = True
        user32.PeekMessageW.return_value = False
        foreground_checked = threading.Event()
        cleanup_started = threading.Event()
        allow_cleanup = threading.Event()
        watcher = MagicMock()
        watcher.__enter__.return_value = watcher

        def foreground():
            foreground_checked.set()
            return 2  # Different from the captured Telegram HWND.

        def cleanup(*_):
            cleanup_started.set()
            allow_cleanup.wait(10)

        user32.GetForegroundWindow.side_effect = foreground
        watcher.__exit__.side_effect = cleanup
        buttons = W.QMessageBox.StandardButton

        def exercise(*_):
            qtapp = W.QApplication.instance()
            window = next(w for w in qtapp.topLevelWidgets() if isinstance(w, W.QMainWindow))
            window.hwnd = 1
            window.bounds = (0, 0, 100, 100)
            window.region = (0, 0, 100, 100)
            window.reference = object()
            window.running = True
            window.stats.begin(time.monotonic())
            window.launch(Path('.'), 'older', 'down')
            worker = window.worker_thread
            try:
                self.assertIsNotNone(worker)
                self.assertTrue(foreground_checked.wait(5), 'Worker did not enter the focus pause')
                with patch.object(W.QMessageBox, 'question', return_value=buttons.No) as question:
                    self.assertFalse(window.close())
                    question.assert_called_once()
                    self.assertEqual(question.call_args.args[-1], buttons.No)
                self.assertTrue(window.isVisible())
                self.assertTrue(window.running)
                self.assertFalse(window.stop_event.is_set())

                with patch.object(W.QMessageBox, 'question', return_value=buttons.Yes) as question:
                    self.assertFalse(window.close())
                    self.assertTrue(window.stop_event.is_set())
                    self.assertTrue(cleanup_started.wait(5), 'Worker did not begin releasing resources')
                    self.assertTrue(window.isVisible())
                    user32.UnregisterHotKey.assert_not_called()
                    self.assertFalse(window.close())  # A repeated close must not prompt again.
                    question.assert_called_once()
                allow_cleanup.set()
                worker.join(5)
                self.assertFalse(worker.is_alive())
                self.assertEqual(user32.UnregisterHotKey.call_args_list, [call(None, 2), call(None, 1)])
                window.poll()
                self.assertFalse(window.running)
                self.assertIsNone(window.worker_thread)
                self.assertFalse(window.isVisible())
            finally:
                window.stop_event.set()
                allow_cleanup.set()
                if worker is not None:
                    worker.join(5)
                window.timer.stop()
                window.settings_timer.stop()

            # Cancellation before the worker starts must not wait for Telegram
            # or allow a queued startup callback to launch another worker.
            startup = type(window)()
            startup.show()
            startup.running = True
            startup.stats.begin(time.monotonic())
            with patch.object(W.QMessageBox, 'question', return_value=buttons.Yes):
                self.assertTrue(startup.close())
            startup.prepare_start(Path('.'), 'older', 'down')
            startup.launch(Path('.'), 'older', 'down')
            self.assertIsNone(startup.worker_thread)
            self.assertTrue(startup.stop_event.is_set())
            self.assertEqual(user32.RegisterHotKey.call_count, 2)
            return 0

        with tempfile.TemporaryDirectory() as folder, \
                patch.dict(os.environ, {'QT_QPA_PLATFORM': 'offscreen'}), \
                patch.object(app.ctypes, 'windll', SimpleNamespace(user32=user32, dwmapi=MagicMock()), create=True), \
                patch.object(app.WindowsMouse, 'failSafeCheck'), \
                patch.object(app, 'WindowsDirectoryWatcher', return_value=watcher), \
                patch.object(app, 'recognition_backend', return_value=(None, None)), \
                patch.object(W.QApplication, 'exec', new=exercise), \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(app.run_gui(Path(folder) / app.SETTINGS_FILENAME), 0)


class KeyboardNavigationTests(unittest.TestCase):
    def test_keyboard_navigation_and_download_direction_settings(self):
        try:
            import PySide6  # noqa: F401
        except ModuleNotFoundError as exc:
            if exc.name == 'PySide6':
                self.skipTest('PySide6 is unavailable in this test environment')
            raise
        command = [sys.executable, '-B', '-c',
                   'import sys; sys.path.insert(0, sys.argv[1]); '
                   'from test_application import KeyboardNavigationTests; '
                   'KeyboardNavigationTests().exercise_keyboard_navigation()', str(ROOT / 'Tests')]
        result = subprocess.run(command, cwd=ROOT, capture_output=True, text=True,
                                env=dict(os.environ, QT_QPA_PLATFORM='offscreen'))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def exercise_keyboard_navigation(self):
        from PIL import Image
        from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
        from PySide6.QtTest import QTest

        def check_mnemonics(window, extra=()):
            buttons = window.findChildren(W.QAbstractButton)
            # Ignore the unnamed arrow buttons internal to Qt's composite widgets.
            texts = [button.text() for button in buttons if isinstance(button, (W.QPushButton, W.QCheckBox))]
            texts += [label.text() for label in window.findChildren(W.QLabel) if label.buddy() is not None]
            texts += list(extra)
            mnemonics = [G.QKeySequence.mnemonic(text).toString() for text in texts]
            self.assertTrue(all(mnemonics), texts)
            self.assertEqual(len(mnemonics), len(set(mnemonics)), list(zip(texts, mnemonics)))

        def check_label_focus(window, *, interactive=()):
            for label in window.findChildren(W.QLabel):
                if label not in interactive:
                    self.assertEqual(label.focusPolicy(), C.Qt.FocusPolicy.NoFocus,
                                     f'Informational label can receive focus: {label.text()!r}')

        def check_tab_order(widgets, *, reverse=False, wrap=False):
            # Check actual Tab/Shift+Tab navigation, including focus proxies.
            # For a full cycle, start at a regular widget in both directions;
            # do not give the link artificial focus before testing traversal.
            qtapp = W.QApplication.instance()
            if wrap:
                sequence = [widgets[0], *(reversed(widgets[1:]) if reverse else widgets[1:]), widgets[0]]
            else:
                sequence = list(reversed(widgets)) if reverse else list(widgets)
            sequence[0].setFocus()
            qtapp.processEvents()
            for index, expected in enumerate(sequence):
                focus = qtapp.focusWidget()
                self.assertTrue(focus is not None and (focus is expected or expected.isAncestorOf(focus)),
                                f'Expected {expected!r}, got {focus!r}')
                if index + 1 < len(sequence):
                    QTest.keyClick(focus, C.Qt.Key.Key_Tab,
                                   C.Qt.KeyboardModifier.ShiftModifier if reverse else C.Qt.KeyboardModifier.NoModifier)
                    qtapp.processEvents()

        def exercise(*_):
            qtapp = W.QApplication.instance()
            window = next(w for w in qtapp.topLevelWidgets() if isinstance(w, W.QMainWindow))
            window.activateWindow()
            qtapp.processEvents()
            self.assertEqual(window.direction_combo.currentData(), 'newer')
            self.assertEqual(window.download_direction_combo.currentData(), 'down')  # Legacy settings.
            self.assertEqual(window.hotkeys, app.DEFAULT_HOTKEYS)
            self.assertEqual(window.hotkey_info.text(), app.hotkey_summary(app.DEFAULT_HOTKEYS))
            check_mnemonics(window)
            check_label_focus(window, interactive=(window.github_link,))
            self.assertTrue(window.github_link.openExternalLinks())
            self.assertTrue(window.github_link.textInteractionFlags() & C.Qt.TextInteractionFlag.LinksAccessibleByMouse)
            self.assertTrue(window.github_link.focusPolicy() & C.Qt.FocusPolicy.TabFocus)
            initial = [window.path, window.browse_btn, window.capture_btn, window.pattern_list,
                       window.direction_combo, window.download_direction_combo, window.advanced_btn,
                       window.wrap_check, window.autoscroll_check, window.log, window.github_link]
            check_tab_order(initial, wrap=True)
            check_tab_order(initial, reverse=True, wrap=True)
            # Reach the link with Shift+Tab, then activate it without launching a browser.
            window.path.setFocus()
            QTest.keyClick(window.path, C.Qt.Key.Key_Tab, C.Qt.KeyboardModifier.ShiftModifier)
            qtapp.processEvents()
            self.assertIs(qtapp.focusWidget(), window.github_link)
            for key in (C.Qt.Key.Key_Return, C.Qt.Key.Key_Enter):
                with patch.object(G.QDesktopServices, 'openUrl', return_value=True) as open_url:
                    QTest.keyClick(window.github_link, key)
                    open_url.assert_called_once_with(C.QUrl(app.PROJECT_URL))
            QTest.keyClick(window.github_link, C.Qt.Key.Key_Tab, C.Qt.KeyboardModifier.ShiftModifier)
            qtapp.processEvents()
            focus = qtapp.focusWidget()
            self.assertTrue(focus is not None and (focus is window.log or window.log.isAncestorOf(focus)))
            window.download_direction_combo.setCurrentIndex(window.download_direction_combo.findData('up'))
            self.assertEqual(json.loads(settings.read_text(encoding='utf-8'))['download_direction'], 'up')
            self.assertEqual(json.loads(settings.read_text(encoding='utf-8'))['scroll_direction'], 'newer')
            window.saved = json.loads(settings.read_text(encoding='utf-8'))
            window.loading_settings = True
            window.restore_settings()
            window.loading_settings = False
            self.assertEqual(window.download_direction_combo.currentData(), 'up')
            window.chat = window.image = Image.new('RGB', (320, 240))
            window.region = (0, 0, 320, 240)
            window.stage = 'preview'
            window.template = (Image.new('RGB', (16, 16)),)
            window.refresh_patterns()
            ready = [window.path, window.browse_btn, window.capture_btn, window.region_btn,
                     window.pattern_list, window.add_btn, window.replace_btn, window.remove_btn,
                     window.clear_btn, window.direction_combo, window.download_direction_combo,
                     window.advanced_btn, window.start_btn, window.wrap_check, window.autoscroll_check,
                     window.log, window.github_link]
            check_tab_order(ready, wrap=True)
            check_tab_order(ready, reverse=True, wrap=True)
            window.running = True
            window.update_actions()
            self.assertFalse(window.direction_combo.isEnabled())
            self.assertFalse(window.download_direction_combo.isEnabled())
            running = [window.stop_btn, window.wrap_check, window.autoscroll_check, window.log, window.github_link]
            check_tab_order(running, wrap=True)
            check_tab_order(running, reverse=True, wrap=True)
            window.running = False
            window.update_actions()

            def inspect_selection(dialog):
                dialog.show()
                dialog.activateWindow()
                qtapp.processEvents()
                check_mnemonics(dialog)
                check_label_focus(dialog)
                buttons = {b.text().replace('&', ''): b for b in dialog.findChildren(W.QPushButton)}
                expected = [buttons[name] for name in ('Fit to window', 'Out (−)', 'In (+)', 'Reset zoom')]
                expected.append(dialog.findChild(W.QScrollArea))
                if 'Capture current view' in buttons:
                    expected.append(buttons['Capture current view'])
                expected.append(buttons['Cancel'])
                check_tab_order(expected)
                confirm = buttons.get('Save selection', buttons.get('Use this area'))
                self.assertFalse(confirm.isEnabled())
                confirm.setEnabled(True)
                check_tab_order([*expected, confirm])
                dialog.hide()
                return W.QDialog.DialogCode.Rejected

            for mode in ('region', 'pattern'):
                with patch.object(W.QDialog, 'exec', new=inspect_selection):
                    self.assertIsNone(window.selection_dialog(mode))
                C.QCoreApplication.sendPostedEvents(None, C.QEvent.Type.DeferredDelete)

            def inspect_advanced(dialog):
                dialog.show()
                dialog.activateWindow()
                qtapp.processEvents()
                tabs = dialog.findChild(W.QTabWidget)
                check_mnemonics(dialog, [tabs.tabText(i) for i in range(tabs.count())])
                check_label_focus(dialog)
                buttons = {b.text().replace('&', ''): b for b in dialog.findChildren(W.QPushButton)}
                for i, (_, definitions) in enumerate(app.ADVANCED_GROUPS):
                    tabs.setCurrentIndex(i)
                    qtapp.processEvents()
                    fields = {field.toolTip(): field for field in tabs.widget(i).findChildren(W.QAbstractSpinBox)}
                    expected = [tabs.tabBar(), *(fields[key] for key, *_ in definitions),
                                buttons['Restore factory defaults (current tab)'],
                                buttons['Restore factory defaults (all tabs)'], buttons['OK'], buttons['Cancel']]
                    check_tab_order(expected)
                    check_tab_order(expected, reverse=True)
                tabs.setCurrentIndex(len(app.ADVANCED_GROUPS))
                qtapp.processEvents()
                hotkeys = tabs.currentWidget().findChildren(W.QKeySequenceEdit)
                self.assertEqual(len(hotkeys), 2)
                self.assertTrue(all(field.maximumSequenceLength() == 1 for field in hotkeys))
                expected = [tabs.tabBar(), *hotkeys, buttons['Restore factory defaults (current tab)'],
                            buttons['Restore factory defaults (all tabs)'], buttons['OK'], buttons['Cancel']]
                check_tab_order(expected)
                check_tab_order(expected, reverse=True)
                hotkeys[0].setKeySequence(G.QKeySequence('Ctrl+Shift+F8'))
                # Cancel must not apply edited shortcuts.
                dialog.hide()
                return W.QDialog.DialogCode.Rejected

            with patch.object(W.QDialog, 'exec', new=inspect_advanced):
                window.settings_dialog()
            C.QCoreApplication.sendPostedEvents(None, C.QEvent.Type.DeferredDelete)
            self.assertEqual(window.hotkeys, app.DEFAULT_HOTKEYS)

            custom = {'stop': 'Ctrl+Shift+F8', 'pause': 'Ctrl+Shift+F7'}
            def edit_advanced(dialog):
                tabs = dialog.findChild(W.QTabWidget)
                tabs.setCurrentIndex(len(app.ADVANCED_GROUPS))
                fields = tabs.currentWidget().findChildren(W.QKeySequenceEdit)
                buttons = dialog.findChild(W.QDialogButtonBox)
                ok = buttons.button(W.QDialogButtonBox.StandardButton.Ok)
                # A duplicate must leave the dialog unaccepted.
                fields[0].setKeySequence(G.QKeySequence(app.DEFAULT_HOTKEYS['pause']))
                with patch.object(W.QMessageBox, 'warning') as warning:
                    ok.click()
                    warning.assert_called_once()
                self.assertNotEqual(dialog.result(), W.QDialog.DialogCode.Accepted)
                for field, action in zip(fields, custom):
                    field.setKeySequence(G.QKeySequence(custom[action]))
                # A Windows registration conflict also keeps the dialog open.
                user32.RegisterHotKey.side_effect = [True, False]
                with patch.object(W.QMessageBox, 'warning') as warning:
                    ok.click()
                    warning.assert_called_once()
                self.assertNotEqual(dialog.result(), W.QDialog.DialogCode.Accepted)
                user32.RegisterHotKey.side_effect = None
                user32.RegisterHotKey.return_value = True
                ok.click()
                self.assertEqual(dialog.result(), W.QDialog.DialogCode.Accepted)
                return dialog.result()
            with patch.object(W.QDialog, 'exec', new=edit_advanced), \
                    patch.object(window, 'show_matches'):
                window.settings_dialog()
            C.QCoreApplication.sendPostedEvents(None, C.QEvent.Type.DeferredDelete)
            self.assertEqual(window.hotkeys, custom)
            self.assertEqual(window.hotkey_info.text(), app.hotkey_summary(custom))
            self.assertEqual(json.loads(settings.read_text(encoding='utf-8'))['hotkeys'], custom)
            restored = type(window)()
            self.assertEqual(restored.hotkeys, custom)
            self.assertEqual(restored.hotkey_info.text(), app.hotkey_summary(custom))
            restored.close()
            restored.timer.stop()
            restored.settings_timer.stop()

            def exercise_factory_reset(dialog, *, accept):
                tabs = dialog.findChild(W.QTabWidget)
                hotkey_index = len(app.ADVANCED_GROUPS)
                fields = {field.toolTip(): field for field in dialog.findChildren(W.QAbstractSpinBox)}
                hotkeys = tabs.widget(hotkey_index).findChildren(W.QKeySequenceEdit)
                buttons = {b.text().replace('&', ''): b for b in dialog.findChildren(W.QPushButton)}
                reset_tab = buttons['Restore factory defaults (current tab)']
                reset_all = buttons['Restore factory defaults (all tabs)']
                answer = W.QMessageBox.StandardButton
                saved_before = settings.read_bytes()
                advanced_before = dict(window.advanced)
                patterns_before = window.template

                edited = {key: (field.minimum() if field.minimum() != app.ADVANCED_DEFAULTS[key]
                                else field.maximum()) for key, field in fields.items()}

                def values():
                    return {key: field.value() for key, field in fields.items()}

                def shortcuts():
                    return {action: field.keySequence().toString(G.QKeySequence.SequenceFormat.PortableText)
                            for action, field in zip(custom, hotkeys)}

                def make_edits():
                    for key, field in fields.items():
                        field.setValue(edited[key])
                    for action, field in zip(custom, hotkeys):
                        field.setKeySequence(G.QKeySequence(custom[action]))

                def click_reset(button, response, scope):
                    with patch.object(W.QMessageBox, 'question', return_value=response) as question:
                        button.click()
                    question.assert_called_once_with(
                        dialog, 'Confirm restore factory defaults',
                        f'Restore factory defaults for {scope}?\n\n'
                        'Changes will only be applied when you click OK.',
                        answer.Yes | answer.No, answer.No)
                    self.assertNotEqual(dialog.result(), W.QDialog.DialogCode.Accepted)
                    self.assertEqual(window.advanced, advanced_before)
                    self.assertEqual(window.hotkeys, custom)
                    self.assertEqual(window.template, patterns_before)
                    self.assertEqual(settings.read_bytes(), saved_before)

                for i, (title, definitions) in enumerate(app.ADVANCED_GROUPS):
                    tabs.setCurrentIndex(i)
                    make_edits()
                    scope = f'the "{title}" tab'
                    click_reset(reset_tab, answer.No, scope)
                    self.assertEqual(values(), edited)
                    self.assertEqual(shortcuts(), custom)
                    click_reset(reset_tab, answer.Yes, scope)
                    expected = dict(edited)
                    expected.update({key: app.ADVANCED_DEFAULTS[key] for key, *_ in definitions})
                    self.assertEqual(values(), expected)
                    self.assertEqual(shortcuts(), custom)

                tabs.setCurrentIndex(hotkey_index)
                make_edits()
                click_reset(reset_tab, answer.No, 'the "Hotkeys" tab')
                self.assertEqual(values(), edited)
                self.assertEqual(shortcuts(), custom)
                click_reset(reset_tab, answer.Yes, 'the "Hotkeys" tab')
                self.assertEqual(values(), edited)
                self.assertEqual(shortcuts(), app.DEFAULT_HOTKEYS)

                # The global reset must work even when a numerical tab is active.
                tabs.setCurrentIndex(0)
                make_edits()
                click_reset(reset_all, answer.No, 'all tabs')
                self.assertEqual(values(), edited)
                self.assertEqual(shortcuts(), custom)
                click_reset(reset_all, answer.Yes, 'all tabs')
                self.assertEqual(values(), app.ADVANCED_DEFAULTS)
                self.assertEqual(shortcuts(), app.DEFAULT_HOTKEYS)
                buttons['OK' if accept else 'Cancel'].click()
                self.assertEqual(dialog.result(), W.QDialog.DialogCode.Accepted if accept
                                 else W.QDialog.DialogCode.Rejected)
                return dialog.result()

            saved_before = settings.read_bytes()
            advanced_before = dict(window.advanced)
            with patch.object(W.QDialog, 'exec', new=lambda dialog: exercise_factory_reset(dialog, accept=False)), \
                    patch.object(window, 'show_matches'):
                window.settings_dialog()
            C.QCoreApplication.sendPostedEvents(None, C.QEvent.Type.DeferredDelete)
            self.assertEqual(window.hotkeys, custom)
            self.assertEqual(window.advanced, advanced_before)
            self.assertEqual(settings.read_bytes(), saved_before)

            # Apply confirmed defaults only after OK, including persisted values.
            patterns_before = window.template
            with patch.object(W.QDialog, 'exec', new=lambda dialog: exercise_factory_reset(dialog, accept=True)), \
                    patch.object(window, 'show_matches'):
                window.settings_dialog()
            C.QCoreApplication.sendPostedEvents(None, C.QEvent.Type.DeferredDelete)
            self.assertEqual(window.hotkeys, app.DEFAULT_HOTKEYS)
            self.assertEqual(window.advanced, app.ADVANCED_DEFAULTS)
            self.assertEqual(window.template, patterns_before)
            saved = json.loads(settings.read_text(encoding='utf-8'))
            self.assertEqual(saved['hotkeys'], app.DEFAULT_HOTKEYS)
            self.assertEqual(saved['advanced_settings'], app.ADVANCED_DEFAULTS)
            self.assertEqual(saved['download_direction'], 'up')
            self.assertEqual(saved['scroll_direction'], 'newer')
            window.close()
            return 0

        with tempfile.TemporaryDirectory() as folder:
            settings = Path(folder) / app.SETTINGS_FILENAME
            # Legacy settings still require the settings schema version; only the
            # new download_direction property should be absent from this fixture.
            legacy_settings = {'version': 1, 'scroll_direction': 'newer'}
            settings.write_text(json.dumps(legacy_settings), encoding='utf-8')
            self.assertEqual(app.load_settings(settings), (legacy_settings, None))
            user32 = MagicMock()
            with patch.object(app.ctypes, 'windll', SimpleNamespace(user32=user32, dwmapi=MagicMock()), create=True), \
                    patch.object(W.QApplication, 'exec', new=exercise):
                self.assertEqual(app.run_gui(settings), 0)


@unittest.skipUnless(os.name == "nt", "Native Windows APIs require Windows")
class WindowsIntegrationTests(unittest.TestCase):
    def test_exclusive_handle_detects_open_file(self):
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / "transfer.bin"
            with target.open("wb") as transfer:
                transfer.write(b"test")
                transfer.flush()
                self.assertFalse(app.exclusive_file_status(target)[0])
            self.assertTrue(app.exclusive_file_status(target)[0])

    def test_native_directory_notifications(self):
        with tempfile.TemporaryDirectory() as folder:
            directory = Path(folder)
            with app.WindowsDirectoryWatcher(directory) as watcher:
                target = directory / "wallpaper (1).jpg"
                target.write_bytes(b"new file")
                seen = set()
                deadline = time.monotonic() + 5.0
                while target not in seen and time.monotonic() < deadline:
                    seen.update(path for _, path in watcher.drain(lambda: None))
                    time.sleep(0.05)
                self.assertIn(target, seen)

    def test_native_existing_downloads_and_renames_do_not_block_new_file(self):
        with tempfile.TemporaryDirectory() as folder:
            directory = Path(folder)
            manual = directory / 'manual.mp4'
            partial = directory / 'manual2.part'
            partial.write_bytes(b'partial')
            with manual.open('wb') as transfer:
                transfer.write(b'manual')
                transfer.flush()
                with app.WindowsDirectoryWatcher(directory) as watcher:
                    index = app.DownloadDirectoryIndex(directory, watcher, lambda: None, lambda _: None)
                    index.begin()
                    transfer.write(b'growth')
                    transfer.flush()
                    partial.rename(directory / 'manual2.mp4')
                    automatic = directory / 'automatic.jpg'
                    automatic.write_bytes(b'automatic')
                    deadline = time.monotonic() + 5.0
                    while True:
                        changed, pending = index.poll()
                        self.assertTrue(set(changed).issubset({automatic}))
                        self.assertFalse(pending)
                        if automatic in changed or time.monotonic() >= deadline:
                            break
                        time.sleep(0.05)
                    self.assertIn(automatic, changed)
                    self.assertTrue(app.exclusive_file_status(automatic)[0])
                    self.assertFalse(app.exclusive_file_status(manual)[0])


if __name__ == "__main__":
    unittest.main()
