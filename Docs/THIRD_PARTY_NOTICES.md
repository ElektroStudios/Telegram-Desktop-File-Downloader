# Third-party components

Telegram Desktop File Downloader is an independent Apache-2.0 project. Its dependencies and their bundled native libraries retain their own licenses. The distribution retains bundled upstream license and notice files, copies missing notices to `ThirdPartyLicenses/`, and records package versions there.

| Component | Upstream project and source |
| --- | --- |
| CPython | [Python source and license](https://www.python.org/downloads/source/) |
| Qt / PySide6 Essentials / Shiboken6 | [Qt source archives](https://download.qt.io/official_releases/qt/), [Qt for Python source](https://code.qt.io/cgit/pyside/pyside-setup.git/), [Qt for Python license information](https://doc.qt.io/qtforpython-6/), [Qt LGPL obligations](https://www.qt.io/licensing/open-source-lgpl-obligations) |
| NumPy | [Source and license](https://github.com/numpy/numpy) |
| OpenCV and its Python wheels | [OpenCV source](https://github.com/opencv/opencv), [wheel build source and notices](https://github.com/opencv/opencv-python) |
| Pillow | [Source and license](https://github.com/python-pillow/Pillow) |
| PyInstaller | [Source and bootloader license exception](https://github.com/pyinstaller/pyinstaller) |

The default build compiles a reduced OpenCV wheel from the official source distribution. For this build, `ThirdPartyLicenses/opencv-build.json` records the upstream source URL and SHA-256, native build options and wheel identity. The original OpenCV and third-party license notices remain part of the distribution.

Qt and Qt for Python are available under open-source license terms including the LGPLv3 for eligible components. The portable package keeps its Qt libraries and Python extension modules separate from the executable; no UPX compression or static Qt linking is requested. Users may replace the applicable LGPL libraries with compatible modified versions. Nothing in this project's license restricts rights granted by upstream licenses, including reverse engineering for debugging such modifications as permitted by the LGPL.

Before distributing a public binary release, verify the licenses of the exact bundled libraries, include all required notices and license texts (including any native third-party components), and arrange access to corresponding source under the applicable license terms. See the upstream projects above and the exact installed versions recorded by the build. This checklist is not a substitute for verifying the final distribution's licensing obligations.

Telegram is a third-party service. This utility is not affiliated with or endorsed by Telegram and includes no Telegram client code or artwork.
