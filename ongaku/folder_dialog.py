"""Selector nativo de carpetas de Windows (IFileDialog) sin tkinter.

Usa COM por ctypes para mostrar el mismo diálogo moderno de carpetas que
Explorer. Cada llamada se ejecuta en un hilo propio con apartamento STA para
no depender del estado COM de los hilos del servidor.
"""
from __future__ import annotations

import ctypes
import os
import threading
from ctypes import wintypes


class _GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", wintypes.DWORD),
        ("Data2", wintypes.WORD),
        ("Data3", wintypes.WORD),
        ("Data4", ctypes.c_ubyte * 8),
    ]


def _guid(text: str) -> _GUID:
    import uuid

    value = uuid.UUID(text)
    return _GUID(value.fields[0], value.fields[1], value.fields[2], (ctypes.c_ubyte * 8)(*value.bytes[8:]))


_CLSID_FILE_OPEN_DIALOG = _guid("DC1C5A9C-E88A-4dde-A5A1-60F82A20AEF7")
_IID_IFILE_DIALOG = _guid("42f85136-db7e-439c-85f1-e4075d135fc8")
_IID_ISHELL_ITEM = _guid("43826d1e-e718-42ee-bc55-a1e261c37bfe")

_FOS_PICKFOLDERS = 0x20
_FOS_FORCEFILESYSTEM = 0x40
_FOS_NOCHANGEDIR = 0x8
_FOS_PATHMUSTEXIST = 0x800
_SIGDN_FILESYSPATH = 0x80058000
_ERROR_CANCELLED = 0x800704C7
_CLSCTX_INPROC_SERVER = 1

# IFileDialog vtable (hereda de IModalWindow -> IUnknown)
_SLOT_RELEASE = 2
_SLOT_SHOW = 3
_SLOT_SET_OPTIONS = 9
_SLOT_GET_OPTIONS = 10
_SLOT_SET_FOLDER = 12
_SLOT_SET_TITLE = 17
_SLOT_GET_RESULT = 20
# IShellItem vtable
_SLOT_ITEM_GET_DISPLAY_NAME = 5

_WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

_TITLE = "Elegir carpeta base para las descargas"
_WINDOW_TITLE = "OngakuDownloader"


def _vtable(pointer: ctypes.c_void_p):
    interface = ctypes.cast(pointer, ctypes.POINTER(ctypes.c_void_p))
    return ctypes.cast(interface.contents, ctypes.POINTER(ctypes.c_void_p))


def _fn(vtable, index: int, restype, *argtypes):
    return ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *argtypes)(vtable[index])


def _release(vtable, pointer) -> None:
    try:
        _fn(vtable, _SLOT_RELEASE, ctypes.c_ulong)(pointer)
    except Exception:
        pass


def _owner_window():
    user32 = ctypes.windll.user32
    try:
        handle = user32.FindWindowW(None, _WINDOW_TITLE)
        if handle:
            return handle
    except Exception:
        pass
    return user32.GetForegroundWindow()


def _pick_folder_windows(initial: str) -> str:
    ole32 = ctypes.windll.ole32
    shell32 = ctypes.windll.shell32
    ole32.CoInitializeEx.argtypes = [ctypes.c_void_p, wintypes.DWORD]
    ole32.CoInitializeEx.restype = ctypes.c_long
    hr = ole32.CoInitializeEx(None, 0x2)  # COINIT_APARTMENTTHREADED
    initialized = hr in (0, 1)
    dialog = ctypes.c_void_p()
    result_item = ctypes.c_void_p()
    try:
        ole32.CoCreateInstance.argtypes = [
            ctypes.POINTER(_GUID), ctypes.c_void_p, wintypes.DWORD,
            ctypes.POINTER(_GUID), ctypes.POINTER(ctypes.c_void_p),
        ]
        ole32.CoCreateInstance.restype = ctypes.c_long
        hr = ole32.CoCreateInstance(
            ctypes.byref(_CLSID_FILE_OPEN_DIALOG), None, _CLSCTX_INPROC_SERVER,
            ctypes.byref(_IID_IFILE_DIALOG), ctypes.byref(dialog),
        )
        if hr != 0 or not dialog.value:
            raise OSError(f"No se pudo crear el diálogo de carpetas (0x{hr & 0xFFFFFFFF:08X}).")
        table = _vtable(dialog)
        get_options = _fn(table, _SLOT_GET_OPTIONS, ctypes.c_long, ctypes.POINTER(wintypes.DWORD))
        set_options = _fn(table, _SLOT_SET_OPTIONS, ctypes.c_long, wintypes.DWORD)
        set_title = _fn(table, _SLOT_SET_TITLE, ctypes.c_long, wintypes.LPCWSTR)
        set_folder = _fn(table, _SLOT_SET_FOLDER, ctypes.c_long, ctypes.c_void_p)
        show = _fn(table, _SLOT_SHOW, ctypes.c_long, ctypes.c_void_p)
        get_result = _fn(table, _SLOT_GET_RESULT, ctypes.c_long, ctypes.POINTER(ctypes.c_void_p))

        options = wintypes.DWORD()
        if get_options(dialog, ctypes.byref(options)) == 0:
            flags = options.value | _FOS_PICKFOLDERS | _FOS_FORCEFILESYSTEM | _FOS_PATHMUSTEXIST | _FOS_NOCHANGEDIR
            set_options(dialog, flags)
        set_title(dialog, _TITLE)

        if initial and os.path.isdir(initial):
            shell32.SHCreateItemFromParsingName.argtypes = [
                wintypes.LPCWSTR, ctypes.c_void_p, ctypes.POINTER(_GUID), ctypes.POINTER(ctypes.c_void_p),
            ]
            shell32.SHCreateItemFromParsingName.restype = ctypes.c_long
            initial_item = ctypes.c_void_p()
            if shell32.SHCreateItemFromParsingName(
                initial, None, ctypes.byref(_IID_ISHELL_ITEM), ctypes.byref(initial_item)
            ) == 0 and initial_item.value:
                set_folder(dialog, initial_item)
                _release(_vtable(initial_item), initial_item)

        hr = show(dialog, _owner_window())
        if hr == 0:
            if get_result(dialog, ctypes.byref(result_item)) == 0 and result_item.value:
                item_table = _vtable(result_item)
                get_name = _fn(item_table, _SLOT_ITEM_GET_DISPLAY_NAME, ctypes.c_long,
                               wintypes.DWORD, ctypes.POINTER(ctypes.c_wchar_p))
                name = ctypes.c_wchar_p()
                if get_name(result_item, _SIGDN_FILESYSPATH, ctypes.byref(name)) == 0 and name.value:
                    selected = name.value
                    ole32.CoTaskMemFree(name)
                    return selected
            return ""
        if (hr & 0xFFFFFFFF) == _ERROR_CANCELLED:
            return ""
        raise OSError(f"El diálogo de carpetas falló (0x{hr & 0xFFFFFFFF:08X}).")
    finally:
        if result_item.value:
            _release(_vtable(result_item), result_item)
        if dialog.value:
            _release(_vtable(dialog), dialog)
        if initialized:
            ole32.CoUninitialize()


def pick_folder(initial: str = "") -> str:
    """Show the native folder picker and return the path, or "" if cancelled."""
    if os.name != "nt":
        raise OSError("El selector nativo de carpetas solo está disponible en Windows.")
    result: dict[str, str] = {}
    errors: list[BaseException] = []

    def worker() -> None:
        try:
            result["path"] = _pick_folder_windows(initial)
        except BaseException as exc:  # se propaga al hilo llamador
            errors.append(exc)

    thread = threading.Thread(target=worker, name="ongaku-folder-dialog", daemon=True)
    thread.start()
    thread.join()
    if errors:
        raise errors[0]
    return result.get("path", "")
