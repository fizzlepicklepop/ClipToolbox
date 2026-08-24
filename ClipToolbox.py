import ctypes
import json
import re
import os
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime
from dataclasses import dataclass
from fractions import Fraction
from io import BytesIO
import threading
import time
from pathlib import Path

import tkinter as tk
from tkinter import filedialog, messagebox, ttk

try:
    from PIL import Image, ImageTk
    PIL_AVAILABLE = True
except Exception:
    Image = None
    ImageTk = None
    PIL_AVAILABLE = False


# ============================================================
# App constants / runtime helpers
# ============================================================

APP_NAME = "ClipToolbox"
APP_VERSION = ""
BUILD_VARIANT = "FuseClips-KeepOG-AdvancedOnly-FIXED"
INTEGRATED_SOURCE_BUILD = "Fuse-Clips-OG-Res-2026-08-02"
FUSE_CLIPS_MODE_FLAG = "--fuse-clips"

# ============================================================
# USER EDIT ME: window / layout sizing
# ============================================================
# These are the main dimensions to tweak while testing the app layout.
# WINDOW_START_WIDTH is the left/main editor column target width.
# The total app width is calculated from:
#   WINDOW_START_WIDTH + LOG_PANEL_WIDTH + LOG_PANEL_GAP + outer padding.
# WINDOW_START_HEIGHT is the initial startup height. With
# AUTO_FIT_WINDOW_HEIGHT_TO_CONTENT enabled below, the app then shrinks to
# the real content height after startup/load so there is no dead space below
# the status line. If you disable auto-fit, WINDOW_AUTO_HEIGHT_BASE controls
# the loaded-video auto-resized height.
WINDOW_START_WIDTH = 500
WINDOW_START_HEIGHT = 900
WINDOW_MIN_WIDTH = 700
WINDOW_MIN_HEIGHT = 520

# When audio tracks load, the app recalculates height. This keeps that
# auto-height behavior while still respecting your chosen window width.
WINDOW_AUTO_HEIGHT_BASE = 760

# Preview frame sizing.
# Edit these two values to make the video preview more compact or larger.
# Current defaults match the previous computed size.
PREVIEW_FRAME_WIDTH = 656
PREVIEW_FRAME_HEIGHT = 370

# Legacy helpers kept for reference. The explicit PREVIEW_FRAME_WIDTH/HEIGHT
# values above are what the app uses now.
PREVIEW_WIDTH_INSET = 64
PREVIEW_HEIGHT_SCALE = 1.042

# Audio-track row sizing.
# Long audio track names are shortened in the UI so they cannot push the
# volume slider under the right-side log panel. The full original label is
# still used in the activity log.
AUDIO_LABEL_MAX_CHARS = 38
AUDIO_SLIDER_MIN_WIDTH = 160
# This is the requested/default slider length. The grid layout stretches the
# slider to fill the available row width and shrinks it only when long labels
# leave less room.
AUDIO_SLIDER_PIXEL_LENGTH = 180
# tk.Scale handle sizing. This shrinks only the draggable thumb, not the full
# slider bar.
AUDIO_SLIDER_HANDLE_LENGTH = 14

# There is no exact FFplay/FFmpeg signal for "this volume change is now
# audible" in the preview pipe. This short delay keeps the log message from
# appearing before the live command has had a moment to pass through buffers.
AUDIO_VOLUME_LIVE_LOG_DELAY_MS = 2000

TRACK_LIST_MAX_VISIBLE_ROWS = 4
TRACK_LIST_EXTRA_VERTICAL_PADDING = 2
TRACK_LIST_EMPTY_HEIGHT = 1

# Keep the app window height tight to the controls instead of leaving empty
# space below the status line. Disable this only if you prefer manual height.
AUTO_FIT_WINDOW_HEIGHT_TO_CONTENT = True
WINDOW_CONTENT_BOTTOM_PADDING = 2

# Reserve a tiny bit of vertical room for Trim buttons so toggling the
# checkbox does not shift the preview/status area downward.
TRIM_BUTTON_VERTICAL_PADDING = 1

# Horizontal layout: keep the main editor close to the old width and add a
# dedicated activity log panel on the right.
LOG_PANEL_WIDTH = 320
LOG_PANEL_GAP = 3

DEFAULT_WINDOW_WIDTH = WINDOW_START_WIDTH + LOG_PANEL_WIDTH + LOG_PANEL_GAP + 48
DEFAULT_WINDOW_HEIGHT = WINDOW_START_HEIGHT
MIN_WINDOW_WIDTH = WINDOW_MIN_WIDTH + LOG_PANEL_WIDTH + LOG_PANEL_GAP
MIN_WINDOW_HEIGHT = WINDOW_MIN_HEIGHT

PREVIEW_WIDTH = max(320, int(PREVIEW_FRAME_WIDTH))
PREVIEW_HEIGHT = max(180, int(PREVIEW_FRAME_HEIGHT))

DEFAULT_COMPRESSION_TARGET_MB = 19.99
# Treat the compression target like Windows Explorer / Discord-visible MB.
# Windows labels MiB as MB, so 9.99 MB here means 9.99 * 1024 * 1024 bytes by default.
WINDOWS_MB_BYTES = 1024 * 1024
DECIMAL_MB_BYTES = 1000 * 1000
COMPRESSION_RETRY_STEP_MB = 0.3
MIN_COMPRESSION_BUDGET_MB = 1.0
COMPRESSION_MAX_ATTEMPTS = 8
COMPRESSION_TARGET_FILL_RATIO = 0.995
COMPRESSION_BUDGET_EPSILON_MB = 0.05
COMPRESSION_DEFAULT_AUDIO_KBPS = 64
DEFAULT_COMPRESSION_RESOLUTION = "1080p"
DEFAULT_TIMESTAMP_WATERMARK_DURATION_MS = 3000
TIMESTAMP_WATERMARK_FADE_MS = 500
COMPRESSION_RESOLUTION_PRESETS = {
    "1080p": (1920, 1080),
    "720p": (1280, 720),
    "600p": (1066, 600),
}


def format_windows_discord_size(size_bytes: int | float | None) -> str:
    """Return filesize using Windows/Discord-style MB first, plus decimal MB for sanity checks."""
    try:
        size_bytes = max(0, int(size_bytes or 0))
    except Exception:
        size_bytes = 0

    windows_mb = size_bytes / WINDOWS_MB_BYTES
    decimal_mb = size_bytes / DECIMAL_MB_BYTES
    return f"{windows_mb:.2f} MB in Windows/Discord ({decimal_mb:.2f} decimal MB)"

IS_WINDOWS = sys.platform == "win32"
CREATE_NO_WINDOW = subprocess.CREATE_NO_WINDOW if IS_WINDOWS else 0

_STATS_CLOCK_RE = re.compile(rb"^\s*(\d+(?:\.\d+)?)\s")


def get_base_dir() -> Path:
    """
    Development layout:
        project/
          app.py
          ffmpeg/
            bin/
              ffmpeg.exe
              ffprobe.exe
              ffplay.exe

    PyInstaller onedir layout:
        AudioTrackMerger/
          AudioTrackMerger.exe
          _internal/
          ffmpeg/
            bin/
              ffmpeg.exe
              ffprobe.exe
              ffplay.exe
          outputs/
    """
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent

    return Path(__file__).resolve().parent


BASE_DIR = get_base_dir()
INTERNAL_DIR = BASE_DIR / "_internal"


def get_resource_dir() -> Path:
    """
    Runtime resource layout:

    Development:
        resources live next to app.py

    PyInstaller --onefile:
        bundled resources are extracted to sys._MEIPASS at runtime
    """
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        return Path(sys._MEIPASS)

    return BASE_DIR


RESOURCE_DIR = get_resource_dir()
APP_ICON_PATH = RESOURCE_DIR / "icon.ico"

FFMPEG_BIN_DIR = RESOURCE_DIR / "ffmpeg" / "bin"
OUTPUTS_DIR = BASE_DIR / "outputs"


def exe_name(name: str) -> str:
    return f"{name}.exe" if IS_WINDOWS else name


def find_tool(name: str) -> str | None:
    local_tool = FFMPEG_BIN_DIR / exe_name(name)

    if local_tool.exists():
        return str(local_tool)

    found = shutil.which(name)
    if found:
        return found

    return None


def ffplay_start_env() -> dict:
    """
    Start FFplay's SDL window offscreen so Windows does not show the temporary
    white SDL window in the middle of the desktop before we re-parent it.
    """
    env = os.environ.copy()
    env["SDL_VIDEO_WINDOW_POS"] = "-32000,-32000"
    env["SDL_VIDEO_CENTERED"] = "0"
    return env


if FFMPEG_BIN_DIR.exists():
    os.environ["PATH"] = str(FFMPEG_BIN_DIR) + os.pathsep + os.environ.get("PATH", "")

FFMPEG = find_tool("ffmpeg")
FFPROBE = find_tool("ffprobe")
FFPLAY = find_tool("ffplay")


# ============================================================
# tkinterdnd2 setup
# ============================================================

TKDND_CANDIDATE_DIRS = [
    RESOURCE_DIR / "tkdnd2.8",
    RESOURCE_DIR / "tkinterdnd2" / "tkdnd",
    RESOURCE_DIR / "tkinterdnd2" / "tkdnd2.8",
    BASE_DIR / "tkdnd2.8",
    INTERNAL_DIR / "tkinterdnd2" / "tkdnd",
    INTERNAL_DIR / "tkinterdnd2" / "tkdnd2.8",
    INTERNAL_DIR / "tkdnd2.8",
]

for possible_tkdnd_dir in TKDND_CANDIDATE_DIRS:
    if possible_tkdnd_dir.exists():
        os.environ["TKDND_LIBRARY"] = str(possible_tkdnd_dir)
        break

try:
    from tkinterdnd2 import TkinterDnD, DND_FILES

    DND_AVAILABLE = True
except Exception:
    TkinterDnD = None
    DND_FILES = None
    DND_AVAILABLE = False


# ============================================================
# Windows native window helpers
# ============================================================

if IS_WINDOWS:
    user32 = ctypes.windll.user32

    EnumWindows = user32.EnumWindows
    EnumWindowsProc = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

    IsWindow = user32.IsWindow
    IsWindowVisible = user32.IsWindowVisible
    GetWindowThreadProcessId = user32.GetWindowThreadProcessId
    GetParent = user32.GetParent
    GetWindowTextLengthW = user32.GetWindowTextLengthW
    GetWindowTextW = user32.GetWindowTextW
    GetClassNameW = user32.GetClassNameW

    SetParent = user32.SetParent
    MoveWindow = user32.MoveWindow
    ShowWindow = user32.ShowWindow
    BringWindowToTop = user32.BringWindowToTop
    UpdateWindow = user32.UpdateWindow
    SetFocus = user32.SetFocus

    if hasattr(user32, "GetWindowLongPtrW"):
        GetWindowLongPtrW = user32.GetWindowLongPtrW
        SetWindowLongPtrW = user32.SetWindowLongPtrW
    else:
        GetWindowLongPtrW = user32.GetWindowLongW
        SetWindowLongPtrW = user32.SetWindowLongW

    SetWindowPos = user32.SetWindowPos
    PostMessageW = user32.PostMessageW
    PostMessageW.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_size_t, ctypes.c_ssize_t]

    GWL_STYLE = -16
    GWL_EXSTYLE = -20

    WS_CHILD = 0x40000000
    WS_VISIBLE = 0x10000000
    WS_CAPTION = 0x00C00000
    WS_THICKFRAME = 0x00040000
    WS_MINIMIZEBOX = 0x00020000
    WS_MAXIMIZEBOX = 0x00010000
    WS_SYSMENU = 0x00080000
    WS_POPUP = 0x80000000
    WS_CLIPSIBLINGS = 0x04000000
    WS_CLIPCHILDREN = 0x02000000

    WS_EX_APPWINDOW = 0x00040000
    WS_EX_TOOLWINDOW = 0x00000080

    SW_HIDE = 0
    SW_SHOW = 5
    SW_RESTORE = 9

    SWP_NOZORDER = 0x0004
    SWP_NOACTIVATE = 0x0010
    SWP_FRAMECHANGED = 0x0020
    SWP_SHOWWINDOW = 0x0040

    WM_KEYDOWN = 0x0100
    WM_KEYUP = 0x0101
    VK_SPACE = 0x20
    # SDL/FFplay needs a real spacebar scancode in lParam. lParam=0 is often ignored.
    SPACE_LPARAM_DOWN = 0x00390001
    SPACE_LPARAM_UP = -(0x100000000 - 0xC0390001)

    kernel32 = ctypes.windll.kernel32
    ntdll = ctypes.windll.ntdll

    PROCESS_SUSPEND_RESUME = 0x0800
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000

    OpenProcess = kernel32.OpenProcess
    OpenProcess.argtypes = [ctypes.c_ulong, ctypes.c_bool, ctypes.c_ulong]
    OpenProcess.restype = ctypes.c_void_p

    CloseHandle = kernel32.CloseHandle
    CloseHandle.argtypes = [ctypes.c_void_p]
    CloseHandle.restype = ctypes.c_bool

    NtSuspendProcess = ntdll.NtSuspendProcess
    NtSuspendProcess.argtypes = [ctypes.c_void_p]
    NtSuspendProcess.restype = ctypes.c_long

    NtResumeProcess = ntdll.NtResumeProcess
    NtResumeProcess.argtypes = [ctypes.c_void_p]
    NtResumeProcess.restype = ctypes.c_long


def _window_text(hwnd: int) -> str:
    if not IS_WINDOWS:
        return ""

    length = GetWindowTextLengthW(hwnd)
    if length <= 0:
        return ""

    buf = ctypes.create_unicode_buffer(length + 1)
    GetWindowTextW(hwnd, buf, length + 1)
    return buf.value


def _window_class(hwnd: int) -> str:
    if not IS_WINDOWS:
        return ""

    buf = ctypes.create_unicode_buffer(256)
    GetClassNameW(hwnd, buf, 256)
    return buf.value


def find_main_window_for_pid(pid: int) -> int | None:
    """
    Finds the top-level SDL/FFplay window owned by a process ID.

    This avoids fragile title matching and fixes the issue where FFplay opens
    as a separate window instead of being embedded into the Tk preview frame.
    """
    if not IS_WINDOWS:
        return None

    candidates: list[tuple[int, str, str]] = []

    def callback(hwnd, _):
        if not IsWindow(hwnd):
            return True

        found_pid = ctypes.c_ulong()
        GetWindowThreadProcessId(hwnd, ctypes.byref(found_pid))

        if found_pid.value != pid:
            return True

        # Only top-level windows.
        if GetParent(hwnd):
            return True

        class_name = _window_class(hwnd)
        title = _window_text(hwnd)
        visible = bool(IsWindowVisible(hwnd))

        # FFplay uses SDL windows. Prefer visible SDL windows, but collect any
        # top-level pid-owned window so we can still embed if the window is not
        # marked visible yet.
        if visible or "SDL" in class_name or title:
            candidates.append((hwnd, class_name, title))

        return True

    EnumWindows(EnumWindowsProc(callback), 0)

    if not candidates:
        return None

    # Prefer SDL windows first.
    for hwnd, class_name, title in candidates:
        if "SDL" in class_name:
            return hwnd

    return candidates[0][0]


def embed_external_window(child_hwnd: int, parent_hwnd: int, width: int, height: int):
    """
    Re-parent FFplay into the Tk preview frame without showing the unpainted
    SDL window first. The old version set WS_VISIBLE/ShowWindow during embed,
    which is what lets the temporary white/black SDL box flash on screen.
    """
    if not IS_WINDOWS or not child_hwnd or not parent_hwnd:
        return False

    if not IsWindow(child_hwnd):
        return False

    width = max(1, int(width))
    height = max(1, int(height))

    ShowWindow(child_hwnd, SW_HIDE)

    style = GetWindowLongPtrW(child_hwnd, GWL_STYLE)
    ex_style = GetWindowLongPtrW(child_hwnd, GWL_EXSTYLE)

    style &= ~WS_POPUP
    style &= ~WS_CAPTION
    style &= ~WS_THICKFRAME
    style &= ~WS_MINIMIZEBOX
    style &= ~WS_MAXIMIZEBOX
    style &= ~WS_SYSMENU

    style |= WS_CHILD
    style |= WS_CLIPSIBLINGS
    style |= WS_CLIPCHILDREN

    ex_style &= ~WS_EX_APPWINDOW
    ex_style |= WS_EX_TOOLWINDOW

    SetWindowLongPtrW(child_hwnd, GWL_STYLE, style)
    SetWindowLongPtrW(child_hwnd, GWL_EXSTYLE, ex_style)

    SetParent(child_hwnd, parent_hwnd)

    SetWindowPos(
        child_hwnd,
        0,
        0,
        0,
        width,
        height,
        SWP_NOZORDER | SWP_NOACTIVATE | SWP_FRAMECHANGED,
    )

    MoveWindow(child_hwnd, 0, 0, width, height, True)
    return True


def show_native_window(hwnd: int | None):
    if not IS_WINDOWS or not hwnd:
        return

    try:
        if IsWindow(hwnd):
            ShowWindow(hwnd, SW_SHOW)
            BringWindowToTop(hwnd)
            UpdateWindow(hwnd)
    except Exception:
        pass


def anchor_child_window(hwnd: int | None, width: int, height: int):
    if not IS_WINDOWS or not hwnd:
        return

    try:
        if IsWindow(hwnd):
            MoveWindow(hwnd, 0, 0, max(1, int(width)), max(1, int(height)), True)
            ShowWindow(hwnd, SW_SHOW)
            BringWindowToTop(hwnd)
            UpdateWindow(hwnd)
    except Exception:
        pass

def send_space_to_window(hwnd: int) -> bool:
    """Toggle FFplay pause/play.

    The important detail from the fork: SDL/FFplay ignores some posted key
    messages unless lParam contains the real keyboard scancode. Do not call
    SetFocus; just post keydown/up directly to the SDL child window.
    """
    if not IS_WINDOWS or not hwnd:
        return False

    try:
        if not IsWindow(hwnd):
            return False
        PostMessageW(hwnd, WM_KEYDOWN, VK_SPACE, SPACE_LPARAM_DOWN)
        PostMessageW(hwnd, WM_KEYUP, VK_SPACE, SPACE_LPARAM_UP)
        return True
    except Exception:
        return False

def set_process_suspended(process: subprocess.Popen | None, suspended: bool) -> bool:
    """Pause/resume FFplay by suspending/resuming its process on Windows."""
    if not IS_WINDOWS or process is None or process.poll() is not None:
        return False

    access = PROCESS_SUSPEND_RESUME | PROCESS_QUERY_LIMITED_INFORMATION
    handle = OpenProcess(access, False, process.pid)

    if not handle:
        return False

    try:
        result = NtSuspendProcess(handle) if suspended else NtResumeProcess(handle)
        return result == 0
    except Exception:
        return False
    finally:
        try:
            CloseHandle(handle)
        except Exception:
            pass


def hide_native_window(hwnd: int | None):
    if not IS_WINDOWS or not hwnd:
        return

    try:
        if IsWindow(hwnd):
            ShowWindow(hwnd, SW_HIDE)
    except Exception:
        pass


# ============================================================
# Main app
# ============================================================

class AudioTrackMergerApp:
    def __init__(self, root: tk.Tk):
        self.root = root

        self.video_path: str | None = None
        self.audio_metadata: list[dict] = []
        self.track_controls: list[tuple[int, tk.BooleanVar, ttk.Scale]] = []

        self.total_duration_seconds: float | None = None

        self.advanced_options_var = tk.BooleanVar(value=False)
        self.trim_enabled_var = tk.BooleanVar(value=False)
        self.trim_start_seconds: float | None = None
        self.trim_end_seconds: float | None = None

        self.compress_enabled_var = tk.BooleanVar(value=False)
        self.compression_target_var = tk.StringVar(value=f"{DEFAULT_COMPRESSION_TARGET_MB:g}")
        self.compression_resolution_var = tk.StringVar(value=DEFAULT_COMPRESSION_RESOLUTION)
        # When enabled, ClipToolbox first writes a normal full-resolution copy
        # beside the compressed Discord copy, then compresses from that file.
        self.og_res_clip_var = tk.BooleanVar(value=False)
        self.timestamp_watermark_enabled_var = tk.BooleanVar(value=False)
        self.timestamp_watermark_text_var = tk.StringVar(value="")
        self.timestamp_watermark_duration_var = tk.StringVar(value=str(DEFAULT_TIMESTAMP_WATERMARK_DURATION_MS))

        self.crop_enabled_var = tk.BooleanVar(value=False)
        self.crop_rect: tuple[int, int, int, int] | None = None
        self.crop_selection_active = False
        self.crop_selection_process: subprocess.Popen | None = None
        self.crop_selection_photo = None
        self.crop_selection_source_size: tuple[int, int] | None = None
        self.crop_selection_display_bounds: tuple[int, int, int, int] | None = None
        self.crop_drag_start: tuple[int, int] | None = None
        self.crop_drag_current: tuple[int, int] | None = None
        self.crop_selection_seconds = 0.0
        self.crop_selection_was_playing = False
        self.crop_selection_was_paused = False

        self.volume_log_after_ids: dict[int, str] = {}

        self.preview_thread: threading.Thread | None = None
        self.export_thread: threading.Thread | None = None

        self.preview_process: subprocess.Popen | None = None
        self.preview_generation_process: subprocess.Popen | None = None
        self.export_process: subprocess.Popen | None = None

        self.preview_stop_requested = False
        self.preview_session_id = 0
        self.preview_temp_path: str | None = None
        self.preview_temp_is_ready = False
        self.preview_filter_signature: str | None = None
        self.preview_refresh_after_id: str | None = None
        self.preview_refresh_pending = False

        self.preview_hwnd: int | None = None
        self.preview_start_position = 0.0
        self.preview_started_at_monotonic: float | None = None

        self.preview_paused = False
        self.pause_started_at_monotonic: float | None = None
        self.total_pause_seconds = 0.0
        self.preview_should_resume_paused = False
        self.paused_seek_without_process = False
        self.paused_frame_process: subprocess.Popen | None = None
        self.paused_frame_image = None
        self.paused_frame_label: tk.Label | None = None
        self.keep_paused_frame_until_first_frame = False
        self.preview_first_frame_seen = False
        self.preview_ended_at_eof = False
        self.preview_end_frame_bytes: bytes | None = None
        self.preview_end_frame_key: tuple[str, float] | None = None
        self.preview_end_frame_prefetching = False
        self.preview_end_frame_displayed = False
        self.preview_anchor_after_ids: list[str] = []
        self.live_volume_command_failed = False
        self.scrub_frame_after_id = None
        self.scrub_frame_request_id = 0
        self.last_scrub_frame_seconds: float | None = None

        self.user_is_seeking = False
        self.is_exporting = False
        self.is_generating_preview = False
        self.auto_preview_after_load = True
        self.preview_width = PREVIEW_WIDTH
        self.preview_height = PREVIEW_HEIGHT

        self.build_ui()
        self.enable_drag_and_drop()
        self.startup_checks()

    # ========================================================
    # Thread-safe UI helpers
    # ========================================================

    def ui(self, callback, *args, **kwargs):
        self.root.after(0, lambda: callback(*args, **kwargs))

    def set_status(self, text: str):
        self.status_var.set(text)

    def log(self, text: str):
        if threading.current_thread() is not threading.main_thread():
            self.ui(self.log, text)
            return

        if not hasattr(self, "log_text"):
            return

        timestamp = time.strftime("%H:%M:%S")
        line = f"[{timestamp}] {text}\n"

        try:
            self.log_text.config(state=tk.NORMAL)
            self.log_text.insert(tk.END, line)
            self.log_text.see(tk.END)
            self.log_text.config(state=tk.DISABLED)
        except Exception:
            pass

    def schedule_volume_log(self, stream_index: int, track_label: str, percentage: int, delay_ms: int = 0):
        previous_after_id = self.volume_log_after_ids.get(stream_index)

        if previous_after_id is not None:
            try:
                self.root.after_cancel(previous_after_id)
            except Exception:
                pass

        def write_log():
            self.volume_log_after_ids.pop(stream_index, None)
            self.log(f"{track_label} volume set to {percentage}%.")

        delay_ms = max(0, int(delay_ms or 0))
        self.volume_log_after_ids[stream_index] = self.root.after(delay_ms, write_log)

    def set_busy(self, busy: bool):
        state = tk.DISABLED if busy else tk.NORMAL

        self.load_button.config(state=state)

        # Advanced export controls stay editable during preview, but are locked
        # while an export is running.
        export_state = tk.DISABLED if self.is_exporting else tk.NORMAL
        if hasattr(self, "advanced_options_checkbox"):
            self.advanced_options_checkbox.config(state=export_state)

        # Compression settings only affect export, so keep them editable during
        # preview/playback. Lock them only while an export is actually running.

        if hasattr(self, "compress_checkbox"):
            self.compress_checkbox.config(state=export_state)
        if hasattr(self, "compression_target_entry"):
            self.compression_target_entry.config(state=export_state)
        if hasattr(self, "compression_resolution_combo"):
            self.compression_resolution_combo.config(state="readonly" if not self.is_exporting else tk.DISABLED)
        if hasattr(self, "og_res_clip_checkbox"):
            self.og_res_clip_checkbox.config(state=export_state)
        if hasattr(self, "timestamp_watermark_checkbox"):
            self.timestamp_watermark_checkbox.config(state=export_state)
        if hasattr(self, "timestamp_watermark_text_entry"):
            self.timestamp_watermark_text_entry.config(state=export_state)
        if hasattr(self, "timestamp_watermark_duration_entry"):
            self.timestamp_watermark_duration_entry.config(state=export_state)
        if hasattr(self, "crop_checkbox"):
            self.crop_checkbox.config(state=export_state)
        if hasattr(self, "crop_set_button"):
            crop_set_state = (
                tk.DISABLED
                if self.is_exporting or self.crop_selection_active or not self.video_path
                else tk.NORMAL
            )
            self.crop_set_button.config(state=crop_set_state)
        if hasattr(self, "crop_reset_button"):
            crop_reset_state = tk.DISABLED if self.is_exporting or self.crop_rect is None else tk.NORMAL
            self.crop_reset_button.config(state=crop_reset_state)

        if self.is_exporting or self.crop_selection_active:
            self.export_button.config(state=tk.DISABLED)
        else:
            self.export_button.config(state=tk.NORMAL)

        self.refresh_playback_button_state()

        # Legacy hidden pause button is kept only so older code paths can safely
        # call .config() on it while the visible UI uses one playback button.
        if hasattr(self, "play_pause_button"):
            self.play_pause_button.config(state=tk.DISABLED)

        # Keep audio sliders live while previewing so users can adjust the mix
        # and let the debounced preview refresh pick up the new levels. During
        # export, however, controls stay locked to avoid changing an in-flight
        # render.
        keep_sliders_live = (
            busy
            and not self.is_exporting
            and (
                self.preview_process is not None
                or self.preview_generation_process is not None
                or self.is_generating_preview
            )
        )

        slider_state = tk.NORMAL if keep_sliders_live else state

        for _, _, slider in self.track_controls:
            slider.config(state=slider_state)

    def refresh_playback_button_state(self):
        """Keep the single visible playback button in sync with preview state."""
        if not hasattr(self, "preview_button"):
            return

        if self.is_exporting:
            self.preview_button.config(text="Play", state=tk.DISABLED)
            return

        if self.crop_selection_active:
            self.preview_button.config(text="Selecting...", state=tk.DISABLED)
            return

        if self.paused_seek_without_process or self.preview_paused:
            self.preview_button.config(text="Play", state=tk.NORMAL)
            return

        # A running FFmpeg process does not necessarily mean the UI is still
        # loading. Once FFplay is embedded, the button should stay usable.
        if self.preview_process is not None and self.preview_hwnd is not None:
            self.preview_button.config(text="Pause", state=tk.NORMAL)
            return

        preview_starting_or_seeking = (
            self.is_generating_preview
            or self.preview_generation_process is not None
            or (self.preview_process is not None and self.preview_hwnd is None)
        )

        if preview_starting_or_seeking:
            self.preview_button.config(text="Loading...", state=tk.DISABLED)
            return

        if self.video_path:
            self.preview_button.config(text="Play", state=tk.NORMAL)
        else:
            self.preview_button.config(text="Play", state=tk.DISABLED)

    # ========================================================
    # UI construction
    # ========================================================

    def setup_styles(self):
        """
        Use a slimmer seekbar thumb than the default Windows ttk scale.

        ttk scale styling is theme-dependent, so this keeps the rest of the app
        native while only shrinking the horizontal Scale slider element used by
        the timeline seekbar.
        """
        try:
            style = ttk.Style(self.root)

            # Clone the current horizontal scale layout but use a smaller
            # slider element when the active theme supports element_create.
            style.configure(
                "Slim.Horizontal.TScale",
                sliderlength=10,
                sliderthickness=8,
                troughrelief="flat",
            )
        except Exception:
            pass

    def build_ui(self):
        self.root.title(f"{APP_NAME} - {APP_VERSION}" if APP_VERSION else APP_NAME)
        self.root.geometry(f"{DEFAULT_WINDOW_WIDTH}x{DEFAULT_WINDOW_HEIGHT}")
        self.root.minsize(MIN_WINDOW_WIDTH, MIN_WINDOW_HEIGHT)
        # Lock manual resizing; the app uses the fixed compact dimensions above.
        self.root.resizable(False, False)

        self.setup_styles()

        outer = ttk.Frame(self.root, padding=12)
        outer.pack(fill=tk.BOTH, expand=True)
        self.outer = outer

        top = ttk.Frame(outer)
        top.pack(fill=tk.X)

        body = ttk.Frame(outer)
        body.pack(fill=tk.BOTH, expand=True, pady=(4, 0))
        self.body = body

        # Pack the fixed-width log panel first so the expanding main editor
        # can never consume its space after dialogs/export cleanup.
        side_column = ttk.Frame(body, width=LOG_PANEL_WIDTH)
        side_column.pack(side=tk.RIGHT, fill=tk.BOTH, expand=False, padx=(LOG_PANEL_GAP, 0))
        side_column.pack_propagate(False)
        self.side_column = side_column

        main_column = ttk.Frame(body)
        main_column.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        self.main_column = main_column

        self.load_button = ttk.Button(
            top,
            text="Load Video File",
            command=self.load_video_dialog,
        )
        self.load_button.pack(side=tk.LEFT, anchor="n")

        self.file_label_var = tk.StringVar(value="No video loaded")
        self.file_label = ttk.Label(top, textvariable=self.file_label_var)
        self.file_label.pack(side=tk.LEFT, padx=12, pady=(2, 0), fill=tk.X, expand=True, anchor="n")

        self.track_container = ttk.LabelFrame(main_column, text="Audio tracks")
        self.track_container.pack(fill=tk.X, expand=False, pady=(0, 8))
        self.track_container.columnconfigure(0, weight=1)

        self.track_canvas = tk.Canvas(self.track_container, highlightthickness=0, height=TRACK_LIST_EMPTY_HEIGHT)
        self.track_scrollbar = ttk.Scrollbar(
            self.track_container,
            orient=tk.VERTICAL,
            command=self.track_canvas.yview,
        )
        self.track_frame = ttk.Frame(self.track_canvas)
        self.track_frame.columnconfigure(0, weight=1)

        self.track_window = self.track_canvas.create_window(
            (0, 0),
            window=self.track_frame,
            anchor="nw",
        )

        def _sync_track_scrollregion(event=None):
            self.track_canvas.configure(scrollregion=self.track_canvas.bbox("all"))
            self.track_canvas.itemconfigure(
                self.track_window,
                width=max(1, self.track_canvas.winfo_width()),
            )

        self.track_frame.bind("<Configure>", _sync_track_scrollregion)

        self.track_canvas.bind(
            "<Configure>",
            lambda event: self.track_canvas.itemconfigure(
                self.track_window,
                width=event.width,
            ),
        )

        self.track_canvas.configure(yscrollcommand=self.track_scrollbar.set)

        self.track_canvas.grid(row=0, column=0, sticky="ew")
        self.track_scrollbar.grid(row=0, column=1, sticky="ns")
        self.track_scrollbar.grid_remove()

        self.preview_container = ttk.LabelFrame(main_column, text="Video preview")
        self.preview_container.pack(fill=tk.X, expand=False, pady=(0, 8))

        # The preview is intentionally 16:9-ish and narrower than the original
        # layout. Most target videos are 16:9, and keeping this frame fixed
        # prevents the window from becoming unnecessarily wide.
        self.preview_frame = tk.Frame(self.preview_container, bg="black", width=PREVIEW_WIDTH, height=PREVIEW_HEIGHT)
        # Do not fill horizontally here. PREVIEW_FRAME_WIDTH/HEIGHT above are
        # meant to be real preview-size knobs, so let the frame keep them.
        self.preview_frame.pack(fill=tk.NONE, expand=False, padx=4, pady=4, anchor=tk.CENTER)
        self.preview_frame.pack_propagate(False)

        self.preview_placeholder_var = tk.StringVar(
            value="Load a video, choose tracks, then click Preview."
        )
        self.preview_placeholder = tk.Label(
            self.preview_frame,
            textvariable=self.preview_placeholder_var,
            fg="white",
            bg="black",
            borderwidth=0,
            highlightthickness=0,
        )
        self.preview_placeholder.place(relx=0.5, rely=0.5, anchor="center")

        self.paused_frame_label = tk.Label(
            self.preview_frame,
            bg="black",
            borderwidth=0,
            highlightthickness=0,
        )
        self.paused_frame_label.place_forget()

        # Crop selection temporarily replaces the native FFplay child with a
        # normal Tk canvas containing a still frame. This keeps the existing
        # preview pipeline untouched while allowing safe mouse overlays.
        self.crop_selection_canvas = tk.Canvas(
            self.preview_frame,
            bg="black",
            borderwidth=0,
            highlightthickness=0,
            cursor="crosshair",
        )
        self.crop_selection_canvas.place_forget()
        self.crop_selection_canvas.bind("<ButtonPress-1>", self.on_crop_drag_start)
        self.crop_selection_canvas.bind("<B1-Motion>", self.on_crop_drag_motion)
        self.crop_selection_canvas.bind("<ButtonRelease-1>", self.on_crop_drag_end)

        self.preview_frame.bind("<Configure>", self.on_preview_frame_resize)

        timeline = ttk.Frame(main_column)
        timeline.pack(fill=tk.X, pady=(9, 6))

        self.time_left_var = tk.StringVar(value="0:00")
        self.time_right_var = tk.StringVar(value="0:00")

        # Keep the primary playback control directly beside the timeline.
        self.preview_button = ttk.Button(
            timeline,
            text="Play",
            command=self.toggle_preview,
            state=tk.DISABLED,
            width=9,
        )
        self.preview_button.pack(side=tk.LEFT, padx=(0, 4), ipadx=2)

        self.time_left_label = ttk.Label(timeline, textvariable=self.time_left_var, width=5)
        self.time_left_label.pack(side=tk.LEFT, padx=(0, 0))

        self.seek_var = tk.DoubleVar(value=0)

        # Use tk.Scale instead of ttk.Scale for the seekbar because Windows
        # ttk themes ignore sliderlength/sliderthickness. tk.Scale gives us
        # real control over the blue handle size.
        self.seekbar = tk.Scale(
            timeline,
            from_=0,
            to=100,
            orient=tk.HORIZONTAL,
            variable=self.seek_var,
            command=self.on_seek_drag,
            showvalue=False,
            sliderlength=14,
            width=16,
            borderwidth=0,
            highlightthickness=0,
            resolution=0.01,
        )
        self.seekbar.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(1, 8))

        # Visible trim indicators are overlaid on the seekbar so trim points
        # are obvious while scrubbing.
        self.seekbar.bind("<Configure>", lambda event: self.update_trim_markers())
        self.seekbar.bind("<Map>", lambda event: self.update_trim_markers())

        self.time_right_label = ttk.Label(timeline, textvariable=self.time_right_var, width=8)
        self.time_right_label.pack(side=tk.RIGHT)

        self.seekbar.bind("<ButtonPress-1>", self.on_seek_press)
        self.seekbar.bind("<B1-Motion>", self.on_seek_motion)
        self.seekbar.bind("<ButtonRelease-1>", self.on_seek_release)

        # Hidden legacy canvas placeholder. Earlier versions drew a trim range
        # line here, but it could get re-packed near the bottom of the window.
        # Markers are now drawn only as overlay widgets above the seekbar.
        self.trim_marker_layer = tk.Canvas(
            main_column,
            height=0,
            highlightthickness=0,
            borderwidth=0,
        )

        trim_controls = ttk.Frame(main_column)
        trim_controls.pack(fill=tk.X, pady=(0, 6))
        self.trim_controls = trim_controls

        self.trim_checkbox = ttk.Checkbutton(
            trim_controls,
            text="Trim video",
            variable=self.trim_enabled_var,
            command=self.on_trim_toggle,
        )
        self.trim_checkbox.pack(side=tk.LEFT)

        self.trim_buttons_frame = ttk.Frame(trim_controls)
        self.trim_buttons_frame.pack(
            side=tk.LEFT,
            padx=(10, 0),
            pady=(TRIM_BUTTON_VERTICAL_PADDING, TRIM_BUTTON_VERTICAL_PADDING),
        )

        self.trim_start_button = ttk.Button(
            self.trim_buttons_frame,
            text="Trim Start",
            command=self.set_trim_start,
        )
        self.trim_start_button.pack(side=tk.LEFT)

        self.trim_end_button = ttk.Button(
            self.trim_buttons_frame,
            text="Trim End",
            command=self.set_trim_end,
        )
        self.trim_end_button.pack(side=tk.LEFT, padx=(6, 0))

        self.clear_trim_button = ttk.Button(
            self.trim_buttons_frame,
            text="Clear Trim",
            command=self.clear_trim_points,
        )
        self.clear_trim_button.pack(side=tk.LEFT, padx=(6, 0))

        self.trim_info_var = tk.StringVar(value="")
        self.trim_info_label = ttk.Label(trim_controls, textvariable=self.trim_info_var)
        self.trim_info_label.pack(side=tk.LEFT, padx=(10, 0))

        self.reserve_trim_controls_height()
        self.set_trim_buttons_visible(False)
        self.trim_marker_layer.pack_forget()

        compression_controls = ttk.Frame(main_column)
        compression_controls.pack(fill=tk.X, pady=(0, 6))

        self.compress_checkbox = ttk.Checkbutton(
            compression_controls,
            text="Compress video",
            variable=self.compress_enabled_var,
            command=self.on_compression_toggle,
        )
        self.compress_checkbox.pack(side=tk.LEFT)

        self.compression_options_frame = ttk.Frame(compression_controls)
        self.compression_options_frame.pack(side=tk.LEFT, padx=(10, 0))

        ttk.Label(self.compression_options_frame, text="Target size:").pack(side=tk.LEFT)
        self.compression_target_entry = ttk.Entry(
            self.compression_options_frame,
            textvariable=self.compression_target_var,
            width=6,
        )
        self.compression_target_entry.pack(side=tk.LEFT, padx=(6, 4))
        ttk.Label(self.compression_options_frame, text="MB max (Windows/Discord)").pack(side=tk.LEFT)

        ttk.Label(self.compression_options_frame, text="Max res:").pack(side=tk.LEFT, padx=(12, 4))
        self.compression_resolution_combo = ttk.Combobox(
            self.compression_options_frame,
            textvariable=self.compression_resolution_var,
            values=list(COMPRESSION_RESOLUTION_PRESETS.keys()),
            width=7,
            state="readonly",
        )
        self.compression_resolution_combo.pack(side=tk.LEFT)
        self.compression_resolution_combo.bind("<<ComboboxSelected>>", self.on_compression_resolution_changed)

        self.og_res_clip_checkbox = ttk.Checkbutton(
            self.compression_options_frame,
            text="Keep OG res clip",
            variable=self.og_res_clip_var,
            command=self.on_og_res_clip_toggle,
        )
        self.og_res_clip_checkbox.pack(side=tk.LEFT, padx=(12, 0))

        self.compression_options_frame.pack_forget()

        # Crop and timestamp watermark are hidden behind Advanced Options.
        self.advanced_options_frame = ttk.Frame(main_column)
        self.advanced_options_frame.pack(fill=tk.X, expand=False)

        crop_controls = ttk.Frame(self.advanced_options_frame)
        crop_controls.pack(fill=tk.X, pady=(0, 6))

        self.crop_checkbox = ttk.Checkbutton(
            crop_controls,
            text="Crop video",
            variable=self.crop_enabled_var,
            command=self.on_crop_toggle,
        )
        self.crop_checkbox.pack(side=tk.LEFT)

        self.crop_options_frame = ttk.Frame(crop_controls)
        self.crop_options_frame.pack(side=tk.LEFT, padx=(10, 0))

        self.crop_set_button = ttk.Button(
            self.crop_options_frame,
            text="Set Crop",
            command=self.begin_crop_selection,
            state=tk.DISABLED,
        )
        self.crop_set_button.pack(side=tk.LEFT)

        self.crop_reset_button = ttk.Button(
            self.crop_options_frame,
            text="Reset Crop",
            command=self.reset_crop,
            state=tk.DISABLED,
        )
        self.crop_reset_button.pack(side=tk.LEFT, padx=(6, 0))

        self.crop_info_var = tk.StringVar(value="No crop selected")
        self.crop_info_label = ttk.Label(self.crop_options_frame, textvariable=self.crop_info_var)
        self.crop_info_label.pack(side=tk.LEFT, padx=(10, 0))

        self.crop_options_frame.pack_forget()

        watermark_controls = ttk.Frame(self.advanced_options_frame)
        watermark_controls.pack(fill=tk.X, pady=(0, 6))

        self.timestamp_watermark_checkbox = ttk.Checkbutton(
            watermark_controls,
            text="Timestamp watermark",
            variable=self.timestamp_watermark_enabled_var,
            command=self.on_timestamp_watermark_toggle,
        )
        self.timestamp_watermark_checkbox.pack(side=tk.LEFT)

        self.timestamp_watermark_options_frame = ttk.Frame(watermark_controls)
        self.timestamp_watermark_options_frame.pack(side=tk.LEFT, padx=(10, 0))

        ttk.Label(self.timestamp_watermark_options_frame, text="Timestamp:").pack(side=tk.LEFT)
        self.timestamp_watermark_text_entry = ttk.Entry(
            self.timestamp_watermark_options_frame,
            textvariable=self.timestamp_watermark_text_var,
            width=21,
        )
        self.timestamp_watermark_text_entry.pack(side=tk.LEFT, padx=(6, 10))

        ttk.Label(self.timestamp_watermark_options_frame, text="Fade out after:").pack(side=tk.LEFT)
        self.timestamp_watermark_duration_entry = ttk.Entry(
            self.timestamp_watermark_options_frame,
            textvariable=self.timestamp_watermark_duration_var,
            width=7,
        )
        self.timestamp_watermark_duration_entry.pack(side=tk.LEFT, padx=(6, 4))
        ttk.Label(self.timestamp_watermark_options_frame, text="ms").pack(side=tk.LEFT)

        self.timestamp_watermark_options_frame.pack_forget()

        # Hidden compatibility container. The visible Play/Pause control now
        # lives beside the timeline, and Export lives above the activity log.
        controls = ttk.Frame(main_column)

        # Hidden compatibility placeholder. Playback now uses the single visible
        # Play/Pause button above, but older internal code paths still reference
        # play_pause_button for state cleanup. Do not pack this widget.
        self.play_pause_button = ttk.Button(
            controls,
            text="Pause",
            command=self.toggle_play_pause,
            state=tk.DISABLED,
        )

        # Export cancellation is intentionally not exposed in the UI.
        # Keep a disabled placeholder attribute so existing export state code
        # can safely call .config(...) without special cases.
        self.stop_export_button = ttk.Button(
            controls,
            text="Cancel Export",
            command=self.cancel_export,
            state=tk.DISABLED,
        )

        self.status_var = tk.StringVar(value="Ready")
        self.status_label = ttk.Label(main_column, textvariable=self.status_var, anchor="w")
        self.status_label.pack(fill=tk.X)

        # Keep the primary export action at the true top-right of the window,
        # aligned with the file-load row instead of below it.
        # Give the export button no extra top inset while adding two pixels
        # beneath the label, so it is slightly taller without sitting lower.
        style = ttk.Style(self.root)
        style.configure("PrimaryExport.TButton", padding=(10, 0, 10, 4))
        self.export_button = ttk.Button(
            top,
            text="Export Merged Video",
            command=self.export_video_dialog,
            width=24,
            style="PrimaryExport.TButton",
        )
        self.export_button.pack(side=tk.RIGHT, padx=(LOG_PANEL_GAP, 0), pady=(0, 0), anchor="n")

        self.advanced_options_checkbox = ttk.Checkbutton(
            top,
            text="Advanced Options",
            variable=self.advanced_options_var,
            command=self.on_advanced_options_toggle,
        )
        self.advanced_options_checkbox.pack(side=tk.RIGHT, padx=(0, 8), anchor="n")

        # Launch Fuse Clips as a completely separate process. Keeping it
        # separate means none of its FFmpeg jobs, windows, or state can change
        # the existing ClipToolbox editor or an in-progress ClipToolbox task.
        # Because right-packed widgets are placed from right to left, packing
        # this after Advanced Options positions it immediately to its left.
        style.configure("FuseClips.TButton", padding=(2, 0, 2, 0))
        self.fuse_clips_button = ttk.Button(
            top,
            text="Fuse Clips",
            command=self.launch_fuse_clips,
            width=10,
            style="FuseClips.TButton",
        )
        # Hidden initially. update_advanced_options_visibility() shows it only
        # while Advanced Options is enabled.

        self.log_container = ttk.LabelFrame(side_column, text="Activity log")
        self.log_container.pack(fill=tk.BOTH, expand=True)
        self.log_container.columnconfigure(0, weight=1)
        self.log_container.rowconfigure(0, weight=1)

        self.log_text = tk.Text(
            self.log_container,
            height=12,
            wrap=tk.WORD,
            state=tk.DISABLED,
            borderwidth=0,
            highlightthickness=0,
        )
        self.log_scrollbar = ttk.Scrollbar(
            self.log_container,
            orient=tk.VERTICAL,
            command=self.log_text.yview,
        )
        self.log_text.configure(yscrollcommand=self.log_scrollbar.set)
        self.log_text.grid(row=0, column=0, sticky="nsew")
        self.log_scrollbar.grid(row=0, column=1, sticky="ns")

        # Keep the variable for error reporting, but do not show the old
        # drag/drop/open-with hint at the bottom of the app.
        self.dnd_hint_var = tk.StringVar(value="")
        self.dnd_hint_label = ttk.Label(main_column, textvariable=self.dnd_hint_var, anchor="w")

        self.root.protocol("WM_DELETE_WINDOW", self.on_close)
        self.update_advanced_options_visibility(log_change=False)
        self.refresh_playback_button_state()
        self.root.after(50, self.fit_window_to_content_height)

    def register_drop_target_widget(self, widget, recursive: bool = True):
        if not DND_AVAILABLE or widget is None:
            return

        try:
            widget.drop_target_register(DND_FILES)
            widget.dnd_bind("<<Drop>>", self.drop_video)
        except Exception:
            # Some ttk/internal widgets cannot be registered. Registering every
            # normal frame/label/button we can is enough to make dropping onto
            # the app replace the currently loaded video.
            pass

        if recursive:
            try:
                for child in widget.winfo_children():
                    self.register_drop_target_widget(child, recursive=True)
            except Exception:
                pass

    def enable_drag_and_drop(self):
        if not DND_AVAILABLE:
            return

        try:
            self.register_drop_target_widget(self.root, recursive=True)
        except Exception as exc:
            self.dnd_hint_var.set(f"Drag and drop failed to initialize: {exc}")

    # ========================================================
    # Startup checks
    # ========================================================

    def startup_checks(self):
        missing = []

        if not FFMPEG:
            missing.append("ffmpeg")
        if not FFPROBE:
            missing.append("ffprobe")
        if not FFPLAY:
            missing.append("ffplay")

        if missing:
            self.set_status("Missing required FFmpeg tools.")
            self.log("Missing required FFmpeg tools: " + ", ".join(missing))
            messagebox.showwarning(
                "FFmpeg tools missing",
                "The app could not find these tools:\n\n"
                + "\n".join(f"- {tool}" for tool in missing)
                + "\n\nExpected folder:\n"
                + str(FFMPEG_BIN_DIR)
                + "\n\nRequired files:\n"
                + str(FFMPEG_BIN_DIR / exe_name("ffmpeg"))
                + "\n"
                + str(FFMPEG_BIN_DIR / exe_name("ffprobe"))
                + "\n"
                + str(FFMPEG_BIN_DIR / exe_name("ffplay")),
            )
        else:
            version_text = f"Ready ({APP_VERSION})." if APP_VERSION else "Ready."
            self.set_status(f"{version_text} FFmpeg folder: {FFMPEG_BIN_DIR}")
            self.log(f"{version_text} FFmpeg folder: {FFMPEG_BIN_DIR}")

    # ========================================================
    # Loading files
    # ========================================================

    def load_video_dialog(self):
        path = filedialog.askopenfilename(
            title="Select video file",
            filetypes=[
                ("Video files", "*.mp4 *.mov *.mkv *.avi *.webm *.m4v"),
                ("All files", "*.*"),
            ],
        )

        if path:
            self.load_video(path)

    def drop_video(self, event):
        try:
            paths = list(self.root.tk.splitlist(event.data))
        except Exception:
            paths = [str(event.data).strip("{}")]

        for raw_path in paths:
            candidate = str(raw_path).strip().strip("{}")
            if not candidate:
                continue

            try:
                candidate_path = Path(candidate).resolve()
            except Exception:
                candidate_path = Path(candidate)

            if candidate_path.exists() and candidate_path.is_file():
                # Dropping a new file should always replace the current video.
                self.load_video(str(candidate_path))
                return

        fallback_path = str(event.data).strip().strip("{}")
        if fallback_path:
            self.load_video(fallback_path)

    def load_video(self, path: str):
        if not FFPROBE:
            messagebox.showerror("Missing ffprobe", "ffprobe was not found.")
            return

        path_obj = Path(path).resolve()

        if not path_obj.exists():
            messagebox.showerror("File not found", str(path_obj))
            return

        self.cancel_crop_selection(resume_preview=False)
        self.stop_preview()
        self.cleanup_preview_temp_file()

        self.video_path = str(path_obj)
        self.reset_crop(silent=True, refresh_preview=False)
        self.populate_timestamp_watermark_from_file_creation_time(path_obj)
        self.refresh_crop_control_state()
        self.preview_end_frame_bytes = None
        self.preview_end_frame_key = None
        self.preview_end_frame_prefetching = False
        self.preview_end_frame_displayed = False
        self.file_label_var.set(path_obj.name)
        self.clear_tracks()
        self.set_seek_range(0)
        self.clear_trim_points(silent=True)
        self.preview_placeholder_var.set("Preparing file...")
        self.preview_placeholder.place(relx=0.5, rely=0.5, anchor="center")
        self.play_pause_button.config(state=tk.DISABLED, text="Pause")
        self.refresh_playback_button_state()
        self.set_status("Reading audio streams...")
        self.log(f"Loaded video: {path_obj.name}")
        self.log("Reading audio streams and duration...")

        def worker():
            streams = self.get_audio_streams(str(path_obj))
            duration = self.get_media_duration(str(path_obj))
            self.ui(self.after_probe, streams, duration)

        threading.Thread(target=worker, daemon=True).start()

    def after_probe(self, streams: list[dict], duration: float | None):
        self.audio_metadata = streams
        self.total_duration_seconds = duration
        self.prefetch_preview_end_frame()
        self.set_seek_range(duration)
        self.update_trim_controls()

        self.clear_tracks()

        if not streams:
            self.set_status("No audio tracks found.")
            self.preview_placeholder_var.set("No audio tracks found.")
            messagebox.showinfo(
                "No audio tracks",
                "No audio streams were found in this file.",
            )
            self.refresh_playback_button_state()
            return

        for row_number, info in enumerate(streams):
            self.add_track_row(row_number, info)

        self.update_track_area_height(len(streams))

        duration_text = self.format_seconds(duration) if duration else "unknown duration"
        self.preview_placeholder_var.set("Starting preview...")
        self.preview_placeholder.place(relx=0.5, rely=0.5, anchor="center")
        self.set_status(f"Loaded {len(streams)} audio track(s), {duration_text}. Starting preview...")
        self.log(f"Found {len(streams)} audio track(s). Duration: {duration_text}.")

        for info in streams:
            self.log(f"Audio stream available: {info['label']}")

        if self.auto_preview_after_load:
            self.root.after(300, self.start_preview)

    def clear_tracks(self):
        self.track_controls.clear()

        for widget in self.track_frame.winfo_children():
            widget.destroy()

        self.update_track_area_height(0)

    def update_track_area_height(self, track_count: int):
        # Keep the audio-track box only as tall as its real row contents.
        # This avoids the dead empty space that appears when row labels/sliders
        # request less height than the old fixed row-height estimate.
        track_count = max(0, int(track_count or 0))

        try:
            self.root.update_idletasks()
        except Exception:
            pass

        if track_count <= 0:
            canvas_height = TRACK_LIST_EMPTY_HEIGHT
        else:
            bbox = self.track_canvas.bbox("all")
            if bbox:
                content_height = max(1, int(bbox[3] - bbox[1]))
            else:
                content_height = max(1, int(self.track_frame.winfo_reqheight()))

            visible_rows = min(track_count, TRACK_LIST_MAX_VISIBLE_ROWS)
            if track_count > TRACK_LIST_MAX_VISIBLE_ROWS:
                row_height = max(1, int(round(content_height / max(1, track_count))))
                visible_content_height = row_height * visible_rows
            else:
                visible_content_height = content_height

            canvas_height = max(28, visible_content_height + TRACK_LIST_EXTRA_VERTICAL_PADDING)

        self.track_canvas.configure(height=canvas_height)
        try:
            self.track_container.grid_propagate(True)
        except Exception:
            pass

        if track_count > TRACK_LIST_MAX_VISIBLE_ROWS:
            if not self.track_scrollbar.winfo_ismapped():
                self.track_scrollbar.grid()
        else:
            if self.track_scrollbar.winfo_ismapped():
                self.track_scrollbar.grid_remove()

        try:
            self.track_canvas.itemconfigure(
                self.track_window,
                width=max(1, self.track_canvas.winfo_width()),
            )
        except Exception:
            pass

        if AUTO_FIT_WINDOW_HEIGHT_TO_CONTENT:
            self.root.after(0, self.fit_window_to_content_height)
        else:
            target_height = WINDOW_AUTO_HEIGHT_BASE + canvas_height
            current_width = max(self.root.winfo_width(), MIN_WINDOW_WIDTH)
            self.root.geometry(f"{current_width}x{target_height}")

    def add_track_row(self, row_number: int, info: dict):
        row = ttk.Frame(self.track_frame, padding=(8, 2))
        row.grid(row=row_number, column=0, sticky="ew")
        row.columnconfigure(0, weight=0)
        row.columnconfigure(1, weight=1, minsize=AUDIO_SLIDER_MIN_WIDTH)
        row.columnconfigure(2, weight=0)

        var = tk.BooleanVar(value=True)
        var.trace_add("write", lambda *args, row=row_number: self.on_track_mix_changed(row))

        display_label = self.compact_track_label(info["label"])
        checkbox = ttk.Checkbutton(row, text=display_label, variable=var)
        checkbox.grid(row=0, column=0, sticky="w", padx=(0, 8))

        volume_label_var = tk.StringVar(value="100%")

        slider = tk.Scale(
            row,
            from_=0.0,
            to=2.0,
            orient=tk.HORIZONTAL,
            length=AUDIO_SLIDER_PIXEL_LENGTH,
            showvalue=False,
            sliderlength=AUDIO_SLIDER_HANDLE_LENGTH,
            width=16,
            borderwidth=0,
            highlightthickness=0,
            resolution=0.01,
        )
        slider.set(1.0)

        def on_volume_change(value, label_var=volume_label_var):
            # Keep dragging lightweight. Updating FFmpeg/live preview on every
            # tiny Scale movement can make Tk feel sluggish or freeze briefly.
            # The real mix change is committed on mouse/key release below.
            try:
                percentage = int(float(value) * 100)
                label_var.set(f"{percentage}%")
            except Exception:
                label_var.set("100%")

        def commit_volume_change(event=None, label_var=volume_label_var, row=row_number):
            try:
                percentage = int(float(slider.get()) * 100)
                label_var.set(f"{percentage}%")
            except Exception:
                percentage = 100
                label_var.set("100%")

            live_update_sent = self.on_track_mix_changed(row)

            try:
                delay_ms = AUDIO_VOLUME_LIVE_LOG_DELAY_MS if live_update_sent else 0
                self.schedule_volume_log(info["index"], info["label"], percentage, delay_ms=delay_ms)
            except Exception:
                pass

        slider.config(command=on_volume_change)
        slider.bind("<ButtonRelease-1>", commit_volume_change)
        slider.bind("<KeyRelease>", commit_volume_change)
        slider.grid(row=0, column=1, sticky="ew", padx=(4, 8))

        volume_label = ttk.Label(row, textvariable=volume_label_var, width=6)
        volume_label.grid(row=0, column=2, sticky="e")

        self.track_controls.append((info["index"], var, slider))

        # Newly-created track rows should also accept dropped replacement videos.
        self.register_drop_target_widget(row, recursive=True)

    # ========================================================
    # ffprobe
    # ========================================================

    def get_audio_streams(self, filepath: str) -> list[dict]:
        cmd = [
            FFPROBE,
            "-v",
            "error",
            "-select_streams",
            "a",
            "-show_entries",
            "stream=index,codec_name,channels:stream_tags=language,title,handler_name",
            "-of",
            "json",
            filepath,
        ]

        try:
            result = subprocess.run(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                check=True,
                creationflags=CREATE_NO_WINDOW,
            )

            data = json.loads(result.stdout)

        except Exception as exc:
            self.ui(
                messagebox.showerror,
                "FFprobe Error",
                f"ffprobe failed:\n\n{exc}",
            )
            return []

        streams = data.get("streams", [])
        output = []

        for display_index, stream in enumerate(streams):
            tags = stream.get("tags", {}) or {}

            stream_index = stream.get("index")
            codec = stream.get("codec_name", "unknown")
            channels = stream.get("channels")

            language = tags.get("language")
            title = tags.get("title")
            handler = tags.get("handler_name")

            details = []

            if language:
                details.append(language)

            if title:
                details.append(title)
            elif handler:
                details.append(handler)

            if codec:
                details.append(codec.upper())

            if channels:
                details.append(f"{channels} ch")

            if details:
                label = f"Track {display_index + 1} - " + " / ".join(details)
            else:
                label = f"Track {display_index + 1}"

            if stream_index is not None:
                output.append(
                    {
                        "index": stream_index,
                        "label": label,
                    }
                )

        return output

    def get_media_duration(self, filepath: str) -> float | None:
        cmd = [
            FFPROBE,
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "default=noprint_wrappers=1:nokey=1",
            filepath,
        ]

        try:
            result = subprocess.run(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                check=True,
                creationflags=CREATE_NO_WINDOW,
            )

            return float(result.stdout.strip())

        except Exception:
            return None

    # ========================================================
    # Seekbar
    # ========================================================

    def set_seek_range(self, duration: float | None):
        duration = duration or 0

        self.seekbar.configure(to=max(duration, 1))
        self.time_right_var.set(self.format_seconds(duration))
        self.time_left_var.set("0:00")
        self.seek_var.set(0)
        self.update_trim_markers()

    def set_seek_position(self, seconds: float):
        seconds = max(0, float(seconds))

        duration = self.total_duration_seconds or 0
        if duration:
            seconds = min(seconds, duration)

        if not self.user_is_seeking:
            self.seek_var.set(seconds)

        self.time_left_var.set(self.format_seconds(seconds))

    def seek_seconds_from_seekbar_event(self, event=None) -> float | None:
        """Return the timeline second represented by a click/drag on the seekbar."""
        if event is None or not hasattr(self, "seekbar"):
            return None

        duration = self.total_duration_seconds or 0
        if duration <= 0:
            return 0.0

        try:
            width = max(1, int(self.seekbar.winfo_width()))
            x = int(event.x)
        except Exception:
            return None

        # Match the same small inset used by the trim marker positioning so a
        # click near the visible start/end of the trough maps naturally.
        usable_left = 8
        usable_width = max(1, width - 16)
        ratio = (x - usable_left) / usable_width
        ratio = max(0.0, min(1.0, ratio))
        return max(0.0, min(duration, ratio * duration))

    def set_seek_position_from_event(self, event=None) -> float | None:
        seconds = self.seek_seconds_from_seekbar_event(event)
        if seconds is None:
            return None

        self.seek_var.set(seconds)
        self.time_left_var.set(self.format_seconds(seconds))

        if self.preview_paused or self.paused_seek_without_process:
            self.schedule_scrub_frame(seconds)

        return seconds

    def on_seek_press(self, event=None):
        self.user_is_seeking = True
        self.set_seek_position_from_event(event)

        if self.preview_paused or self.paused_seek_without_process:
            self.preview_should_resume_paused = True
            if self.preview_paused and self.preview_process is not None and self.preview_hwnd:
                hide_native_window(self.preview_hwnd)
            self.paused_seek_without_process = True

    def on_seek_motion(self, event=None):
        if self.user_is_seeking:
            self.set_seek_position_from_event(event)

    def on_seek_drag(self, value):
        if self.user_is_seeking:
            try:
                seconds = float(value)
                self.time_left_var.set(self.format_seconds(seconds))

                if self.preview_paused or self.paused_seek_without_process:
                    self.schedule_scrub_frame(seconds)
            except Exception:
                pass

    def on_seek_release(self, event=None):
        self.user_is_seeking = False

        clicked_seconds = self.seek_seconds_from_seekbar_event(event)
        if clicked_seconds is not None:
            target_seconds = clicked_seconds
            self.seek_var.set(target_seconds)
        else:
            try:
                target_seconds = float(self.seek_var.get())
            except Exception:
                target_seconds = 0.0

        self.set_seek_position(target_seconds)
        self.update_trim_markers()

        if self.preview_process is not None or self.preview_generation_process is not None:
            if self.preview_paused:
                self.pause_preview_at_seek_position(target_seconds)
            else:
                self.preview_should_resume_paused = False
                self.restart_preview_at(target_seconds)
        elif self.paused_seek_without_process or self.preview_paused:
            # Already paused with no FFplay process running. Keep the app paused
            # at the dropped position and make sure the frame shown matches it.
            self.paused_seek_without_process = True
            self.preview_paused = True
            self.preview_should_resume_paused = True
            self.preview_start_position = max(0.0, float(target_seconds))
            self.preview_button.config(text="Play", state=tk.NORMAL)
            self.play_pause_button.config(text="Play", state=tk.NORMAL)
            self.set_status(f"Preview paused at {self.format_seconds(target_seconds)}. Click Play to resume.")
            self.request_scrub_frame(target_seconds)

    def schedule_scrub_frame(self, seconds: float):
        """
        Show frame previews while dragging in paused mode.

        FFmpeg frame extraction is not fast enough to request every single
        video frame, so this throttles requests while still feeling like media
        player scrubbing.
        """
        if not self.video_path or not FFMPEG or not PIL_AVAILABLE:
            return

        duration = self.total_duration_seconds or 0
        if duration:
            seconds = min(max(0.0, float(seconds)), duration)
        else:
            seconds = max(0.0, float(seconds))

        # Avoid requesting almost-identical frames repeatedly.
        if (
            self.last_scrub_frame_seconds is not None
            and abs(seconds - self.last_scrub_frame_seconds) < 0.08
        ):
            return

        self.last_scrub_frame_seconds = seconds

        if self.scrub_frame_after_id is not None:
            try:
                self.root.after_cancel(self.scrub_frame_after_id)
            except Exception:
                pass

        self.scrub_frame_after_id = self.root.after(
            90,
            lambda s=seconds: self.request_scrub_frame(s),
        )

    def request_scrub_frame(self, seconds: float):
        self.scrub_frame_after_id = None
        self.scrub_frame_request_id += 1
        request_id = self.scrub_frame_request_id

        self.paused_seek_without_process = True
        self.preview_paused = True
        self.preview_should_resume_paused = True

        self.generate_paused_frame_at(seconds, request_id=request_id, quiet=True)


    # ========================================================
    # Trim controls
    # ========================================================

    def reserve_trim_controls_height(self):
        """Reserve enough height for Trim buttons before they are shown."""
        try:
            self.root.update_idletasks()
            checkbox_height = int(self.trim_checkbox.winfo_reqheight())
            button_height = int(self.trim_buttons_frame.winfo_reqheight())
            reserved_height = max(
                checkbox_height,
                button_height + (TRIM_BUTTON_VERTICAL_PADDING * 2),
            )
            self.trim_controls.configure(height=max(1, reserved_height))
            self.trim_controls.pack_propagate(False)
        except Exception:
            pass

    def set_trim_buttons_visible(self, visible: bool):
        """Show/hide Trim buttons without changing the reserved row height."""
        try:
            if visible:
                if not self.trim_start_button.winfo_ismapped():
                    self.trim_start_button.pack(side=tk.LEFT)
                if not self.trim_end_button.winfo_ismapped():
                    self.trim_end_button.pack(side=tk.LEFT, padx=(6, 0))
                if not self.clear_trim_button.winfo_ismapped():
                    self.clear_trim_button.pack(side=tk.LEFT, padx=(6, 0))
            else:
                self.trim_start_button.pack_forget()
                self.trim_end_button.pack_forget()
                self.clear_trim_button.pack_forget()
        except Exception:
            pass

    def on_advanced_options_toggle(self):
        self.update_advanced_options_visibility(log_change=True)

    def update_advanced_options_visibility(self, log_change: bool = False):
        if not hasattr(self, "advanced_options_frame"):
            return

        if self.advanced_options_var.get():
            if not self.advanced_options_frame.winfo_ismapped():
                pack_args = {"fill": tk.X, "expand": False}
                if hasattr(self, "status_label"):
                    pack_args["before"] = self.status_label
                self.advanced_options_frame.pack(**pack_args)
            # Since both controls use pack(side=RIGHT), packing the launcher
            # after the checkbox places it immediately to the checkbox's left.
            if hasattr(self, "fuse_clips_button") and not self.fuse_clips_button.winfo_ismapped():
                self.fuse_clips_button.pack(side=tk.RIGHT, padx=(0, 4), anchor="n")

            if log_change:
                self.log("Advanced options shown.")
        else:
            if self.crop_selection_active:
                self.cancel_crop_selection(resume_preview=True)
            self.advanced_options_frame.pack_forget()

            if hasattr(self, "fuse_clips_button"):
                self.fuse_clips_button.pack_forget()

            if log_change:
                self.log("Advanced options hidden.")

        self.root.after(0, self.fit_window_to_content_height)

    def on_trim_toggle(self):
        self.update_trim_controls()
        self.log("Trim controls enabled." if self.trim_enabled_var.get() else "Trim controls disabled.")

    def update_trim_controls(self):
        if not hasattr(self, "trim_buttons_frame"):
            return

        if self.trim_enabled_var.get():
            self.set_trim_buttons_visible(True)
        else:
            self.set_trim_buttons_visible(False)

        self.trim_marker_layer.pack_forget()

        self.update_trim_info()
        self.update_trim_markers()
        self.root.after(50, self.update_trim_markers)
        self.root.after(0, self.fit_window_to_content_height)

    def on_compression_toggle(self):
        if not hasattr(self, "compression_options_frame"):
            return

        if self.compress_enabled_var.get():
            self.compression_options_frame.pack(side=tk.LEFT, padx=(10, 0))
            self.log(
                f"Compression enabled. Target size: {self.compression_target_var.get().strip() or f'{DEFAULT_COMPRESSION_TARGET_MB:g}'} MB "
                f"(Windows/Explorer/Discord), max resolution {self.get_compression_resolution_label()}."
            )
        else:
            self.compression_options_frame.pack_forget()
            self.log("Compression disabled.")

        self.root.after(0, self.fit_window_to_content_height)

    def on_compression_resolution_changed(self, event=None):
        if self.compress_enabled_var.get():
            self.log(f"Compression max resolution set to {self.get_compression_resolution_label()}.")

    def on_og_res_clip_toggle(self):
        if self.og_res_clip_var.get():
            self.log(
                "OG res clip enabled. ClipToolbox will save a full-resolution YouTube copy first, "
                "then create and select the compressed Discord copy."
            )
        else:
            self.log("OG res clip disabled.")

    def on_crop_toggle(self):
        if self.crop_enabled_var.get():
            self.crop_options_frame.pack(side=tk.LEFT, padx=(10, 0))
            self.log("Video crop enabled for preview/export.")
        else:
            if self.crop_selection_active:
                self.cancel_crop_selection(resume_preview=True)
            self.crop_options_frame.pack_forget()
            self.log("Video crop disabled.")

        self.refresh_crop_control_state()
        if self.crop_rect is not None:
            self.refresh_preview_after_crop_change()
        self.root.after(0, self.fit_window_to_content_height)

    def refresh_crop_control_state(self):
        if hasattr(self, "crop_info_var"):
            if self.crop_rect is None:
                self.crop_info_var.set("No crop selected")
            else:
                x, y, width, height = self.crop_rect
                self.crop_info_var.set(f"Crop: {width} x {height} at {x},{y}")

        if hasattr(self, "crop_set_button"):
            self.crop_set_button.config(
                state=(
                    tk.DISABLED
                    if self.is_exporting or self.crop_selection_active or not self.video_path
                    else tk.NORMAL
                )
            )
        if hasattr(self, "crop_reset_button"):
            self.crop_reset_button.config(
                state=tk.DISABLED if self.is_exporting or self.crop_rect is None else tk.NORMAL
            )

    def get_active_crop_rect(self, require_selection: bool = False) -> tuple[int, int, int, int] | None:
        if not self.crop_enabled_var.get():
            return None
        if self.crop_rect is None and require_selection:
            raise ValueError("Crop video is enabled, but no crop area has been selected. Click Set Crop first.")
        return self.crop_rect

    @staticmethod
    def build_crop_filter(crop_rect: tuple[int, int, int, int]) -> str:
        x, y, width, height = crop_rect
        return f"crop={width}:{height}:{x}:{y}"

    def refresh_preview_after_crop_change(self):
        if not self.video_path or self.is_exporting:
            return

        self.preview_end_frame_displayed = False

        if self.preview_paused or self.paused_seek_without_process:
            self.preview_refresh_pending = True
            self.refresh_preview_from_current_settings()
        else:
            self.invalidate_preview()

    def reset_crop(self, silent: bool = False, refresh_preview: bool = True):
        if self.crop_selection_active:
            self.cancel_crop_selection(resume_preview=False)

        had_crop = self.crop_rect is not None
        self.crop_rect = None
        self.refresh_crop_control_state()

        if refresh_preview and self.crop_enabled_var.get() and had_crop:
            self.refresh_preview_after_crop_change()

        if not silent:
            self.set_status("Crop reset to full frame.")
            self.log("Crop reset to full frame.")

    def begin_crop_selection(self):
        if not self.video_path:
            messagebox.showwarning("No video loaded", "Please load a video file first.")
            return
        if not FFMPEG or not PIL_AVAILABLE:
            messagebox.showerror(
                "Crop unavailable",
                "Crop selection requires FFmpeg and Pillow, which could not be loaded.",
            )
            return
        if self.is_exporting or self.crop_selection_active:
            return

        target_seconds = self.current_preview_position()
        self.crop_selection_seconds = target_seconds
        self.crop_selection_was_playing = bool(
            self.preview_process is not None
            and self.preview_process.poll() is None
            and not self.preview_paused
        )
        self.crop_selection_was_paused = bool(
            self.preview_paused or self.paused_seek_without_process
        )
        self.crop_selection_active = True
        self.crop_drag_start = None
        self.crop_drag_current = None

        self.preview_session_id += 1
        selection_session_id = self.preview_session_id
        self.preview_stop_requested = True
        self.preview_should_resume_paused = True
        self.paused_seek_without_process = True
        self.preview_paused = True
        self.keep_paused_frame_until_first_frame = False
        self.preview_ended_at_eof = False

        self.kill_preview_pipeline()
        self.hide_paused_frame()
        self.set_seek_position(target_seconds)
        self.preview_start_position = target_seconds
        self.preview_button.config(text="Play", state=tk.DISABLED)
        self.play_pause_button.config(text="Play", state=tk.DISABLED)
        self.preview_placeholder_var.set("Loading frame for crop selection...")
        self.preview_placeholder.place(relx=0.5, rely=0.5, anchor="center")
        self.set_busy(False)
        self.set_status("Loading frame for crop selection...")

        self.request_crop_selection_frame(target_seconds, selection_session_id)

    def request_crop_selection_frame(self, seconds: float, selection_session_id: int):
        self.stop_crop_selection_process()

        seconds = max(0.0, float(seconds))
        duration = self.total_duration_seconds or 0
        if duration:
            seconds = min(seconds, max(0.0, duration - 0.05))

        frame_path = tempfile.NamedTemporaryFile(delete=False, suffix=".jpg").name

        def worker():
            image_bytes = b""
            try:
                cmd = [
                    FFMPEG,
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-ss",
                    f"{seconds:.3f}",
                    "-i",
                    self.video_path,
                    "-map",
                    "0:v:0",
                    "-frames:v",
                    "1",
                    "-an",
                    "-sn",
                    "-dn",
                    "-q:v",
                    "2",
                    "-y",
                    frame_path,
                ]
                process = subprocess.Popen(
                    cmd,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    creationflags=CREATE_NO_WINDOW,
                )
                self.crop_selection_process = process
                try:
                    return_code = process.wait(timeout=8)
                except subprocess.TimeoutExpired:
                    try:
                        process.kill()
                    except Exception:
                        pass
                    return_code = -1

                if return_code == 0 and Path(frame_path).exists():
                    image_bytes = Path(frame_path).read_bytes()
            except Exception:
                image_bytes = b""
            finally:
                self.crop_selection_process = None
                try:
                    Path(frame_path).unlink(missing_ok=True)
                except Exception:
                    pass

            if (
                image_bytes
                and self.crop_selection_active
                and selection_session_id == self.preview_session_id
            ):
                self.ui(self.show_crop_selection_frame, image_bytes, selection_session_id)
            elif self.crop_selection_active and selection_session_id == self.preview_session_id:
                self.ui(self.crop_selection_failed)

        threading.Thread(target=worker, daemon=True).start()

    def crop_selection_failed(self):
        messagebox.showerror("Crop selection failed", "The app could not extract a frame for crop selection.")
        self.cancel_crop_selection(resume_preview=True)

    def show_crop_selection_frame(self, image_bytes: bytes, selection_session_id: int):
        if not self.crop_selection_active or selection_session_id != self.preview_session_id:
            return

        try:
            image = Image.open(BytesIO(image_bytes)).convert("RGB")
            source_width, source_height = image.size
            frame_width = max(1, self.preview_frame.winfo_width())
            frame_height = max(1, self.preview_frame.winfo_height())
            image.thumbnail((frame_width, frame_height), Image.LANCZOS)
            display_width, display_height = image.size
            left = max(0, (frame_width - display_width) // 2)
            top = max(0, (frame_height - display_height) // 2)

            self.crop_selection_photo = ImageTk.PhotoImage(image)
            self.crop_selection_source_size = (source_width, source_height)
            self.crop_selection_display_bounds = (
                left,
                top,
                left + display_width,
                top + display_height,
            )

            canvas = self.crop_selection_canvas
            canvas.delete("all")
            canvas.create_image(
                left,
                top,
                image=self.crop_selection_photo,
                anchor="nw",
                tags="crop_frame",
            )
            canvas.place(x=0, y=0, relwidth=1, relheight=1)
            canvas.tk.call("raise", canvas._w)
            self.preview_placeholder.place_forget()
            self.redraw_crop_selection_overlay()
            self.set_status("Drag over the video to choose the crop area.")
        except Exception as exc:
            self.log(f"Crop selection frame failed: {exc}")
            self.crop_selection_failed()

    def crop_canvas_point(self, x: int, y: int) -> tuple[int, int] | None:
        bounds = self.crop_selection_display_bounds
        if bounds is None:
            return None
        left, top, right, bottom = bounds
        return (
            max(left, min(right, int(x))),
            max(top, min(bottom, int(y))),
        )

    def on_crop_drag_start(self, event):
        if not self.crop_selection_active:
            return
        point = self.crop_canvas_point(event.x, event.y)
        if point is None:
            return
        self.crop_drag_start = point
        self.crop_drag_current = point
        self.redraw_crop_selection_overlay()

    def on_crop_drag_motion(self, event):
        if not self.crop_selection_active or self.crop_drag_start is None:
            return
        point = self.crop_canvas_point(event.x, event.y)
        if point is None:
            return
        self.crop_drag_current = point
        self.redraw_crop_selection_overlay()

    def on_crop_drag_end(self, event):
        if not self.crop_selection_active or self.crop_drag_start is None:
            return
        point = self.crop_canvas_point(event.x, event.y)
        if point is None:
            return
        self.crop_drag_current = point

        x0, y0 = self.crop_drag_start
        x1, y1 = self.crop_drag_current
        if abs(x1 - x0) < 4 or abs(y1 - y0) < 4:
            self.set_status("Crop area is too small. Drag a larger rectangle.")
            return

        crop_rect = self.crop_rect_from_display_points((x0, y0), (x1, y1))
        if crop_rect is None:
            self.set_status("Crop area is too small. Drag a larger rectangle.")
            return

        self.crop_rect = crop_rect
        self.refresh_crop_control_state()
        x, y, width, height = crop_rect
        self.log(f"Crop selected: {width} x {height} at {x},{y}.")
        self.finish_crop_selection(apply_crop=True)

    def crop_rect_from_display_points(
        self,
        start: tuple[int, int],
        end: tuple[int, int],
    ) -> tuple[int, int, int, int] | None:
        bounds = self.crop_selection_display_bounds
        source_size = self.crop_selection_source_size
        if bounds is None or source_size is None:
            return None

        left, top, right, bottom = bounds
        source_width, source_height = source_size
        display_width = max(1, right - left)
        display_height = max(1, bottom - top)

        x0, x1 = sorted((start[0], end[0]))
        y0, y1 = sorted((start[1], end[1]))

        source_x0 = int(round((x0 - left) * source_width / display_width))
        source_y0 = int(round((y0 - top) * source_height / display_height))
        source_x1 = int(round((x1 - left) * source_width / display_width))
        source_y1 = int(round((y1 - top) * source_height / display_height))

        source_x0 = max(0, min(max(0, source_width - 2), source_x0))
        source_y0 = max(0, min(max(0, source_height - 2), source_y0))
        source_x1 = max(source_x0 + 2, min(source_width, source_x1))
        source_y1 = max(source_y0 + 2, min(source_height, source_y1))

        # yuv420p/H.264/H.265 encoders are safest with even crop geometry.
        source_x0 -= source_x0 % 2
        source_y0 -= source_y0 % 2
        width = source_x1 - source_x0
        height = source_y1 - source_y0
        width -= width % 2
        height -= height % 2

        width = min(width, source_width - source_x0)
        height = min(height, source_height - source_y0)
        width -= width % 2
        height -= height % 2

        if width < 2 or height < 2:
            return None
        return source_x0, source_y0, width, height

    def redraw_crop_selection_overlay(self):
        if not self.crop_selection_active:
            return
        canvas = self.crop_selection_canvas
        canvas.delete("crop_overlay")
        bounds = self.crop_selection_display_bounds
        if bounds is None:
            return

        left, top, right, bottom = bounds
        selection = None
        if self.crop_drag_start is not None and self.crop_drag_current is not None:
            x0, x1 = sorted((self.crop_drag_start[0], self.crop_drag_current[0]))
            y0, y1 = sorted((self.crop_drag_start[1], self.crop_drag_current[1]))
            selection = (x0, y0, x1, y1)
        elif self.crop_rect is not None and self.crop_selection_source_size is not None:
            source_width, source_height = self.crop_selection_source_size
            crop_x, crop_y, crop_width, crop_height = self.crop_rect
            display_width = right - left
            display_height = bottom - top
            x0 = left + int(round(crop_x * display_width / max(1, source_width)))
            y0 = top + int(round(crop_y * display_height / max(1, source_height)))
            x1 = left + int(round((crop_x + crop_width) * display_width / max(1, source_width)))
            y1 = top + int(round((crop_y + crop_height) * display_height / max(1, source_height)))
            selection = (x0, y0, x1, y1)

        if selection is None:
            return

        x0, y0, x1, y1 = selection
        shade_options = {
            "fill": "black",
            "stipple": "gray50",
            "width": 0,
            "tags": "crop_overlay",
        }
        canvas.create_rectangle(left, top, right, y0, **shade_options)
        canvas.create_rectangle(left, y1, right, bottom, **shade_options)
        canvas.create_rectangle(left, y0, x0, y1, **shade_options)
        canvas.create_rectangle(x1, y0, right, y1, **shade_options)
        canvas.create_rectangle(
            x0,
            y0,
            x1,
            y1,
            outline="#00ffc8",
            width=2,
            tags="crop_overlay",
        )

    def finish_crop_selection(self, apply_crop: bool):
        was_playing = self.crop_selection_was_playing
        target_seconds = self.crop_selection_seconds
        self.hide_crop_selection_overlay()

        if not apply_crop:
            self.set_status("Crop selection cancelled.")

        self.preview_stop_requested = False
        self.set_seek_position(target_seconds)

        if was_playing:
            self.paused_seek_without_process = False
            self.preview_paused = False
            self.preview_should_resume_paused = False
            self.set_busy(False)
            self.preview_button.config(text="Loading...", state=tk.DISABLED)
            self.root.after(100, lambda: self.restart_preview_at(target_seconds, show_placeholder=False))
        else:
            self.paused_seek_without_process = True
            self.preview_paused = True
            self.preview_should_resume_paused = True
            self.preview_start_position = target_seconds
            self.set_busy(False)
            self.preview_button.config(text="Play", state=tk.NORMAL)
            self.play_pause_button.config(text="Play", state=tk.NORMAL)
            self.preview_placeholder_var.set("Loading paused frame...")
            self.preview_placeholder.place(relx=0.5, rely=0.5, anchor="center")
            self.generate_paused_frame_at(target_seconds)

        if apply_crop:
            self.set_status("Crop applied to preview and export.")

    def cancel_crop_selection(self, resume_preview: bool = True):
        if not self.crop_selection_active:
            return
        if resume_preview:
            self.finish_crop_selection(apply_crop=False)
        else:
            self.hide_crop_selection_overlay()

    def hide_crop_selection_overlay(self):
        self.stop_crop_selection_process()
        self.crop_selection_active = False
        self.crop_drag_start = None
        self.crop_drag_current = None
        self.crop_selection_source_size = None
        self.crop_selection_display_bounds = None
        self.crop_selection_photo = None
        if hasattr(self, "crop_selection_canvas"):
            try:
                self.crop_selection_canvas.delete("all")
                self.crop_selection_canvas.place_forget()
            except Exception:
                pass

    def stop_crop_selection_process(self):
        process = self.crop_selection_process
        if process is not None and process.poll() is None:
            try:
                process.kill()
            except Exception:
                try:
                    process.terminate()
                except Exception:
                    pass
        self.crop_selection_process = None

    def on_timestamp_watermark_toggle(self):
        if self.timestamp_watermark_enabled_var.get():
            self.timestamp_watermark_options_frame.pack(side=tk.LEFT, padx=(10, 0))
            self.log("Timestamp watermark enabled for export.")
        else:
            self.timestamp_watermark_options_frame.pack_forget()
            self.log("Timestamp watermark disabled.")

        self.root.after(0, self.fit_window_to_content_height)

    @staticmethod
    def file_creation_timestamp(filepath: str | Path) -> str:
        created_seconds = os.path.getctime(filepath)
        return datetime.fromtimestamp(created_seconds).strftime("%Y-%m-%d %H:%M:%S")

    def populate_timestamp_watermark_from_file_creation_time(self, filepath: str | Path):
        try:
            timestamp_text = self.file_creation_timestamp(filepath)
        except Exception:
            timestamp_text = ""

        self.timestamp_watermark_text_var.set(timestamp_text)

    def get_timestamp_watermark_settings(self) -> tuple[str, float] | None:
        if not self.timestamp_watermark_enabled_var.get():
            return None

        timestamp_text = self.timestamp_watermark_text_var.get().strip()
        if not timestamp_text:
            raise ValueError("Timestamp watermark text cannot be empty.")

        raw_duration = self.timestamp_watermark_duration_var.get().strip().lower().replace("ms", "").strip()
        try:
            duration_ms = int(raw_duration)
        except Exception as exc:
            raise ValueError("Watermark duration must be a whole number of milliseconds, like 3000.") from exc

        if duration_ms <= 0:
            raise ValueError("Watermark duration must be larger than 0 milliseconds.")

        return timestamp_text, duration_ms / 1000.0

    def build_timestamp_watermark_filter(self, timestamp_text: str, duration_seconds: float) -> str:
        fade_out_after_seconds = max(0.001, float(duration_seconds))
        requested_fade_seconds = TIMESTAMP_WATERMARK_FADE_MS / 1000.0
        fade_seconds = min(requested_fade_seconds, max(0.05, fade_out_after_seconds / 2.0))
        fade_end_seconds = fade_out_after_seconds + fade_seconds

        fade_out_after_text = f"{fade_out_after_seconds:.3f}"
        fade_end_text = f"{fade_end_seconds:.3f}"
        fade_text = f"{fade_seconds:.3f}"
        escaped_text = str(timestamp_text).replace("\\", r"\\").replace(":", r"\:").replace("'", r"\'")

        alpha_expression = (
            f"if(lt(t,{fade_text}),t/{fade_text},"
            f"if(lt(t,{fade_out_after_text}),1,"
            f"if(lt(t,{fade_end_text}),({fade_end_text}-t)/{fade_text},0)))"
        )

        font_option = ""
        if IS_WINDOWS:
            windows_dir = Path(os.environ.get("WINDIR", r"C:\Windows"))
            font_path = windows_dir / "Fonts" / "segoeui.ttf"
            if font_path.exists():
                escaped_font_path = str(font_path).replace("\\", "/").replace(":", r"\:")
                font_option = f"fontfile='{escaped_font_path}':"

        return (
            f"drawtext={font_option}"
            f"text='{escaped_text}':expansion=none:"
            "x=20:y=h-th-20:fontsize=h/26:"
            "fontcolor=white:borderw=2:bordercolor=black@0.85:"
            f"alpha='{alpha_expression}':enable='between(t,0,{fade_end_text})'"
        )

    def get_compression_resolution_label(self) -> str:
        selected = self.compression_resolution_var.get().strip()
        if selected not in COMPRESSION_RESOLUTION_PRESETS:
            selected = DEFAULT_COMPRESSION_RESOLUTION
            self.compression_resolution_var.set(selected)
        return selected

    def get_compression_resolution_limit(self, resolution_label: str | None = None) -> tuple[int, int, str]:
        label = resolution_label or self.get_compression_resolution_label()
        if label not in COMPRESSION_RESOLUTION_PRESETS:
            label = DEFAULT_COMPRESSION_RESOLUTION
        width, height = COMPRESSION_RESOLUTION_PRESETS[label]
        return width, height, label

    def get_compression_target_mb(self) -> float | None:
        if not self.compress_enabled_var.get():
            return None

        raw_value = self.compression_target_var.get().strip().lower().replace("mb", "").strip()
        raw_value = raw_value.replace(",", ".")

        try:
            target_mb = float(raw_value)
        except Exception as exc:
            raise ValueError("Compression target must be a number, like 9.99.") from exc

        if target_mb <= 0:
            raise ValueError("Compression target must be larger than 0 MB.")

        return target_mb

    def current_seek_seconds(self) -> float:
        try:
            value = float(self.seek_var.get())
        except Exception:
            value = 0.0

        duration = self.total_duration_seconds or 0
        if duration:
            value = min(max(0.0, value), duration)

        return max(0.0, value)

    def set_trim_start(self):
        self.trim_start_seconds = self.current_seek_seconds()

        if (
            self.trim_end_seconds is not None
            and self.trim_start_seconds >= self.trim_end_seconds
        ):
            self.trim_end_seconds = None

        self.trim_enabled_var.set(True)
        self.update_trim_controls()
        self.set_status(f"Trim start set to {self.format_seconds(self.trim_start_seconds)}.")
        self.log(f"Trim start set to {self.format_seconds(self.trim_start_seconds)}.")

    def set_trim_end(self):
        self.trim_end_seconds = self.current_seek_seconds()

        if (
            self.trim_start_seconds is not None
            and self.trim_end_seconds <= self.trim_start_seconds
        ):
            self.trim_start_seconds = None

        self.trim_enabled_var.set(True)
        self.update_trim_controls()
        self.set_status(f"Trim end set to {self.format_seconds(self.trim_end_seconds)}.")
        self.log(f"Trim end set to {self.format_seconds(self.trim_end_seconds)}.")

    def clear_trim_points(self, silent: bool = False):
        self.trim_start_seconds = None
        self.trim_end_seconds = None

        if hasattr(self, "trim_info_var"):
            self.update_trim_info()
        if hasattr(self, "trim_marker_layer"):
            self.update_trim_markers()

        if not silent:
            self.set_status("Trim points cleared.")
            self.log("Trim points cleared.")

    def get_active_trim_points(self) -> tuple[float | None, float | None]:
        if not self.trim_enabled_var.get():
            return None, None

        start = self.trim_start_seconds
        end = self.trim_end_seconds
        duration = self.total_duration_seconds

        if duration:
            if start is not None:
                start = min(max(0.0, start), duration)
            if end is not None:
                end = min(max(0.0, end), duration)

        if start is not None and end is not None and end <= start:
            return None, None

        return start, end

    def update_trim_info(self):
        if not hasattr(self, "trim_info_var"):
            return

        if not self.trim_enabled_var.get():
            self.trim_info_var.set("")
            return

        start, end = self.get_active_trim_points()

        if start is None and end is None:
            self.trim_info_var.set("No trim points set")
        elif start is not None and end is not None:
            self.trim_info_var.set(
                f"Export trim: {self.format_seconds(start)} to {self.format_seconds(end)}"
            )
        elif start is not None:
            self.trim_info_var.set(f"Export trim: from {self.format_seconds(start)}")
        else:
            self.trim_info_var.set(f"Export trim: until {self.format_seconds(end)}")

    def seekbar_screen_bounds(self) -> tuple[int, int, int, int] | None:
        """
        Returns seekbar bounds relative to the root window.

        The markers are placed as tiny overlay labels directly on the seekbar
        track area instead of only drawing below it.
        """
        if not hasattr(self, "seekbar"):
            return None

        try:
            root_x = self.root.winfo_rootx()
            root_y = self.root.winfo_rooty()
            x = self.seekbar.winfo_rootx() - root_x
            y = self.seekbar.winfo_rooty() - root_y
            width = self.seekbar.winfo_width()
            height = self.seekbar.winfo_height()
        except Exception:
            return None

        if width <= 1 or height <= 1:
            return None

        return x, y, width, height

    def ensure_seekbar_marker_widgets(self):
        if hasattr(self, "trim_start_seek_marker"):
            return

        # Bright markers are intentionally regular tk.Label widgets. ttk
        # widgets follow system theming too closely and can disappear on the
        # scale background.
        marker_bg = self.root.cget("bg")

        self.trim_start_seek_marker = tk.Label(
            self.root,
            text="▼",
            fg="green",
            bg=marker_bg,
            font=("Segoe UI", 12, "bold"),
            padx=0,
            pady=0,
            borderwidth=0,
            highlightthickness=0,
            relief=tk.FLAT,
        )
        self.trim_end_seek_marker = tk.Label(
            self.root,
            text="▼",
            fg="red",
            bg=marker_bg,
            font=("Segoe UI", 12, "bold"),
            padx=0,
            pady=0,
            borderwidth=0,
            highlightthickness=0,
            relief=tk.FLAT,
        )

    def hide_seekbar_marker_widgets(self):
        for attr in ("trim_start_seek_marker", "trim_end_seek_marker"):
            widget = getattr(self, attr, None)
            if widget is not None:
                try:
                    widget.place_forget()
                except Exception:
                    pass

    def update_trim_markers(self):
        if not hasattr(self, "seekbar"):
            return

        if not self.trim_enabled_var.get():
            self.hide_seekbar_marker_widgets()
            return

        duration = self.total_duration_seconds or 0
        if duration <= 0:
            self.hide_seekbar_marker_widgets()
            return

        start, end = self.get_active_trim_points()

        if start is None and end is None:
            self.hide_seekbar_marker_widgets()
            return

        self.ensure_seekbar_marker_widgets()
        bounds = self.seekbar_screen_bounds()
        if bounds is None:
            self.hide_seekbar_marker_widgets()
            return

        seek_x, seek_y, seek_width, seek_height = bounds

        def x_for_time(seconds: float, target_width: int) -> int:
            return int((seconds / duration) * target_width)

        # Slight inset keeps markers aligned with the usable scale track rather
        # than the full widget border.
        usable_x = seek_x + 8
        usable_width = max(1, seek_width - 16)

        # Put the triangle labels directly above the seekbar track.
        marker_y = max(0, seek_y - 24)

        if start is not None:
            marker_x = usable_x + x_for_time(start, usable_width)
            self.trim_start_seek_marker.place(
                x=max(0, marker_x - 7),
                y=marker_y,
            )
            self.trim_start_seek_marker.lift()
        else:
            self.trim_start_seek_marker.place_forget()

        if end is not None:
            marker_x = usable_x + x_for_time(end, usable_width)
            self.trim_end_seek_marker.place(
                x=max(0, marker_x - 7),
                y=marker_y,
            )
            self.trim_end_seek_marker.lift()
        else:
            self.trim_end_seek_marker.place_forget()


    # ========================================================
    # FFmpeg filter building
    # ========================================================

    def selected_tracks(self) -> list[tuple[int, float]]:
        selected = []

        for stream_index, var, slider in self.track_controls:
            if var.get():
                selected.append((stream_index, float(slider.get())))

        return selected

    def build_audio_filter_for_tracks(self, tracks: list[tuple[int, float]]) -> str:
        if not tracks:
            raise ValueError("Please select at least one audio track.")

        filters = []
        maps = []

        for i, (stream_index, volume) in enumerate(tracks):
            volume_text = f"{max(0.0, float(volume)):.3f}"
            filters.append(f"[0:{stream_index}]volume={volume_text}[a{i}]")
            maps.append(f"[a{i}]")

        amix = (
            f"{''.join(maps)}"
            f"amix=inputs={len(maps)}:duration=longest:"
            f"dropout_transition=0:normalize=0[aout]"
        )

        return ";".join(filters + [amix])

    def build_audio_filter(self) -> str:
        return self.build_audio_filter_for_tracks(self.selected_tracks())

    def preview_tracks(self) -> list[tuple[int, float]]:
        # Preview uses a superset graph so volume/mute changes can be pushed
        # live to FFmpeg. Disabled tracks are included at 0 volume; export still
        # uses selected_tracks() above.
        tracks = []
        for stream_index, var, slider in self.track_controls:
            volume = float(slider.get()) if var.get() else 0.0
            tracks.append((stream_index, volume))
        return tracks

    def build_preview_filter(self) -> str:
        audio = self.build_audio_filter_for_tracks(self.preview_tracks())
        width = max(2, int(getattr(self, "preview_width", PREVIEW_WIDTH)))
        height = max(2, int(getattr(self, "preview_height", PREVIEW_HEIGHT)))
        crop_rect = self.get_active_crop_rect()
        crop_filter = self.build_crop_filter(crop_rect) + "," if crop_rect is not None else ""
        video = (
            f"[0:v:0]{crop_filter}scale={width}:{height}:"
            f"force_original_aspect_ratio=decrease:force_divisible_by=2[vout]"
        )
        # Audio filters come first so FFmpeg names them Parsed_volume_0,
        # Parsed_volume_1, etc. That is what live volume commands target.
        return f"{audio};{video}"

    def on_track_mix_changed(self, row_number: int | None = None) -> bool:
        preview_is_running = (
            self.preview_process is not None
            or self.preview_generation_process is not None
            or self.is_generating_preview
        )

        if preview_is_running and not self.is_exporting:
            if row_number is not None and self.try_live_track_volume(row_number):
                self.set_status("Preview audio mix updated.")
                return True

            # Do not tear down/restart preview just for an audio edit. If this
            # FFmpeg build does not accept live volume commands, the edit still
            # applies on the next preview restart and always applies to export.
            self.set_status("Audio change will apply on next preview restart/export.")
            return False

        self.invalidate_preview()
        return False

    def try_live_track_volume(self, row_number: int) -> bool:
        if self.is_exporting or self.live_volume_command_failed:
            return False

        process = self.preview_generation_process
        if process is None or process.poll() is not None or process.stdin is None:
            return False

        if not (0 <= row_number < len(self.track_controls)):
            return False

        _, var, slider = self.track_controls[row_number]
        volume = float(slider.get()) if var.get() else 0.0

        try:
            process.stdin.write(
                f"cParsed_volume_{row_number} -1 volume {volume:.3f}\n".encode("ascii")
            )
            process.stdin.flush()
            return True
        except Exception as exc:
            self.live_volume_command_failed = True
            self.log(f"Live preview volume update failed; change will apply on next preview restart/export: {exc}")
            return False

    def invalidate_preview(self):
        preview_is_active = (
            self.preview_process is not None
            or self.preview_generation_process is not None
            or self.is_generating_preview
        )

        if preview_is_active and not self.is_exporting:
            self.schedule_preview_refresh()
            return

        if self.preview_temp_is_ready:
            self.stop_preview()
            self.cleanup_preview_temp_file()
            self.preview_filter_signature = None
            self.preview_placeholder_var.set("Preview settings changed. Click Preview again.")
            self.preview_placeholder.place(relx=0.5, rely=0.5, anchor="center")
            self.set_status("Preview settings changed. Click Preview again.")

    def clamp_preview_start_seconds(self, seconds: float | None) -> float:
        try:
            value = float(seconds or 0.0)
        except Exception:
            value = 0.0

        value = max(0.0, value)
        duration = self.total_duration_seconds or 0
        if duration > 0:
            # Starting FFmpeg/FFplay at exact EOF can produce no frames and make
            # preview look broken after export. Wrap exact/end positions to 0.
            if value >= max(0.0, duration - 0.05):
                return 0.0
            value = min(value, duration)

        return value

    def fit_window_to_content_height(self):
        """Shrink the app height to the actual controls/log content."""
        if not AUTO_FIT_WINDOW_HEIGHT_TO_CONTENT:
            return

        try:
            self.root.update_idletasks()

            outer = getattr(self, "outer", None)
            if outer is not None and outer.winfo_exists():
                requested_height = int(outer.winfo_reqheight())
            else:
                requested_height = int(self.root.winfo_reqheight())

            target_height = max(MIN_WINDOW_HEIGHT, requested_height + WINDOW_CONTENT_BOTTOM_PADDING)
            current_width = max(int(self.root.winfo_width()), MIN_WINDOW_WIDTH)

            # Lower the runtime minimum if the compact layout is shorter than
            # the previous minimum. This keeps the top-level size knobs useful
            # while allowing the window to end at the status line.
            self.root.minsize(MIN_WINDOW_WIDTH, MIN_WINDOW_HEIGHT)
            self.root.geometry(f"{current_width}x{target_height}")
        except Exception:
            pass

    def ensure_horizontal_layout(self):
        """Force the right-hand log panel back into the layout after dialogs/export cleanup."""
        try:
            body = getattr(self, "body", None)
            side_column = getattr(self, "side_column", None)
            main_column = getattr(self, "main_column", None)

            if (
                body is None
                or side_column is None
                or main_column is None
                or not body.winfo_exists()
                or not side_column.winfo_exists()
                or not main_column.winfo_exists()
            ):
                return

            # Repack in a deterministic order every time. The fixed-width log
            # panel goes first, then the main column expands into whatever is
            # left. This prevents the preview column from stretching over the
            # log panel's space after modal dialogs or export cleanup.
            try:
                side_column.pack_forget()
            except Exception:
                pass
            try:
                main_column.pack_forget()
            except Exception:
                pass

            side_column.configure(width=LOG_PANEL_WIDTH)
            side_column.pack_propagate(False)
            side_column.pack(side=tk.RIGHT, fill=tk.BOTH, expand=False, padx=(LOG_PANEL_GAP, 0))
            main_column.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

            # Keep the fixed-size window wide enough for both columns. This is
            # especially important because manual resizing is disabled.
            try:
                current_height = max(int(self.root.winfo_height()), MIN_WINDOW_HEIGHT)
                self.root.geometry(f"{DEFAULT_WINDOW_WIDTH}x{current_height}")
            except Exception:
                pass

            try:
                side_column.lift()
                self.log_container.lift()
            except Exception:
                pass
        except Exception:
            pass

    def reset_preview_after_export(self, trim_start: float | None = None):
        # Export can leave the seekbar at exact EOF and can also leave a stale
        # embedded FFplay child window covering the Tk placeholder. Reset both.
        self.preview_session_id += 1
        self.preview_stop_requested = True

        for after_id in getattr(self, "preview_anchor_after_ids", []):
            try:
                self.root.after_cancel(after_id)
            except Exception:
                pass
        self.preview_anchor_after_ids = []

        try:
            self.kill_preview_pipeline()
        except Exception:
            pass

        self.preview_stop_requested = False
        self.preview_should_resume_paused = False
        self.paused_seek_without_process = False
        self.preview_paused = False
        self.preview_started_at_monotonic = None
        self.pause_started_at_monotonic = None
        self.total_pause_seconds = 0.0
        self.keep_paused_frame_until_first_frame = False
        self.preview_first_frame_seen = False
        self.preview_ended_at_eof = False
        self.live_volume_command_failed = False
        self.is_generating_preview = False
        self.preview_generation_process = None
        self.preview_process = None
        self.preview_hwnd = None

        self.hide_paused_frame()
        self.preview_placeholder_var.set("Export complete. Click Play to preview again.")
        self.preview_placeholder.place(relx=0.5, rely=0.5, anchor="center")
        try:
            self.preview_placeholder.lift()
        except Exception:
            pass

        self.set_seek_position(self.clamp_preview_start_seconds(trim_start or 0.0))
        self.ensure_horizontal_layout()
        self.refresh_playback_button_state()

    def current_preview_position(self) -> float:
        try:
            fallback_position = float(self.seek_var.get())
        except Exception:
            fallback_position = 0.0

        if self.preview_started_at_monotonic is None:
            return fallback_position

        if self.preview_paused:
            return fallback_position

        elapsed = (
            time.monotonic()
            - self.preview_started_at_monotonic
            - self.total_pause_seconds
        )
        position = self.preview_start_position + elapsed

        duration = self.total_duration_seconds or 0
        if duration:
            position = min(position, duration)

        return max(0.0, position)

    def schedule_preview_refresh(self, delay_ms: int = 700):
        if not self.video_path or self.is_exporting:
            return

        self.preview_refresh_pending = True

        if self.preview_refresh_after_id is not None:
            try:
                self.root.after_cancel(self.preview_refresh_after_id)
            except Exception:
                pass

        self.set_status("Preview settings changed. Refreshing shortly...")
        self.preview_refresh_after_id = self.root.after(delay_ms, self.refresh_preview_from_current_settings)

    def refresh_preview_from_current_settings(self):
        self.preview_refresh_after_id = None

        if not self.preview_refresh_pending or self.is_exporting:
            return

        self.preview_refresh_pending = False

        if not self.video_path:
            return

        target_seconds = self.current_preview_position()

        try:
            self.build_audio_filter()
        except ValueError as exc:
            self.stop_preview()
            self.cleanup_preview_temp_file()
            self.preview_filter_signature = None
            self.preview_placeholder_var.set(str(exc))
            self.preview_placeholder.place(relx=0.5, rely=0.5, anchor="center")
            self.set_status(str(exc))
            return

        self.preview_filter_signature = None
        self.set_seek_position(target_seconds)

        # If the preview is paused, changing audio levels should not start
        # playback. Keep the app paused at the same timestamp; the new slider
        # settings will apply when the user clicks Play/export.
        if self.preview_paused or self.paused_seek_without_process:
            self.preview_session_id += 1
            self.preview_stop_requested = True
            self.preview_should_resume_paused = True
            self.paused_seek_without_process = True
            self.preview_paused = True

            self.kill_preview_pipeline()

            self.preview_start_position = max(0.0, float(target_seconds))
            self.preview_button.config(text="Play", state=tk.NORMAL)
            self.play_pause_button.config(text="Play", state=tk.NORMAL)
            self.preview_placeholder_var.set("Loading paused frame...")
            self.preview_placeholder.place(relx=0.5, rely=0.5, anchor="center")
            self.set_busy(False)
            self.play_pause_button.config(text="Play", state=tk.NORMAL)
            self.set_status(
                f"Preview paused at {self.format_seconds(target_seconds)}. Audio changes will apply when you play/export."
            )
            self.generate_paused_frame_at(target_seconds)
            return

        self.stop_preview()
        self.preview_filter_signature = None
        self.set_seek_position(target_seconds)
        self.preview_placeholder_var.set("Refreshing mixed preview...")
        self.preview_placeholder.place(relx=0.5, rely=0.5, anchor="center")

        # Give the old FFplay/FFmpeg process a short moment to exit before
        # starting the next render. This avoids stale worker threads racing the
        # new preview session.
        self.root.after(250, self.start_preview)

    # ========================================================
    # Paused still-frame preview
    # ========================================================

    def hide_paused_frame(self):
        try:
            if self.paused_frame_label is not None:
                self.paused_frame_label.place_forget()
                self.paused_frame_label.config(image="")
            self.paused_frame_image = None
        except Exception:
            pass

    def hide_preview_placeholder(self):
        try:
            self.preview_placeholder.place_forget()
        except Exception:
            pass

    def prefetch_preview_end_frame(self):
        """Prepare the final frame while the preview can keep playing normally."""
        if not self.video_path or not FFMPEG or not PIL_AVAILABLE:
            return

        duration = self.total_duration_seconds or 0
        if duration <= 0:
            return

        crop_rect = self.get_active_crop_rect()
        key = (self.video_path, round(float(duration), 3), crop_rect)
        if self.preview_end_frame_key == key and self.preview_end_frame_bytes:
            return
        if self.preview_end_frame_prefetching:
            return

        self.preview_end_frame_prefetching = True
        seconds = max(0.0, float(duration) - 0.05)
        frame_path = tempfile.NamedTemporaryFile(delete=False, suffix=".jpg").name

        def worker():
            image_bytes = b""
            try:
                cmd = [
                    FFMPEG,
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-ss",
                    f"{seconds:.3f}",
                    "-i",
                    self.video_path,
                    "-map",
                    "0:v:0",
                ]
                if crop_rect is not None:
                    cmd.extend(["-vf", self.build_crop_filter(crop_rect)])
                cmd.extend(
                    [
                        "-frames:v",
                        "1",
                        "-an",
                        "-sn",
                        "-dn",
                        "-q:v",
                        "2",
                        "-y",
                        frame_path,
                    ]
                )
                subprocess.run(
                    cmd,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=8,
                    creationflags=CREATE_NO_WINDOW,
                )
                if Path(frame_path).exists():
                    image_bytes = Path(frame_path).read_bytes()
            except Exception:
                image_bytes = b""
            finally:
                try:
                    Path(frame_path).unlink(missing_ok=True)
                except Exception:
                    pass

            self.ui(self.store_preview_end_frame, key, image_bytes)

        threading.Thread(target=worker, daemon=True).start()

    def store_preview_end_frame(self, key: tuple, image_bytes: bytes):
        self.preview_end_frame_prefetching = False
        current_key = (
            self.video_path,
            round(float(self.total_duration_seconds or 0), 3),
            self.get_active_crop_rect(),
        ) if self.video_path else None

        if key != current_key:
            self.prefetch_preview_end_frame()
            return
        if not image_bytes:
            return

        self.preview_end_frame_key = key
        self.preview_end_frame_bytes = image_bytes

    def show_preview_end_frame_overlay(self, session_id: int) -> bool:
        """Place the already-cached final frame over FFplay before it vanishes."""
        if session_id != self.preview_session_id:
            return False
        if self.preview_end_frame_displayed:
            return True
        image_bytes = self.preview_end_frame_bytes
        if not image_bytes or not PIL_AVAILABLE or self.paused_frame_label is None:
            return False

        try:
            image = Image.open(BytesIO(image_bytes))
            image.thumbnail(
                (
                    max(320, int(getattr(self, "preview_width", PREVIEW_WIDTH))),
                    max(180, int(getattr(self, "preview_height", PREVIEW_HEIGHT))),
                ),
                Image.LANCZOS,
            )
            self.paused_frame_image = ImageTk.PhotoImage(image)
            self.paused_frame_label.config(image=self.paused_frame_image, bg="black")
            self.paused_frame_label.place(relx=0.5, rely=0.5, anchor="center")
            self.paused_frame_label.lift()
            self.preview_placeholder.place_forget()
            self.preview_end_frame_displayed = True
            return True
        except Exception:
            return False

    def show_paused_frame_from_bytes(self, image_bytes: bytes):
        if not PIL_AVAILABLE or self.paused_frame_label is None:
            self.preview_placeholder_var.set("Paused. Click Play to resume preview.")
            return

        try:
            image = Image.open(BytesIO(image_bytes))
            image.thumbnail(
                (
                    max(320, int(getattr(self, "preview_width", 960))),
                    max(180, int(getattr(self, "preview_height", 540))),
                ),
                Image.LANCZOS,
            )
            self.paused_frame_image = ImageTk.PhotoImage(image)
            self.paused_frame_label.config(image=self.paused_frame_image, bg="black")
            self.paused_frame_label.place(relx=0.5, rely=0.5, anchor="center")
            self.paused_frame_label.lift()
            self.preview_placeholder.place_forget()
            if getattr(self, "preview_ended_at_eof", False):
                self.set_status("Preview ended. Click Play to restart.")
            else:
                self.set_status("Paused frame loaded. Click Play to resume.")
        except Exception:
            self.preview_placeholder_var.set("Paused. Click Play to resume preview.")
            self.preview_placeholder.place(relx=0.5, rely=0.5, anchor="center")

    def generate_paused_frame_at(self, seconds: float, request_id: int | None = None, quiet: bool = False):
        if not self.video_path or not FFMPEG or not PIL_AVAILABLE:
            self.preview_placeholder_var.set("Paused. Click Play to resume preview.")
            return

        if self.paused_frame_process is not None:
            try:
                self.paused_frame_process.kill()
            except Exception:
                pass
            self.paused_frame_process = None

        seconds = max(0.0, float(seconds))
        duration = self.total_duration_seconds or 0
        if duration:
            seconds = min(seconds, max(0.0, duration - 0.05))

        if request_id is None:
            self.scrub_frame_request_id += 1
            request_id = self.scrub_frame_request_id

        session_id = self.preview_session_id
        crop_rect = self.get_active_crop_rect()
        frame_path = tempfile.NamedTemporaryFile(delete=False, suffix=".jpg").name

        def worker():
            try:
                cmd = [
                    FFMPEG,
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-ss",
                    f"{seconds:.3f}",
                    "-i",
                    self.video_path,
                    "-map",
                    "0:v:0",
                ]
                if crop_rect is not None:
                    cmd.extend(["-vf", self.build_crop_filter(crop_rect)])
                cmd.extend(
                    [
                        "-frames:v",
                        "1",
                        "-an",
                        "-sn",
                        "-dn",
                        "-q:v",
                        "2",
                        "-y",
                        frame_path,
                    ]
                )

                process = subprocess.Popen(
                    cmd,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    creationflags=CREATE_NO_WINDOW,
                )
                self.paused_frame_process = process

                try:
                    return_code = process.wait(timeout=6)
                except subprocess.TimeoutExpired:
                    try:
                        process.kill()
                    except Exception:
                        pass
                    return_code = -1

                self.paused_frame_process = None

                image_bytes = b""
                if return_code == 0 and Path(frame_path).exists():
                    try:
                        image_bytes = Path(frame_path).read_bytes()
                    except Exception:
                        image_bytes = b""

                if (
                    image_bytes
                    and session_id == self.preview_session_id
                    and request_id == self.scrub_frame_request_id
                    and self.paused_seek_without_process
                ):
                    self.ui(self.show_paused_frame_from_bytes, image_bytes)
                elif (
                    not quiet
                    and session_id == self.preview_session_id
                    and request_id == self.scrub_frame_request_id
                    and self.paused_seek_without_process
                ):
                    self.ui(
                        self.preview_placeholder_var.set,
                        "Paused. Click Play to resume preview.",
                    )

            except Exception:
                if (
                    not quiet
                    and session_id == self.preview_session_id
                    and request_id == self.scrub_frame_request_id
                    and self.paused_seek_without_process
                ):
                    self.ui(
                        self.preview_placeholder_var.set,
                        "Paused. Click Play to resume preview.",
                    )
            finally:
                self.paused_frame_process = None
                try:
                    Path(frame_path).unlink(missing_ok=True)
                except Exception:
                    pass

        threading.Thread(target=worker, daemon=True).start()


    # ========================================================
    # Embedded preview
    # ========================================================

    def toggle_preview(self):
        # The visible control is now a media-style Play/Pause button. Stopping
        # the FFmpeg/FFplay pipeline still exists internally for file changes,
        # export, close, seek, and preview refreshes.
        if self.is_exporting:
            return

        if self.paused_seek_without_process or self.preview_paused:
            self.toggle_play_pause()
            return

        if self.preview_process is not None and self.preview_hwnd is not None:
            self.toggle_play_pause()
            return

        if self.preview_generation_process is not None or self.is_generating_preview:
            return

        self.start_preview()

    def start_preview(self):
        if not self.video_path:
            messagebox.showwarning("No video loaded", "Please load a video file first.")
            return

        if not FFMPEG:
            messagebox.showerror("Missing ffmpeg", "ffmpeg was not found.")
            return

        if not FFPLAY:
            messagebox.showerror(
                "Missing ffplay",
                "ffplay was not found. Video preview requires ffplay.exe.",
            )
            return

        if not IS_WINDOWS:
            messagebox.showerror(
                "Embedded preview unsupported",
                "Embedded preview in the app window is currently implemented for Windows.",
            )
            return

        try:
            filter_complex = self.build_preview_filter()
        except ValueError as exc:
            messagebox.showwarning("No tracks selected", str(exc))
            return

        try:
            start_seconds = float(self.seek_var.get())
        except Exception:
            start_seconds = 0.0
        start_seconds = self.clamp_preview_start_seconds(start_seconds)
        self.set_seek_position(start_seconds)

        self.preview_session_id += 1
        session_id = self.preview_session_id

        if not self.keep_paused_frame_until_first_frame:
            self.hide_paused_frame()
        self.prefetch_preview_end_frame()
        self.preview_first_frame_seen = False
        self.preview_ended_at_eof = False
        self.preview_end_frame_displayed = False
        self.live_volume_command_failed = False
        self.preview_stop_requested = False
        self.preview_should_resume_paused = False
        self.paused_seek_without_process = False
        self.preview_paused = False
        self.pause_started_at_monotonic = None
        self.total_pause_seconds = 0.0
        self.preview_filter_signature = filter_complex
        self.is_generating_preview = True

        self.preview_button.config(text="Loading...", state=tk.DISABLED)
        self.play_pause_button.config(text="Pause", state=tk.DISABLED)
        self.set_busy(True)
        self.refresh_playback_button_state()

        self.preview_placeholder.place_forget()
        self.set_status("Starting streaming preview...")
        self.log(f"Starting preview at {self.format_seconds(start_seconds)}.")

        self.preview_thread = threading.Thread(
            target=self.preview_worker,
            args=(filter_complex, start_seconds, session_id),
            daemon=True,
        )
        self.preview_thread.start()

    def preview_worker(self, filter_complex: str, start_seconds: float, session_id: int):
        """
        Start preview as a streaming FFmpeg -> FFplay pipeline.

        The old implementation rendered a full mixed temporary video before
        playback, which made Preview wait several seconds on longer files.
        This version starts FFplay immediately and feeds it remuxed/mixed bytes
        from FFmpeg over a pipe.
        """
        self.is_generating_preview = True

        try:
            self.play_preview_stream(filter_complex, start_seconds, session_id)

        except Exception as exc:
            # Stopping/restarting preview intentionally tears down processes.
            # Do not show stale worker errors after Stop Preview or seek/refresh.
            if not self.preview_stop_requested and session_id == self.preview_session_id:
                self.ui(
                    messagebox.showerror,
                    "Preview Error",
                    f"Preview failed:\n\n{exc}",
                )

        finally:
            if session_id == self.preview_session_id:
                self.preview_generation_process = None
                self.preview_process = None
                self.preview_hwnd = None
                self.preview_started_at_monotonic = None

                if not self.paused_seek_without_process:
                    self.preview_stop_requested = False
                    self.preview_paused = False
                    self.pause_started_at_monotonic = None
                    self.total_pause_seconds = 0.0
                    self.ui(self.preview_button.config, text="Play")
                    self.ui(self.play_pause_button.config, text="Pause", state=tk.DISABLED)
                    self.ui(self.refresh_playback_button_state)
                    self.ui(self.set_status, "Ready.")

                self.is_generating_preview = False
                self.preview_temp_is_ready = False
                self.ui(self.set_busy, False)

    def play_preview_stream(self, filter_complex: str, start_seconds: float, session_id: int):
        if not self.video_path:
            return

        start_seconds = self.clamp_preview_start_seconds(start_seconds)

        duration = self.total_duration_seconds or 0

        should_start_paused = bool(self.preview_should_resume_paused)

        self.preview_start_position = start_seconds
        self.preview_started_at_monotonic = time.monotonic()
        self.preview_hwnd = None

        self.preview_paused = False
        self.pause_started_at_monotonic = None
        self.total_pause_seconds = 0.0

        if not self.keep_paused_frame_until_first_frame:
            self.ui(self.hide_paused_frame)
        self.ui(self.preview_placeholder.place_forget)

        # Use cached preview dimensions. Avoid blocking worker threads on
        # root.update_idletasks(), which can contribute to "Not Responding"
        # when preview is being restarted repeatedly.
        width = max(320, int(getattr(self, "preview_width", 960)))
        height = max(180, int(getattr(self, "preview_height", 540)))

        ffmpeg_cmd = [
            FFMPEG,
            "-hide_banner",
            "-loglevel",
            "error",
            "-stdin",
            "-ss",
            f"{start_seconds:.3f}",
            "-i",
            self.video_path,
            "-filter_complex",
            filter_complex,
            "-map",
            "[vout]",
            "-map",
            "[aout]",
            "-c:v",
            "rawvideo",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "pcm_s16le",
            "-f",
            "nut",
            "pipe:1",
        ]

        ffplay_cmd = [
            FFPLAY,
            "-autoexit",
            "-loglevel",
            "info",
            "-stats",
            "-fflags",
            "nobuffer",
            "-analyzeduration",
            "0",
            "-x",
            str(width),
            "-y",
            str(height),
            "-left",
            "-32000",
            "-top",
            "-32000",
            "-i",
            "pipe:0",
        ]

        ffmpeg_process = subprocess.Popen(
            ffmpeg_cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            creationflags=CREATE_NO_WINDOW,
        )

        ffplay_process = subprocess.Popen(
            ffplay_cmd,
            stdin=ffmpeg_process.stdout,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            creationflags=CREATE_NO_WINDOW,
            env=ffplay_start_env(),
        )

        # Let ffplay own the pipe endpoint. This helps ffmpeg receive broken
        # pipe correctly if ffplay is stopped.
        if ffmpeg_process.stdout:
            try:
                ffmpeg_process.stdout.close()
            except Exception:
                pass

        self.preview_generation_process = ffmpeg_process
        self.preview_process = ffplay_process

        self.ui(self.set_busy, True)
        self.ui(self.set_status, "Playing preview...")

        self.ui(self.embed_preview_window_when_ready, ffplay_process.pid, session_id)
        threading.Thread(
            target=self.ffplay_stats_reader,
            args=(ffplay_process, session_id),
            daemon=True,
        ).start()

        last_reported_position = start_seconds
        end_overlay_requested = False

        if should_start_paused:
            # Pause no longer uses suspended FFplay/FFmpeg processes. If this
            # path is reached, stop the fresh pipeline and show a still frame.
            self.preview_stop_requested = True
            try:
                ffplay_process.kill()
            except Exception:
                pass
            try:
                ffmpeg_process.kill()
            except Exception:
                pass

            self.paused_seek_without_process = True
            self.preview_paused = True
            self.ui(self.set_seek_position, start_seconds)
            self.ui(self.preview_button.config, text="Play", state=tk.NORMAL)
            self.ui(self.play_pause_button.config, text="Play", state=tk.NORMAL)
            self.ui(self.refresh_playback_button_state)
            self.ui(self.generate_paused_frame_at, start_seconds)
            return


        while ffplay_process.poll() is None:
            if self.preview_stop_requested or session_id != self.preview_session_id:
                try:
                    ffplay_process.terminate()
                except Exception:
                    pass
                try:
                    ffmpeg_process.terminate()
                except Exception:
                    pass
                break

            if self.preview_started_at_monotonic is not None and not self.preview_paused:
                elapsed = (
                    time.monotonic()
                    - self.preview_started_at_monotonic
                    - self.total_pause_seconds
                )
                current_position = self.preview_start_position + elapsed

                if duration:
                    current_position = min(current_position, duration)

                last_reported_position = current_position
                self.ui(self.set_seek_position, current_position)

                # If the final frame was prefetched, put it over FFplay shortly
                # before natural EOF. Then when FFplay autoexits there is no
                # exposed black frame behind it.
                if (
                    duration
                    and not end_overlay_requested
                    and self.preview_end_frame_bytes
                    and current_position >= max(0.0, duration - 0.18)
                ):
                    end_overlay_requested = True
                    self.ui(self.show_preview_end_frame_overlay, session_id)

            sleep_seconds = 0.05 if duration and (duration - last_reported_position) <= 1.0 else 0.25
            time.sleep(sleep_seconds)

        return_code = ffplay_process.poll()
        natural_end = (
            session_id == self.preview_session_id
            and not self.preview_stop_requested
            and duration > 0
            and (
                return_code == 0
                or last_reported_position >= max(0.0, duration - 0.75)
            )
        )

        # Clean up both sides of the streaming pipeline.
        if session_id == self.preview_session_id:
            self.ui(hide_native_window, self.preview_hwnd)

        for proc in (ffplay_process, ffmpeg_process):
            if proc is not None and proc.poll() is None:
                try:
                    proc.terminate()
                except Exception:
                    pass

        if ffmpeg_process.poll() is None:
            try:
                ffmpeg_process.wait(timeout=0.5)
            except Exception:
                try:
                    ffmpeg_process.kill()
                except Exception:
                    pass

        if ffplay_process.poll() is None:
            try:
                ffplay_process.wait(timeout=0.5)
            except Exception:
                try:
                    ffplay_process.kill()
                except Exception:
                    pass

        if natural_end:
            self.paused_seek_without_process = True
            self.preview_paused = True
            self.preview_should_resume_paused = True
            self.preview_start_position = duration
            self.preview_started_at_monotonic = None
            self.ui(self.show_preview_end_frame, session_id, duration)

    def show_preview_end_frame(self, session_id: int, duration: float):
        if session_id != self.preview_session_id:
            return

        self.preview_ended_at_eof = True
        self.paused_seek_without_process = True
        self.preview_paused = True
        self.preview_should_resume_paused = True
        self.keep_paused_frame_until_first_frame = False
        self.preview_first_frame_seen = False
        self.preview_generation_process = None
        self.preview_process = None
        self.preview_hwnd = None
        self.preview_started_at_monotonic = None

        self.set_seek_position(duration)
        self.preview_start_position = duration
        self.preview_button.config(text="Play", state=tk.NORMAL)
        self.play_pause_button.config(text="Play", state=tk.NORMAL)
        self.set_busy(False)

        if self.preview_end_frame_displayed or self.show_preview_end_frame_overlay(session_id):
            self.set_status("Preview ended. Click Play to restart.")
        else:
            self.set_status("Preview ended. Loading final frame...")
            self.generate_paused_frame_at(max(0.0, duration - 0.05), quiet=True)

    def ffplay_stats_reader(self, ffplay_process: subprocess.Popen, session_id: int):
        stream = ffplay_process.stderr
        if stream is None:
            return

        buffer = b""
        first_frame_emitted = False

        # Keep draining stderr for the whole FFplay lifetime. With -stats, FFplay
        # keeps writing progress; if we stop reading after the first line, the
        # stderr pipe can fill and stall playback.
        while True:
            try:
                chunk = os.read(stream.fileno(), 4096)
            except OSError:
                break
            if not chunk:
                break

            buffer += chunk
            *lines, buffer = re.split(rb"[\r\n]", buffer)
            for line in lines:
                if session_id != self.preview_session_id:
                    return
                if not first_frame_emitted and _STATS_CLOCK_RE.match(line):
                    first_frame_emitted = True
                    self.ui(self.on_preview_first_frame, session_id)

    def on_preview_first_frame(self, session_id: int):
        if session_id != self.preview_session_id:
            return

        self.preview_first_frame_seen = True

        # The stats line can arrive before the SDL window has been found and
        # embedded. In that race, keep the old still/placeholder up and let the
        # embed success path call this again once preview_hwnd exists.
        if not (IS_WINDOWS and self.preview_hwnd and IsWindow(self.preview_hwnd)):
            return

        self.keep_paused_frame_until_first_frame = False
        self.hide_paused_frame()
        self.preview_placeholder.place_forget()

        width = max(1, self.preview_frame.winfo_width())
        height = max(1, self.preview_frame.winfo_height())
        anchor_child_window(self.preview_hwnd, width, height)

        # FFplay can reposition its SDL window once when the first frame is
        # opened. A couple of delayed anchors wins that race without polling.
        for after_id in self.preview_anchor_after_ids:
            try:
                self.root.after_cancel(after_id)
            except Exception:
                pass
        self.preview_anchor_after_ids = []
        for delay in (120, 400):
            self.preview_anchor_after_ids.append(
                self.root.after(
                    delay,
                    lambda hwnd=self.preview_hwnd: anchor_child_window(
                        hwnd,
                        max(1, self.preview_frame.winfo_width()),
                        max(1, self.preview_frame.winfo_height()),
                    ),
                )
            )

        if not self.preview_paused:
            self.preview_button.config(text="Pause", state=tk.NORMAL)
            self.play_pause_button.config(state=tk.DISABLED, text="Pause")
            self.set_status("Playing preview...")

    def show_preview_window_after_embed_fallback(self, session_id: int):
        # If ffplay -stats output is unavailable for some build, do not leave
        # the UI stuck on Loading. The window is already embedded, so this
        # fallback cannot create the old desktop-level white SDL popup.
        if session_id != self.preview_session_id or self.preview_first_frame_seen:
            return
        if self.preview_hwnd and self.preview_process is not None and self.preview_process.poll() is None:
            self.on_preview_first_frame(session_id)

    def embed_preview_window_when_ready(self, pid: int, session_id: int | None = None):
        """
        Finds the FFplay/SDL window by process ID and embeds it into preview_frame.
        This version uses WindowLongPtr and retries aggressively until the native
        SDL window exists, then hides/reparents/restyles it.
        """
        if not IS_WINDOWS:
            return

        parent_hwnd = self.preview_frame.winfo_id()
        attempts = {"count": 0}

        def try_embed():
            if session_id is not None and session_id != self.preview_session_id:
                return

            preview_process = self.preview_process
            if preview_process is None or preview_process.poll() is not None:
                return

            hwnd = find_main_window_for_pid(pid)

            if hwnd:
                hide_native_window(hwnd)
                self.preview_hwnd = hwnd

                width = max(1, self.preview_frame.winfo_width())
                height = max(1, self.preview_frame.winfo_height())

                ok = embed_external_window(hwnd, parent_hwnd, width, height)

                if ok:
                    if self.preview_first_frame_seen:
                        self.on_preview_first_frame(session_id)
                    else:
                        self.preview_button.config(state=tk.DISABLED, text="Loading...")
                        self.play_pause_button.config(state=tk.DISABLED, text="Pause")
                        self.root.after(500, lambda sid=session_id: self.show_preview_window_after_embed_fallback(sid))
                else:
                    self.set_status("Found preview window, but embedding failed.")
                return

            attempts["count"] += 1
            if attempts["count"] < 200:
                self.root.after(25, try_embed)
            else:
                self.set_status("Preview is playing, but the video window could not be embedded.")

        self.root.after(25, try_embed)

    def on_preview_frame_resize(self, event=None):
        try:
            if event is not None:
                self.preview_width = max(320, int(event.width))
                self.preview_height = max(180, int(event.height))
            else:
                self.preview_width = max(320, self.preview_frame.winfo_width())
                self.preview_height = max(180, self.preview_frame.winfo_height())
        except Exception:
            pass

        self.update_trim_markers()

        if not IS_WINDOWS:
            return

        if self.preview_hwnd and IsWindow(self.preview_hwnd):
            width = max(1, self.preview_width)
            height = max(1, self.preview_height)
            try:
                anchor_child_window(self.preview_hwnd, width, height)
            except Exception:
                pass

    def restart_preview_at(self, target_seconds: float, show_placeholder: bool = True):
        if not self.video_path:
            return

        was_paused = bool(self.preview_paused)
        self.preview_should_resume_paused = was_paused

        self.kill_preview_pipeline()

        self.preview_session_id += 1
        session_id = self.preview_session_id

        try:
            filter_complex = self.build_preview_filter()
        except ValueError as exc:
            self.stop_preview()
            self.preview_placeholder_var.set(str(exc))
            self.preview_placeholder.place(relx=0.5, rely=0.5, anchor="center")
            self.set_status(str(exc))
            return

        self.preview_filter_signature = filter_complex
        self.preview_first_frame_seen = False
        self.live_volume_command_failed = False
        self.preview_stop_requested = False
        self.preview_process = None
        self.preview_generation_process = None
        self.preview_hwnd = None
        self.preview_paused = False
        self.pause_started_at_monotonic = None
        self.total_pause_seconds = 0.0
        self.is_generating_preview = True

        self.preview_button.config(text="Loading...", state=tk.DISABLED)
        self.play_pause_button.config(text="Play" if was_paused else "Pause", state=tk.DISABLED)

        self.preview_placeholder.place_forget()

        self.set_busy(True)
        self.set_status("Seeking preview...")

        def worker():
            try:
                self.preview_worker(filter_complex, target_seconds, session_id)
            except Exception:
                # Stale seek/restart errors are expected when processes are torn
                # down rapidly. Do not show modal popups for these.
                pass

        threading.Thread(target=worker, daemon=True).start()

    def kill_preview_pipeline(self):
        """
        Tear down preview processes without process suspension.

        Suspending FFmpeg/FFplay on Windows while they own pipe handles can
        deadlock Tkinter after the app idles in the background. Pause is now
        represented by a still frame plus no running preview process.
        """
        hide_native_window(self.preview_hwnd)

        generation_process = self.preview_generation_process
        preview_process = self.preview_process

        for proc in (preview_process, generation_process):
            if proc is not None:
                try:
                    proc.kill()
                except Exception:
                    try:
                        proc.terminate()
                    except Exception:
                        pass

        self.preview_generation_process = None
        self.preview_process = None
        self.preview_hwnd = None
        self.preview_started_at_monotonic = None
        self.pause_started_at_monotonic = None
        self.total_pause_seconds = 0.0

    def pause_preview_at_seek_position(self, target_seconds: float):
        """Seek/scrub fallback while paused: drop FFplay and show a still."""
        self.preview_session_id += 1
        self.preview_stop_requested = True
        self.preview_should_resume_paused = True
        self.paused_seek_without_process = True
        self.preview_paused = True
        self.keep_paused_frame_until_first_frame = False
        self.preview_ended_at_eof = False

        self.kill_preview_pipeline()

        self.set_seek_position(target_seconds)
        self.preview_start_position = max(0.0, float(target_seconds))
        self.preview_button.config(text="Play", state=tk.NORMAL)
        self.play_pause_button.config(text="Play", state=tk.NORMAL)
        self.preview_placeholder_var.set("Loading paused frame...")
        self.preview_placeholder.place(relx=0.5, rely=0.5, anchor="center")
        self.set_busy(False)
        self.set_status(f"Preview paused at {self.format_seconds(target_seconds)}. Click Play to resume.")
        self.generate_paused_frame_at(target_seconds)

    def toggle_play_pause(self):
        # Resume from old still-frame paused state. Keep the still visible until
        # the first frame of the replacement FFplay pipeline is actually shown.
        if self.paused_seek_without_process:
            resume_seconds = self.current_seek_seconds()
            self.keep_paused_frame_until_first_frame = True
            self.preview_placeholder.place_forget()
            self.paused_seek_without_process = False
            self.preview_paused = False
            self.preview_should_resume_paused = False
            self.preview_ended_at_eof = False
            self.preview_button.config(text="Loading...", state=tk.DISABLED)
            self.play_pause_button.config(text="Pause", state=tk.DISABLED)
            self.restart_preview_at(resume_seconds, show_placeholder=False)
            return

        # Smooth native resume: unpause the same embedded FFplay window.
        if self.preview_paused and self.preview_process is not None and self.preview_hwnd:
            resume_seconds = self.current_seek_seconds()
            if send_space_to_window(self.preview_hwnd):
                self.preview_paused = False
                self.paused_seek_without_process = False
                self.preview_should_resume_paused = False
                self.keep_paused_frame_until_first_frame = False
                self.preview_ended_at_eof = False
                self.hide_paused_frame()
                self.preview_placeholder.place_forget()
                show_native_window(self.preview_hwnd)
                self.preview_start_position = resume_seconds
                self.preview_started_at_monotonic = time.monotonic()
                self.pause_started_at_monotonic = None
                self.total_pause_seconds = 0.0
                self.preview_button.config(text="Pause", state=tk.NORMAL)
                self.play_pause_button.config(text="Pause", state=tk.DISABLED)
                # Do not call set_busy(True) here: preview is already embedded,
                # and set_busy refreshes button state. Calling it during resume
                # caused the visible button to become stuck on Loading...
                self.set_status("Playing preview...")
                return

            # If FFplay ignored the key, fall back to the reliable restart path.
            self.paused_seek_without_process = True
            self.toggle_play_pause()
            return

        if self.preview_process is None or self.preview_hwnd is None:
            return

        # Smooth native pause: leave FFplay alive and frozen. No black loading
        # card, no JPEG extraction, no process teardown.
        paused_at = self.current_preview_position()
        if send_space_to_window(self.preview_hwnd):
            self.preview_paused = True
            self.paused_seek_without_process = False
            self.preview_should_resume_paused = False
            self.set_seek_position(paused_at)
            self.preview_start_position = max(0.0, float(paused_at))
            self.preview_started_at_monotonic = None
            self.pause_started_at_monotonic = None
            self.total_pause_seconds = 0.0
            self.preview_button.config(text="Play", state=tk.NORMAL)
            self.play_pause_button.config(text="Play", state=tk.NORMAL)
            self.set_busy(False)
            self.set_status(f"Preview paused at {self.format_seconds(paused_at)}. Click Play to resume.")
            return

        # Fallback: old reliable pause.
        self.pause_preview_at_seek_position(paused_at)

    def stop_preview(self):
        if self.crop_selection_active:
            self.cancel_crop_selection(resume_preview=False)

        had_active_preview = (
            self.preview_process is not None
            or self.preview_generation_process is not None
            or self.paused_seek_without_process
        )

        self.preview_stop_requested = True
        self.preview_session_id += 1

        if self.preview_refresh_after_id is not None:
            try:
                self.root.after_cancel(self.preview_refresh_after_id)
            except Exception:
                pass
            self.preview_refresh_after_id = None

        if self.scrub_frame_after_id is not None:
            try:
                self.root.after_cancel(self.scrub_frame_after_id)
            except Exception:
                pass
            self.scrub_frame_after_id = None

        for after_id in self.preview_anchor_after_ids:
            try:
                self.root.after_cancel(after_id)
            except Exception:
                pass
        self.preview_anchor_after_ids = []

        self.preview_refresh_pending = False
        self.preview_end_frame_displayed = False
        self.preview_should_resume_paused = False
        self.paused_seek_without_process = False
        self.keep_paused_frame_until_first_frame = False
        self.preview_first_frame_seen = False
        self.preview_ended_at_eof = False
        self.hide_paused_frame()

        if self.paused_frame_process is not None:
            try:
                self.paused_frame_process.kill()
            except Exception:
                pass
            self.paused_frame_process = None

        self.kill_preview_pipeline()

        self.preview_paused = False

        self.preview_button.config(text="Play")
        self.play_pause_button.config(text="Pause", state=tk.DISABLED)
        self.refresh_playback_button_state()

        if not self.is_exporting:
            self.set_busy(False)
            self.set_status("Preview stopped.")
            if had_active_preview:
                self.log("Preview stopped.")

    def cleanup_preview_temp_file(self):
        try:
            if self.preview_temp_path and Path(self.preview_temp_path).exists():
                Path(self.preview_temp_path).unlink()
        except Exception:
            pass

        self.preview_temp_path = None
        self.preview_temp_is_ready = False
        self.preview_hwnd = None

    # ========================================================
    # Export
    # ========================================================

    def make_og_res_output_path(
        self,
        compressed_output_path: str | Path,
        compression_target_mb: float | None,
        compression_resolution_label: str | None,
    ) -> Path:
        """Return a clear companion filename beside the compressed export."""
        compressed_path = Path(compressed_output_path).resolve()
        stem = compressed_path.stem

        if compression_target_mb is not None and compression_resolution_label:
            marker = f"_compressed_{compression_target_mb:g}mb_{compression_resolution_label}"
            if marker in stem:
                stem = stem.replace(marker, "_og_res", 1)
            else:
                stem = f"{stem}_og_res"
        else:
            stem = f"{stem}_og_res"

        candidate = compressed_path.with_name(stem + compressed_path.suffix)

        # Never overwrite the loaded source or the compressed destination, even
        # if the user manually chooses an unusual filename in the Save dialog.
        forbidden = {compressed_path}
        if self.video_path:
            forbidden.add(Path(self.video_path).resolve())
        if candidate in forbidden:
            candidate = compressed_path.with_name(
                compressed_path.stem + "_youtube_og_res" + compressed_path.suffix
            )

        return candidate

    def export_video_dialog(self):
        if not self.video_path:
            messagebox.showwarning("No video loaded", "Please load a video file first.")
            return

        if not FFMPEG:
            messagebox.showerror("Missing ffmpeg", "ffmpeg was not found.")
            return

        try:
            filter_complex = self.build_audio_filter()
        except ValueError as exc:
            messagebox.showwarning("No tracks selected", str(exc))
            return

        try:
            compression_target_mb = self.get_compression_target_mb()
        except ValueError as exc:
            messagebox.showwarning("Invalid compression target", str(exc))
            return

        compression_resolution_label = (
            self.get_compression_resolution_label()
            if compression_target_mb is not None
            else None
        )
        keep_og_res_clip = bool(
            compression_target_mb is not None and self.og_res_clip_var.get()
        )

        try:
            timestamp_watermark = self.get_timestamp_watermark_settings()
        except ValueError as exc:
            messagebox.showwarning("Invalid timestamp watermark", str(exc))
            return

        try:
            crop_rect = self.get_active_crop_rect(require_selection=True)
        except ValueError as exc:
            messagebox.showwarning("Invalid crop", str(exc))
            return

        source = Path(self.video_path)

        OUTPUTS_DIR.mkdir(exist_ok=True)

        trim_start, trim_end = self.get_active_trim_points()
        trim_suffix = "_trimmed" if (trim_start is not None or trim_end is not None) else ""
        compression_suffix = (
            f"_compressed_{compression_target_mb:g}mb_{compression_resolution_label}"
            if compression_target_mb is not None
            else ""
        )
        crop_suffix = "_cropped" if crop_rect is not None else ""
        watermark_suffix = "_timestamp" if timestamp_watermark is not None else ""
        default_output = OUTPUTS_DIR / f"{source.stem}_mixed_audio{trim_suffix}{compression_suffix}{crop_suffix}{watermark_suffix}.mp4"

        output_path = filedialog.asksaveasfilename(
            title="Save merged video as",
            initialdir=str(OUTPUTS_DIR),
            initialfile=default_output.name,
            defaultextension=".mp4",
            filetypes=[
                ("MP4 video", "*.mp4"),
                ("MKV video", "*.mkv"),
                ("All files", "*.*"),
            ],
        )

        if not output_path:
            return

        output_path_obj = Path(output_path).resolve()
        og_res_output_path_obj = (
            self.make_og_res_output_path(
                output_path_obj,
                compression_target_mb,
                compression_resolution_label,
            )
            if keep_og_res_clip
            else None
        )

        if output_path_obj == source:
            messagebox.showerror(
                "Invalid output",
                "The output file cannot be the same as the source video.",
            )
            return

        self.stop_preview()

        self.update_trim_info()

        self.is_exporting = True
        self.stop_export_button.config(state=tk.NORMAL)
        self.set_busy(True)

        if compression_target_mb is not None:
            if keep_og_res_clip:
                self.set_status("Exporting OG-resolution clip before Discord compression...")
            else:
                self.set_status(f"Compressing merged video to under {compression_target_mb:g} MB (Windows/Explorer/Discord)...")
            self.log(
                f"Export requested with compression target under {compression_target_mb:g} MB "
                f"(Windows/Explorer/Discord) using H.265 NVENC, {compression_resolution_label} max resolution, "
                f"preserved FPS, and 64 kbps AAC audio."
            )
            if keep_og_res_clip and og_res_output_path_obj is not None:
                self.log(
                    f"OG res clip enabled. Full-resolution YouTube copy will be saved first: "
                    f"{og_res_output_path_obj}"
                )
        elif trim_start is not None or trim_end is not None:
            self.set_status("Exporting trimmed merged video...")
            self.log("Export requested with trim enabled.")
        else:
            self.set_status("Exporting merged video...")
            self.log("Export requested.")

        if trim_start is not None or trim_end is not None:
            trim_start_text = self.format_seconds(trim_start) if trim_start is not None else "start"
            trim_end_text = self.format_seconds(trim_end) if trim_end is not None else "end"
            self.log(f"Trim range: {trim_start_text} to {trim_end_text}.")

        if crop_rect is not None:
            crop_x, crop_y, crop_width, crop_height = crop_rect
            self.log(f"Video crop: {crop_width} x {crop_height} at {crop_x},{crop_y}.")

        if timestamp_watermark is not None:
            timestamp_text, watermark_duration_seconds = timestamp_watermark
            self.log(
                f"Timestamp watermark: {timestamp_text}, bottom-left, "
                f"fades out after {int(round(watermark_duration_seconds * 1000))} ms."
            )

        self.log(f"Compressed output path: {output_path_obj}" if compression_target_mb is not None else f"Output path: {output_path_obj}")
        if og_res_output_path_obj is not None:
            self.log(f"OG-resolution output path: {og_res_output_path_obj}")

        self.export_thread = threading.Thread(
            target=self.export_worker,
            args=(
                filter_complex,
                str(output_path_obj),
                trim_start,
                trim_end,
                compression_target_mb,
                compression_resolution_label,
                timestamp_watermark,
                crop_rect,
                str(og_res_output_path_obj) if og_res_output_path_obj is not None else None,
            ),
            daemon=True,
        )
        self.export_thread.start()

    def export_progress_duration(
        self,
        trim_start: float | None = None,
        trim_end: float | None = None,
    ) -> float:
        full_duration = self.total_duration_seconds or 0

        if trim_start is not None or trim_end is not None:
            effective_start = trim_start or 0
            effective_end = trim_end or full_duration
            return max(0.0, effective_end - effective_start)

        return max(0.0, full_duration)

    def add_export_input_args(
        self,
        cmd: list[str],
        trim_start: float | None = None,
        trim_end: float | None = None,
    ):
        # Fast stream-copy video trimming. Putting -ss before -i avoids
        # re-encoding in normal exports. Compression exports re-encode video,
        # but this still keeps seeking responsive on long files.
        if trim_start is not None and trim_start > 0:
            cmd.extend(["-ss", f"{trim_start:.3f}"])

        cmd.extend(["-i", self.video_path])

        if trim_end is not None:
            if trim_start is not None and trim_start > 0:
                trim_duration = max(0.001, trim_end - trim_start)
                cmd.extend(["-t", f"{trim_duration:.3f}"])
            else:
                cmd.extend(["-to", f"{trim_end:.3f}"])

    def build_standard_export_command(
        self,
        filter_complex: str,
        output_path: str,
        trim_start: float | None = None,
        trim_end: float | None = None,
        timestamp_watermark: tuple[str, float] | None = None,
        crop_rect: tuple[int, int, int, int] | None = None,
    ) -> list[str]:
        cmd = [
            FFMPEG,
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
        ]

        self.add_export_input_args(cmd, trim_start, trim_end)

        cmd.extend(
            [
                "-filter_complex",
                filter_complex,

                "-map",
                "0:v:0?",
                "-map",
                "[aout]",
            ]
        )

        video_filters = []
        if crop_rect is not None:
            video_filters.append(self.build_crop_filter(crop_rect))
        if timestamp_watermark is not None:
            timestamp_text, duration_seconds = timestamp_watermark
            video_filters.append(self.build_timestamp_watermark_filter(timestamp_text, duration_seconds))

        if video_filters:
            cmd.extend(
                [
                    "-vf",
                    ",".join(video_filters),
                    "-c:v",
                    "libx264",
                    "-preset",
                    "medium",
                    "-crf",
                    "18",
                    "-pix_fmt",
                    "yuv420p",
                ]
            )
        else:
            cmd.extend(["-c:v", "copy"])

        cmd.extend(
            [
                "-c:a",
                "aac",
                "-b:a",
                "192k",
            ]
        )

        if Path(output_path).suffix.lower() in {".mp4", ".mov", ".m4v"}:
            cmd.extend(["-movflags", "+faststart"])

        cmd.extend(
            [
                "-nostats",
                "-progress",
                "pipe:1",
                output_path,
            ]
        )

        return cmd

    def compression_bitrates_for_budget(
        self,
        budget_mb: float,
        duration_seconds: float,
    ) -> tuple[int, int, float]:
        if duration_seconds <= 0:
            raise ValueError("Cannot compress to a target size because the video duration is unknown.")

        budget_bytes = max(1, int(budget_mb * WINDOWS_MB_BYTES))
        total_kbps = (budget_bytes * 8) / duration_seconds / 1000

        # Reserve a little room for the MP4/MKV container and bitrate overshoot.
        overhead_kbps = max(10, int(total_kbps * 0.04))

        # Discord-sized exports need the bits more on video than audio. Keep
        # compressed audio fixed and predictable at 64 kbps so the remaining
        # target budget can be spent on video.
        audio_kbps = COMPRESSION_DEFAULT_AUDIO_KBPS

        video_kbps = int(total_kbps - audio_kbps - overhead_kbps)

        if video_kbps < 50:
            raise ValueError(
                "This target is too small for the clip length. Try a larger MB limit, "
                "a shorter trim, or a smaller source clip."
            )

        return video_kbps, audio_kbps, total_kbps

    def build_compressed_export_command(
        self,
        filter_complex: str,
        output_path: str,
        trim_start: float | None,
        trim_end: float | None,
        budget_mb: float,
        duration_seconds: float,
        compression_resolution_label: str | None,
        timestamp_watermark: tuple[str, float] | None = None,
        crop_rect: tuple[int, int, int, int] | None = None,
    ) -> tuple[list[str], int, int, float]:
        video_kbps, audio_kbps, total_kbps = self.compression_bitrates_for_budget(
            budget_mb,
            duration_seconds,
        )
        max_width, max_height, _ = self.get_compression_resolution_limit(compression_resolution_label)
        video_filters = []
        if crop_rect is not None:
            video_filters.append(self.build_crop_filter(crop_rect))
        video_filters.append(
            f"scale=w='min({max_width},iw)':"
            f"h='min({max_height},ih)':"
            "force_original_aspect_ratio=decrease:"
            "force_divisible_by=2,setsar=1"
        )

        if timestamp_watermark is not None:
            timestamp_text, watermark_duration_seconds = timestamp_watermark
            video_filters.append(
                self.build_timestamp_watermark_filter(
                    timestamp_text,
                    watermark_duration_seconds,
                )
            )

        video_filter = ",".join(video_filters)

        cmd = [
            FFMPEG,
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
        ]

        self.add_export_input_args(cmd, trim_start, trim_end)

        cmd.extend(
            [
                "-filter_complex",
                filter_complex,

                "-map",
                "0:v:0?",
                "-map",
                "[aout]",

                "-vf",
                video_filter,

                "-c:v",
                "hevc_nvenc",
                "-preset",
                "slow",
                "-rc",
                "cbr",
                "-b:v",
                f"{video_kbps}k",
                "-maxrate",
                f"{video_kbps}k",
                "-bufsize",
                f"{max(video_kbps, 100)}k",
                "-pix_fmt",
                "yuv420p",

                "-c:a",
                "aac",
                "-b:a",
                f"{audio_kbps}k",
                "-ac",
                "2",
            ]
        )

        if Path(output_path).suffix.lower() in {".mp4", ".mov", ".m4v"}:
            cmd.extend(["-tag:v", "hvc1", "-movflags", "+faststart"])

        cmd.extend(
            [
                "-nostats",
                "-progress",
                "pipe:1",
                output_path,
            ]
        )

        return cmd, video_kbps, audio_kbps, total_kbps

    def build_compressed_rendered_file_command(
        self,
        input_path: str,
        output_path: str,
        budget_mb: float,
        duration_seconds: float,
        compression_resolution_label: str | None,
    ) -> tuple[list[str], int, int, float]:
        """Compress a completed OG-resolution export without applying edits twice."""
        video_kbps, audio_kbps, total_kbps = self.compression_bitrates_for_budget(
            budget_mb,
            duration_seconds,
        )
        max_width, max_height, _ = self.get_compression_resolution_limit(
            compression_resolution_label
        )
        video_filter = (
            f"scale=w='min({max_width},iw)':"
            f"h='min({max_height},ih)':"
            "force_original_aspect_ratio=decrease:"
            "force_divisible_by=2,setsar=1"
        )

        cmd = [
            FFMPEG,
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-i",
            input_path,
            "-map",
            "0:v:0",
            "-map",
            "0:a:0?",
            "-vf",
            video_filter,
            "-c:v",
            "hevc_nvenc",
            "-preset",
            "slow",
            "-rc",
            "cbr",
            "-b:v",
            f"{video_kbps}k",
            "-maxrate",
            f"{video_kbps}k",
            "-bufsize",
            f"{max(video_kbps, 100)}k",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-b:a",
            f"{audio_kbps}k",
            "-ac",
            "2",
        ]

        if Path(output_path).suffix.lower() in {".mp4", ".mov", ".m4v"}:
            cmd.extend(["-tag:v", "hvc1", "-movflags", "+faststart"])

        cmd.extend(["-nostats", "-progress", "pipe:1", output_path])
        return cmd, video_kbps, audio_kbps, total_kbps

    def run_export_command(
        self,
        cmd: list[str],
        progress_duration: float,
        progress_label: str,
    ) -> tuple[int, str]:
        self.export_process = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            creationflags=CREATE_NO_WINDOW,
        )

        last_percentage = -1

        if self.export_process.stdout:
            for line in self.export_process.stdout:
                line = line.strip()

                if line.startswith("out_time_ms=") and progress_duration > 0:
                    try:
                        out_time_ms = int(line.split("=", 1)[1])
                        current_seconds = out_time_ms / 1_000_000
                        percentage = int((current_seconds / progress_duration) * 100)
                        percentage = max(0, min(100, percentage))

                        if percentage != last_percentage:
                            last_percentage = percentage
                            self.ui(self.set_status, f"{progress_label} {percentage}%")
                    except Exception:
                        pass

                elif line == "progress=end":
                    # Do not leave the preview seekbar at exact EOF. Starting
                    # FFplay from EOF can produce a black/no-frame preview after
                    # export. reset_preview_after_export() chooses the safe
                    # post-export seek position.
                    pass

        return_code = self.export_process.wait()

        stderr_text = ""
        if self.export_process.stderr:
            stderr_text = self.export_process.stderr.read()

        self.export_process = None
        return return_code, stderr_text

    def export_worker(
        self,
        filter_complex: str,
        output_path: str,
        trim_start: float | None = None,
        trim_end: float | None = None,
        compression_target_mb: float | None = None,
        compression_resolution_label: str | None = None,
        timestamp_watermark: tuple[str, float] | None = None,
        crop_rect: tuple[int, int, int, int] | None = None,
        og_res_output_path: str | None = None,
    ):
        try:
            progress_duration = self.export_progress_duration(trim_start, trim_end)
            full_duration = self.total_duration_seconds or 0

            if compression_target_mb is None:
                cmd = self.build_standard_export_command(
                    filter_complex,
                    output_path,
                    trim_start,
                    trim_end,
                    timestamp_watermark,
                    crop_rect,
                )

                if crop_rect is not None or timestamp_watermark is not None:
                    effects = []
                    if crop_rect is not None:
                        effects.append("crop")
                    if timestamp_watermark is not None:
                        effects.append("timestamp watermark")
                    self.ui(self.log, f"Starting standard export: {' + '.join(effects)} + AAC mixed audio.")
                else:
                    self.ui(self.log, "Starting standard export: video copy + AAC mixed audio.")
                return_code, stderr_text = self.run_export_command(
                    cmd,
                    progress_duration,
                    "Exporting...",
                )

                if return_code != 0:
                    if self.is_exporting:
                        self.ui(
                            messagebox.showerror,
                            "Export Error",
                            "FFmpeg export failed.\n\n"
                            + (stderr_text[-3000:] if stderr_text else "No FFmpeg error output."),
                        )
                    return

                self.ui(self.reset_preview_after_export, trim_start)

                self.ui(self.set_status, f"Export complete: {output_path}")
                self.ui(self.log, f"Export complete: {output_path}")
                self.ui(
                    messagebox.showinfo,
                    "Export complete",
                    f"Saved:\n\n{output_path}",
                )
                self.ui(self.reveal_file, output_path)
                return

            if progress_duration <= 0:
                raise ValueError("Cannot compress to a target size because the video duration is unknown.")

            compression_input_path: str | None = None
            if og_res_output_path:
                og_path = Path(og_res_output_path).resolve()
                og_path.parent.mkdir(parents=True, exist_ok=True)
                self.ui(self.set_status, "Exporting OG-resolution YouTube clip...")
                self.ui(
                    self.log,
                    "Rendering the full-resolution companion clip before compression. "
                    "The compressed Discord copy will be created from this completed file.",
                )

                og_cmd = self.build_standard_export_command(
                    filter_complex,
                    str(og_path),
                    trim_start,
                    trim_end,
                    timestamp_watermark,
                    crop_rect,
                )
                og_return_code, og_stderr_text = self.run_export_command(
                    og_cmd,
                    progress_duration,
                    "Exporting OG res clip...",
                )

                if not self.is_exporting:
                    try:
                        og_path.unlink(missing_ok=True)
                    except Exception:
                        pass
                    self.ui(self.log, "Export cancelled while creating the OG-resolution clip.")
                    return

                if og_return_code != 0:
                    try:
                        og_path.unlink(missing_ok=True)
                    except Exception:
                        pass
                    self.ui(
                        messagebox.showerror,
                        "OG Resolution Export Error",
                        "The full-resolution companion clip could not be created, so compression was not started.\n\n"
                        + (og_stderr_text[-3000:] if og_stderr_text else "No FFmpeg error output."),
                    )
                    return

                compression_input_path = str(og_path)
                self.ui(self.log, f"OG-resolution YouTube clip saved: {og_path}")
                self.ui(self.set_status, "OG-resolution clip saved. Starting Discord compression...")

            _, _, compression_resolution_label = self.get_compression_resolution_limit(compression_resolution_label)

            target_limit_bytes = int(compression_target_mb * WINDOWS_MB_BYTES)
            target_fill_bytes = int(target_limit_bytes * COMPRESSION_TARGET_FILL_RATIO)
            target_limit_mb = target_limit_bytes / WINDOWS_MB_BYTES

            budget_mb = float(compression_target_mb)
            lower_budget_mb: float | None = None
            upper_budget_mb: float | None = None

            last_error = ""
            stop_reason = ""
            final_size_bytes = 0
            best_size_bytes = 0
            best_temp_path: str | None = None
            temp_paths: list[str] = []

            self.ui(
                self.log,
                (
                    f"Compression tuning target: keep the best file under {target_limit_mb:.2f} MB in Windows/Discord "
                    f"and retry if it lands below {target_fill_bytes / WINDOWS_MB_BYTES:.2f} MB in Windows/Discord."
                ),
            )

            try:
                for attempt in range(1, COMPRESSION_MAX_ATTEMPTS + 1):
                    if not self.is_exporting:
                        self.ui(self.log, "Export cancelled.")
                        return

                    if budget_mb < MIN_COMPRESSION_BUDGET_MB:
                        stop_reason = "The bitrate budget became too small to continue."
                        self.ui(self.log, f"Compression stopped: {stop_reason}")
                        break

                    suffix = Path(output_path).suffix or ".mp4"
                    temp_file = tempfile.NamedTemporaryFile(delete=False, suffix=suffix)
                    temp_output_path = temp_file.name
                    temp_file.close()
                    temp_paths.append(temp_output_path)

                    try:
                        if compression_input_path is not None:
                            cmd, video_kbps, audio_kbps, total_kbps = self.build_compressed_rendered_file_command(
                                compression_input_path,
                                temp_output_path,
                                budget_mb,
                                progress_duration,
                                compression_resolution_label,
                            )
                        else:
                            cmd, video_kbps, audio_kbps, total_kbps = self.build_compressed_export_command(
                                filter_complex,
                                temp_output_path,
                                trim_start,
                                trim_end,
                                budget_mb,
                                progress_duration,
                                compression_resolution_label,
                                timestamp_watermark,
                                crop_rect,
                            )
                    except ValueError as exc:
                        stop_reason = str(exc)
                        self.ui(self.log, f"Compression stopped: {stop_reason}")
                        break

                    self.ui(
                        self.log,
                        (
                            f"Compression attempt {attempt}/{COMPRESSION_MAX_ATTEMPTS}: "
                            f"encode budget {budget_mb:.2f} MB internal, video {video_kbps} kbps, "
                            f"audio {audio_kbps} kbps. Video is capped to {compression_resolution_label} if needed; FPS is preserved."
                        ),
                    )

                    return_code, stderr_text = self.run_export_command(
                        cmd,
                        progress_duration,
                        f"Compressing attempt {attempt}...",
                    )

                    if not self.is_exporting:
                        self.ui(self.log, "Export cancelled.")
                        return

                    if return_code != 0:
                        last_error = stderr_text[-3000:] if stderr_text else "No FFmpeg error output."
                        break

                    try:
                        final_size_bytes = Path(temp_output_path).stat().st_size
                    except Exception:
                        final_size_bytes = 0

                    final_size_mb = final_size_bytes / WINDOWS_MB_BYTES if final_size_bytes else 0
                    final_size_text = format_windows_discord_size(final_size_bytes)

                    self.ui(
                        self.log,
                        f"Compression attempt {attempt} finished at {final_size_text}. Limit is {target_limit_mb:.2f} MB in Windows/Discord.",
                    )

                    if final_size_bytes and final_size_bytes <= target_limit_bytes:
                        lower_budget_mb = budget_mb

                        if final_size_bytes > best_size_bytes:
                            if best_temp_path and best_temp_path != temp_output_path:
                                try:
                                    Path(best_temp_path).unlink(missing_ok=True)
                                except Exception:
                                    pass
                            best_size_bytes = final_size_bytes
                            best_temp_path = temp_output_path
                        else:
                            try:
                                Path(temp_output_path).unlink(missing_ok=True)
                            except Exception:
                                pass

                        if final_size_bytes >= target_fill_bytes:
                            shutil.copy2(best_temp_path, output_path)

                            self.ui(self.reset_preview_after_export, trim_start)

                            best_size_text = format_windows_discord_size(best_size_bytes)
                            self.ui(
                                self.set_status,
                                f"Export complete: {output_path} ({best_size_text})",
                            )
                            self.ui(
                                self.log,
                                (
                                    f"Compression succeeded at {best_size_text} after {attempt} attempt(s), "
                                    f"using the closest successful file under {target_limit_mb:.2f} MB in Windows/Discord."
                                ),
                            )
                            completion_message = (
                                f"Compressed Discord clip:\n\n{output_path}\n\nSize: {best_size_text}"
                            )
                            if og_res_output_path:
                                completion_message += (
                                    f"\n\nOG-resolution YouTube clip:\n\n{og_res_output_path}"
                                )
                                self.ui(
                                    self.log,
                                    f"Both exports are ready. OG-resolution clip: {og_res_output_path}",
                                )
                            self.ui(
                                messagebox.showinfo,
                                "Export complete",
                                completion_message,
                            )
                            # Keep existing behavior: Explorer selects the compressed clip.
                            self.ui(self.reveal_file, output_path)
                            return

                        if upper_budget_mb is not None:
                            next_budget_mb = (budget_mb + upper_budget_mb) / 2
                        else:
                            desired_bytes = max(target_fill_bytes, int(target_limit_bytes * 0.99))
                            ratio = desired_bytes / final_size_bytes if final_size_bytes else 1.0
                            next_budget_mb = budget_mb * ratio

                        next_budget_mb = max(budget_mb + COMPRESSION_BUDGET_EPSILON_MB, next_budget_mb)
                        self.ui(
                            self.log,
                            (
                                f"File is under the limit but leaves room unused. "
                                f"Retrying with a {next_budget_mb:.2f} MB internal encode budget."
                            ),
                        )

                    else:
                        upper_budget_mb = budget_mb

                        if lower_budget_mb is not None:
                            next_budget_mb = (lower_budget_mb + budget_mb) / 2
                        else:
                            if final_size_bytes:
                                ratio = target_fill_bytes / final_size_bytes
                                next_budget_mb = budget_mb * ratio
                            else:
                                next_budget_mb = budget_mb - COMPRESSION_RETRY_STEP_MB

                            next_budget_mb = min(next_budget_mb, budget_mb - COMPRESSION_BUDGET_EPSILON_MB)

                        self.ui(
                            self.log,
                            (
                                f"File is too large. Retrying with a {next_budget_mb:.2f} MB internal encode budget "
                                f"while keeping the best previous under-limit file."
                            ),
                        )

                    if abs(next_budget_mb - budget_mb) < COMPRESSION_BUDGET_EPSILON_MB:
                        stop_reason = "Further bitrate tuning would barely change the result."
                        self.ui(self.log, f"Compression stopped: {stop_reason}")
                        break

                    budget_mb = next_budget_mb

                if best_temp_path and best_size_bytes:
                    shutil.copy2(best_temp_path, output_path)

                    self.ui(self.reset_preview_after_export, trim_start)

                    best_size_text = format_windows_discord_size(best_size_bytes)
                    self.ui(
                        self.set_status,
                        f"Export complete: {output_path} ({best_size_text})",
                    )
                    self.ui(
                        self.log,
                        (
                            f"Compression finished using the best successful attempt: {best_size_text} "
                            f"under the {target_limit_mb:.2f} MB in Windows/Discord limit."
                        ),
                    )
                    completion_message = (
                        f"Compressed Discord clip:\n\n{output_path}\n\nSize: {best_size_text}"
                    )
                    if og_res_output_path:
                        completion_message += (
                            f"\n\nOG-resolution YouTube clip:\n\n{og_res_output_path}"
                        )
                        self.ui(
                            self.log,
                            f"Both exports are ready. OG-resolution clip: {og_res_output_path}",
                        )
                    self.ui(
                        messagebox.showinfo,
                        "Export complete",
                        completion_message,
                    )
                    # Keep existing behavior: Explorer selects the compressed clip.
                    self.ui(self.reveal_file, output_path)
                    return

            finally:
                for temp_path in temp_paths:
                    if temp_path != best_temp_path:
                        try:
                            Path(temp_path).unlink(missing_ok=True)
                        except Exception:
                            pass
                if best_temp_path:
                    try:
                        Path(best_temp_path).unlink(missing_ok=True)
                    except Exception:
                        pass

            if last_error:
                og_note = (
                    f"\n\nThe OG-resolution clip was still saved here:\n{og_res_output_path}"
                    if og_res_output_path
                    else ""
                )
                self.ui(
                    messagebox.showerror,
                    "Compression Error",
                    "FFmpeg compression failed.\n\n"
                    "This usually means hevc_nvenc is unavailable, the NVIDIA driver/GPU does not support it, "
                    "or FFmpeg rejected the NVENC settings.\n\n"
                    + last_error
                    + og_note,
                )
            else:
                final_size_text = format_windows_discord_size(final_size_bytes)
                extra_reason = f"\n\nReason: {stop_reason}" if stop_reason else ""
                og_note = (
                    f"\n\nThe OG-resolution clip was still saved here:\n{og_res_output_path}"
                    if og_res_output_path
                    else ""
                )
                self.ui(
                    messagebox.showerror,
                    "Compression Target Not Reached",
                    f"The output could not be compressed below {compression_target_mb:g} MB in Windows/Discord.\n\n"
                    f"Last size: {final_size_text}"
                    f"{extra_reason}\n\n"
                    "Try trimming the clip shorter or using a larger MB target."
                    + og_note,
                )

        except Exception as exc:
            self.ui(
                messagebox.showerror,
                "Export Error",
                f"Export failed:\n\n{exc}",
            )
            self.ui(self.log, f"Export failed: {exc}")

        finally:
            self.export_process = None
            self.is_exporting = False
            self.ui(self.stop_export_button.config, state=tk.DISABLED)
            self.ui(self.set_busy, False)
            self.ui(self.ensure_horizontal_layout)
            self.root.after(150, self.ensure_horizontal_layout)
            self.ui(self.refresh_playback_button_state)

    def cancel_export(self):
        if self.export_process is not None:
            try:
                self.export_process.terminate()
            except Exception:
                pass

        self.is_exporting = False
        self.stop_export_button.config(state=tk.DISABLED)
        self.set_status("Export cancelled.")

    def reveal_file(self, path: str):
        try:
            path_obj = Path(path).resolve()

            if IS_WINDOWS:
                # Explorer's /select switch is most reliable when passed as one
                # Windows command line with the selected path quoted after the
                # comma. Passing "/select," and the path as separate argv items
                # often opens a default folder instead of selecting the file.
                selected_path = os.path.normpath(str(path_obj))
                try:
                    subprocess.Popen(
                        f'explorer.exe /select,"{selected_path}"',
                        creationflags=CREATE_NO_WINDOW,
                    )
                except Exception:
                    subprocess.Popen(
                        ["explorer.exe", os.path.normpath(str(path_obj.parent))],
                        creationflags=CREATE_NO_WINDOW,
                    )
            elif sys.platform == "darwin":
                subprocess.Popen(["open", "-R", str(path_obj)])
            else:
                subprocess.Popen(["xdg-open", str(path_obj.parent)])
        except Exception:
            pass
        finally:
            try:
                self.root.after(0, self.ensure_horizontal_layout)
                self.root.after(100, self.ensure_horizontal_layout)
            except Exception:
                pass

    # ========================================================
    # Fuse Clips launcher
    # ========================================================

    def launch_fuse_clips(self):
        """
        Open Fuse Clips from this same source file / executable.

        A separate process is intentional: ClipToolbox and Fuse Clips keep
        independent Tk event loops, FFmpeg jobs, windows, and application state.
        Fuse Clips implementation itself remains clearly separated later in
        this file under the FUSE CLIPS section.
        """
        if getattr(sys, "frozen", False):
            command = [sys.executable, FUSE_CLIPS_MODE_FLAG]
            working_directory = BASE_DIR
        else:
            command = [
                sys.executable,
                str(Path(__file__).resolve()),
                FUSE_CLIPS_MODE_FLAG,
            ]
            working_directory = Path(__file__).resolve().parent

        try:
            subprocess.Popen(
                command,
                cwd=str(working_directory),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=CREATE_NO_WINDOW,
                close_fds=True,
            )
            self.log("Opened the integrated Fuse Clips in a separate process.")
        except Exception as exc:
            self.log(f"Could not open Fuse Clips: {exc}")
            messagebox.showerror(
                "Could not open Fuse Clips",
                f"Fuse Clips could not be started.\n\n{exc}",
            )

    # ========================================================
    # Closing
    # ========================================================

    def on_close(self):
        self.hide_seekbar_marker_widgets()
        self.stop_crop_selection_process()
        self.stop_preview()

        if self.export_process is not None:
            should_quit = messagebox.askyesno(
                "Export in progress",
                "An export is still running. Quit anyway?",
            )

            if not should_quit:
                return

            try:
                self.export_process.terminate()
            except Exception:
                pass

        self.cleanup_preview_temp_file()
        self.root.destroy()

    # ========================================================
    # Utility
    # ========================================================

    @staticmethod
    def compact_track_label(label: str) -> str:
        label = str(label or "")
        if len(label) <= AUDIO_LABEL_MAX_CHARS:
            return label
        return label[: max(0, AUDIO_LABEL_MAX_CHARS - 3)].rstrip() + "..."

    @staticmethod
    def format_seconds(seconds: float | None) -> str:
        if seconds is None:
            return "0:00"

        seconds = int(max(0, seconds))
        hours = seconds // 3600
        minutes = (seconds % 3600) // 60
        secs = seconds % 60

        if hours:
            return f"{hours}:{minutes:02d}:{secs:02d}"

        return f"{minutes}:{secs:02d}"



# ============================================================================
# FUSE CLIPS - BEGIN
# ============================================================================
# This is the complete secondary application. It deliberately uses prefixed
# names and is launched in a separate process through FUSE_CLIPS_MODE_FLAG.
# Changes inside this section do not alter AudioTrackMergerApp / ClipToolbox.

FUSE_CLIPS_APP_NAME = "Fuse Clips"
FUSE_CLIPS_BUILD_ID = "fuse-clips-integrated-og-res-2026-08-02"
FUSE_CLIPS_VIDEO_EXTENSIONS = {
    ".mp4", ".mov", ".mkv", ".avi", ".webm", ".m4v", ".mts", ".m2ts", ".wmv"
}

@dataclass
class FuseClipInfo:
    path: Path
    duration: float
    width: int
    height: int
    fps: float
    has_audio: bool


def fuse_clips_parse_rate(value: str | None) -> float:
    if not value or value in {"0/0", "N/A"}:
        return 30.0
    try:
        return float(Fraction(value))
    except Exception:
        return 30.0


def fuse_clips_even(value: int) -> int:
    value = max(2, int(value))
    return value if value % 2 == 0 else value - 1


class FuseClipsApp:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.clips: list[Path] = []
        self.drag_index: int | None = None
        self.export_process: subprocess.Popen | None = None
        self.exporting = False

        self.fade_ms = tk.StringVar(value="250")
        self.output_4k = tk.BooleanVar(value=False)
        self.status = tk.StringVar(value="Drop video files here")
        self.progress = tk.DoubleVar(value=0.0)

        self.build_ui()
        self.enable_drop()
        self.check_tools()
        self.log(f"Started {FUSE_CLIPS_BUILD_ID}. Live FFmpeg logging is enabled.")

    def build_ui(self):
        self.root.title(FUSE_CLIPS_APP_NAME)
        self.root.geometry("1080x560")
        self.root.minsize(820, 400)

        outer = ttk.Frame(self.root, padding=12)
        outer.pack(fill=tk.BOTH, expand=True)

        body = ttk.Frame(outer)
        body.pack(fill=tk.BOTH, expand=True)

        main_column = ttk.Frame(body)
        main_column.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        log_column = ttk.LabelFrame(body, text="Activity log", width=350)
        log_column.pack(side=tk.RIGHT, fill=tk.BOTH, padx=(10, 0))
        log_column.pack_propagate(False)

        self.log_text = tk.Text(
            log_column,
            wrap=tk.WORD,
            state=tk.DISABLED,
            font=("Consolas", 9),
            borderwidth=0,
            highlightthickness=0,
        )
        log_scroll = ttk.Scrollbar(log_column, orient=tk.VERTICAL, command=self.log_text.yview)
        self.log_text.configure(yscrollcommand=log_scroll.set)
        self.log_text.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        log_scroll.pack(side=tk.RIGHT, fill=tk.Y)

        top_controls = ttk.Frame(main_column)
        top_controls.pack(fill=tk.X, pady=(0, 8))

        ttk.Label(top_controls, text="Clip order").pack(side=tk.LEFT)
        self.output_4k_button = ttk.Button(
            top_controls,
            text="4K output: OFF",
            command=self.toggle_4k_output,
            width=18,
        )
        self.output_4k_button.pack(side=tk.RIGHT)

        self.listbox = tk.Listbox(
            main_column,
            selectmode=tk.EXTENDED,
            activestyle="none",
            font=("Segoe UI", 11),
            borderwidth=1,
            relief=tk.SOLID,
        )
        self.listbox.pack(fill=tk.BOTH, expand=True)
        self.listbox.bind("<ButtonPress-1>", self.begin_reorder)
        self.listbox.bind("<B1-Motion>", self.drag_reorder)
        self.listbox.bind("<Delete>", lambda _event: self.remove_selected())

        controls = ttk.Frame(main_column)
        controls.pack(fill=tk.X, pady=(10, 0))

        ttk.Button(controls, text="Add clips", command=self.add_dialog).pack(side=tk.LEFT)
        ttk.Button(controls, text="Remove", command=self.remove_selected).pack(side=tk.LEFT, padx=(6, 0))
        ttk.Button(controls, text="Clear", command=self.clear).pack(side=tk.LEFT, padx=(6, 0))

        ttk.Label(controls, text="Crossfade:").pack(side=tk.LEFT, padx=(18, 5))
        fade_entry = ttk.Entry(controls, textvariable=self.fade_ms, width=8)
        fade_entry.pack(side=tk.LEFT)
        ttk.Label(controls, text="ms").pack(side=tk.LEFT, padx=(4, 0))

        self.export_button = ttk.Button(controls, text="Export video", command=self.export_dialog)
        self.export_button.pack(side=tk.RIGHT)

        self.progress_bar = ttk.Progressbar(main_column, variable=self.progress, maximum=100)
        self.progress_bar.pack(fill=tk.X, pady=(10, 4))

        ttk.Label(main_column, textvariable=self.status, anchor="w").pack(fill=tk.X)

        self.root.protocol("WM_DELETE_WINDOW", self.close)

    def toggle_4k_output(self):
        enabled = not self.output_4k.get()
        self.output_4k.set(enabled)
        self.output_4k_button.config(text=f"4K output: {'ON' if enabled else 'OFF'}")
        if enabled:
            self.status.set("4K output enabled - final video will be 3840 x 2160")
            self.log("4K output enabled. Export canvas: 3840x2160.")
        else:
            self.status.set("4K output disabled - output will match the first clip")
            self.log("4K output disabled. Export canvas will match the first clip.")


    def log(self, text: str):
        def write():
            if not hasattr(self, "log_text"):
                return
            timestamp = time.strftime("%H:%M:%S")
            try:
                self.log_text.config(state=tk.NORMAL)
                self.log_text.insert(tk.END, f"[{timestamp}] {text.rstrip()}\n")
                self.log_text.see(tk.END)
                self.log_text.config(state=tk.DISABLED)
            except Exception:
                pass

        if threading.current_thread() is threading.main_thread():
            write()
        else:
            try:
                self.root.after(0, write)
            except Exception:
                pass

    def enable_drop(self):
        if not DND_AVAILABLE:
            self.status.set("Drag-and-drop unavailable; use Add clips")
            return
        for widget in (self.root, self.listbox):
            try:
                widget.drop_target_register(DND_FILES)
                widget.dnd_bind("<<Drop>>", self.on_drop)
            except Exception:
                pass

    def check_tools(self):
        missing = [name for name, value in (("ffmpeg", FFMPEG), ("ffprobe", FFPROBE)) if not value]
        if missing:
            self.status.set("Missing " + ", ".join(missing))
            self.log("Missing required tools: " + ", ".join(missing))
            messagebox.showerror(
                "FFmpeg missing",
                "Could not find: " + ", ".join(missing) + "\n\nExpected them in:\n" + str(FFMPEG_BIN_DIR),
            )
        else:
            self.log(f"FFmpeg: {FFMPEG}")
            self.log(f"FFprobe: {FFPROBE}")
            self.log("Ready. Drop clips into the list or use Add clips.")

    def on_drop(self, event):
        try:
            paths = self.root.tk.splitlist(event.data)
        except Exception:
            paths = [event.data]
        self.add_paths(paths)

    def add_dialog(self):
        paths = filedialog.askopenfilenames(
            title="Choose video clips",
            filetypes=[("Video files", "*.mp4 *.mov *.mkv *.avi *.webm *.m4v *.mts *.m2ts *.wmv"), ("All files", "*.*")],
        )
        self.add_paths(paths)

    def add_paths(self, paths):
        added = 0
        for raw in paths:
            path = Path(str(raw).strip().strip("{}")).expanduser()
            try:
                path = path.resolve()
            except Exception:
                pass
            if path.is_file() and path.suffix.lower() in FUSE_CLIPS_VIDEO_EXTENSIONS:
                self.clips.append(path)
                added += 1
        self.refresh_list()
        if added:
            self.status.set(f"{len(self.clips)} clip{'s' if len(self.clips) != 1 else ''} ready - drag rows to reorder")
            self.log(f"Added {added} clip(s). Total: {len(self.clips)}.")

    def refresh_list(self, selection: list[int] | None = None):
        self.listbox.delete(0, tk.END)
        for index, path in enumerate(self.clips, start=1):
            self.listbox.insert(tk.END, f"{index:02d}.  {path.name}")
        for index in selection or []:
            if 0 <= index < len(self.clips):
                self.listbox.selection_set(index)

    def remove_selected(self):
        selected = list(self.listbox.curselection())
        if not selected:
            return
        for index in reversed(selected):
            del self.clips[index]
        self.refresh_list()
        self.status.set(f"{len(self.clips)} clip{'s' if len(self.clips) != 1 else ''} ready")

    def clear(self):
        if self.exporting:
            return
        self.clips.clear()
        self.refresh_list()
        self.progress.set(0)
        self.status.set("Drop video files here")

    def begin_reorder(self, event):
        self.drag_index = self.listbox.nearest(event.y)

    def drag_reorder(self, event):
        if self.drag_index is None or not self.clips:
            return
        target = self.listbox.nearest(event.y)
        if target == self.drag_index or not (0 <= target < len(self.clips)):
            return
        clip = self.clips.pop(self.drag_index)
        self.clips.insert(target, clip)
        self.drag_index = target
        self.refresh_list([target])
        self.listbox.activate(target)
        self.listbox.see(target)

    def fade_seconds(self) -> float:
        raw = self.fade_ms.get().strip().replace(",", ".")
        try:
            milliseconds = float(raw)
        except ValueError as exc:
            raise ValueError("Crossfade must be a number of milliseconds.") from exc
        if milliseconds < 0:
            raise ValueError("Crossfade cannot be negative.")
        return milliseconds / 1000.0

    def probe(self, path: Path) -> FuseClipInfo:
        cmd = [
            FFPROBE, "-v", "error", "-show_entries",
            "format=duration:stream=index,codec_type,width,height,r_frame_rate",
            "-of", "json", str(path),
        ]
        result = subprocess.run(cmd, capture_output=True, text=True, check=True, creationflags=CREATE_NO_WINDOW)
        data = json.loads(result.stdout)
        duration = float(data.get("format", {}).get("duration") or 0)
        video = next((stream for stream in data.get("streams", []) if stream.get("codec_type") == "video"), None)
        if video is None or duration <= 0:
            raise ValueError(f"Could not read video information from {path.name}")
        return FuseClipInfo(
            path=path,
            duration=duration,
            width=int(video.get("width") or 1920),
            height=int(video.get("height") or 1080),
            fps=fuse_clips_parse_rate(video.get("r_frame_rate")),
            has_audio=any(stream.get("codec_type") == "audio" for stream in data.get("streams", [])),
        )

    def export_dialog(self):
        if self.exporting:
            return
        if not FFMPEG or not FFPROBE:
            messagebox.showerror("FFmpeg missing", "FFmpeg and FFprobe are required.")
            return
        if not self.clips:
            messagebox.showwarning("No clips", "Drop or add at least one video clip.")
            return
        try:
            fade = self.fade_seconds()
        except ValueError as exc:
            messagebox.showwarning("Invalid crossfade", str(exc))
            return

        output_4k = self.output_4k.get()
        suffix = "_stitched_4k.mp4" if output_4k else "_stitched.mp4"
        default_name = self.clips[0].stem + suffix
        output = filedialog.asksaveasfilename(
            title="Save stitched video",
            initialfile=default_name,
            defaultextension=".mp4",
            filetypes=[("MP4 video", "*.mp4")],
        )
        if not output:
            return

        self.exporting = True
        self.export_button.config(state=tk.DISABLED)
        self.output_4k_button.config(state=tk.DISABLED)
        self.log_text.config(state=tk.NORMAL)
        self.log_text.delete("1.0", tk.END)
        self.log_text.config(state=tk.DISABLED)
        self.log(f"Export requested: {output}")
        self.log(
            f"Clips: {len(self.clips)} | Requested crossfade: {fade * 1000:.0f} ms | "
            f"Output: {'3840x2160 (4K)' if output_4k else 'match first clip'}"
        )
        self.progress.set(0)
        self.status.set("Reading clips...")
        threading.Thread(
            target=self.export_worker,
            args=(Path(output), fade, output_4k),
            daemon=True,
        ).start()

    def build_command(
        self,
        infos: list[FuseClipInfo],
        output: Path,
        requested_fade: float,
        output_4k: bool,
    ):
        if output_4k:
            target_width = 3840
            target_height = 2160
        else:
            target_width = fuse_clips_even(infos[0].width)
            target_height = fuse_clips_even(infos[0].height)
        target_fps = min(60.0, max(24.0, infos[0].fps or 30.0))

        max_valid_fade = min((info.duration for info in infos), default=0) * 0.45
        fade = min(requested_fade, max_valid_fade) if len(infos) > 1 else 0.0

        cmd = [FFMPEG, "-hide_banner", "-y"]
        for info in infos:
            cmd.extend(["-i", str(info.path)])

        filters: list[str] = []
        for i, info in enumerate(infos):
            filters.append(
                f"[{i}:v:0]settb=AVTB,setpts=PTS-STARTPTS,fps={target_fps:.6f},"
                f"scale={target_width}:{target_height}:force_original_aspect_ratio=decrease,"
                f"pad={target_width}:{target_height}:(ow-iw)/2:(oh-ih)/2,format=yuv420p[v{i}]"
            )
            if info.has_audio:
                filters.append(
                    f"[{i}:a:0]aformat=sample_rates=48000:channel_layouts=stereo,"
                    f"aresample=async=1:first_pts=0,asetpts=PTS-STARTPTS[a{i}]"
                )
            else:
                filters.append(f"anullsrc=r=48000:cl=stereo,atrim=duration={info.duration:.6f},asetpts=PTS-STARTPTS[a{i}]")

        if len(infos) == 1:
            video_out, audio_out = "v0", "a0"
            total_duration = infos[0].duration
        elif fade <= 0.0005:
            video_inputs = "".join(f"[v{i}][a{i}]" for i in range(len(infos)))
            filters.append(f"{video_inputs}concat=n={len(infos)}:v=1:a=1[vout][aout]")
            video_out, audio_out = "vout", "aout"
            total_duration = sum(info.duration for info in infos)
        else:
            current_video = "v0"
            current_audio = "a0"
            running_duration = infos[0].duration
            for i in range(1, len(infos)):
                offset = max(0.0, running_duration - fade)
                next_video = f"vx{i}"
                next_audio = f"ax{i}"
                filters.append(
                    f"[{current_video}][v{i}]xfade=transition=fade:duration={fade:.6f}:offset={offset:.6f}[{next_video}]"
                )
                filters.append(
                    f"[{current_audio}][a{i}]acrossfade=d={fade:.6f}:c1=tri:c2=tri[{next_audio}]"
                )
                current_video = next_video
                current_audio = next_audio
                running_duration += infos[i].duration - fade
            video_out, audio_out = current_video, current_audio
            total_duration = running_duration

        cmd.extend([
            "-filter_complex", ";".join(filters),
            "-map", f"[{video_out}]", "-map", f"[{audio_out}]",
            "-c:v", "libx264", "-preset", "medium", "-crf", "18",
            "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "192k",
            "-movflags", "+faststart",
            "-progress", "pipe:1", "-nostats",
            str(output),
        ])
        return cmd, max(0.01, total_duration), fade

    def export_worker(self, output: Path, requested_fade: float, output_4k: bool):
        try:
            infos = []
            clip_snapshot = list(self.clips)
            for i, path in enumerate(clip_snapshot, start=1):
                self.root.after(0, self.status.set, f"Reading clip {i} of {len(clip_snapshot)}...")
                self.log(f"Probing clip {i}/{len(clip_snapshot)}: {path.name}")
                info = self.probe(path)
                infos.append(info)
                self.log(
                    f"  duration={info.duration:.3f}s, {info.width}x{info.height}, "
                    f"fps={info.fps:.3f}, audio={'yes' if info.has_audio else 'no'}"
                )

            cmd, total_duration, actual_fade = self.build_command(
                infos, output, requested_fade, output_4k
            )
            self.log(
                "Output resolution: "
                + ("3840x2160 (4K mode)" if output_4k else f"{fuse_clips_even(infos[0].width)}x{fuse_clips_even(infos[0].height)}")
            )
            if actual_fade < requested_fade:
                self.root.after(0, self.status.set, f"Crossfade reduced to {actual_fade * 1000:.0f} ms for short clips...")
                self.log(f"Crossfade reduced to {actual_fade * 1000:.0f} ms because one or more clips are short.")
            else:
                self.root.after(0, self.status.set, "Exporting...")

            self.log(f"Expected output duration: {total_duration:.3f}s")
            self.log("Starting FFmpeg...")
            self.log("Command: " + subprocess.list2cmdline([str(part) for part in cmd]))

            self.export_process = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                bufsize=1,
                creationflags=CREATE_NO_WINDOW,
            )

            stderr_lines: list[str] = []

            def read_stderr():
                stream = self.export_process.stderr if self.export_process else None
                if stream is None:
                    return
                for raw_line in iter(stream.readline, ""):
                    line = raw_line.rstrip()
                    if not line:
                        continue
                    stderr_lines.append(line)
                    if len(stderr_lines) > 500:
                        del stderr_lines[:100]
                    self.log("FFmpeg: " + line)

            stderr_thread = threading.Thread(target=read_stderr, daemon=True)
            stderr_thread.start()

            if self.export_process.stdout:
                for raw_line in self.export_process.stdout:
                    line = raw_line.strip()
                    if not line:
                        continue
                    if line.startswith(("out_time_us=", "out_time_ms=")):
                        try:
                            microseconds = int(line.split("=", 1)[1])
                            percent = min(99.5, (microseconds / 1_000_000) / total_duration * 100.0)
                            self.root.after(0, self.progress.set, percent)
                            self.root.after(0, self.status.set, f"Exporting... {percent:.0f}%")
                        except Exception:
                            pass
                    elif line.startswith("frame="):
                        self.log("Progress: " + line)
                    elif line == "progress=end":
                        self.root.after(0, self.progress.set, 100.0)
                        self.log("FFmpeg reported progress=end.")

            return_code = self.export_process.wait()
            stderr_thread.join(timeout=2.0)
            self.log(f"FFmpeg exited with code {return_code}.")

            if return_code != 0:
                stderr = "\n".join(stderr_lines[-120:])
                raise RuntimeError(stderr.strip() or f"FFmpeg export failed with exit code {return_code}.")

            self.root.after(0, self.export_complete, output)
        except Exception as exc:
            self.log(f"ERROR: {exc}")
            self.root.after(0, self.export_failed, str(exc))
        finally:
            self.export_process = None

    def export_complete(self, output: Path):
        self.exporting = False
        self.export_button.config(state=tk.NORMAL)
        self.output_4k_button.config(state=tk.NORMAL)
        self.progress.set(100)
        self.status.set(f"Done: {output.name}")
        messagebox.showinfo("Export complete", f"Saved:\n{output}")

    def export_failed(self, error: str):
        self.exporting = False
        self.export_button.config(state=tk.NORMAL)
        self.output_4k_button.config(state=tk.NORMAL)
        self.progress.set(0)
        self.status.set("Export failed")
        messagebox.showerror("Export failed", error[-4000:])

    def close(self):
        if self.export_process and self.export_process.poll() is None:
            if not messagebox.askyesno("Export in progress", "Cancel the export and close?"):
                return
            try:
                self.export_process.kill()
            except Exception:
                pass
        self.root.destroy()


def create_fuse_clips_root():
    """Create a dedicated root window for the separate Fuse Clips process."""
    if DND_AVAILABLE:
        try:
            return TkinterDnD.Tk()
        except Exception:
            pass
    return tk.Tk()


def run_fuse_clips():
    """Run only the integrated Fuse Clips application."""
    if IS_WINDOWS:
        try:
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(
                "ClipToolbox.FuseClips"
            )
        except Exception:
            pass

    root = create_fuse_clips_root()
    apply_app_icon(root)
    FuseClipsApp(root)
    root.mainloop()

# ============================================================================
# FUSE CLIPS - END
# ============================================================================

# ============================================================
# Command-line / Open With support
# ============================================================

def get_startup_file_from_args() -> str | None:
    """
    Return the first real file argument used by Windows Open With.

    Internal application-mode flags are ignored so the same EXE can launch
    the integrated Fuse Clips tool without being mistaken for a video filename.
    """
    for raw_argument in sys.argv[1:]:
        if raw_argument == FUSE_CLIPS_MODE_FLAG or raw_argument.startswith("--"):
            continue

        try:
            possible_file = Path(raw_argument).resolve()
        except Exception:
            continue

        if possible_file.exists() and possible_file.is_file():
            return str(possible_file)

    return None


def create_root_window():
    global DND_AVAILABLE

    if not DND_AVAILABLE:
        return tk.Tk()

    try:
        return TkinterDnD.Tk()

    except Exception as exc:
        DND_AVAILABLE = False

        root = tk.Tk()
        root.withdraw()

        messagebox.showerror(
            "Drag and drop failed",
            "Drag and drop could not start because the tkdnd library could not be loaded.\n\n"
            "This usually means tkinterdnd2 was not packaged correctly.\n\n"
            "Rebuild with:\n"
            "pyinstaller --collect-all tkinterdnd2 ...\n\n"
            f"Details:\n{exc}",
        )

        root.deiconify()
        return root


def set_windows_app_identity():
    """Give the running app a stable Windows taskbar identity."""
    if not IS_WINDOWS:
        return

    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(
            "ClipToolbox.DesktopApp"
        )
    except Exception:
        pass


def apply_app_icon(root: tk.Tk):
    """Set the Tk title-bar/taskbar window icon from the bundled ICO file."""
    try:
        if APP_ICON_PATH.exists():
            root.iconbitmap(default=str(APP_ICON_PATH))
    except Exception:
        pass


def main():
    if FUSE_CLIPS_MODE_FLAG in sys.argv[1:]:
        run_fuse_clips()
        return

    set_windows_app_identity()
    startup_file = get_startup_file_from_args()

    root = create_root_window()
    apply_app_icon(root)
    app = AudioTrackMergerApp(root)

    if startup_file:
        root.after(250, lambda: app.load_video(startup_file))

    root.mainloop()


if __name__ == "__main__":
    main()
