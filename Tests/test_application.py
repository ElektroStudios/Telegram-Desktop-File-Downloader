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
import unittest
from unittest.mock import patch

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
        for flag in ("--no-project", "--isolated", "--no-python-downloads", "--no-build"):
            self.assertIn(flag, command)
        self.assertEqual(command[command.index("--python") + 1], "C:/Python311/python.exe")
        self.assertEqual(command[command.index("--with-requirements") + 1], ROOT / "requirements-build.txt")
        self.assertEqual(command[-3:], ("-B", ROOT / "build.py", "--_build-in-uv"))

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
        with patch.object(build, "build_target_error", return_value=None), \
                patch.object(build, "ensure_uv", return_value="cached-uv.exe") as ensure, \
                patch.object(build, "run") as run, \
                patch.object(sys, "argv", ["build.py"]), patch.dict(os.environ):
            self.assertEqual(build.main(), 0)
        ensure.assert_called_once_with()
        run.assert_called_once_with(*build.uv_build_command("cached-uv.exe", sys.executable))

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


class PackagingTests(unittest.TestCase):
    def test_exclusions_preserve_required_qt_modules(self):
        for name in ('PySide6.QtCore', 'PySide6.QtGui', 'PySide6.QtWidgets', 'cv2', 'numpy', 'PIL'):
            self.assertNotIn(name, build.EXCLUDED_MODULES)
        for name in ('PySide6.QtCharts', 'PySide6.QtQuick', 'tensorflow', 'scipy', 'PyQt6'):
            self.assertIn(name, build.EXCLUDED_MODULES)

    def test_pruning_preserves_required_and_dynamic_fallback_binaries(self):
        for name in ('PySide6/Qt6Core.dll', 'PySide6/Qt6Gui.dll', 'PySide6/Qt6Widgets.dll',
                     'PySide6/plugins/platforms/qwindows.dll', 'PySide6/plugins/imageformats/qico.dll',
                     'PySide6/opengl32sw.dll', 'cv2/cv2.pyd', 'numpy.libs/openblas.dll'):
            self.assertFalse(build.optional_native_file(Path(name)), name)
        for name in ('PySide6/Qt6Qml.dll', 'PySide6/Qt6Quick.dll', 'PySide6/Qt6Pdf.dll',
                     'PySide6/plugins/platforminputcontexts/qtvirtualkeyboardplugin.dll',
                     'PySide6/plugins/imageformats/qpdf.dll', 'cv2/opencv_videoio_ffmpeg4130_64.dll'):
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
            with patch.object(build, 'native_imports', side_effect=ValueError('bad PE')):
                with self.assertRaises(ValueError):
                    build.prune_optional_native_files(root)
            self.assertTrue(candidate.exists())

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


class RegressionTests(unittest.TestCase):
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
            app.notification_paths(b"", Path("downloads"))

    def test_notification_parser_handles_unicode_names(self):
        name = "Wallpaper (1) ñ.jpg"
        encoded = name.encode("utf-16-le")
        data = struct.pack("<III", 0, 1, len(encoded)) + encoded
        self.assertEqual(app.notification_paths(data, Path("downloads")), {Path("downloads") / name})

    def test_idle_polling_never_scans_the_directory(self):
        class Watcher:
            k = None
            def drain(self, check_abort):
                return set()
        with tempfile.TemporaryDirectory() as folder:
            directory = Path(folder)
            (directory / "existing.jpg").write_bytes(b"old")
            index = app.DownloadDirectoryIndex(directory, Watcher(), lambda: None, lambda _: None)
            with patch.object(app, "exclusive_file_status", return_value=(True, "available")):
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

    def test_zoom_limits(self):
        self.assertEqual(app.clamp_preview_zoom(0), 0.5)
        self.assertEqual(app.clamp_preview_zoom(9), 8.0)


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
                    seen.update(watcher.drain(lambda: None))
                    time.sleep(0.05)
                self.assertIn(target, seen)


if __name__ == "__main__":
    unittest.main()
