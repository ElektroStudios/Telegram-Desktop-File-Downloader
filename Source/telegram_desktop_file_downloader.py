"""Telegram Desktop File Downloader for Windows.
Automates visible download controls (text links and circular arrow icons). Counts only files saved normally by
Telegram to the configured directory; never reads its private cache.
"""
from __future__ import annotations

import ctypes
import base64
from functools import lru_cache
from io import BytesIO
import json
import math
from ctypes import wintypes
from contextlib import contextmanager
import os
import stat
import struct
from pathlib import Path
import sys
import time
import traceback
import threading
import tempfile
import queue

from app_info import APP_NAME, SMOKE_REPORT_FILENAME, application_directory, application_version, asset_path, version_text, window_title_text

# =========================== CONFIGURATION ===========================
# Must match Telegram Desktop's configured Download path. Do not use its cache.
DOWNLOAD_DIRECTORY = Path.home() / "Downloads" / "Telegram Desktop"
# Global hotkeys use Qt's portable, single-chord names in the settings file.
DEFAULT_HOTKEYS = {'stop': 'Ctrl+Alt+F10', 'pause': 'Ctrl+Alt+F9'}
HOTKEY_IDS = {'stop': 1, 'pause': 2}
HOTKEY_MODIFIERS = {'Ctrl': 0x0002, 'Alt': 0x0001, 'Shift': 0x0004, 'Meta': 0x0008}
HOTKEY_KEYS = {
    **{chr(vk): vk for vk in range(0x30, 0x3A)},
    **{chr(vk): vk for vk in range(0x41, 0x5B)},
    **{f'F{i}': 0x6F + i for i in range(1, 25)},
    'Esc': 0x1B, 'Tab': 0x09, 'Backspace': 0x08, 'Return': 0x0D,
    'Enter': 0x0D, 'Space': 0x20, 'PgUp': 0x21, 'PgDown': 0x22,
    'End': 0x23, 'Home': 0x24, 'Left': 0x25, 'Up': 0x26,
    'Right': 0x27, 'Down': 0x28, 'Ins': 0x2D, 'Del': 0x2E,
    'Pause': 0x13, 'Print': 0x2C, 'Menu': 0x5D,
    'CapsLock': 0x14, 'NumLock': 0x90, 'ScrollLock': 0x91,
}
# Maximum polling interval during interruptible waits, in seconds.
ABORT_POLL_INTERVAL = 0.05
# Minimum normalized similarity (0.0 to 1.0) to a selected color template.
# A high threshold reduces accidental clicks on unrelated text.
MATCH_THRESHOLD = 0.92
# Time for Telegram to repaint after activating its window, in seconds.
WINDOW_SETTLE_DELAY = 0.6
# Default history traversal direction: "older" (wheel up) or "newer" (wheel down).
# The GUI can override this value for each run.
DEFAULT_SCROLL_DIRECTION = "older"
# Default order of visible download controls (independent of history scrolling).
DEFAULT_DOWNLOAD_DIRECTION = "down"
# Maximum position difference used only for informational startup diagnostics.
# A moved control is not an error: all actions use freshly detected controls.
START_BUTTON_POSITION_TOLERANCE = 12
# Delay before the final target verification and mouse movement (seconds).
# Do not compare the normal template after hovering: Telegram may redraw the link.
CLICK_DELAY = 0.15
# Time between the native left-button press and release (seconds).
CLICK_HOLD_SECONDS = 0.08
# Maximum consecutive target changes before stopping instead of looping forever.
MAX_TARGET_CHANGES = 5
# Optional idle timeout in seconds. 0 = wait indefinitely, even if a transfer
# stalls for minutes or has not yet created a file. A timeout stops automation;
# it never starts another download.
DOWNLOAD_IDLE_TIMEOUT = 0
# Absolute timeout per download (seconds), even if progress continues. 0 = unlimited.
DOWNLOAD_MAX_TIMEOUT = 0
# Continuous time for which the candidate must be unchanged AND exclusively
# openable (no conflicting read/write/delete handle) AND the original download
# control must no longer be present. This is a guard interval, not a transfer
# inactivity timeout. Any candidate lock, temporary file, or change resets the interval.
FILE_UNLOCK_CONFIRM_SECONDS = 2.0
# Periodic status report while waiting, including stalled or locked transfers.
WAIT_STATUS_INTERVAL = 30.0
# Interval between checks of notified files and their handles (seconds).
FILE_POLL_INTERVAL = 0.25
# File suffixes used for incomplete downloads. Matching is case-insensitive.
# Their growth counts as progress, but they never count as completed files.
TEMPORARY_FILE_SUFFIXES = ('.tdownload', '.part', '.partial', '.tmp', '.crdownload', '.download')
# File extensions to accept (case-insensitive, including the leading dot).
# An empty tuple accepts every regular non-temporary file, including extensionless files.
# Example: ('.zip', '.rar', '.7z')
FILE_EXTENSIONS = ()
# Pause after a completed download, before looking for another control.
# Does not include FILE_UNLOCK_CONFIRM_SECONDS or the actual transfer time.
DOWNLOAD_DELAY = 0.25
# Absolute mouse-wheel ticks per scroll. Positive magnitude; the GUI selects the direction.
# Keep consecutive pages overlapping to avoid skipping file cards.
SCROLL_TICKS = 3
# Delay for Telegram to render newly visible messages after scrolling.
SCROLL_DELAY = 1.5
# Stop after this many consecutive visually unchanged scroll attempts.
MAX_UNCHANGED_SCROLLS = 10
# Safety limit on scrolling per execution. Set to 0 for no limit.
# Animated content can prevent reliable detection of the oldest visible message.
MAX_SCROLLS = 10000
# Tile comparison threshold for detecting a stationary message list after scrolling.
# Small moving overlays and localized animation do not count as a full-page change.
SCROLL_TILE_SIZE = 64
SCROLL_TILE_DIFFERENCE = 2.0
SCROLL_UNCHANGED_FRACTION = 0.85
# Enable the custom dark Qt theme. False uses the operating-system appearance.
USE_DARK_THEME = True
# Absolute zoom limits relative to original image dimensions (0.5 = 50%).
MIN_PREVIEW_ZOOM = 0.5
MAX_PREVIEW_ZOOM = 8.0
# Additive zoom increment per button press or mouse-wheel notch (0.1 = 10 percentage points).
PREVIEW_ZOOM_STEP = 0.1
# Persist settings and button templates next to the executable (or script). No chat screenshots are saved.
SETTINGS_FILENAME = 'telegram_desktop_file_downloader.settings.json'
# Time to allow Telegram to repaint after regaining focus (seconds).
FOCUS_RESUME_DELAY = 0.6
# =====================================================================

SETTINGS_PATH = application_directory() / SETTINGS_FILENAME
PROJECT_URL = "https://github.com/ElektroStudios/Telegram-Desktop-File-Downloader"

# User-facing runtime settings. The hardcoded values above remain the factory
# defaults; persisted values are validated before they are applied. Internal
# Windows constants and visual zoom limits stay in source.
# Fields: key, label, explanation, minimum, maximum, decimal places, step, unit.
ADVANCED_GROUPS = (
    ('Recognition & input', (
        ('MATCH_THRESHOLD', 'Minimum button similarity', 'Required OpenCV template similarity (0 to 1). Higher values reduce false matches; lower values may match unrelated controls. Review the green preview rectangles after changing it.', .50, 1.0, 3, .01, ''),
        ('WINDOW_SETTLE_DELAY', 'Wait after activating Telegram', 'Time for Telegram to repaint before a capture or the start of automation.', 0, 30, 2, .1, ' s'),
        ('FOCUS_RESUME_DELAY', 'Wait after Telegram regains focus', 'Time Telegram must remain in the foreground before automatic clicks and scrolling resume.', 0, 30, 2, .1, ' s'),
        ('CLICK_DELAY', 'Wait before verifying a click target', 'Delay before the final visual check of a detected download button.', 0, 30, 2, .05, ' s'),
        ('CLICK_HOLD_SECONDS', 'Left mouse button hold duration', 'Time between pressing and releasing the native left mouse button.', .01, 1, 2, .01, ' s'),
        ('MAX_TARGET_CHANGES', 'Maximum consecutive moved targets', 'Stop safely after this many consecutive controls move or change before a click.', 1, 100, 0, 1, ''),
    )),
    ('Download completion', (
        ('FILE_UNLOCK_CONFIRM_SECONDS', 'Confirm the file is no longer in use', 'Required continuous observed interval during which the file is unchanged, exclusively openable, no temporary file belonging to the current click exists and the original download control is absent. This is not a download inactivity timeout.', .5, 120, 2, .25, ' s'),
        ('DOWNLOAD_DELAY', 'Pause before starting the next download', 'Extra delay after the current file passes the completion checks. Does not include transfer time or the confirmation interval.', 0, 120, 2, .05, ' s'),
        ('FILE_POLL_INTERVAL', 'Check affected files every', 'Interval between metadata and handle checks for files reported by Windows. The whole directory is not rescanned.', .05, 60, 2, .05, ' s'),
        ('WAIT_STATUS_INTERVAL', 'Report download waiting status every', 'How often to append a progress/waiting message to the Activity log while a download is pending.', 1, 3600, 1, 5, ' s'),
        ('DOWNLOAD_IDLE_TIMEOUT', 'Stop after no disk changes for', '0 = unlimited. A nonzero value stops automation after this period without disk changes; it never marks a stalled file complete or starts another transfer.', 0, 604800, 0, 60, ' s'),
        ('DOWNLOAD_MAX_TIMEOUT', 'Maximum time for a single download', '0 = unlimited. A nonzero value stops automation when this duration elapses, even if the transfer is progressing.', 0, 604800, 0, 60, ' s'),
    )),
    ('History scrolling', (
        ('SCROLL_TICKS', 'Mouse-wheel ticks per scroll', 'Number of wheel notches per scrolling action. Keep consecutive views overlapping so download controls are not skipped.', 1, 30, 0, 1, ' ticks'),
        ('SCROLL_DELAY', 'Wait after scrolling', 'Time for Telegram to load and render the next visible messages before searching for download controls.', 0, 60, 2, .25, ' s'),
        ('MAX_UNCHANGED_SCROLLS', 'Stop after consecutive unchanged scrolls', 'Number of consecutive scroll attempts with no detected movement before assuming the end of the visible history.', 1, 100, 0, 1, ''),
        ('MAX_SCROLLS', 'Maximum scrolls per run', 'Safety limit on the number of scroll actions during a run. 0 = unlimited.', 0, 1000000, 0, 100, ''),
        ('SCROLL_TILE_SIZE', 'Scroll comparison tile size', 'Size of square image regions used to distinguish history movement from local video or GIF animation.', 8, 512, 0, 8, ' px'),
        ('SCROLL_TILE_DIFFERENCE', 'Unchanged tile difference threshold', 'Maximum average pixel difference treated as unchanged. Higher values tolerate more local visual changes.', .1, 255, 2, .5, ''),
        ('SCROLL_UNCHANGED_FRACTION', 'Fraction of tiles required to be unchanged', 'Fraction (0 to 1) of detailed image tiles that must remain unchanged to count a scroll as stationary.', .05, 1, 2, .05, ''),
    )),
)
ADVANCED_FIELDS = {field[0]: field for _, fields in ADVANCED_GROUPS for field in fields}
ADVANCED_DEFAULTS = {key: globals()[key] for key in ADVANCED_FIELDS}


def validated_advanced_settings(data):
    """Merge validated persisted settings with the original source defaults."""
    values = dict(ADVANCED_DEFAULTS)
    if not isinstance(data, dict):
        return values
    advanced = data.get('advanced_settings', {})
    if not isinstance(advanced, dict):
        advanced = {}
    legacy = {'FILE_UNLOCK_CONFIRM_SECONDS': 'file_unlock_confirm_seconds',
              'DOWNLOAD_DELAY': 'download_delay'}
    for key, field in ADVANCED_FIELDS.items():
        _, _, _, low, high, decimals, _, _ = field
        raw = advanced.get(key, data.get(legacy.get(key), values[key]))
        try:
            if isinstance(raw, bool):
                continue
            number = float(raw)
            if not math.isfinite(number) or not low <= number <= high:
                continue
            if decimals == 0 and not number.is_integer():
                continue
            values[key] = int(number) if decimals == 0 else round(number, decimals)
        except (ValueError, TypeError, OverflowError):
            pass
    return values


def hotkey_binding(text):
    """Convert one portable key combination to Windows modifier and VK flags.

    Use layout-independent keys; do not guess OEM punctuation or keypad mappings.
    """
    if not isinstance(text, str):
        raise ValueError('Enter a single key combination.')
    parts = text.split('+')
    modifiers, key = parts[:-1], parts[-1]
    if (key not in HOTKEY_KEYS or len(set(modifiers)) != len(modifiers)
            or any(modifier not in HOTKEY_MODIFIERS for modifier in modifiers)):
        raise ValueError('Use one combination of Ctrl, Alt, Shift or Win with a letter, digit, function or navigation key.')
    return sum(HOTKEY_MODIFIERS[modifier] for modifier in modifiers), HOTKEY_KEYS[key]


def check_hotkey_settings(hotkeys):
    bindings = {action: hotkey_binding(hotkeys[action]) for action in DEFAULT_HOTKEYS}
    if bindings['stop'] == bindings['pause']:
        raise ValueError('Global stop and pause/resume must use different key combinations.')
    return bindings


def restored_hotkeys(data):
    """Keep old settings compatible and recover invalid persisted shortcuts."""
    saved = data.get('hotkeys', {}) if isinstance(data, dict) else {}
    result = dict(DEFAULT_HOTKEYS)
    if isinstance(saved, dict):
        for action in result:
            try:
                hotkey_binding(saved.get(action))
            except ValueError:
                continue
            result[action] = saved[action]
    try:
        check_hotkey_settings(result)
    except ValueError:
        return dict(DEFAULT_HOTKEYS)
    return result


def hotkey_label(text):
    return text.replace('Meta+', 'Win+')


def hotkey_summary(hotkeys):
    return f'Global stop: {hotkey_label(hotkeys["stop"])}  |  Global pause/resume: {hotkey_label(hotkeys["pause"])}'


def apply_advanced_settings(values):
    # Only called at startup or after accepting the settings dialog while idle.
    checked = validated_advanced_settings({'advanced_settings': values})
    globals().update(checked)
    return checked




# Dark palette inspired by the supplied SVG mockup. Applied to actual Qt widgets.
DARK_STYLESHEET = """
QWidget { background-color: #202327; color: #e8ebee; font-family: "Segoe UI"; font-size: 13px; }
QLabel { background: transparent; }
QLabel#heading { font-size: 22px; font-weight: 600; color: #ffffff; }
QLabel#hint { color: #a7b3bd; }
QStatusBar { background-color: #1b1e22; border-top: 1px solid #454b51; }
QStatusBar::item { border: none; }
QStatusBar QLabel { font-size: 12px; color: #c9d2da; }
QStatusBar QLabel#status { font-weight: 600; color: #e9f2f7; }
QPushButton, QComboBox, QLineEdit, QDoubleSpinBox, QSpinBox {
    border: 1px solid #50565e; border-radius: 6px; padding: 6px 9px;
    min-height: 19px;
}
QPushButton { background: #393e44; color: #f2f4f6; }
QPushButton:hover { background: #474f57; border-color: #72808d; }
QPushButton:pressed { background: #292f35; }
QPushButton:disabled { background: #292d31; color: #777e85; border-color: #3a4046; }
QPushButton#primary { background: #276e4b; border: 1px solid #388d63; font-weight: 600; color: white; }
QPushButton#primary:hover { background: #31875c; }
QPushButton#primary:pressed { background: #20583c; }
QPushButton#primary:disabled { background: #293d34; color: #7d9185; border-color: #394b42; }
QLineEdit, QComboBox, QDoubleSpinBox, QSpinBox, QPlainTextEdit, QListWidget {
    background: #141619; selection-background-color: #315a76;
    selection-color: white;
}
QLineEdit:focus, QComboBox:focus, QDoubleSpinBox:focus, QSpinBox:focus { border-color: #70baff; }
QComboBox QAbstractItemView { background: #293038; border: 1px solid #50565e; selection-background-color: #315a76; }
QPlainTextEdit, QListWidget { border: 1px solid #454b51; border-radius: 6px; padding: 4px; }
QListWidget::item { padding: 4px; border-radius: 4px; }
QListWidget::item:selected { background: #315a76; }
QGroupBox { border: 1px solid #454b51; border-radius: 7px; margin-top: 10px; padding: 8px; }
QGroupBox::title { subcontrol-origin: margin; left: 10px; padding: 0 4px; color: #c9d2da; }
QSplitter::handle { background: #30373e; border-radius: 3px; }
QSplitter::handle:hover { background: #505e69; }
QScrollArea { border: none; }
QScrollBar:vertical { width: 16px; background: #11161b; border: 1px solid #454e57; margin: 0px; }
QScrollBar:horizontal { height: 16px; background: #11161b; border: 1px solid #454e57; margin: 0px; }
QScrollBar::handle:vertical { background: #30373e; border: 1px solid #505e69; border-radius: 5px; min-height: 32px; }
QScrollBar::handle:horizontal { background: #30373e; border: 1px solid #505e69; border-radius: 5px; min-width: 32px; }
QScrollBar::handle:vertical:hover, QScrollBar::handle:horizontal:hover { background: #505e69; }
QScrollBar::handle:vertical:pressed, QScrollBar::handle:horizontal:pressed { background: #454f58; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0px; border: none; }
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal { width: 0px; border: none; }
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical, QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal { background: #11161b; }
QCheckBox { spacing: 7px; }
QCheckBox::indicator { width: 15px; height: 15px; }
QTabWidget::pane { border: 1px solid #454b51; border-radius: 6px; }
QTabBar::tab { background: #30373e; border: 1px solid #454b51; padding: 8px 12px; }
QTabBar::tab:selected { background: #315a76; color: white; }
QToolTip { color: #f2f4f6; background: #303943; border: 1px solid #69737d; padding: 5px; }
"""


def load_settings(path=SETTINGS_PATH):
    if not path.exists():
        return {}, None
    try:
        data=json.loads(path.read_text(encoding='utf-8'))
        if not isinstance(data, dict) or data.get('version') != 1:
            raise ValueError('Unsupported settings format.')
        return data, None
    except (OSError, ValueError) as exc:
        return {}, f'Could not load settings: {exc}'


def restored_splitter_sizes(data):
    """Convert stored [preview, controls] widths to the new visual order."""
    sizes = data.get('splitter_sizes')
    if isinstance(sizes, list) and len(sizes) == 2:
        try:
            preview, controls = (max(100, int(value)) for value in sizes)
            return [controls, preview]
        except (TypeError, ValueError, OverflowError):
            pass
    return [600, 400]


def stored_splitter_sizes(sizes):
    """Preserve the original settings format, including for older releases."""
    controls, preview = sizes
    return [preview, controls]


def save_settings(data, path=SETTINGS_PATH):
    temporary=path.with_suffix(path.suffix+'.tmp')
    with temporary.open('w',encoding='utf-8') as stream:
        json.dump(data,stream,ensure_ascii=False,indent=2)
        stream.flush(); os.fsync(stream.fileno())
    os.replace(temporary,path)


class SettingsWriter:
    """Avoid rewriting and flushing an unchanged settings file.

    Compare against the last successful save in memory. A changed or missing
    file on disk invalidates the cache, preserving the previous save behavior.
    Real changes still use the same atomic replacement and fsync.
    """
    def __init__(self, path):
        self.path = path
        self.last_data = None
        self.last_signature = None

    def _signature(self):
        try:
            info = self.path.stat()
        except FileNotFoundError:
            return None
        return (info.st_size, info.st_mtime_ns, info.st_ctime_ns, info.st_ino)

    def save(self, data):
        if data == self.last_data and self.last_signature is not None:
            if self._signature() == self.last_signature:
                return False
        save_settings(data, self.path)
        self.last_data = data
        self.last_signature = self._signature()
        return True



def stored_region(data, box):
    try:
        old_box=tuple(int(v) for v in data['capture_bounds'])
        old_region=tuple(int(v) for v in data['region'])
        return reusable_region(old_box,old_region,box)
    except (KeyError,ValueError,TypeError):
        return None


def reusable_region(old_box, old_region, new_box):
    """Rebase a selected area when the same window is moved but not resized."""
    if old_box is None or old_region is None:
        return None
    l,t,r,b = old_box
    nl,nt,nr,nb = new_box
    if (r-l,b-t) != (nr-nl,nb-nt):
        return None
    x,y,w,h = old_region
    if not (l <= x < x+w <= r and t <= y < y+h <= b):
        return None
    return (nl+x-l, nt+y-t, w, h)


FILE_ACTION_ADDED = 1
FILE_ACTION_REMOVED = 2
FILE_ACTION_MODIFIED = 3
FILE_ACTION_RENAMED_OLD_NAME = 4
FILE_ACTION_RENAMED_NEW_NAME = 5


def notification_events(data, directory):
    """Decode ordered FILE_NOTIFY_INFORMATION records, preserving rename pairs."""
    if not data:
        raise RuntimeError('Directory notification buffer overflowed. Automation stopped; restart to check existing downloads.')
    events = []
    offset = 0
    while True:
        if offset + 12 > len(data):
            raise RuntimeError('Incomplete directory notification. Automation stopped.')
        following, action, name_size = struct.unpack_from('<III', data, offset)
        end = offset + 12 + name_size
        if action not in (1, 2, 3, 4, 5) or not name_size or name_size % 2 or end > len(data):
            raise RuntimeError('Invalid directory notification. Automation stopped.')
        name = data[offset+12:end].decode('utf-16-le', errors='surrogatepass')
        if name in ('.', '..') or any(c in name for c in ('/', '\\', ':', '\x00')):
            raise RuntimeError('Unexpected directory notification path. Automation stopped.')
        events.append((action, directory / name))
        if not following:
            return events
        if following % 4 or following < 12 + name_size or offset + following >= len(data):
            raise RuntimeError('Invalid directory notification offset. Automation stopped.')
        offset += following


class DirectoryOverlapped(ctypes.Structure):
    _fields_ = [('Internal', ctypes.c_size_t), ('InternalHigh', ctypes.c_size_t),
                ('Offset', wintypes.DWORD), ('OffsetHigh', wintypes.DWORD),
                ('hEvent', wintypes.HANDLE)]


class WindowsDirectoryWatcher:
    """One continuously armed ReadDirectoryChangesW request; no scanning fallback.

    A lost notification is fatal to the run: we cannot safely attribute a file
    to a click after an overflow. The next explicit run performs a fresh check.
    """
    def __init__(self, directory):
        self.directory = directory
        self.k = ctypes.WinDLL('kernel32', use_last_error=True)
        self.handle = self.event = None
        self.pending = False
        self.buffer = ctypes.create_string_buffer(65536)
        self.ov = DirectoryOverlapped()
        k = self.k
        ptr = ctypes.POINTER(DirectoryOverlapped)
        signatures = {
            'CreateFileW': ((wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE), wintypes.HANDLE),
            'CreateEventW': ((ctypes.c_void_p, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR), wintypes.HANDLE),
            'ResetEvent': ((wintypes.HANDLE,), wintypes.BOOL),
            'ReadDirectoryChangesW': ((wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD, wintypes.BOOL, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD), ptr, ctypes.c_void_p), wintypes.BOOL),
            'GetOverlappedResult': ((wintypes.HANDLE, ptr, ctypes.POINTER(wintypes.DWORD), wintypes.BOOL), wintypes.BOOL),
            'CancelIoEx': ((wintypes.HANDLE, ptr), wintypes.BOOL),
            'CloseHandle': ((wintypes.HANDLE,), wintypes.BOOL),
        }
        for name, (args, result) in signatures.items():
            fn = getattr(k, name)
            fn.argtypes = args
            fn.restype = result

    def __enter__(self):
        try:
            # FILE_LIST_DIRECTORY, share read/write/delete, OPEN_EXISTING,
            # FILE_FLAG_BACKUP_SEMANTICS | FILE_FLAG_OVERLAPPED.
            handle = self.k.CreateFileW(str(self.directory), 1, 7, None, 3, 0x42000000, None)
            if handle in (None, ctypes.c_void_p(-1).value):
                raise ctypes.WinError(ctypes.get_last_error())
            self.handle = handle
            self.event = self.k.CreateEventW(None, True, False, None)
            if not self.event:
                raise ctypes.WinError(ctypes.get_last_error())
            self._arm()
            return self
        except BaseException:
            self.__exit__(None, None, None)
            raise

    def _arm(self):
        if not self.k.ResetEvent(self.event):
            raise ctypes.WinError(ctypes.get_last_error())
        self.ov = DirectoryOverlapped()
        self.ov.hEvent = self.event
        # FILE_NOTIFY_CHANGE_FILE_NAME | SIZE | LAST_WRITE; nonrecursive.
        ok = self.k.ReadDirectoryChangesW(self.handle, self.buffer, len(self.buffer), False,
                                          0x01 | 0x08 | 0x10, None, ctypes.byref(self.ov), None)
        if not ok and ctypes.get_last_error() != 997:  # ERROR_IO_PENDING
            raise ctypes.WinError(ctypes.get_last_error())
        self.pending = True

    def drain(self, check_abort):
        events = []
        # Avoid an unbounded drain in a busy folder. A constantly busy folder
        # is unsafe for attribution to a single Telegram click anyway.
        for _ in range(256):
            check_abort()
            count = wintypes.DWORD()
            if not self.k.GetOverlappedResult(self.handle, ctypes.byref(self.ov), ctypes.byref(count), False):
                error = ctypes.get_last_error()
                if error == 996:  # ERROR_IO_INCOMPLETE
                    return events
                self.pending = False
                raise ctypes.WinError(error)
            self.pending = False
            # Copy only the notification bytes, not the entire 64 KiB buffer.
            if count.value > len(self.buffer):
                raise RuntimeError('Invalid directory notification size. Automation stopped.')
            data = ctypes.string_at(self.buffer, count.value)
            self._arm()  # rearm before decoding
            events.extend(notification_events(data, self.directory))
        raise RuntimeError('Download directory is continuously busy. Automation stopped to avoid ambiguous downloads.')

    def __exit__(self, *_):
        try:
            if self.pending:
                self.k.CancelIoEx(self.handle, ctypes.byref(self.ov))
                count = wintypes.DWORD()
                # Wait until cancellation/completion before freeing buffer/OVERLAPPED.
                self.k.GetOverlappedResult(self.handle, ctypes.byref(self.ov), ctypes.byref(count), True)
                self.pending = False
        finally:
            if self.event:
                self.k.CloseHandle(self.event)
                self.event = None
            if self.handle:
                self.k.CloseHandle(self.handle)
                self.handle = None


def file_state(path):
    """Read metadata for one notified path only; missing paths are normal."""
    try:
        info = path.stat(follow_symlinks=False)
    except (FileNotFoundError, NotADirectoryError):
        return None
    if not stat.S_ISREG(info.st_mode):
        return None
    return info.st_size, info.st_mtime_ns


class DownloadDirectoryIndex:
    """Index existing names once, then track only new files for each click.

    Existing downloads may keep writing or rename their files without becoming
    candidates. Keep the notification order so a rename inherits the origin of
    its old name, even if its two records arrive in different drains. The
    baseline is the persistent index, not an O(N) copy made before each click.
    """
    def __init__(self, directory, watcher, check_abort, emit):
        self.directory, self.watcher = directory, watcher
        self.check_abort, self.emit = check_abort, emit
        self.index = set()
        self.poll_paths = set()
        # None: no rename awaiting its new name; True/False: candidate/background.
        self.pending_rename = None
        self.initialized = False

    def initialize(self):
        if self.initialized:
            return
        self.emit('Indexing existing download files once; subsequent checks are event-driven.')
        count = 0
        next_drain = time.monotonic() + 1.0
        with os.scandir(self.directory) as entries:
            for number, entry in enumerate(entries):
                if number % 128 == 0:
                    self.check_abort()
                    if time.monotonic() >= next_drain:
                        self._consume_events(track_new=False)
                        next_drain = time.monotonic() + 1.0
                try:
                    if not entry.is_file(follow_symlinks=False):
                        continue
                except FileNotFoundError:
                    continue
                self.index.add(Path(entry.path))
                count += 1
                if count % 10000 == 0:
                    self.emit(f'Initial index: {count:,} files recorded.')
        self._consume_events(track_new=False)
        self.initialized = True
        self.emit(f'Initial index complete: {count:,} files. Existing transfers may continue; monitoring new files through Windows notifications.')

    def _consume_events(self, *, track_new):
        for action, path in self.watcher.drain(self.check_abort):
            self.check_abort()
            if action == FILE_ACTION_RENAMED_OLD_NAME:
                candidate = path in self.poll_paths
                if self.pending_rename is not None and (self.pending_rename or candidate):
                    raise RuntimeError('Overlapping rename notifications prevent reliable download attribution.')
                self.pending_rename = candidate
                self.poll_paths.discard(path)
                self.index.discard(path)
            elif action == FILE_ACTION_RENAMED_NEW_NAME:
                candidate = self.pending_rename is True
                self.pending_rename = None
                self.index.add(path)
                self.poll_paths.discard(path)
                if track_new and candidate:
                    self.poll_paths.add(path)
            elif action == FILE_ACTION_REMOVED:
                self.index.discard(path)
                self.poll_paths.discard(path)
            else:
                # A modification alone is not evidence that a transfer was
                # started by our click. Never promote an existing file, even
                # if it is still growing or was locked during the initial scan.
                if track_new and action == FILE_ACTION_ADDED and path not in self.index:
                    self.poll_paths.add(path)
                self.index.add(path)

    def begin(self):
        self.initialize()
        # Everything observed before this click belongs to the background,
        # including a rename whose new name has not arrived yet.
        self.poll_paths.clear()
        if self.pending_rename is not None:
            self.pending_rename = False
        self._consume_events(track_new=False)

    def poll(self):
        self._consume_events(track_new=True)
        changed = {}
        temporary_active = self.pending_rename is True
        # Only candidates created during this click need metadata or handle
        # checks. Existing manual transfers cannot delay their confirmation.
        for path in self.poll_paths:
            self.check_abort()
            state = file_state(path)
            if state is not None:
                changed[path] = state
                if is_temporary(path):
                    temporary_active = True
        return changed, temporary_active


def find_button(frame, templates, cv2):
    best = None
    for image in templates:
        h, w = image.shape[:2]
        if h > frame.shape[0] or w > frame.shape[1]:
            continue
        scores = cv2.matchTemplate(frame, image, cv2.TM_CCOEFF_NORMED)
        _, confidence, _, (x, y) = cv2.minMaxLoc(scores)
        if confidence >= MATCH_THRESHOLD and (best is None or confidence > best[0]):
            best = (confidence, x + w // 2, y + h // 2)
    return best



class UserAbort(KeyboardInterrupt):
    """Requested emergency stop."""


@contextmanager
def global_hotkeys(user32, hotkeys=None):
    """Register both keys on the calling thread and release even partial registrations."""
    hotkeys = DEFAULT_HOTKEYS if hotkeys is None else hotkeys
    bindings = check_hotkey_settings(hotkeys)
    user32.RegisterHotKey.argtypes = (wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT)
    user32.RegisterHotKey.restype = wintypes.BOOL
    user32.UnregisterHotKey.argtypes = (wintypes.HWND, ctypes.c_int)
    user32.UnregisterHotKey.restype = wintypes.BOOL
    user32.PeekMessageW.argtypes = (ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT, wintypes.UINT)
    user32.PeekMessageW.restype = wintypes.BOOL
    registered = []
    paused = False
    try:
        for action, (modifiers, vk) in bindings.items():
            identifier = HOTKEY_IDS[action]
            if not user32.RegisterHotKey(None, identifier, modifiers | 0x4000, vk):  # MOD_NOREPEAT
                raise RuntimeError(f'Could not register the global {action} hotkey ({hotkey_label(hotkeys[action])}). Choose a different shortcut or close the application using it.')
            registered.append(identifier)

        def check():
            nonlocal paused
            msg = wintypes.MSG()
            while user32.PeekMessageW(ctypes.byref(msg), None, 0x0312, 0x0312, 1):
                if msg.wParam == HOTKEY_IDS['stop']:
                    raise UserAbort('Emergency stop.')
                if msg.wParam == HOTKEY_IDS['pause']:
                    paused = not paused
            return paused
        yield check
    finally:
        for identifier in reversed(registered):
            user32.UnregisterHotKey(None, identifier)


def window_title(user32, hwnd):
    title_buf = ctypes.create_unicode_buffer(512)
    user32.GetWindowTextW(ctypes.c_void_p(hwnd), title_buf, len(title_buf))
    return title_buf.value


def telegram_window(user32, hwnd):
    """Verify the specified window belongs to Telegram Desktop."""
    if not hwnd:
        return None
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    kernel32 = ctypes.windll.kernel32
    kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.QueryFullProcessImageNameW.argtypes = (wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD))
    kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    kernel32.CloseHandle.restype = wintypes.BOOL
    handle = kernel32.OpenProcess(0x1000, False, pid.value)
    if not handle:
        return None
    try:
        path = ctypes.create_unicode_buffer(32768)
        length = wintypes.DWORD(len(path))
        if kernel32.QueryFullProcessImageNameW(handle, 0, path, ctypes.byref(length)):
            if Path(path.value).name.casefold() == 'telegram.exe':
                return hwnd
    finally:
        kernel32.CloseHandle(handle)
    return None




def window_bounds(user32, hwnd):
    rect = wintypes.RECT()
    if not user32.GetWindowRect(hwnd, ctypes.byref(rect)):
        raise RuntimeError('Could not get the Telegram window position.')
    return rect.left, rect.top, rect.right, rect.bottom


def list_telegram_windows(user32):
    result = []
    callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    @callback_type
    def visit(hwnd, _):
        if user32.IsWindowVisible(hwnd) and window_title(user32, hwnd) and telegram_window(user32, hwnd):
            result.append((hwnd, window_title(user32, hwnd)))
        return True
    user32.EnumWindows.argtypes = (callback_type, wintypes.LPARAM)
    user32.EnumWindows(visit, 0)
    return result


def as_templates(templates):
    """Accept a single ndarray or a sequence of selected controls."""
    return templates if isinstance(templates, (list, tuple)) else (templates,)


def all_matches(frame, templates, cv2, np):
    """Find non-overlapping color-template matches in reading order."""
    candidates = []
    for template in as_templates(templates):
        h, w = template.shape[:2]
        if h > frame.shape[0] or w > frame.shape[1]:
            continue
        scores = cv2.matchTemplate(frame, template, cv2.TM_CCOEFF_NORMED)
        for _ in range(500):
            _, confidence, _, (x, y) = cv2.minMaxLoc(scores)
            if confidence < MATCH_THRESHOLD:
                break
            candidates.append((confidence, x, y, w, h))
            scores[max(0, y-h+1):y+h, max(0, x-w+1):x+w] = -1
    matches = []
    for candidate in sorted(candidates, key=lambda a: -a[0]):
        _, x, y, w, h = candidate
        # Suppress duplicate detections of the same physical control across templates.
        if any(max(0, min(x+w, ax+aw)-max(x, ax)) *
               max(0, min(y+h, ay+ah)-max(y, ay)) >= .5 * min(w*h, aw*ah)
               for _, ax, ay, aw, ah in matches):
            continue
        matches.append(candidate)
    return sorted(matches, key=lambda match: (match[2], match[1]))


def target_similarity(patch, templates, cv2):
    return max((float(cv2.matchTemplate(patch, template, cv2.TM_CCOEFF_NORMED)[0, 0])
                for template in as_templates(templates) if patch.shape == template.shape), default=-1.0)


def is_temporary(path):
    return path.name.casefold().endswith(tuple(s.casefold() for s in TEMPORARY_FILE_SUFFIXES))


def is_final_file(path, state):
    return (state[0] > 0 and not is_temporary(path) and
            (not FILE_EXTENSIONS or path.suffix.casefold() in {s.casefold() for s in FILE_EXTENSIONS}))


def exclusive_file_status(path, kernel32=None):
    """Probe without modifying a file. Return (available, reason).

    Share mode zero conflicts with existing read/write/delete access. Close our
    own handle immediately. Unknown errors are NOT proof of completion.
    """
    if kernel32 is None:
        kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel32.CreateFileW.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                                        ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE)
        kernel32.CreateFileW.restype = wintypes.HANDLE
        kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
        kernel32.CloseHandle.restype = wintypes.BOOL
    # WindowsDirectoryWatcher already binds these Win32 signatures once. Reuse
    # them instead of rebuilding ctypes signatures for each candidate probe.
    create = kernel32.CreateFileW
    close = kernel32.CloseHandle
    # GENERIC_READ, no sharing, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL.
    handle = create(str(path), 0x80000000, 0, None, 3, 0x80, None)
    if handle == ctypes.c_void_p(-1).value or handle is None:
        error = ctypes.get_last_error()
        if error in (32, 33):
            return False, 'file in use (sharing/lock violation)'
        return False, f'exclusive open failed (Win32 error {error})'
    if not close(handle):
        raise OSError('Could not close the file-probe handle.')
    return True, 'exclusive open succeeded'


def scroll_parameters(direction):
    """Return signed wheel ticks and the history direction for status messages."""
    if direction not in ('older', 'newer'):
        raise ValueError(f'Invalid scroll direction: {direction!r}')
    ticks = abs(int(SCROLL_TICKS))
    if ticks == 0:
        raise ValueError('SCROLL_TICKS must be nonzero.')
    return (ticks if direction == 'older' else -ticks), direction


def next_download_control(matches, direction=DEFAULT_DOWNLOAD_DIRECTION):
    """Select the next live control vertically, keeping left-to-right ties."""
    if direction not in ('up', 'down'):
        raise ValueError(f'Invalid download direction: {direction!r}')
    return min(matches, key=lambda match: (match[2] if direction == 'down' else -match[2], match[1]),
               default=None)


def pointer_parking_position(bounds, region=None):
    """Keep the pointer away from message controls, preferably in the chat header."""
    l,t,r,b = bounds
    x = (l+r)//2
    y = t + min(30, max(1,(b-t)//4))
    if region is not None:
        rx,ry,rw,rh = region
        if ry-t >= 12:
            y = max(t+6, min(y,ry-6))
        elif rx-l >= 12:
            x = rx-6
        elif r-(rx+rw) >= 12:
            x = rx+rw+6
        elif b-(ry+rh) >= 12:
            y = ry+rh+6
        else:
            return None
    return x,y


def live_preview_matches(reference, current, template, cv2, np):
    """Report positional overlap for diagnostics; never require stale coordinates."""
    if current.shape != reference.shape:
        raise RuntimeError('The live capture dimensions differ from the selected area. Capture Telegram again.')
    expected = all_matches(reference, template, cv2, np)
    actual = all_matches(current, template, cv2, np)
    remaining = list(actual)
    matched = 0
    for _, x, y, _, _ in expected:
        candidates = [(abs(a[1]-x)+abs(a[2]-y), i) for i,a in enumerate(remaining)
                      if abs(a[1]-x) <= START_BUTTON_POSITION_TOLERANCE
                      and abs(a[2]-y) <= START_BUTTON_POSITION_TOLERANCE]
        if candidates:
            remaining.pop(min(candidates)[1]); matched += 1
    return matched, len(expected), len(actual)


def stationary_frame(old, new, cv2, np):
    """Ignore small local changes while looking for an unchanged scroll position."""
    if old.shape != new.shape:
        return False
    diff = cv2.absdiff(old, new)
    h,w = diff.shape[:2]
    size = SCROLL_TILE_SIZE
    # Count tiles containing visible details, not the flat background of the chat.
    values = []
    for y in range(0,h,size):
        for x in range(0,w,size):
            a = old[y:y+size,x:x+size]; b = new[y:y+size,x:x+size]
            if max(float(a.std()),float(b.std())) >= 6:
                values.append(float(np.mean(diff[y:y+size,x:x+size])))
    if not values:
        return float(np.mean(diff)) < SCROLL_TILE_DIFFERENCE
    return sum(v < SCROLL_TILE_DIFFERENCE for v in values)/len(values) >= SCROLL_UNCHANGED_FRACTION


class AutomationStats:
    """Per-run confirmed file count and monotonic active time, excluding pauses."""

    def __init__(self):
        self.completed = 0
        self._elapsed = 0.0
        self._active_since = None
        self._running = False

    def begin(self, now):
        self.completed = 0
        self._elapsed = 0.0
        self._active_since = now
        self._running = True

    def pause(self, now):
        if self._active_since is not None:
            self._elapsed += max(0.0, now - self._active_since)
            self._active_since = None

    def resume(self, now):
        if self._running and self._active_since is None:
            self._active_since = now

    def finish(self, now):
        self.pause(now)
        self._running = False

    def confirm(self, count):
        if self._running:
            self.completed = max(self.completed, count)

    def elapsed_seconds(self, now):
        return self._elapsed + (max(0.0, now - self._active_since)
                                if self._active_since is not None else 0.0)

    def labels(self, now):
        hours, remainder = divmod(int(self.elapsed_seconds(now)), 3600)
        minutes, seconds = divmod(remainder, 60)
        return f'Downloaded: {self.completed:,}', f'Active: {hours:02d}:{minutes:02d}:{seconds:02d}'


def automate(gui, cv2, np, user32, hwnd, bounds, region, template, reference, directory, emit, direction=DEFAULT_SCROLL_DIRECTION, stop_event=None, on_progress=None, *, download_direction=DEFAULT_DOWNLOAD_DIRECTION, hotkeys=None):
    hotkeys = dict(DEFAULT_HOTKEYS if hotkeys is None else hotkeys)

    def progress(kind, value=None):
        if on_progress is not None:
            on_progress(kind, value, time.monotonic())

    wheel_ticks, direction = scroll_parameters(direction)
    x1, y1, width, height = region
    x2, y2 = x1 + width, y1 + height
    completed = unchanged = scrolls = target_changes = 0
    with global_hotkeys(user32, hotkeys) as check_hotkey, WindowsDirectoryWatcher(directory) as watcher:
        manual_paused = False
        transfer_pending = False
        paused_seconds = 0.0

        def check_abort():
            nonlocal manual_paused
            if stop_event is not None and stop_event.is_set():
                raise UserAbort('Stop requested from the interface.')
            manual_paused = check_hotkey()

        download_index = DownloadDirectoryIndex(directory, watcher, check_abort, emit)
        focus_generation = 0

        def active_now():
            return time.monotonic() - paused_seconds

        def verify():
            nonlocal focus_generation, paused_seconds
            reason = None
            pause_started = None
            ready_since = None
            pause_label = hotkey_label(hotkeys['pause'])
            while True:
                check_abort()
                gui.failSafeCheck()
                if hasattr(user32, 'IsWindow') and not user32.IsWindow(hwnd):
                    raise RuntimeError('Telegram was closed. Capture its window again.')
                foreground = (user32.GetForegroundWindow() == hwnd
                              and not (hasattr(user32, 'IsIconic') and user32.IsIconic(hwnd)))
                blocked = 'manual' if manual_paused else ('focus' if not foreground else None)
                if blocked is not None:
                    if reason is None:
                        pause_started = time.monotonic()
                        focus_generation += 1
                    if reason != blocked:
                        progress('paused', 'manual' if blocked == 'manual' else None)
                        if blocked == 'manual':
                            emit(f'Paused manually. Press {pause_label} to resume.')
                        else:
                            emit('Paused: Telegram is not in the foreground. Return to Telegram to resume.')
                        reason = blocked
                    ready_since = None
                else:
                    if window_bounds(user32, hwnd) != bounds:
                        raise RuntimeError('Telegram moved or resized. Capture the window again.')
                    if reason is None:
                        return
                    if ready_since is None:
                        ready_since = time.monotonic()
                    now = time.monotonic()
                    if now - ready_since >= FOCUS_RESUME_DELAY:
                        paused_seconds += now - pause_started
                        progress('running')
                        emit('Automation resumed.' if reason == 'manual' else 'Telegram is in the foreground again. Resuming automatically.')
                        return
                # Telegram may finish an in-flight transfer during a pause. Keep
                # draining ordered notifications without confirming any file or
                # issuing input; preserve attribution across the pause.
                download_index._consume_events(track_new=transfer_pending)
                time.sleep(ABORT_POLL_INTERVAL)

        def wait(seconds):
            deadline = active_now() + seconds
            while True:
                verify()
                remaining = deadline - active_now()
                if remaining <= 0:
                    return
                time.sleep(min(ABORT_POLL_INTERVAL, remaining))

        def frame():
            while True:
                verify()
                generation = focus_generation
                image = gui.screenshot()
                verify()
                if generation == focus_generation:
                    return rgb_array(image.crop((x1, y1, x2, y2)), np)

        def wait_for_file(control):
            observed = {}
            announced = {}
            started = last_progress = last_report = active_now()
            previous = ({}, False)
            left, top, w, h = control
            last_generation = focus_generation
            while True:
                verify()
                if last_generation != focus_generation:
                    # Do not credit manual or focus pauses as continuously
                    # observed unlocked time. Recheck from the beginning.
                    observed.clear()
                    last_generation = focus_generation
                now = active_now()
                changed, temporary_active = download_index.poll()
                snapshot = (changed, temporary_active)
                if snapshot != previous:
                    last_progress = now
                    previous = snapshot
                candidates = {p: state for p,state in changed.items() if is_final_file(p,state)}
                # Multiple changed files cannot be attributed reliably to one click.
                if len(candidates) > 1:
                    raise RuntimeError('Multiple new files appeared after one click. The automated download cannot be identified reliably.')
                for path, state in candidates.items():
                    # While a temporary file for this click exists, completion is impossible.
                    # Do not open the final candidate just to discard the result.
                    if temporary_active:
                        available, status = False, 'waiting for temporary files'
                    else:
                        available, status = exclusive_file_status(path, watcher.k)
                    if announced.get(path) != status:
                        emit(f'{path.name}: {status}.')
                        announced[path] = status
                    # Never count an unchanged size or a sharing violation as completion.
                    if not available or temporary_active:
                        observed.pop(path, None)
                        continue
                    live = frame()
                    if last_generation != focus_generation:
                        observed.clear()
                        last_generation = focus_generation
                        continue
                    patch = live[top:top+h,left:left+w]
                    if target_similarity(patch, template, cv2) >= MATCH_THRESHOLD:
                        observed.pop(path,None)
                        continue
                    # Re-read metadata after the exclusive-open check; the file may
                    # have changed between directory enumeration and the probe.
                    confirmed_snapshot = download_index.poll()
                    verify()
                    if last_generation != focus_generation:
                        observed.clear()
                        last_generation = focus_generation
                        continue
                    if confirmed_snapshot != snapshot:
                        observed.pop(path,None)
                        continue
                    prev = observed.get(path)
                    if prev is None or prev[0] != state:
                        observed[path] = (state, now)
                        emit(f'{path.name}: checking that the file remains unlocked for {FILE_UNLOCK_CONFIRM_SECONDS:g} s.')
                    elif now - prev[1] >= FILE_UNLOCK_CONFIRM_SECONDS:
                        return path
                for path in list(observed):
                    if path not in candidates:
                        del observed[path]
                if DOWNLOAD_MAX_TIMEOUT and now - started >= DOWNLOAD_MAX_TIMEOUT:
                    raise RuntimeError('Maximum download duration reached.')
                if DOWNLOAD_IDLE_TIMEOUT and now - last_progress >= DOWNLOAD_IDLE_TIMEOUT:
                    raise RuntimeError('Download idle timeout reached.')
                if now-last_report >= WAIT_STATUS_INTERVAL:
                    emit(f'Still waiting for the current download ({int(now-started)} s elapsed, {int(now-last_progress)} s without disk changes).')
                    last_report=now
                wait(FILE_POLL_INTERVAL)

        verify()
        park = pointer_parking_position(bounds, region)
        if park is not None:
            gui.moveTo(*park)
            wait(WINDOW_SETTLE_DELAY)
        current = frame()
        matched, expected, visible = live_preview_matches(reference,current,template,cv2,np)
        emit(f'Startup: {visible} live control(s); {matched}/{expected} previous controls at their original positions (informational only).')
        if visible == 0:
            emit(f'No saved pattern currently visible. Searching {direction} messages.')
        elif matched != expected:
            emit('Control positions changed. Using live detections instead of the previous coordinates.')
        progress('running')
        emit(f'Started. Scroll direction: {direction}. Download direction: {download_direction}. {hotkey_summary(hotkeys)}. Unlocked confirmation: {FILE_UNLOCK_CONFIRM_SECONDS:g} s; post-download delay: {DOWNLOAD_DELAY:g} s.')
        while True:
            current = frame()
            generation = focus_generation
            button = next_download_control(all_matches(current, template, cv2, np), download_direction)
            if button is not None:
                confidence, left, top, w, h = button
                x, y = left + w//2, top + h//2
                # The initial O(N) index runs only once, not per click.
                download_index.initialize()
                wait(CLICK_DELAY)
                # Verify BEFORE hovering, because hovering can underline or recolor DOWNLOAD.
                live = frame()
                if generation != focus_generation:
                    continue
                patch = live[top:top+h,left:left+w]
                if target_similarity(patch, template, cv2) < MATCH_THRESHOLD:
                    target_changes += 1
                    emit(f'The control moved before the mouse was moved ({target_changes}/{MAX_TARGET_CHANGES}).')
                    if target_changes >= MAX_TARGET_CHANGES:
                        raise RuntimeError('Controls keep moving. Capture Telegram again.')
                    continue
                target_changes = 0
                generation = focus_generation
                verify()
                if generation != focus_generation:
                    continue
                gui.moveTo(x1 + x, y1 + y)
                verify()
                if generation != focus_generation:
                    continue
                # Capture a sparse baseline immediately before sending input.
                download_index.begin()
                verify()
                if generation != focus_generation:
                    continue
                try:
                    gui.click(x1 + x, y1 + y, hwnd)
                except FocusInterrupted:
                    verify()
                    continue
                transfer_pending = True
                emit(f'Left click sent to ({x1+x}, {y1+y}); match={confidence:.3f}. Waiting for a file in {directory}…')
                # Park the pointer immediately, so hover effects cannot obscure controls.
                verify()
                gui.moveTo(*(park if park is not None else (x2-8,y2-8)))
                path = wait_for_file((left, top, w, h))
                if path is None:
                    raise RuntimeError('The current download could not be confirmed.')
                transfer_pending = False
                completed += 1
                progress('downloaded', completed)
                unchanged = 0
                emit(f'[{completed}] {path.name}')
                wait(DOWNLOAD_DELAY)
                after = frame()
                # Check the clicked location, not the entire frame (a video may be playing).
                patch = after[top:top+h,left:left+w]
                if target_similarity(patch, template, cv2) >= MATCH_THRESHOLD:
                    raise RuntimeError('The same download control is still visible at the clicked position. Stopped to avoid repeated downloads.')
                continue
            if MAX_SCROLLS and scrolls >= MAX_SCROLLS:
                break
            verify()
            if generation != focus_generation:
                continue
            gui.moveTo((x1+x2)//2, (y1+y2)//2)
            verify()
            if generation != focus_generation:
                continue
            if user32.GetForegroundWindow() != hwnd:
                continue
            verify()
            if generation != focus_generation:
                continue
            try:
                if hasattr(gui,'scroll_in_window'):
                    gui.scroll_in_window(wheel_ticks,hwnd)
                else:
                    gui.scroll(wheel_ticks)
            except FocusInterrupted:
                verify()
                continue
            scrolls += 1
            emit(f'Looking for {direction} messages… scroll {scrolls}')
            wait(SCROLL_DELAY)
            new = frame()
            if generation != focus_generation:
                unchanged = 0
                continue
            unchanged = unchanged + 1 if stationary_frame(current,new,cv2,np) else 0
            if unchanged >= MAX_UNCHANGED_SCROLLS:
                emit(f'No visible scrolling progress after {unchanged} attempts toward {direction} messages.')
                break
        emit(f'Finished. Files detected on disk: {completed}. Scrolls: {scrolls}.')


class FocusInterrupted(RuntimeError):
    """The foreground changed before an input event was sent."""


class MouseInput(ctypes.Structure):
    _fields_ = [('dx', ctypes.c_int32), ('dy', ctypes.c_int32),
                ('mouseData', ctypes.c_uint32), ('dwFlags', ctypes.c_uint32),
                ('time', ctypes.c_uint32), ('dwExtraInfo', ctypes.c_size_t)]


class InputUnion(ctypes.Union):
    _fields_ = [('mi', MouseInput)]


class NativeInput(ctypes.Structure):
    _fields_ = [('type', ctypes.c_uint32), ('data', InputUnion)]


class WindowsMouse:
    """Minimal native mouse adapter; no dependency on Tk or PyAutoGUI."""
    class FailSafeException(RuntimeError):
        pass

    def __init__(self, user32):
        from PIL import ImageGrab
        self.user32 = user32
        self.grab = ImageGrab.grab
        user32.GetCursorPos.argtypes = (ctypes.POINTER(wintypes.POINT),)
        user32.GetCursorPos.restype = wintypes.BOOL
        user32.SetCursorPos.argtypes = (ctypes.c_int, ctypes.c_int)
        user32.SetCursorPos.restype = wintypes.BOOL
        user32.SendInput.argtypes = (wintypes.UINT, ctypes.POINTER(NativeInput), ctypes.c_int)
        user32.SendInput.restype = wintypes.UINT
        user32.WindowFromPoint.argtypes = (wintypes.POINT,)
        user32.WindowFromPoint.restype = wintypes.HWND
        user32.GetAncestor.argtypes = (wintypes.HWND, wintypes.UINT)
        user32.GetAncestor.restype = wintypes.HWND

    def failSafeCheck(self):
        point = wintypes.POINT()
        if not self.user32.GetCursorPos(ctypes.byref(point)):
            raise RuntimeError('Could not get the mouse position.')
        w, h = self.user32.GetSystemMetrics(0), self.user32.GetSystemMetrics(1)
        if (point.x, point.y) in ((0,0), (0,h-1), (w-1,0), (w-1,h-1)):
            raise self.FailSafeException('Mouse emergency stop.')

    def screenshot(self):
        return self.grab(all_screens=False)

    def moveTo(self, x, y):
        self.failSafeCheck()
        if not self.user32.SetCursorPos(int(x), int(y)):
            raise RuntimeError('Could not move the mouse.')

    def send_mouse(self, flags, data=0):
        event = NativeInput(0, InputUnion(mi=MouseInput(0, 0, data & 0xffffffff, flags, 0, 0)))
        if self.user32.SendInput(1, ctypes.byref(event), ctypes.sizeof(event)) != 1:
            raise RuntimeError('Windows rejected a mouse event (SendInput). Check that Telegram and this program run with the same privilege level.')

    def click(self, x, y, hwnd):
        self.failSafeCheck()
        point = wintypes.POINT()
        if not self.user32.GetCursorPos(ctypes.byref(point)) or (point.x, point.y) != (x, y):
            raise RuntimeError('The cursor moved before the click. Automation stopped.')
        if self.user32.GetForegroundWindow() != hwnd:
            raise FocusInterrupted('Telegram lost focus before the click.')
        target = self.user32.WindowFromPoint(point)
        if not target or self.user32.GetAncestor(target, 2) != hwnd:
            if self.user32.GetForegroundWindow() != hwnd:
                raise FocusInterrupted('Telegram lost focus before the click.')
            raise RuntimeError('Another window covers the download control. Automation stopped.')
        self.send_mouse(0x0002)  # MOUSEEVENTF_LEFTDOWN
        try:
            time.sleep(CLICK_HOLD_SECONDS)
        finally:
            self.send_mouse(0x0004)  # MOUSEEVENTF_LEFTUP

    def scroll(self, ticks):
        self.failSafeCheck()
        self.send_mouse(0x0800, int(ticks)*120)

    def scroll_in_window(self, ticks, hwnd):
        self.failSafeCheck()
        if self.user32.GetForegroundWindow() != hwnd:
            raise FocusInterrupted('Telegram lost focus before scrolling.')
        point = wintypes.POINT()
        if not self.user32.GetCursorPos(ctypes.byref(point)):
            raise RuntimeError('Could not get the mouse position.')
        target=self.user32.WindowFromPoint(point)
        if not target or self.user32.GetAncestor(target,2)!=hwnd:
            if self.user32.GetForegroundWindow()!=hwnd:
                raise FocusInterrupted('Telegram lost focus before scrolling.')
            raise RuntimeError('Another window covers the scrolling area. Automation stopped.')
        self.scroll(ticks)


def clamp_preview_zoom(scale):
    return max(MIN_PREVIEW_ZOOM, min(MAX_PREVIEW_ZOOM, scale))


def preview_zoom_scroll_value(current_scroll, image_origin, image_coordinate, scale, viewport_anchor):
    """Shift a scrollbar to keep an original image coordinate at the viewport anchor.

    The image origin is measured in viewport coordinates after changing the
    scale. Qt clamps the requested value to the available scroll range.
    """
    return round(current_scroll + image_origin + image_coordinate * scale - viewport_anchor)


def preview_selection_bounds(first, last, width, height):
    """Convert a nonempty drag in image coordinates to a clipped, half-open pixel box."""
    ax, ay = first; bx, by = last
    if abs(ax-bx) < 1e-8 or abs(ay-by) < 1e-8:
        return None
    x1 = max(0, min(width, math.floor(min(ax,bx)+1e-8)))
    y1 = max(0, min(height, math.floor(min(ay,by)+1e-8)))
    x2 = max(0, min(width, math.ceil(max(ax,bx)-1e-8)))
    y2 = max(0, min(height, math.ceil(max(ay,by)-1e-8)))
    return (x1,y1,x2,y2) if x2>x1 and y2>y1 else None


def windows_memory_sample():
    """Return process memory counters without introducing a runtime dependency."""
    class ProcessMemoryCounters(ctypes.Structure):
        _fields_ = [('cb', wintypes.DWORD), ('PageFaultCount', wintypes.DWORD)] + [
            (name, ctypes.c_size_t) for name in (
                'PeakWorkingSetSize', 'WorkingSetSize', 'QuotaPeakPagedPoolUsage',
                'QuotaPagedPoolUsage', 'QuotaPeakNonPagedPoolUsage', 'QuotaNonPagedPoolUsage',
                'PagefileUsage', 'PeakPagefileUsage', 'PrivateUsage')]

    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    get_process = kernel.GetCurrentProcess
    get_process.argtypes = ()
    get_process.restype = wintypes.HANDLE
    psapi = ctypes.WinDLL('psapi', use_last_error=True)
    get_memory = psapi.GetProcessMemoryInfo
    get_memory.argtypes = (wintypes.HANDLE, ctypes.POINTER(ProcessMemoryCounters), wintypes.DWORD)
    get_memory.restype = wintypes.BOOL
    counters = ProcessMemoryCounters()
    counters.cb = ctypes.sizeof(counters)
    if not get_memory(get_process(), ctypes.byref(counters), counters.cb):
        raise ctypes.WinError(ctypes.get_last_error())
    return {'working_set_bytes': counters.WorkingSetSize,
            'peak_working_set_bytes': counters.PeakWorkingSetSize,
            'private_bytes': counters.PrivateUsage}


def windows_loaded_modules():
    """List loaded native module filenames in the current Windows process."""
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    get_process = kernel.GetCurrentProcess
    get_process.argtypes = ()
    get_process.restype = wintypes.HANDLE
    process = get_process()
    enumerate_modules = ctypes.WinDLL('psapi', use_last_error=True).EnumProcessModules
    enumerate_modules.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.HMODULE),
                                 wintypes.DWORD, ctypes.POINTER(wintypes.DWORD))
    enumerate_modules.restype = wintypes.BOOL
    get_filename = kernel.GetModuleFileNameW
    get_filename.argtypes = (wintypes.HMODULE, wintypes.LPWSTR, wintypes.DWORD)
    get_filename.restype = wintypes.DWORD
    capacity = 256
    while True:
        modules = (wintypes.HMODULE * capacity)()
        needed = wintypes.DWORD()
        if not enumerate_modules(process, modules, ctypes.sizeof(modules), ctypes.byref(needed)):
            raise ctypes.WinError(ctypes.get_last_error())
        if needed.value <= ctypes.sizeof(modules):
            break
        capacity = needed.value // ctypes.sizeof(wintypes.HMODULE) + 32
    names = set()
    for module in modules[:needed.value // ctypes.sizeof(wintypes.HMODULE)]:
        buffer = ctypes.create_unicode_buffer(32768)
        length = get_filename(module, buffer, len(buffer))
        if length:
            names.add(Path(buffer.value).name)
    return sorted(names, key=str.casefold)


def rgb_array(image, np):
    """Expose RGB pixels for read-only recognition without a redundant copy."""
    return np.asarray(image if image.mode == 'RGB' else image.convert('RGB'))


# Keep native DLL search registrations alive for the process lifetime.
_recognition_dll_directory = None


@lru_cache(maxsize=1)
def recognition_backend():
    """Load numerical libraries on demand, with no unnecessary BLAS workers."""
    global _recognition_dll_directory
    # NumPy's OpenBLAS backend may commit substantial memory per worker on
    # Windows. This app never performs BLAS matrix operations. Set the limit
    # BEFORE importing NumPy or OpenCV (which itself imports NumPy).
    os.environ['OPENBLAS_NUM_THREADS'] = '1'
    os.environ['OPENBLAS_DEFAULT_NUM_THREADS'] = '1'
    if os.name == 'nt' and getattr(sys, 'frozen', False):
        libs = Path(sys._MEIPASS) / 'numpy.libs'
        if libs.is_dir() and _recognition_dll_directory is None:
            _recognition_dll_directory = os.add_dll_directory(str(libs))
    import numpy as np
    import cv2
    # Bound OpenCV's own worker pool separately from BLAS; color matching
    # still uses OpenCV's optimized native implementation.
    cv2.setNumThreads(min(4, os.cpu_count() or 1))
    return cv2, np


def decode_pattern(encoded):
    """Restore an RGB PNG pattern without initializing numerical libraries."""
    from PIL import Image
    if not isinstance(encoded, str) or len(encoded) > 400000:
        raise ValueError('Invalid template size')
    with Image.open(BytesIO(base64.b64decode(encoded, validate=True)), formats=['PNG']) as image:
        if not (8 <= image.width <= 320 and 6 <= image.height <= 160):
            raise ValueError('Invalid template dimensions')
        return image.convert('RGB')


def encode_pattern(image):
    """Keep the existing base64 PNG settings format, without OpenCV."""
    with BytesIO() as output:
        image.save(output, format='PNG')
        return base64.b64encode(output.getvalue()).decode('ascii')


def run_gui(settings_path=SETTINGS_PATH, *, smoke_test=False):
    from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
    user32 = ctypes.windll.user32
    user32.GetForegroundWindow.restype = wintypes.HWND
    for name in ('GetWindowRect', 'IsWindowVisible', 'IsIconic', 'IsWindow', 'SetForegroundWindow'):
        fn = getattr(user32, name)
        fn.restype = wintypes.BOOL
        fn.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.RECT)) if name == 'GetWindowRect' else (wintypes.HWND,)
    user32.ShowWindow.argtypes = (wintypes.HWND, ctypes.c_int)
    user32.ShowWindow.restype = wintypes.BOOL
    gui = WindowsMouse(user32)
    downloads = C.QStandardPaths.writableLocation(C.QStandardPaths.StandardLocation.DownloadLocation)
    default_directory = Path(downloads) / 'Telegram Desktop' if downloads else DOWNLOAD_DIRECTORY

    def set_tab_order(*widgets):
        for first, second in zip(widgets, widgets[1:]):
            W.QWidget.setTabOrder(first, second)

    class GripHandle(W.QSplitterHandle):
        def paintEvent(self,event):
            super().paintEvent(event)
            p=G.QPainter(self)
            p.setRenderHint(G.QPainter.RenderHint.Antialiasing)
            p.setPen(C.Qt.PenStyle.NoPen)
            p.setBrush(G.QColor('#c2ccd5'))
            cx,cy=self.width()/2,self.height()/2
            for yy in (-8,0,8):
                p.drawEllipse(C.QPointF(cx,cy+yy),2.0,2.0)

    class GripSplitter(W.QSplitter):
        def createHandle(self):
            return GripHandle(self.orientation(),self)

    class Preview(W.QWidget):
        selected = C.Signal(int, int, int, int)
        def __init__(self):
            super().__init__()
            self.image = None
            self.matches = []
            self.drag = self.end = None
            self.selectable = False
            self.target = C.QRectF()
            self.setMinimumSize(100, 100)
            self.zoom_area = None
            self.zoom_scale = None
            self.zoom_label = None
            self.pan_position = None
            self.wheel_remainder = 0
            self.selection_color = '#27ef77'
            self.setCursor(C.Qt.CursorShape.ArrowCursor)

        def set_image(self, image, matches=(), selectable=False):
            self.drag = self.end = self.pan_position = None
            self.matches = list(matches)
            self.selectable = selectable
            self.setCursor(C.Qt.CursorShape.CrossCursor if selectable else C.Qt.CursorShape.ArrowCursor)
            if image is None:
                self.image = None
            else:
                rgb = image if image.mode == 'RGB' else image.convert('RGB')
                self.image = G.QImage(rgb.tobytes(), rgb.width, rgb.height, rgb.width*3, G.QImage.Format.Format_RGB888).copy()
            # The main preview follows its available space. Dialogs use a fixed
            # scale, initialized once after their layout has been displayed.
            if self.zoom_area is None:
                self.zoom_scale = None
                self.setMinimumSize(100,100)
            elif self.zoom_scale is None:
                self.set_zoom(1.0)
            else:
                self.set_zoom(self.zoom_scale)
            self.update()

        def fit_image(self):
            if self.image is None or self.zoom_area is None: return
            available=self.zoom_area.maximumViewportSize()
            self.set_zoom(min(max(1,available.width()-16)/self.image.width(),
                              max(1,available.height()-16)/self.image.height()))
            self.zoom_area.horizontalScrollBar().setValue(0)
            self.zoom_area.verticalScrollBar().setValue(0)

        def viewport_center(self):
            viewport = self.zoom_area.viewport()
            return C.QPointF(viewport.width() / 2, viewport.height() / 2)

        def viewport_image_point(self, anchor):
            """Map a viewport position to original, unscaled image coordinates."""
            origin = C.QPointF(self.mapTo(self.zoom_area.viewport(), C.QPoint(0, 0)))
            return self.point(anchor - origin)

        def set_zoom(self, scale, *, anchor=None):
            """Zoom around the viewport center, or a supplied cursor position."""
            if self.image is None or self.zoom_area is None: return
            center = anchor is None
            if center:
                anchor = self.viewport_center()
            image_x, image_y = self.viewport_image_point(anchor)
            self.zoom_scale = clamp_preview_zoom(scale)
            self.setMinimumSize(max(100, math.ceil(self.image.width() * self.zoom_scale) + 16),
                                max(100, math.ceil(self.image.height() * self.zoom_scale) + 16))
            # Update the scroll ranges and canvas geometry synchronously, including
            # when zooming out, before calculating the new scrollbar positions.
            # Do not pump the entire GUI event queue during a wheel event.
            # Scrollbar visibility is updated by queued calls in QScrollArea.
            # Flush only those calls on this scroll area (not unrelated events).
            # A second pass covers one scrollbar making the other necessary.
            for _ in range(2):
                C.QCoreApplication.sendEvent(self.zoom_area, C.QEvent(C.QEvent.Type.LayoutRequest))
                C.QCoreApplication.sendPostedEvents(self.zoom_area, C.QEvent.Type.MetaCall)
            if center:
                anchor = self.viewport_center()
            target, _ = self.image_geometry()
            origin = C.QPointF(self.mapTo(self.zoom_area.viewport(), C.QPoint(0, 0)))
            horizontal = self.zoom_area.horizontalScrollBar()
            vertical = self.zoom_area.verticalScrollBar()
            horizontal.setValue(preview_zoom_scroll_value(horizontal.value(), origin.x() + target.x(),
                                                          image_x, self.zoom_scale, anchor.x()))
            vertical.setValue(preview_zoom_scroll_value(vertical.value(), origin.y() + target.y(),
                                                        image_y, self.zoom_scale, anchor.y()))
            if self.zoom_label is not None: self.zoom_label.setText(f'{self.zoom_scale*100:.0f}%')
            self.update()

        def zoom(self, steps, *, anchor=None):
            if self.image is None or self.zoom_area is None: return
            scale = clamp_preview_zoom((self.zoom_scale if self.zoom_scale is not None else 1.0)
                                       + steps * PREVIEW_ZOOM_STEP)
            if self.zoom_scale is None or not math.isclose(scale, self.zoom_scale, rel_tol=0.0, abs_tol=1e-9):
                self.set_zoom(scale, anchor=anchor)

        def wheelEvent(self,event):
            if self.zoom_area is not None and event.angleDelta().y():
                self.wheel_remainder += event.angleDelta().y()
                steps=math.trunc(self.wheel_remainder/120)
                self.wheel_remainder -= steps*120
                if steps:
                    origin = C.QPointF(self.mapTo(self.zoom_area.viewport(), C.QPoint(0, 0)))
                    self.zoom(steps, anchor=origin + event.position())
                event.accept()
            else: super().wheelEvent(event)

        def image_geometry(self):
            # Always derive from the current widget size and scale, not a stale paint event.
            w,h=self.image.width(),self.image.height()
            scale=self.zoom_scale if self.zoom_scale is not None else min(max(1,self.width()-16)/w,max(1,self.height()-16)/h,2.0)
            dw,dh=w*scale,h*scale
            return C.QRectF((self.width()-dw)/2,(self.height()-dh)/2,dw,dh),scale

        def paintEvent(self, event):
            painter = G.QPainter(self)
            painter.setRenderHint(G.QPainter.RenderHint.Antialiasing)
            painter.setBrush(G.QColor('#131d25'))
            painter.setPen(G.QPen(G.QColor('#39434c'), 1))
            painter.drawRoundedRect(self.rect().adjusted(0,0,-1,-1), 7, 7)
            painter.setBrush(C.Qt.BrushStyle.NoBrush)
            if self.image is None:
                painter.setPen(G.QColor('white'))
                painter.drawText(self.rect(), C.Qt.AlignmentFlag.AlignCenter, 'Your Telegram capture will appear here')
                return
            target,scale=self.image_geometry()
            painter.setRenderHint(G.QPainter.RenderHint.SmoothPixmapTransform)
            painter.drawImage(target,self.image)
            # The red frame sits outside the image; selection overlays stay inside.
            painter.setPen(G.QPen(G.QColor('#ff5a62'),2))
            painter.drawRect(target.adjusted(-1,-1,1,1))
            painter.setPen(G.QPen(G.QColor(self.selection_color),2))
            for _,x,y,mw,mh in self.matches:
                rect=C.QRectF(target.x()+x*scale,target.y()+y*scale,mw*scale,mh*scale).intersected(target)
                if rect.width()>0 and rect.height()>0:
                    painter.drawRect(rect.adjusted(min(1,rect.width()/4),min(1,rect.height()/4),-min(1,rect.width()/4),-min(1,rect.height()/4)))
            if self.drag is not None and self.end is not None:
                a,b=self.drag,self.end
                rect=C.QRectF(C.QPointF(target.x()+a[0]*scale,target.y()+a[1]*scale),
                              C.QPointF(target.x()+b[0]*scale,target.y()+b[1]*scale)).normalized().intersected(target)
                color=G.QColor(self.selection_color); color.setAlpha(35)
                painter.fillRect(rect,color)
                if rect.width()>0 and rect.height()>0:
                    painter.drawRect(rect.adjusted(min(1,rect.width()/4),min(1,rect.height()/4),-min(1,rect.width()/4),-min(1,rect.height()/4)))

        def point(self,p):
            target,scale=self.image_geometry()
            w,h=self.image.width(),self.image.height()
            return (max(0.0,min(w,(p.x()-target.x())/scale)),
                    max(0.0,min(h,(p.y()-target.y())/scale)))

        def mousePressEvent(self,event):
            if (event.button()==C.Qt.MouseButton.RightButton and self.zoom_area is not None
                    and self.image is not None and self.drag is None):
                # Global positions remain stable while scrolling moves this widget.
                self.pan_position=event.globalPosition().toPoint()
                self.setCursor(C.Qt.CursorShape.ClosedHandCursor)
                event.accept(); return
            if (self.pan_position is None and self.selectable and self.image is not None
                    and self.image_geometry()[0].adjusted(-2,-2,2,2).contains(event.position()) and event.button()==C.Qt.MouseButton.LeftButton):
                self.drag=self.end=self.point(event.position()); self.update(); event.accept(); return
            super().mousePressEvent(event)

        def mouseMoveEvent(self,event):
            if self.pan_position is not None:
                if not (event.buttons() & C.Qt.MouseButton.RightButton):
                    self.end_pan(); return
                point=event.globalPosition().toPoint()
                delta=point-self.pan_position; self.pan_position=point
                horizontal=self.zoom_area.horizontalScrollBar()
                vertical=self.zoom_area.verticalScrollBar()
                horizontal.setValue(horizontal.value()-delta.x())
                vertical.setValue(vertical.value()-delta.y())
                event.accept(); return
            if self.drag is not None:
                self.end=self.point(event.position()); self.update(); event.accept(); return
            super().mouseMoveEvent(event)

        def end_pan(self):
            self.pan_position=None
            self.setCursor(C.Qt.CursorShape.CrossCursor if self.selectable else C.Qt.CursorShape.ArrowCursor)

        def mouseReleaseEvent(self,event):
            if event.button()==C.Qt.MouseButton.RightButton and self.pan_position is not None:
                self.end_pan(); event.accept(); return
            if self.drag is None or event.button()!=C.Qt.MouseButton.LeftButton:
                super().mouseReleaseEvent(event); return
            bounds=preview_selection_bounds(self.drag,self.point(event.position()),self.image.width(),self.image.height())
            self.drag=self.end=None; self.update()
            self.selected.emit(*(bounds or (0,0,0,0)))
            event.accept()

    class RepositoryLink(W.QLabel):
        """A single interactive hyperlink, with one stop in the focus chain."""
        def __init__(self, color):
            super().__init__(f'<a href="{PROJECT_URL}" style="color: {color};">🌐&nbsp;GitHub</a>')
            self.link_color=G.QColor(color)
            self.setTextFormat(C.Qt.TextFormat.RichText)
            # QLabel's keyboard-link mode traverses its internal HTML anchors
            # in addition to the widget focus chain. There is only one link:
            # use the normal widget focus chain and activate it directly.
            self.setTextInteractionFlags(C.Qt.TextInteractionFlag.LinksAccessibleByMouse)
            self.setOpenExternalLinks(True)
            self.setFocusPolicy(C.Qt.FocusPolicy.StrongFocus)
            self.setAccessibleName('GitHub')

        def keyPressEvent(self, event):
            if event.key() in (C.Qt.Key.Key_Return, C.Qt.Key.Key_Enter):
                if not event.isAutoRepeat():
                    G.QDesktopServices.openUrl(C.QUrl(PROJECT_URL))
                event.accept()
                return
            super().keyPressEvent(event)

        def paintEvent(self, event):
            super().paintEvent(event)
            if self.hasFocus():
                painter=G.QPainter(self)
                painter.setPen(G.QPen(self.link_color, 1, C.Qt.PenStyle.DotLine))
                painter.drawRect(self.rect().adjusted(1,1,-2,-2))
                painter.end()

    class App(W.QMainWindow):
        def __init__(self):
            super().__init__()
            self.setWindowTitle(window_title_text())
            self.resize(1040,850)
            self.setMinimumSize(440,360)
            self.saved, self.settings_error=load_settings(settings_path)
            self.settings_writer=SettingsWriter(settings_path)
            self.encoded_template_source=None
            self.encoded_patterns=[]
            self.advanced=apply_advanced_settings(validated_advanced_settings(self.saved))
            self.hotkeys=restored_hotkeys(self.saved)
            self.stop_event=threading.Event()
            self.last_region_settings={k:self.saved[k] for k in ('capture_bounds','region') if k in self.saved}
            self.loading_settings=True
            self.stage='empty'
            self.image=self.chat=self.reference=None
            self.template=()
            self.array_template_source=None; self.array_templates=()
            self.capture_hwnd=None
            self.replace_index=None
            self.hwnd=self.bounds=self.capture_bounds=self.region=None
            self.matches=[]; self.events=queue.Queue(); self.running=False; self.capture_pending=False
            self.worker_thread=None
            self.close_requested=False
            self.close_confirmation_open=False
            self.stats=AutomationStats()
            central=W.QWidget(self); self.setCentralWidget(central)
            layout=W.QVBoxLayout(central)
            layout.setContentsMargins(14,12,14,12); layout.setSpacing(9)
            self.splitter=GripSplitter(C.Qt.Orientation.Horizontal)
            self.splitter.setChildrenCollapsible(False)
            self.splitter.setHandleWidth(14)
            layout.addWidget(self.splitter,1)
            self.canvas=Preview()
            controls=W.QWidget(); panel=W.QVBoxLayout(controls); panel.setContentsMargins(8,0,4,4); panel.setSpacing(7)
            scroll=W.QScrollArea(); scroll.setWidgetResizable(True); scroll.setFrameShape(W.QFrame.Shape.NoFrame); scroll.setWidget(controls)
            scroll.setMinimumWidth(100)
            scroll.setSizePolicy(W.QSizePolicy.Policy.Ignored,W.QSizePolicy.Policy.Expanding)
            scroll.setVerticalScrollBarPolicy(C.Qt.ScrollBarPolicy.ScrollBarAlwaysOn)
            self.controls_scroll=scroll
            # Controls are the primary workflow; the preview receives extra space.
            self.splitter.addWidget(scroll)
            self.splitter.addWidget(self.canvas)
            self.splitter.setStretchFactor(0,0); self.splitter.setStretchFactor(1,1)
            def section(title):
                group=W.QGroupBox(title); inner=W.QVBoxLayout(group)
                inner.setSpacing(8); panel.addWidget(group); return inner
            setup=section('1. Download destination')
            destination_label = W.QLabel('Save &files to (Telegram download folder)')
            destination_label.setWordWrap(True)
            setup.addWidget(destination_label)
            row=W.QHBoxLayout(); setup.addLayout(row)
            self.path=W.QLineEdit(str(default_directory)); row.addWidget(self.path,1)
            destination_label.setBuddy(self.path)
            self.browse_btn=self.button(row,'&Browse…',self.browse)
            capture=section('2. Capture and select the chat')
            self.capture_btn=self.button(capture,'&Capture Telegram',self.capture)
            self.region_btn=self.button(capture,'C&hange chat area…',self.reset_selection)
            self.region_btn.setEnabled(False)
            self.detail=W.QLabel('Capture Telegram to select the area containing messages.'); self.detail.setWordWrap(True); self.detail.setObjectName('hint'); capture.addWidget(self.detail)
            pattern_layout=section('3. Teach the download buttons')
            explain=W.QLabel('Add each type of download button once. Select a button from the last capture, or refresh it inside the dialog if needed.'); explain.setWordWrap(True); pattern_layout.addWidget(explain)
            self.patterns_label=W.QLabel('0 saved patterns'); self.patterns_label.setObjectName('hint'); pattern_layout.addWidget(self.patterns_label)
            self.pattern_list=W.QListWidget(); self.pattern_list.setTabKeyNavigation(False); self.pattern_list.setIconSize(C.QSize(100,40)); self.pattern_list.setMinimumHeight(76); self.pattern_list.setMaximumHeight(125); pattern_layout.addWidget(self.pattern_list)
            self.pattern_list.currentRowChanged.connect(lambda _: self.update_actions())
            self.add_btn=self.button(pattern_layout,'&Add download button…',self.add_button)
            row=W.QHBoxLayout(); pattern_layout.addLayout(row)
            self.replace_btn=self.button(row,'&Replace…',self.reset_button)
            self.remove_btn=self.button(row,'Re&move',self.remove_pattern)
            self.clear_btn=self.button(pattern_layout,'Remove a&ll',self.clear_patterns)
            run_layout=section('4. Run downloads')
            directions=W.QFormLayout(); run_layout.addLayout(directions)
            directions.setFieldGrowthPolicy(W.QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
            scroll_label=W.QLabel('&Scroll direction:')
            self.direction_combo=W.QComboBox()
            self.direction_combo.addItem('Up – older messages','older')
            self.direction_combo.addItem('Down – newer messages','newer')
            self.direction_combo.setCurrentIndex(max(0,self.direction_combo.findData(DEFAULT_SCROLL_DIRECTION)))
            directions.addRow(scroll_label,self.direction_combo)
            scroll_label.setBuddy(self.direction_combo)
            download_label=W.QLabel('&Download direction:')
            self.download_direction_combo=W.QComboBox()
            self.download_direction_combo.addItem('Up – bottom to top','up')
            self.download_direction_combo.addItem('Down – top to bottom','down')
            directions.addRow(download_label,self.download_direction_combo)
            download_label.setBuddy(self.download_direction_combo)
            self.advanced_btn=self.button(run_layout,'Ad&vanced settings…',self.settings_dialog)
            self.start_btn=self.button(run_layout,'S&tart downloads',self.start); self.start_btn.setEnabled(False)
            self.start_btn.setMinimumHeight(36); self.start_btn.setObjectName('primary')
            self.stop_btn=self.button(run_layout,'Sto&p automation',self.request_stop); self.stop_btn.setEnabled(False)
            self.hotkey_info=W.QLabel(hotkey_summary(self.hotkeys))
            self.hotkey_info.setWordWrap(True)
            self.hotkey_info.setFocusPolicy(C.Qt.FocusPolicy.NoFocus)
            run_layout.addWidget(self.hotkey_info)
            log_layout=section('5. Activity log')
            log_options=W.QHBoxLayout(); log_layout.addLayout(log_options)
            self.wrap_check=W.QCheckBox('&Word wrap'); self.wrap_check.setChecked(True); log_options.addWidget(self.wrap_check)
            self.autoscroll_check=W.QCheckBox('A&uto scroll'); self.autoscroll_check.setChecked(True); log_options.addWidget(self.autoscroll_check)
            log_options.addStretch(1)
            self.log=W.QPlainTextEdit(); self.log.setReadOnly(True); self.log.setTabChangesFocus(True); self.log.setMinimumHeight(150); self.log.setMaximumHeight(230); self.log.setVerticalScrollBarPolicy(C.Qt.ScrollBarPolicy.ScrollBarAsNeeded); self.log.setMaximumBlockCount(0); log_layout.addWidget(self.log)
            # Application-wide information belongs outside the workflow groups
            # and the scroll area, so it remains visible throughout automation.
            self.status_bar=W.QStatusBar(self)
            self.status_bar.setSizeGripEnabled(False)
            self.setStatusBar(self.status_bar)
            self.status=W.QLabel('Ready'); self.status.setObjectName('status')
            self.status.setToolTip('Capture Telegram to begin.')
            self.status.setSizePolicy(W.QSizePolicy.Policy.Ignored, W.QSizePolicy.Policy.Preferred)
            self.download_count=W.QLabel()
            self.active_time=W.QLabel()
            self.download_count.setContentsMargins(4,0,4,0)
            self.active_time.setContentsMargins(4,0,4,0)
            self.download_count.setToolTip('Files confirmed on disk during the current or most recent automation run.')
            self.active_time.setToolTip('Active time of the current or most recent automation run, excluding pauses.')
            self.status_bar.addWidget(self.status, 1)
            self.status_bar.addPermanentWidget(self.download_count)
            self.status_bar.addPermanentWidget(self.active_time)
            link_color = '#70baff' if USE_DARK_THEME else '#005ea8'
            self.github_link = RepositoryLink(link_color)
            self.github_link.setToolTip(f'Open the project repository in your browser: {PROJECT_URL}')
            self.github_link.setContentsMargins(6,0,6,0)
            self.status_bar.addPermanentWidget(self.github_link)
            self.refresh_statistics()
            panel.addStretch(1)
            self.restore_settings()
            self.loading_settings=False
            self.wrap_check.toggled.connect(self.log_options_changed)
            self.autoscroll_check.toggled.connect(self.log_options_changed)
            self.path.editingFinished.connect(self.persist)
            self.direction_combo.currentIndexChanged.connect(lambda _: self.persist())
            self.download_direction_combo.currentIndexChanged.connect(lambda _: self.persist())
            self.settings_timer=C.QTimer(self); self.settings_timer.setSingleShot(True); self.settings_timer.timeout.connect(self.persist)
            self.path.textChanged.connect(lambda _: self.settings_timer.start(400))
            self.splitter.splitterMoved.connect(lambda *_: self.settings_timer.start(400))
            self.update_actions()
            self.controls_scroll.setFocusPolicy(C.Qt.FocusPolicy.NoFocus)
            set_tab_order(self.path, self.browse_btn, self.capture_btn, self.region_btn,
                          self.pattern_list, self.add_btn, self.replace_btn, self.remove_btn,
                          self.clear_btn, self.direction_combo, self.download_direction_combo,
                          self.advanced_btn, self.start_btn, self.stop_btn, self.wrap_check,
                          self.autoscroll_check, self.log, self.github_link)
            self.path.setFocus()
            self.timer=C.QTimer(self); self.timer.timeout.connect(self.poll); self.timer.start(100)

        def set_status(self, text, detail=None):
            self.status.setText(text)
            self.status.setToolTip(detail or text)

        def refresh_statistics(self):
            count, elapsed = self.stats.labels(time.monotonic())
            for label, text in ((self.download_count, count), (self.active_time, elapsed)):
                if label.text() != text:
                    label.setText(text)

        def button(self,row,text,callback):
            button=W.QPushButton(text); button.clicked.connect(callback); row.addWidget(button); return button

        def restore_settings(self):
            data=self.saved
            self.hotkeys=restored_hotkeys(data)
            self.hotkey_info.setText(hotkey_summary(self.hotkeys))
            self.path.setText(str(data.get('download_directory',default_directory)))
            self.direction_combo.setCurrentIndex(max(0,self.direction_combo.findData(data.get('scroll_direction',DEFAULT_SCROLL_DIRECTION))))
            download_direction=data.get('download_direction', DEFAULT_DOWNLOAD_DIRECTION)
            if download_direction not in ('up','down'):
                download_direction=DEFAULT_DOWNLOAD_DIRECTION
            self.download_direction_combo.setCurrentIndex(self.download_direction_combo.findData(download_direction))
            for key, checkbox in (('log_word_wrap',self.wrap_check),('log_auto_scroll',self.autoscroll_check)):
                value=data.get(key,True)
                checkbox.setChecked(value if isinstance(value,bool) else True)
            self.apply_log_options()
            restored=[]
            for encoded in data.get('patterns',[]) if isinstance(data.get('patterns',[]),list) else []:
                try:
                    restored.append(decode_pattern(encoded))
                except Exception as exc: self.write(f'Skipped an invalid saved pattern: {exc}')
            self.template=tuple(restored); self.refresh_patterns()
            try:
                if data.get('geometry'): self.restoreGeometry(C.QByteArray.fromBase64(data['geometry'].encode('ascii')))
            except (TypeError,ValueError,AttributeError): pass
            self.splitter.setSizes(restored_splitter_sizes(data))
            if self.settings_error: self.write(self.settings_error)
            elif data: self.write(f'Settings loaded. {len(self.template)} saved pattern(s). Capture Telegram to resume.')

        def persist(self):
            if self.loading_settings: return
            try:
                if self.capture_bounds is not None and self.region is not None:
                    self.last_region_settings={'capture_bounds':list(self.capture_bounds),'region':list(self.region)}
                # Patterns are replaced as tuples, never mutated in place.
                # Encode again only when a pattern is added/replaced/removed.
                if self.encoded_template_source is not self.template:
                    patterns=[encode_pattern(patch) for patch in self.template]
                    self.encoded_template_source=self.template
                    self.encoded_patterns=patterns
                data={'version':1,'download_directory':self.path.text(),'scroll_direction':self.direction_combo.currentData(),
                      'download_direction':self.download_direction_combo.currentData(),
                      'advanced_settings':dict(self.advanced),
                      'hotkeys':dict(self.hotkeys),
                      'file_unlock_confirm_seconds':self.advanced['FILE_UNLOCK_CONFIRM_SECONDS'],
                      'download_delay':self.advanced['DOWNLOAD_DELAY'],
                      'log_word_wrap':self.wrap_check.isChecked(),'log_auto_scroll':self.autoscroll_check.isChecked(),
                      'geometry':bytes(self.saveGeometry().toBase64()).decode('ascii'),
                      'splitter_sizes':stored_splitter_sizes(self.splitter.sizes()),
                      'patterns':self.encoded_patterns,**self.last_region_settings}
                self.settings_writer.save(data)
            except Exception as exc: self.write(f'Could not save settings: {exc}')

        def settings_dialog(self):
            if self.running or self.capture_pending: return
            dialog=W.QDialog(self); dialog.setWindowTitle('Advanced settings'); dialog.resize(700,650)
            dialog.setWindowFlag(C.Qt.WindowType.WindowMaximizeButtonHint,True)
            layout=W.QVBoxLayout(dialog)
            intro=W.QLabel('Configure recognition, download completion, history scrolling and global hotkeys. Changes take effect only when you click OK.'); intro.setWordWrap(True); layout.addWidget(intro)
            tabs=W.QTabWidget(); layout.addWidget(tabs,1)
            fields={}
            for title, definitions in ADVANCED_GROUPS:
                scroll=W.QScrollArea(); scroll.setWidgetResizable(True)
                scroll.setFocusPolicy(C.Qt.FocusPolicy.NoFocus)
                body=W.QWidget(); column=W.QVBoxLayout(body)
                for key,label,description,low,high,decimals,step,unit in definitions:
                    group=W.QGroupBox(label); form=W.QVBoxLayout(group)
                    hint=W.QLabel(description); hint.setWordWrap(True); hint.setObjectName('hint'); form.addWidget(hint)
                    field=W.QDoubleSpinBox() if decimals else W.QSpinBox()
                    if decimals: field.setDecimals(decimals)
                    field.setRange(low,high); field.setSingleStep(step); field.setSuffix(unit)
                    field.setValue(self.advanced[key]); field.setKeyboardTracking(False)
                    field.setToolTip(key); field.setAccessibleName(label); field.setAccessibleDescription(description)
                    form.addWidget(field); column.addWidget(group); fields[key]=field
                column.addStretch(1); scroll.setWidget(body); tabs.addTab(scroll,'&'+title.replace('&','&&'))
            hotkey_tab=W.QWidget(); hotkey_layout=W.QVBoxLayout(hotkey_tab)
            hotkey_hint=W.QLabel('Select a field and press a single key combination. Use letters, digits, function or navigation keys, with optional Ctrl, Alt, Shift or Win modifiers. Both shortcuts must be available in Windows. They are active only during automation.')
            hotkey_hint.setWordWrap(True); hotkey_hint.setObjectName('hint'); hotkey_layout.addWidget(hotkey_hint)
            hotkey_form=W.QFormLayout(); hotkey_layout.addLayout(hotkey_form)
            hotkey_fields={}
            for action, label in (('stop', 'Global &stop:'), ('pause', 'Global &pause/resume:')):
                field=W.QKeySequenceEdit(G.QKeySequence.fromString(self.hotkeys[action], G.QKeySequence.SequenceFormat.PortableText))
                field.setMaximumSequenceLength(1)
                # Preserve reverse tab navigation even when Qt reports Shift+Tab
                # instead of Key_Backtab (for example synthetic keyboard events).
                field.setFinishingKeyCombinations([
                    *field.finishingKeyCombinations(),
                    C.QKeyCombination(C.Qt.KeyboardModifier.ShiftModifier, C.Qt.Key.Key_Tab),
                    C.QKeyCombination(C.Qt.KeyboardModifier.ShiftModifier, C.Qt.Key.Key_Backtab),
                ])
                field.setAccessibleName(label.replace('&', '').rstrip(':'))
                field.setToolTip(f'Press the desired {action} key combination.')
                hotkey_form.addRow(label,field); hotkey_fields[action]=field
            hotkey_layout.addStretch(1); tabs.addTab(hotkey_tab,'Hot&keys')
            buttons=W.QDialogButtonBox(W.QDialogButtonBox.StandardButton.Ok|W.QDialogButtonBox.StandardButton.Cancel)
            reset_row=W.QHBoxLayout(); layout.addLayout(reset_row)
            reset_tab=W.QPushButton('Restore factory defaults (current &tab)')
            reset_all=W.QPushButton('Restore factory defaults (&all tabs)')
            for button in (reset_tab, reset_all):
                button.setAutoDefault(False)
                reset_row.addWidget(button)
            reset_row.addStretch(1)
            ok=buttons.button(W.QDialogButtonBox.StandardButton.Ok); ok.setText('&OK')
            cancel=buttons.button(W.QDialogButtonBox.StandardButton.Cancel); cancel.setText('&Cancel')

            def restore_defaults(*, all_tabs):
                current=tabs.currentIndex()
                if all_tabs:
                    scope='all tabs'
                else:
                    title='Hotkeys' if tabs.currentWidget() is hotkey_tab else ADVANCED_GROUPS[current][0]
                    scope=f'the "{title}" tab'
                answer=W.QMessageBox.question(
                    dialog, 'Confirm restore factory defaults',
                    f'Restore factory defaults for {scope}?\n\n'
                    'Changes will only be applied when you click OK.',
                    W.QMessageBox.StandardButton.Yes | W.QMessageBox.StandardButton.No,
                    W.QMessageBox.StandardButton.No)
                if answer != W.QMessageBox.StandardButton.Yes:
                    return
                for index, (_, definitions) in enumerate(ADVANCED_GROUPS):
                    if all_tabs or index == current:
                        for key, *_ in definitions:
                            fields[key].setValue(ADVANCED_DEFAULTS[key])
                if all_tabs or current == tabs.indexOf(hotkey_tab):
                    for action,field in hotkey_fields.items():
                        field.setKeySequence(G.QKeySequence.fromString(DEFAULT_HOTKEYS[action], G.QKeySequence.SequenceFormat.PortableText))

            def edited_hotkeys():
                return {action: field.keySequence().toString(G.QKeySequence.SequenceFormat.PortableText)
                        for action,field in hotkey_fields.items()}

            def accept_settings():
                proposed=edited_hotkeys()
                try:
                    check_hotkey_settings(proposed)
                    # Probe both together, then release them. The worker checks
                    # again when starting in case another application claims one.
                    if proposed != self.hotkeys:
                        with global_hotkeys(user32, proposed):
                            pass
                except (ValueError, RuntimeError) as exc:
                    tabs.setCurrentWidget(hotkey_tab)
                    W.QMessageBox.warning(dialog,'Invalid global hotkeys',str(exc))
                    return
                dialog.accept()

            reset_tab.clicked.connect(lambda: restore_defaults(all_tabs=False))
            reset_all.clicked.connect(lambda: restore_defaults(all_tabs=True))
            buttons.accepted.connect(accept_settings); buttons.rejected.connect(dialog.reject); layout.addWidget(buttons)
            set_tab_order(tabs.tabBar(), *fields.values(), *hotkey_fields.values(), reset_tab, reset_all, ok, cancel)
            tabs.tabBar().setFocus()
            try:
                if dialog.exec()==W.QDialog.DialogCode.Accepted:
                    self.advanced=apply_advanced_settings({key:field.value() for key,field in fields.items()})
                    self.hotkeys=edited_hotkeys()
                    self.hotkey_info.setText(hotkey_summary(self.hotkeys))
                    # Threshold edits must also update the preview, not just future clicks.
                    if self.region is not None and self.image is not None: self.show_matches()
                    self.persist()
                    self.write('Advanced settings saved.')
            finally:
                # A parent-owned dialog is otherwise retained until the main
                # window closes, along with its widgets and connected callbacks.
                dialog.deleteLater()

        def browse(self):
            directory=W.QFileDialog.getExistingDirectory(self,'Download directory',self.path.text(), W.QFileDialog.Option.ShowDirsOnly | W.QFileDialog.Option.DontUseNativeDialog)
            if directory: self.path.setText(directory); self.persist()

        def find_window(self):
            # Telegram is detected automatically. Prefer the foreground or the last captured window.
            windows=list_telegram_windows(user32)
            if not windows: return None
            handles=[hwnd for hwnd,_ in windows]
            foreground=user32.GetForegroundWindow()
            if foreground in handles: return foreground
            if self.capture_hwnd in handles: return self.capture_hwnd
            def area(hwnd):
                try:
                    l,t,r,b=window_bounds(user32,hwnd); return max(0,r-l)*max(0,b-t)
                except Exception: return 0
            return max(handles,key=area)

        def apply_log_options(self):
            mode=W.QPlainTextEdit.LineWrapMode.WidgetWidth if self.wrap_check.isChecked() else W.QPlainTextEdit.LineWrapMode.NoWrap
            self.log.setLineWrapMode(mode)
            self.log.setHorizontalScrollBarPolicy(C.Qt.ScrollBarPolicy.ScrollBarAsNeeded)
            if self.autoscroll_check.isChecked():
                self.log.verticalScrollBar().setValue(self.log.verticalScrollBar().maximum())

        def log_options_changed(self, _checked):
            self.apply_log_options(); self.persist()

        def write(self,text):
            vertical=self.log.verticalScrollBar(); horizontal=self.log.horizontalScrollBar()
            old_v,old_h=vertical.value(),horizontal.value()
            self.log.appendPlainText(text)
            if self.autoscroll_check.isChecked():
                vertical.setValue(vertical.maximum())
            else:
                # Qt may follow the end automatically when appendPlainText is used.
                # Restore the previous scroll position even if it was at the end.
                vertical.setValue(old_v); horizontal.setValue(old_h)
            if sys.stdout is not None:
                print(text,flush=True)

        def activate(self):
            if user32.IsIconic(self.hwnd): user32.ShowWindow(self.hwnd,9)
            user32.SetForegroundWindow(self.hwnd)

        def update_actions(self):
            # The list can emit selection signals during initialization.
            if not hasattr(self,'start_btn'): return
            ready = self.region is not None and self.image is not None and self.stage == 'preview' and not self.running
            selected = 0 <= self.pattern_list.currentRow() < len(self.template)
            self.region_btn.setEnabled(self.chat is not None and not self.running)
            self.add_btn.setEnabled(ready)
            self.replace_btn.setEnabled(ready and selected)
            self.remove_btn.setEnabled(selected and not self.running)
            self.clear_btn.setEnabled(bool(self.template) and not self.running)
            self.start_btn.setEnabled(ready and self.stage=='preview' and bool(self.template))
            for control in (self.path,self.browse_btn,self.capture_btn,self.direction_combo,self.download_direction_combo,self.advanced_btn,self.pattern_list):
                control.setEnabled(not self.running and not self.capture_pending)
            self.stop_btn.setEnabled(self.running and not self.stop_event.is_set())

        def recognition_templates(self, np):
            # Convert only when the immutable tuple of taught patterns changes.
            if self.array_template_source is not self.template:
                self.array_templates=tuple(rgb_array(image,np) for image in self.template)
                self.array_template_source=self.template
            return self.array_templates

        def refresh_patterns(self):
            self.array_template_source=None; self.array_templates=()
            previous = self.pattern_list.currentRow()
            self.pattern_list.blockSignals(True)
            self.pattern_list.clear()
            for i, patch in enumerate(self.template):
                w,h = patch.size
                image = G.QImage(patch.tobytes(),w,h,w*3,G.QImage.Format.Format_RGB888).copy()
                pixmap = G.QPixmap.fromImage(image).scaled(100,40,C.Qt.AspectRatioMode.KeepAspectRatio,C.Qt.TransformationMode.SmoothTransformation)
                item=W.QListWidgetItem(G.QIcon(pixmap),f'Pattern {i+1}  ·  {w} × {h} px')
                self.pattern_list.addItem(item)
            if self.template: self.pattern_list.setCurrentRow(min(max(0,previous),len(self.template)-1))
            self.pattern_list.blockSignals(False)
            self.patterns_label.setText(f'{len(self.template)} saved pattern(s)')
            self.update_actions()

        def capture(self):
            if self.capture_pending or self.running: return
            self.hwnd=self.find_window()
            if not self.hwnd:
                W.QMessageBox.warning(self,'Telegram','Open Telegram Desktop, then click Capture Telegram.'); return
            self.capture_pending=True
            self.controls_scroll.setEnabled(False)
            # Keep our window visible. Telegram is raised above it by Windows.
            self.activate()
            C.QTimer.singleShot(round(WINDOW_SETTLE_DELAY*1000),self.capture_now)

        def capture_foreground(self):
            """Capture the foreground Telegram window without hiding our UI or moving the cursor."""
            if user32.GetForegroundWindow()!=self.hwnd:
                raise RuntimeError('Windows could not activate Telegram. Click the capture button again.')
            bounds=window_bounds(user32,self.hwnd)
            screen=gui.screenshot()
            if user32.GetForegroundWindow()!=self.hwnd or window_bounds(user32,self.hwnd)!=bounds:
                raise RuntimeError('Telegram changed during capture. Capture again.')
            return bounds,screen

        def capture_now(self):
            error=None
            try:
                bounds,screen=self.capture_foreground()
                l,t,r,b=bounds
                if l < -16 or t < -16 or r > screen.width+16 or b > screen.height+16 or r<=l or b<=t:
                    raise RuntimeError('Move Telegram fully onto the primary monitor and capture it again.')
                box=(max(0,l),max(0,t),min(screen.width,r),min(screen.height,b))
                region=reusable_region(self.capture_bounds,self.region,box) if self.hwnd==self.capture_hwnd and self.bounds and (r-l,b-t)==(self.bounds[2]-self.bounds[0],self.bounds[3]-self.bounds[1]) else None
                if region is None and self.capture_hwnd is None:
                    region=stored_region(self.last_region_settings,box)
                self.bounds=bounds; self.capture_bounds=box; self.capture_hwnd=self.hwnd
                self.chat=screen.crop(box).convert('RGB')
                self.replace_index=None
                if region is not None:
                    self.set_region(region)
                else:
                    self.region=self.reference=None; self.image=self.chat; self.stage='empty'; self.canvas.set_image(self.chat)
                self.set_status('Ready' if self.region is not None else 'Select chat area')
                self.write(f'Window captured. {len(self.template)} existing pattern(s) retained.' + (' Message area reused.' if region is not None else ' Select the message area.'))
            except Exception as exc:
                error=str(exc)
                self.chat=self.image=self.reference=self.region=None
                self.matches=[]; self.stage='empty'; self.capture_hwnd=None
                self.canvas.set_image(None); self.update_actions()
            finally:
                self.capture_pending=False
                self.controls_scroll.setEnabled(True)
                self.update_actions()
                self.raise_(); self.activateWindow()
            if error:
                W.QMessageBox.critical(self,'Capture',error)
            elif self.region is None:
                self.reset_selection()
                self.set_status('Ready' if self.region is not None else 'Select chat area')

        def selection_dialog(self, mode, replace=None):
            """Keep the old region and patterns until the dialog is accepted."""
            dialog=W.QDialog(self); dialog.setWindowTitle('Select chat area' if mode=='region' else 'Add download button' if replace is None else 'Replace download button')
            dialog.setWindowFlag(C.Qt.WindowType.WindowMaximizeButtonHint,True)
            # The floating resize grip overlaps the rightmost confirmation button.
            # Keep normal window-border resizing and the maximize button instead.
            dialog.setSizeGripEnabled(False)
            dialog.resize(820,740)
            layout=W.QVBoxLayout(dialog)
            title=W.QLabel('Select the chat area' if mode=='region' else 'Select one download button'); title.setObjectName('heading'); layout.addWidget(title)
            instructions=W.QLabel('Drag a rectangle around all messages, from below the chat header to above the message input. Then click Use this area.' if mode=='region' else '1. Drag a rectangle around one complete DOWNLOAD label or circular arrow in the screenshot below.\n2. Click Save selection.\nNot visible in the last capture? Switch to Telegram, scroll to the button, return here and click Capture current view.')
            instructions.setWordWrap(True); layout.addWidget(instructions)
            view=Preview()
            view.selection_color='#27ef77'
            zoom_row=W.QHBoxLayout(); layout.addLayout(zoom_row)
            fit_zoom=self.button(zoom_row, '&Fit to window', view.fit_image)
            zoom_row.addWidget(W.QLabel('Zoom:'))
            zoom_out = self.button(zoom_row, '&Out (−)', lambda: view.zoom(-1))
            zoom_out.setToolTip('Zoom out by 10 percentage points')
            zoom_out.setAccessibleName('Zoom out')
            zoom_text = W.QLabel('100%')
            zoom_text.setAlignment(C.Qt.AlignmentFlag.AlignCenter)
            zoom_text.setMinimumWidth(zoom_text.fontMetrics().horizontalAdvance('800%') + 8)
            zoom_row.addWidget(zoom_text)
            zoom_in = self.button(zoom_row, '&In (+)', lambda: view.zoom(1))
            zoom_in.setToolTip('Zoom in by 10 percentage points')
            zoom_in.setAccessibleName('Zoom in')
            reset_zoom = self.button(zoom_row, '&Reset zoom', lambda: view.set_zoom(1.0))
            reset_zoom.setToolTip('Reset zoom to 100%')
            zoom_row.addStretch()
            zoom_help=W.QLabel('Mouse wheel: zoom around the cursor (50–800%, 10 percentage-point steps). Right-click and drag: pan. Left-click and drag: select.'); zoom_help.setWordWrap(True); layout.addWidget(zoom_help)
            image_scroll=W.QScrollArea(); image_scroll.setWidgetResizable(True); image_scroll.setWidget(view)
            view.zoom_area=image_scroll; view.zoom_label=zoom_text
            layout.addWidget(image_scroll,1)
            hint=W.QLabel('No rectangle selected yet.'); hint.setWordWrap(True); layout.addWidget(hint)
            state={'selection':None,'chat':self.chat,'image':self.chat if mode=='region' else self.image}
            view.set_image(state['image'],selectable=True)
            # Fit once after the dialog is laid out, without binding scale to resize events.
            initial_fit=C.QTimer(dialog); initial_fit.setSingleShot(True)
            initial_fit.timeout.connect(view.fit_image); initial_fit.start(0)
            row=W.QHBoxLayout(); layout.addLayout(row)
            confirm=W.QPushButton('&Use this area' if mode=='region' else '&Save selection'); confirm.setObjectName('primary'); confirm.setEnabled(False)
            cancel=W.QPushButton('&Cancel'); cancel.clicked.connect(dialog.reject)
            def selected(x1,y1,x2,y2):
                w,h=x2-x1,y2-y1; state['selection']=None
                reason=None
                if w<=0 or h<=0:
                    reason='Draw a rectangle with nonzero width and height.'
                elif mode=='region':
                    if w<100 or h<100:
                        reason='The chat area must be at least 100 × 100 original pixels.'
                elif not (8<=w<=320 and 6<=h<=160):
                    reason='A download pattern must be 8–320 pixels wide and 6–160 pixels high (original image size).'
                else:
                    from PIL import ImageStat
                    patch=state['image'].crop((x1,y1,x2,y2)).convert('RGB')
                    # Same population standard deviation per RGB channel,
                    # without initializing the numerical recognition backend.
                    contrast=max(ImageStat.Stat(patch).stddev)
                    if contrast<8:
                        reason='The selected patch has too little visual contrast to recognize safely. Include the complete arrow or DOWNLOAD text.'
                valid=reason is None
                if valid:
                    state['selection']=(x1,y1,x2,y2)
                    hint.setText(f'Selected {w} × {h} pixels. Confirm or draw another rectangle.')
                else:
                    hint.setText(f'Selected {w} × {h} pixels. {reason}')
                view.matches=[(1,x1,y1,w,h)] if valid else []; view.update(); confirm.setEnabled(valid)
            view.selected.connect(selected)
            # Start with the existing screenshot. Refresh only on explicit request.
            # A dialog-owned timer is cancelled if the user closes the dialog.
            capture_timer=C.QTimer(dialog); capture_timer.setSingleShot(True)
            dialog.finished.connect(lambda _: capture_timer.stop())
            def finish_capture():
                try:
                    bounds,screen=self.capture_foreground()
                    if bounds!=self.bounds:
                        raise RuntimeError('Telegram moved or resized. Cancel and capture Telegram again.')
                    new_chat=screen.crop(self.capture_bounds).convert('RGB')
                    x,y,w,h=self.region
                    new_image=screen.crop((x,y,x+w,y+h)).convert('RGB')
                    state['chat']=new_chat; state['image']=new_image
                    state['selection']=None; view.set_image(new_image,selectable=True)
                    hint.setText('New capture ready. Draw a rectangle around the button.')
                except Exception as exc:
                    # Retain the previous screenshot and selection if refresh fails.
                    hint.setText(f'Capture failed: {exc} Previous image retained.')
                finally:
                    view.selectable=True
                    view.setCursor(C.Qt.CursorShape.CrossCursor)
                    capture_btn.setEnabled(True)
                    confirm.setEnabled(state['selection'] is not None)
                    dialog.raise_(); dialog.activateWindow()
            def recapture():
                if capture_timer.isActive(): return
                capture_btn.setEnabled(False); confirm.setEnabled(False)
                view.selectable=False
                hint.setText('Capturing Telegram…')
                # No hide/show, opacity changes or synthetic mouse movement.
                self.activate()
                capture_timer.start(round(WINDOW_SETTLE_DELAY*1000))
            capture_timer.timeout.connect(finish_capture)
            navigation=[fit_zoom, zoom_out, zoom_in, reset_zoom, image_scroll]
            if mode=='pattern':
                capture_btn=W.QPushButton('Capture current &view'); capture_btn.clicked.connect(recapture); row.addWidget(capture_btn)
                navigation.append(capture_btn)
            row.addStretch(); row.addWidget(cancel); row.addWidget(confirm); confirm.clicked.connect(dialog.accept)
            set_tab_order(*navigation, cancel, confirm)
            fit_zoom.setFocus()
            try:
                if dialog.exec()!=W.QDialog.DialogCode.Accepted or state['selection'] is None:
                    return None
                return state
            finally:
                capture_timer.stop()
                initial_fit.stop()
                # Release the full-size QImage and callbacks, including their
                # references to old screenshots, after the modal loop exits.
                dialog.deleteLater()

        def reset_selection(self):
            if self.chat is None: return
            state=self.selection_dialog('region')
            if state is None:
                if self.region is None:
                    self.stage='empty'; self.canvas.set_image(self.chat); self.detail.setText('No chat area selected. Click Change chat area to try again.')
                self.update_actions(); return
            x1,y1,x2,y2=state['selection']; l,t,_,_=self.capture_bounds
            self.set_region((l+x1,t+y1,x2-x1,y2-y1))

        def set_region(self,region):
            self.region=region
            x,y,w,h=region; l,t,_,_=self.capture_bounds
            self.image=self.chat.crop((x-l,y-t,x-l+w,y-t+h))
            self.reference=None
            self.show_matches()

        def show_matches(self):
            self.replace_index=None
            if self.region is None or self.image is None:
                self.update_actions(); self.persist(); return
            if self.template:
                cv2,np=recognition_backend()
                if self.reference is None:
                    self.reference=rgb_array(self.image,np)
                self.matches=all_matches(self.reference,self.recognition_templates(np),cv2,np)
            else:
                self.reference=None; self.matches=[]
            self.stage='preview'
            self.detail.setText(f'Chat area selected. {len(self.matches)} download button(s) detected in the preview.' if self.template else 'Chat area selected. Click Add download button to teach the first button.')
            self.canvas.set_image(self.image,self.matches); self.update_actions(); self.persist()
            if not self.running: self.set_status('Ready')

        def reset_button(self):
            index=self.pattern_list.currentRow()
            if 0<=index<len(self.template): self.add_button(index)

        def add_button(self, replace=None):
            if isinstance(replace,bool): replace=None
            if self.region is None or self.image is None: return
            state=self.selection_dialog('pattern',replace)
            if state is None: return
            x1,y1,x2,y2=state['selection']
            patch=state['image'].crop((x1,y1,x2,y2)).convert('RGB')
            proposed=list(self.template)
            if replace is None: proposed.append(patch)
            else: proposed[replace]=patch
            self.template=tuple(proposed); self.chat=state['chat']; self.image=state['image']; self.reference=None
            self.refresh_patterns(); self.show_matches()

        def remove_pattern(self):
            index=self.pattern_list.currentRow()
            if not 0<=index<len(self.template): return
            self.template=self.template[:index]+self.template[index+1:]
            self.replace_index=None
            self.refresh_patterns(); self.show_matches()

        def clear_patterns(self):
            if not self.template: return
            answer=W.QMessageBox.question(self,'Clear patterns','Remove all saved download patterns?')
            if answer!=W.QMessageBox.StandardButton.Yes: return
            self.template=(); self.replace_index=None
            self.refresh_patterns(); self.show_matches()

        def start(self):
            if self.stage!='preview' or self.running or self.close_requested: return
            if not self.capture_hwnd or not user32.IsWindow(self.capture_hwnd) or not telegram_window(user32,self.capture_hwnd):
                W.QMessageBox.warning(self,'Capture required','Capture Telegram again before starting.'); return
            self.hwnd=self.capture_hwnd
            directory=Path(self.path.text()).expanduser()
            if not self.path.text().strip() or not directory.is_absolute() or not directory.is_dir():
                W.QMessageBox.critical(self,'Directory','Select an existing Telegram download directory.'); return
            direction=self.direction_combo.currentData()
            download_direction=self.download_direction_combo.currentData()
            order_description='bottom to top' if download_direction=='up' else 'top to bottom'
            answer=W.QMessageBox.question(self,'Confirm start',f'The program will locate the saved download patterns in the live Telegram window, click matching controls from {order_description} and scroll toward {direction} messages. The current view may differ from the preview.\n\nDirectory: {directory}\n\n{hotkey_summary(self.hotkeys)}\n\nDo not change chats or move Telegram. Existing transfers with files already present in the download directory may continue. Avoid starting additional manual downloads during automation: files first appearing after an automatic click cannot be distinguished reliably. Keep both windows side by side to see the Activity log. Telegram must be in the foreground for automatic clicks. Press the global pause/resume shortcut to pause or resume manually; leaving Telegram also pauses automation.')
            if answer!=W.QMessageBox.StandardButton.Yes: return
            self.persist()
            self.stop_event.clear()
            self.stats.begin(time.monotonic())
            self.refresh_statistics()
            self.running=True; self.update_actions()
            self.set_status('Starting automation…')
            self.write('Starting automation. Use the global stop or pause/resume shortcuts to control the run.')
            C.QTimer.singleShot(0,lambda:self.prepare_start(directory,direction,download_direction))

        def request_stop(self):
            if not self.running: return
            self.stop_event.set()
            self.stop_btn.setEnabled(False)
            self.set_status('Stopping automation…')
            self.write('Stop requested. Telegram may continue a transfer that has already started.')

        def prepare_start(self,directory,direction,download_direction):
            if self.stop_event.is_set():
                self.events.put(('progress',('finished',None,time.monotonic())))
                self.events.put(('stopped',('Automation stopped by the user.',None))); return
            self.activate()
            C.QTimer.singleShot(round(WINDOW_SETTLE_DELAY*1000),lambda:self.launch(directory,direction,download_direction))

        def launch(self,directory,direction,download_direction):
            if self.stop_event.is_set():
                self.events.put(('progress',('finished',None,time.monotonic())))
                self.events.put(('stopped',('Automation stopped by the user.',None))); return
            try:
                cv2,np=recognition_backend()
                templates=self.recognition_templates(np)
                if self.reference is None:
                    self.reference=rgb_array(self.image,np)
            except Exception as exc:
                self.events.put(('log',traceback.format_exc()))
                self.events.put(('progress',('finished',None,time.monotonic())))
                self.events.put(('error',(str(exc),None)))
                return
            run_hotkeys=dict(self.hotkeys)
            def worker():
                kind,msg='done','Finished scanning the chat.'
                try:
                    automate(gui,cv2,np,user32,self.hwnd,self.bounds,self.region,templates,self.reference,directory,lambda s:self.events.put(('log',s)),direction=direction,stop_event=self.stop_event,
                             on_progress=lambda kind,value,now:self.events.put(('progress',(kind,value,now))),
                             download_direction=download_direction,hotkeys=run_hotkeys)
                except (UserAbort,gui.FailSafeException,KeyboardInterrupt):
                    kind,msg='stopped','Automation stopped by the user.'
                except Exception as exc:
                    self.events.put(('log',traceback.format_exc())); kind,msg='error',str(exc)
                finally:
                    self.events.put(('progress',('finished',None,time.monotonic())))
                    # No more automation or registered hotkeys at this point. Refresh
                    # the preview while Telegram is still foreground and unobstructed.
                    preview=None
                    try:
                        if not self.close_requested and user32.GetForegroundWindow()==self.hwnd and window_bounds(user32,self.hwnd)==self.bounds:
                            x,y,w,h=self.region
                            screen=gui.screenshot()
                            if user32.GetForegroundWindow()==self.hwnd and window_bounds(user32,self.hwnd)==self.bounds:
                                chat=screen.crop(self.capture_bounds).convert('RGB')
                                image=screen.crop((x,y,x+w,y+h)).convert('RGB')
                                reference=rgb_array(image, np)
                                preview=(chat,image,reference,all_matches(reference,templates,cv2,np))
                    except Exception:
                        self.events.put(('log','Could not refresh the preview automatically.'))
                    self.events.put((kind,(msg,preview)))
            self.worker_thread=threading.Thread(target=worker,daemon=False)
            try:
                self.worker_thread.start()
            except Exception as exc:
                self.worker_thread=None
                self.events.put(('log',traceback.format_exc()))
                self.events.put(('progress',('finished',None,time.monotonic())))
                self.events.put(('error',(str(exc),None)))

        def poll(self):
            try:
                while True:
                    kind,payload=self.events.get_nowait()
                    if kind=='log':
                        self.write(payload)
                        continue
                    if kind=='progress':
                        event,value,now=payload
                        if event=='downloaded': self.stats.confirm(value)
                        elif event=='paused':
                            self.stats.pause(now)
                            if not self.stop_event.is_set():
                                if value=='manual':
                                    self.set_status('Paused (manual)', f'Press {hotkey_label(self.hotkeys["pause"])} to resume.')
                                else:
                                    self.set_status('Paused', 'Return to Telegram to resume automatically.')
                        elif event=='running':
                            self.stats.resume(now)
                            if not self.stop_event.is_set(): self.set_status('Automation running')
                        elif event=='finished': self.stats.finish(now)
                        continue
                    # A terminal event is posted only after automation has unwound its
                    # native resource contexts and finished all preview work. Join here,
                    # never while waiting for cancellation or for a foreground change.
                    if self.worker_thread is not None:
                        self.worker_thread.join()
                        self.worker_thread=None
                    msg,preview=payload; self.write(msg)
                    self.stats.finish(time.monotonic())
                    self.running=False; self.stage='preview'
                    summary = ('Automation failed' if kind=='error' else
                               'Automation stopped' if kind=='stopped' else 'Automation completed')
                    self.set_status(summary, msg)
                    if preview is not None:
                        self.chat,self.image,self.reference,self.matches=preview
                        self.canvas.set_image(self.image,self.matches)
                        self.detail.setText(f'Preview refreshed: {len(self.matches)} download button(s).')
                    else:
                        self.detail.setText('Previous chat area retained. Capture Telegram again if its position or chat changed.')
                    self.update_actions()
                    # Keep the window in its existing Z-order; the log and status show the result.
                    # Do not steal focus from Telegram or another application.
            except queue.Empty: pass
            self.refresh_statistics()
            if self.close_requested and not self.running:
                self.close()

        def closeEvent(self,event):
            if self.capture_pending or self.close_confirmation_open:
                event.ignore()
                return
            if self.running and not self.close_requested:
                self.close_confirmation_open=True
                try:
                    answer=W.QMessageBox.question(
                        self, 'Confirm exit',
                        'Automation is still running. Stop automation and exit?\n\n'
                        'Telegram may continue a download that has already started.',
                        W.QMessageBox.StandardButton.Yes | W.QMessageBox.StandardButton.No,
                        W.QMessageBox.StandardButton.No)
                finally:
                    self.close_confirmation_open=False
                if answer != W.QMessageBox.StandardButton.Yes:
                    event.ignore()
                    return
                self.close_requested=True
                self.request_stop()
            if self.running:
                if self.worker_thread is not None:
                    # Keep processing events until the worker releases its hotkey,
                    # watcher and any native handles. poll() will close the window.
                    event.ignore()
                    return
                # The start is still queued; no worker owns native resources yet.
                # Its callbacks check stop_event before doing any work.
                self.running=False
                self.stats.finish(time.monotonic())
            self.settings_timer.stop()
            self.persist()
            self.timer.stop()
            event.accept()

    C.QLocale.setDefault(C.QLocale(C.QLocale.Language.English, C.QLocale.Country.UnitedStates))
    app=W.QApplication(sys.argv[:1]); app.setQuitOnLastWindowClosed(True)
    app.setApplicationName(APP_NAME)
    app.setApplicationVersion(version_text(application_version()))
    icon = G.QIcon(str(asset_path('App.ico')))
    if icon.isNull():
        raise RuntimeError('The application icon is missing or invalid.')
    app.setWindowIcon(icon)
    if USE_DARK_THEME:
        app.setStyle('Fusion')
        palette=G.QPalette()
        for role,color in {'Window':'#202327','WindowText':'#e8ebee','Base':'#141619','AlternateBase':'#293038','Text':'#e8ebee','Button':'#393e44','ButtonText':'#f2f4f6','Highlight':'#315a76','HighlightedText':'#ffffff','ToolTipBase':'#303943','ToolTipText':'#f2f4f6'}.items():
            palette.setColor(getattr(G.QPalette.ColorRole,role),G.QColor(color))
        palette.setColor(G.QPalette.ColorGroup.Disabled,G.QPalette.ColorRole.Text,G.QColor('#777e85'))
        app.setPalette(palette); app.setStyleSheet(DARK_STYLESHEET)
    window=App(); window.setWindowIcon(icon); window.show()
    if smoke_test:
        from PIL import Image
        import random

        app.processEvents()
        if window.windowTitle() != window_title_text() or window.windowIcon().pixmap(32, 32).isNull():
            raise RuntimeError('Application metadata or icon smoke test failed.')
        if (window.splitter.count() != 2 or
                window.splitter.widget(0) is not window.controls_scroll or
                window.splitter.widget(1) is not window.canvas):
            raise RuntimeError('Main window splitter panel order smoke test failed.')
        if (window.controls_scroll.sizePolicy().horizontalStretch() != 0 or
                window.canvas.sizePolicy().horizontalStretch() != 1):
            raise RuntimeError('Main window splitter stretch policy smoke test failed.')
        if any(label.objectName() in ('heading', 'subtitle') for label in window.findChildren(W.QLabel)):
            raise RuntimeError('Redundant main window header was retained.')
        if (PROJECT_URL not in window.github_link.text() or "🌐&nbsp;GitHub" not in window.github_link.text()
                or not window.github_link.openExternalLinks()
                or window.github_link.parentWidget() is not window.statusBar()):
            raise RuntimeError('Project repository status-bar link smoke test failed.')
        if (window.statusBar().isSizeGripEnabled() or window.status.parentWidget() is not window.statusBar()
                or window.controls_scroll.isAncestorOf(window.statusBar())
                or window.download_count.text() != 'Downloaded: 0' or window.active_time.text() != 'Active: 00:00:00'):
            raise RuntimeError('Status bar layout or initial statistics smoke test failed.')
        # Exercise structured progress events without touching Telegram or disk.
        now=time.monotonic()
        window.stats.begin(now-3661)
        window.events.put(('progress',('downloaded',1234,now)))
        window.events.put(('progress',('paused',None,now)))
        window.poll()
        if (window.status.text() != 'Paused' or window.download_count.text() != 'Downloaded: 1,234'
                or window.active_time.text() != 'Active: 01:01:01'):
            raise RuntimeError('Status bar count, active time or pause smoke test failed.')
        window.events.put(('progress',('running',None,now+1)))
        window.events.put(('progress',('finished',None,now+3)))
        window.events.put(('stopped',('Automation stopped by the user.',None)))
        window.poll()
        if window.status.text() != 'Automation stopped' or window.active_time.text() != 'Active: 01:01:03':
            raise RuntimeError('Status bar stop and resume smoke test failed.')
        window.stats=AutomationStats(); window.refresh_statistics(); window.set_status('Ready')
        window.stage='empty'
        memory = {'startup': windows_memory_sample()}
        native_startup = windows_loaded_modules()
        if 'numpy' in sys.modules or 'cv2' in sys.modules:
            raise RuntimeError('Numerical libraries were loaded before recognition was needed.')
        # Verify previewing a selected chat without patterns stays lazy.
        window.chat=Image.new('RGB',(320,240))
        window.capture_bounds=(0,0,320,240)
        window.set_region((0,0,320,240))
        app.processEvents()
        if 'numpy' in sys.modules or 'cv2' in sys.modules or not window.add_btn.isEnabled():
            raise RuntimeError('Empty chat selection initialized numerical libraries or disabled pattern selection.')
        memory['capture_without_patterns']=windows_memory_sample()
        # Verify saved-pattern restoration and thumbnail creation are also lazy.
        saved_pattern=Image.frombytes('RGB',(80,24),random.Random(42).randbytes(24*80*3))
        window.template=(decode_pattern(encode_pattern(saved_pattern)),)
        window.refresh_patterns()
        app.processEvents()
        if 'numpy' in sys.modules or 'cv2' in sys.modules:
            raise RuntimeError('Pattern restoration initialized numerical libraries.')
        memory['saved_patterns_preview']=windows_memory_sample()
        cv2,np=recognition_backend()
        memory['recognition_backend_loaded']=windows_memory_sample()
        if cv2.getNumThreads()>4 or os.environ.get('OPENBLAS_NUM_THREADS')!='1':
            raise RuntimeError('Recognition thread limits were not applied.')
        # Exercise the actual image pipeline with a representative synthetic
        # desktop-size screenshot. No Telegram account or downloads required.
        frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
        pattern = rgb_array(saved_pattern,np)
        frame[100:124, 200:280] = pattern
        window.chat = window.image = Image.fromarray(frame)
        window.reference = rgb_array(window.image, np)
        window.template = (saved_pattern,)
        window.matches = all_matches(window.reference, window.recognition_templates(np), cv2, np)
        if [match[1:] for match in window.matches] != [(200, 100, 80, 24)]:
            raise RuntimeError('Frozen template recognition smoke test failed.')
        ok, encoded = cv2.imencode('.png', cv2.cvtColor(pattern, cv2.COLOR_RGB2BGR))
        if (not ok or not np.array_equal(cv2.cvtColor(cv2.imdecode(encoded, cv2.IMREAD_COLOR), cv2.COLOR_BGR2RGB), pattern)
                or decode_pattern(encode_pattern(saved_pattern)).tobytes() != saved_pattern.tobytes()
                or decode_pattern(base64.b64encode(encoded.tobytes()).decode('ascii')).tobytes() != saved_pattern.tobytes()):
            raise RuntimeError('Frozen PNG codec smoke test failed.')
        window.canvas.set_image(window.image, window.matches)
        window.refresh_patterns()
        app.processEvents()
        memory['recognition_and_preview'] = windows_memory_sample()
        # Closing and reopening modal dialogs must not accumulate hidden widgets
        # or retained screenshots. Exercise both modal paths repeatedly.
        zoom_samples = []
        callback_errors = []

        def close_modal():
            modal = app.activeModalWidget()
            if not isinstance(modal, W.QDialog):
                callback_errors.append('The expected modal dialog was not active.')
                for child in window.findChildren(W.QDialog):
                    child.reject()
                return
            try:
                views = modal.findChildren(Preview)
                if views:
                    view = views[0]
                    if modal.isSizeGripEnabled():
                        raise RuntimeError('Selection dialog still has an overlapping size grip.')
                    view.set_zoom(2.0)
                    app.processEvents()
                    horizontal = view.zoom_area.horizontalScrollBar()
                    vertical = view.zoom_area.verticalScrollBar()
                    horizontal.setValue(horizontal.maximum() // 2)
                    vertical.setValue(vertical.maximum() // 2)
                    # At these scales the synthetic image is larger than the viewport;
                    # both anchor points are well inside the available scroll ranges.
                    before = view.viewport_image_point(view.viewport_center())
                    view.zoom(1)
                    app.processEvents()
                    after = view.viewport_image_point(view.viewport_center())
                    if (not math.isclose(view.zoom_scale, 2.1, rel_tol=0.0, abs_tol=1e-9)
                            or any(abs(a - b) > 1 for a, b in zip(before, after))):
                        raise RuntimeError('Button zoom did not preserve the viewport center or apply a 10-point increment.')
                    cursor = C.QPointF(view.zoom_area.viewport().width() * 0.3,
                                       view.zoom_area.viewport().height() * 0.65)
                    before = view.viewport_image_point(cursor)
                    origin = C.QPointF(view.mapTo(view.zoom_area.viewport(), C.QPoint(0, 0)))
                    local = cursor - origin
                    global_pos = C.QPointF(view.mapToGlobal(local.toPoint()))
                    event = G.QWheelEvent(local, global_pos, C.QPoint(), C.QPoint(0, 120),
                                          C.Qt.MouseButton.NoButton, C.Qt.KeyboardModifier.NoModifier,
                                          C.Qt.ScrollPhase.NoScrollPhase, False)
                    C.QCoreApplication.sendEvent(view, event)
                    app.processEvents()
                    after = view.viewport_image_point(cursor)
                    if (not math.isclose(view.zoom_scale, 2.2, rel_tol=0.0, abs_tol=1e-9)
                            or any(abs(a - b) > 1 for a, b in zip(before, after))):
                        raise RuntimeError('Mouse wheel zoom did not preserve the cursor anchor.')
                    view.zoom(-1)
                    if not math.isclose(view.zoom_scale, 2.1, rel_tol=0.0, abs_tol=1e-9):
                        raise RuntimeError('Zoom out did not apply a 10-point decrement.')
                    view.set_zoom(MAX_PREVIEW_ZOOM)
                    app.processEvents()
                    if not math.isclose(view.zoom_scale, MAX_PREVIEW_ZOOM, rel_tol=0.0, abs_tol=1e-9):
                        raise RuntimeError('Maximum zoom was not applied.')
                    zoom_samples.append(windows_memory_sample())
            except Exception as exc:
                callback_errors.append(str(exc))
            finally:
                modal.reject()

        for index in range(5):
            C.QTimer.singleShot(50, close_modal)
            window.selection_dialog('region' if index == 0 else 'pattern')
            C.QTimer.singleShot(50, close_modal)
            window.settings_dialog()
            C.QCoreApplication.sendPostedEvents(None, C.QEvent.Type.DeferredDelete)
            app.processEvents()
            if window.findChildren(W.QDialog):
                raise RuntimeError('Closed dialogs were retained by the main window.')
        if callback_errors or len(zoom_samples) != 5:
            raise RuntimeError(f'Modal zoom smoke test failed: {callback_errors}; samples={len(zoom_samples)}')
        memory['zoom_800_percent'] = max(zoom_samples, key=lambda sample: sample['private_bytes'])
        memory['after_repeated_dialogs'] = windows_memory_sample()
        qt_modules = sorted(name for name in sys.modules if name.startswith('PySide6.Qt'))
        if set(qt_modules) - {'PySide6.QtCore', 'PySide6.QtGui', 'PySide6.QtWidgets'}:
            raise RuntimeError(f'Unexpected Qt Python modules loaded: {qt_modules}')
        result = {'memory': memory, 'qt_modules': qt_modules,
                  'qt_platform': app.platformName(), 'native_modules_at_startup': native_startup,
                  'native_modules_after_workload': windows_loaded_modules(),
                  'checks': ['metadata', 'icon', 'splitter layout', 'lazy backend', 'capture without patterns', 'saved pattern preview',
                             'thread limits', 'template matching', 'PNG round trip',
                             'preview', 'centered button zoom', 'cursor-anchored wheel zoom',
                             'selection dialog grip', 'status bar', 'automation statistics', 'project link', '800% zoom', 'repeated dialog disposal']}
        window.close()
        return result
    if USE_DARK_THEME:
        # Request a matching native title bar on supported Windows builds.
        try:
            enabled=ctypes.c_int(1)
            dwm=ctypes.windll.dwmapi.DwmSetWindowAttribute
            dwm.argtypes=(wintypes.HWND,wintypes.DWORD,ctypes.c_void_p,wintypes.DWORD)
            dwm.restype=ctypes.c_long
            for attr in (20,19):
                if dwm(int(window.winId()),attr,ctypes.byref(enabled),ctypes.sizeof(enabled))==0: break
        except (AttributeError,OSError):
            pass
    return app.exec()


def run_smoke_test():
    """Write a diagnostic report to a fixed, exclusively created application file.

    No command-line argument controls the output path. Refuse to overwrite an
    existing report, including an existing symbolic link or hard link.
    """
    with (application_directory() / SMOKE_REPORT_FILENAME).open('x', encoding='utf-8') as report:
        try:
            # Never read or overwrite a user's portable settings during a build check.
            # Exercise the actual shipped Windows platform, not an unshipped
            # offscreen or minimal plugin inherited from a development shell.
            os.environ['QT_QPA_PLATFORM'] = 'windows'
            with tempfile.TemporaryDirectory(prefix='tdfd-smoke-') as directory:
                result = run_gui(Path(directory) / SETTINGS_FILENAME, smoke_test=True)
        except Exception:
            error = traceback.format_exc()
            if sys.stderr is not None:
                print(error, file=sys.stderr, flush=True)
            json.dump({'error': error}, report, indent=2)
            return 1
        json.dump(result, report, indent=2)
        return 0


def entrypoint():
    """Launch the application without installing or updating dependencies."""
    args = sys.argv[1:]
    smoke_test = '--smoke-test' in args
    # Reject the removed path option even without smoke-test mode. A smoke
    # invocation accepts exactly one flag and no caller-controlled paths.
    if any(arg == '--smoke-report' or arg.startswith('--smoke-report=') for arg in args) or (
            smoke_test and args != ['--smoke-test']):
        if sys.stderr is not None:
            print('Invalid smoke-test arguments. Use --smoke-test without an output path.', file=sys.stderr)
        return 2
    try:
        if '--version' in sys.argv[1:]:
            if sys.stdout is not None:
                print(window_title_text())
            return 0
        if os.name != 'nt':
            raise RuntimeError('This tool requires Windows and Telegram Desktop.')
        try:
            ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
        except (AttributeError, OSError):
            pass
        if smoke_test:
            return run_smoke_test()
        return run_gui()
    except KeyboardInterrupt:
        return 0
    except Exception:
        error = traceback.format_exc()
        if sys.stderr is not None:
            print(error, file=sys.stderr, flush=True)
        if os.name == 'nt' and not smoke_test:
            ctypes.windll.user32.MessageBoxW(None, error, f'{APP_NAME} — Error', 0x10)
        return 1


if __name__ == '__main__':
    sys.exit(entrypoint())
