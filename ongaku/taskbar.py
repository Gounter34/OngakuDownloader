"""Native Windows taskbar progress for active download jobs.

The desktop window shows the same fill-over-the-icon progress that Explorer
uses when copying files. The bar follows the whole active queue: queued jobs
show an indeterminate state, running jobs an overall percentage and finished
jobs with errors leave a short red mark before clearing.
"""
from __future__ import annotations

import ctypes
import os
import threading
import time
import uuid


class _GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", ctypes.c_uint32),
        ("Data2", ctypes.c_uint16),
        ("Data3", ctypes.c_uint16),
        ("Data4", ctypes.c_ubyte * 8),
    ]


TBPF_NOPROGRESS = 0
TBPF_INDETERMINATE = 1
TBPF_NORMAL = 2
TBPF_ERROR = 4
TBPF_PAUSED = 8

_PROGRESS_STATES = {
    "none": TBPF_NOPROGRESS,
    "indeterminate": TBPF_INDETERMINATE,
    "normal": TBPF_NORMAL,
    "error": TBPF_ERROR,
    "paused": TBPF_PAUSED,
}


class TaskbarProgress:
    """Turn the current job states into one taskbar progress mode/percent."""

    def __init__(self, error_seconds=5.0):
        self.error_seconds = error_seconds
        self.session = {}
        self.error_until = 0.0

    @staticmethod
    def _progress(state):
        try:
            value = float(state.get("progress", 0))
        except (TypeError, ValueError):
            return 0.0
        if value != value:
            return 0.0
        return max(0.0, min(100.0, value))

    def update(self, states, now=None):
        if now is None:
            now = time.monotonic()
        states = states if isinstance(states, dict) else {}
        active = {
            job_id: state for job_id, state in states.items()
            if isinstance(state, dict) and state.get("status") in ("running", "queued")
        }
        if not active:
            if self.session:
                had_error = any(
                    isinstance(states.get(job_id), dict) and states[job_id].get("status") == "error"
                    for job_id in self.session
                )
                self.session = {}
                if had_error:
                    self.error_until = now + self.error_seconds
            if now < self.error_until:
                return "error", 100
            return "none", 0
        # A new job cancels a lingering error display from the previous queue.
        self.error_until = 0.0
        for job_id, state in active.items():
            entry = self.session.setdefault(job_id, {"started": False})
            if state.get("status") == "running":
                entry["started"] = True
        for job_id in list(self.session):
            if job_id in active:
                continue
            if job_id not in states and not self.session[job_id].get("started"):
                # A queued job was removed before it ever ran: drop its weight.
                self.session.pop(job_id, None)
        total = max(1, len(self.session))
        accumulated = 0.0
        has_running = False
        for job_id in self.session:
            if job_id not in active:
                # Finished/cancelled/errored after running: keep it in the
                # session total as complete so the bar does not jump back.
                accumulated += 100.0
                continue
            state = active[job_id]
            if state.get("status") == "running":
                has_running = True
                accumulated += self._progress(state)
            # queued jobs contribute 0 until they start.
        percent = round(max(0.0, min(100.0, accumulated / total)))
        if not has_running:
            return "indeterminate", percent
        return "normal", percent


def _make_guid(text):
    value = uuid.UUID(text)
    return _GUID(value.fields[0], value.fields[1], value.fields[2],
                 (ctypes.c_ubyte * 8)(*value.bytes[8:]))


class WindowsTaskbar:
    """Minimal ITaskbarList3 wrapper using ctypes (no extra dependencies)."""

    def __init__(self):
        self._ole32 = None
        self._pointer = None
        self._set_value = None
        self._set_state = None
        self._failed = False

    def _ensure(self):
        if os.name != "nt" or self._failed:
            return False
        if self._pointer:
            return True
        try:
            c_void_p = ctypes.c_void_p
            fn_type = getattr(ctypes, "WINFUNCTYPE", ctypes.CFUNCTYPE)
            ole32 = ctypes.windll.ole32
            ole32.CoInitializeEx.argtypes = [c_void_p, ctypes.c_uint32]
            ole32.CoInitializeEx.restype = ctypes.c_long
            ole32.CoInitializeEx(None, 0x2)  # COINIT_APARTMENTTHREADED
            class_guid = _make_guid("56FDF344-FD6D-11d0-958A-006097C9A090")
            iid_guid = _make_guid("EA1AFB91-9E28-4B86-90E9-9E9F8A5EEFAF")
            ole32.CoCreateInstance.argtypes = [
                c_void_p, c_void_p, ctypes.c_uint32, c_void_p, ctypes.POINTER(c_void_p),
            ]
            ole32.CoCreateInstance.restype = ctypes.c_long
            pointer = c_void_p()
            result = ole32.CoCreateInstance(
                ctypes.byref(class_guid), None, 1, ctypes.byref(iid_guid), ctypes.byref(pointer)
            )
            if result != 0 or not pointer.value:
                raise OSError(result)
            interface = ctypes.cast(pointer, ctypes.POINTER(c_void_p))
            vtable = ctypes.cast(interface.contents, ctypes.POINTER(c_void_p))
            init = fn_type(ctypes.c_long, c_void_p)(vtable[3])
            if init(pointer) != 0:
                release = fn_type(ctypes.c_ulong, c_void_p)(vtable[2])
                release(pointer)
                raise OSError("ITaskbarList no se pudo inicializar.")
            self._ole32 = ole32
            self._pointer = pointer
            self._set_state = fn_type(ctypes.c_long, c_void_p, c_void_p, ctypes.c_int)(vtable[10])
            self._set_value = fn_type(
                ctypes.c_long, c_void_p, c_void_p, ctypes.c_ulonglong, ctypes.c_ulonglong
            )(vtable[9])
            return True
        except Exception:
            self._failed = True
            return False

    def apply(self, hwnd, mode, percent=0):
        if not hwnd or not self._ensure():
            return
        try:
            state = _PROGRESS_STATES.get(mode, TBPF_NOPROGRESS)
            handle = ctypes.c_void_p(int(hwnd))
            self._set_state(self._pointer, handle, state)
            if state in (TBPF_NORMAL, TBPF_ERROR, TBPF_PAUSED):
                value = max(0, min(100, int(percent)))
                self._set_value(self._pointer, handle, value, 100)
        except Exception:
            pass

    def clear(self, hwnd):
        if not hwnd or not self._ensure():
            return
        try:
            self._set_state(self._pointer, ctypes.c_void_p(int(hwnd)), TBPF_NOPROGRESS)
        except Exception:
            pass


class TaskbarWatcher:
    """Poll job states and reflect them on the native window's taskbar button."""

    def __init__(self, window, states_provider, stop_event=None, interval=0.4,
                 taskbar=None, clock=time.monotonic):
        self.window = window
        self.states_provider = states_provider
        self.stop_event = stop_event or threading.Event()
        self.interval = interval
        self.progress = TaskbarProgress()
        self.taskbar = taskbar if taskbar is not None else WindowsTaskbar()
        self.clock = clock
        self.thread = None
        self._last_mode = None
        self._captured_hwnd = None

    @staticmethod
    def _window_handle(window):
        native = getattr(window, "native", None)
        handle = getattr(native, "Handle", None)
        if handle is None:
            return None
        try:
            if hasattr(handle, "ToInt64"):
                raw = handle.ToInt64()
            elif hasattr(handle, "ToInt32"):
                raw = handle.ToInt32()
            else:
                raw = handle
            if isinstance(raw, bool) or not isinstance(raw, int):
                return None
            value = raw
        except Exception:
            return None
        if value < 0:
            value &= 0xFFFFFFFFFFFFFFFF
        return value if value > 0 else None

    def capture_handle(self, *args):
        """Read the window handle on the GUI thread (from pywebview's shown event)."""
        value = self._window_handle(self.window)
        if value:
            self._captured_hwnd = value

    def _hwnd(self):
        if self._captured_hwnd:
            return self._captured_hwnd
        return self._window_handle(self.window)

    def _run(self):
        try:
            while not self.stop_event.wait(self.interval):
                hwnd = self._hwnd()
                if not hwnd:
                    continue
                try:
                    states = self.states_provider() or {}
                except Exception:
                    states = {}
                mode, percent = self.progress.update(states, now=self.clock())
                if mode != self._last_mode or mode in ("normal", "indeterminate"):
                    self.taskbar.apply(hwnd, mode, percent)
                    self._last_mode = mode
        finally:
            hwnd = self._hwnd()
            if hwnd:
                try:
                    self.taskbar.clear(hwnd)
                except Exception:
                    pass

    def start(self):
        self.thread = threading.Thread(target=self._run, name="ongaku-taskbar", daemon=True)
        self.thread.start()
        return self

    def stop(self):
        self.stop_event.set()
        if self.thread and self.thread.is_alive() and threading.current_thread() is not self.thread:
            self.thread.join(timeout=2)
