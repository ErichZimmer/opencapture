import ctypes as ct
import json
import os
import sys
from contextlib import ExitStack
from pathlib import Path
from uuid import UUID


__all__ = [
    'tk_picker',
    'windows_picker',
]

_POINTER = ct.c_void_p
_POINTER_OUT = ct.POINTER(_POINTER)
_GUID = ct.c_ubyte * 16

_DESKTOP_READOBJECTS = 0x0001
_COINIT_APARTMENTTHREADED = 2
_CLSCTX_INPROC_SERVER = 1

_FOS_NOCHANGEDIR = 0x8
_FOS_PICKFOLDERS = 0x20
_FOS_FORCEFILESYSTEM = 0x40
_FOS_PATHMUSTEXIST = 0x800
_FOS_FILEMUSTEXIST = 0x1000

_WS_EX_TOOLWINDOW_TOPMOST = 0x88
_WS_POPUP = 0x80000000

_ERROR_CANCELLED_HRESULT = 0x800704C7
_SIGDN_FILESYSPATH = 0x80058000

_CLSID_FILE_OPEN_DIALOG = 'dc1c5a9c-e88a-4dde-a5a1-60f82a20aef7'
_IID_IFILE_DIALOG = '42f85136-db7e-439c-85f1-e4075d135fc8'
_IID_ISHELL_ITEM = '43826d1e-e718-42ee-bc55-a1e261c37bfe'


class _FileType(ct.Structure):
    _fields_ = [
        ('name', ct.c_wchar_p),
        ('pattern', ct.c_wchar_p),
    ]


def _guid_bytes(value):
    return _GUID.from_buffer_copy(UUID(value).bytes_le)


def _check_hresult(hresult):
    if hresult < 0:
        code = hresult & 0xFFFFFFFF
        msg = f'Windows picker returned HRESULT 0x{code:08x}.'
        raise OSError(msg)


def _com_method(interface, index, *parameters):
    # The first COM argument is always the interface pointer.
    table = ct.cast(interface, ct.POINTER(ct.POINTER(_POINTER))).contents
    prototype = ct.WINFUNCTYPE(ct.c_long, _POINTER, *parameters)

    return prototype(table[index])


def _release_com(interface):
    release_method = _com_method(interface, 2)  # IUnknown::Release
    release_method(interface)


def _load_win32_apis():
    from ctypes import wintypes

    ole = ct.WinDLL('ole32')
    shell = ct.WinDLL('shell32')
    user = ct.WinDLL('user32', use_last_error=True)

    user.OpenInputDesktop.argtypes = (
        wintypes.DWORD,
        wintypes.BOOL,
        wintypes.DWORD,
    )
    user.OpenInputDesktop.restype = wintypes.HANDLE
    user.CloseDesktop.argtypes = (wintypes.HANDLE,)
    user.GetForegroundWindow.argtypes = ()
    user.GetForegroundWindow.restype = wintypes.HWND
    user.GetWindowRect.argtypes = (wintypes.HWND, ct.POINTER(wintypes.RECT))
    user.CreateWindowExW.argtypes = (
        wintypes.DWORD,
        wintypes.LPCWSTR,
        wintypes.LPCWSTR,
        wintypes.DWORD,
        ct.c_int,
        ct.c_int,
        ct.c_int,
        ct.c_int,
        wintypes.HWND,
        wintypes.HMENU,
        wintypes.HINSTANCE,
        _POINTER,
    )
    user.CreateWindowExW.restype = wintypes.HWND
    user.DestroyWindow.argtypes = (wintypes.HWND,)

    ole.CoInitializeEx.argtypes = (_POINTER, wintypes.DWORD)
    ole.CoCreateInstance.argtypes = (
        ct.POINTER(_GUID),
        _POINTER,
        wintypes.DWORD,
        ct.POINTER(_GUID),
        _POINTER_OUT,
    )
    ole.CoTaskMemFree.argtypes = (_POINTER,)
    ole.CoTaskMemFree.restype = None
    ole.CoUninitialize.argtypes = ()
    ole.CoUninitialize.restype = None

    shell.SHCreateItemFromParsingName.argtypes = (
        wintypes.LPCWSTR,
        _POINTER,
        ct.POINTER(_GUID),
        _POINTER_OUT,
    )

    return ole, shell, user


def _check_interactive_desktop(user):
    desktop = user.OpenInputDesktop(0, False, _DESKTOP_READOBJECTS)
    if not desktop:
        raise OSError('An interactive Windows desktop is unavailable.')

    user.CloseDesktop(desktop)


def _create_dialog_owner(user):
    from ctypes import wintypes

    foreground = user.GetForegroundWindow()
    bounds = wintypes.RECT()
    if foreground:
        user.GetWindowRect(foreground, ct.byref(bounds))

    # The dialog inherits the hidden owner's topmost position without sharing
    # an input queue with the foreground application.
    owner = user.CreateWindowExW(
        _WS_EX_TOOLWINDOW_TOPMOST,
        'STATIC',
        None,
        _WS_POPUP,
        bounds.left,
        bounds.top,
        bounds.right - bounds.left,
        bounds.bottom - bounds.top,
        None,
        None,
        None,
        None,
    )
    if not owner:
        raise ct.WinError(ct.get_last_error())

    return owner


def _configure_file_dialog(
    dialog,
    shell,
    initial,
    title,
    select_file,
    resources,
):
    from ctypes import wintypes

    options = wintypes.DWORD()
    get_options = _com_method(dialog, 10, ct.POINTER(wintypes.DWORD))
    set_options = _com_method(dialog, 9, wintypes.DWORD)

    _check_hresult(get_options(dialog, ct.byref(options)))
    common = (
        options.value
        | _FOS_FORCEFILESYSTEM
        | _FOS_PATHMUSTEXIST
        | _FOS_NOCHANGEDIR
    )
    selection = _FOS_FILEMUSTEXIST if select_file else _FOS_PICKFOLDERS
    _check_hresult(set_options(dialog, common | selection))

    if select_file:
        python_files = _FileType('Python adapters (*.py)', '*.py')
        set_types = _com_method(
            dialog,
            4,
            wintypes.UINT,
            ct.POINTER(_FileType),
        )
        _check_hresult(set_types(dialog, 1, ct.byref(python_files)))

    item_iid = _guid_bytes(_IID_ISHELL_ITEM)
    folder = _POINTER()
    parsed = shell.SHCreateItemFromParsingName(
        initial,
        None,
        ct.byref(item_iid),
        ct.byref(folder),
    )
    _check_hresult(parsed)
    resources.callback(_release_com, folder)

    set_folder = _com_method(dialog, 12, _POINTER)
    set_title = _com_method(dialog, 17, wintypes.LPCWSTR)
    _check_hresult(set_folder(dialog, folder))
    _check_hresult(set_title(dialog, title))


def windows_picker(
    initial: str,
    title: str,
    select_file: bool,
) -> str | None:
    from ctypes import wintypes

    ole, shell, user = _load_win32_apis()
    _check_interactive_desktop(user)

    clsid = _guid_bytes(_CLSID_FILE_OPEN_DIALOG)
    dialog_iid = _guid_bytes(_IID_IFILE_DIALOG)

    with ExitStack() as resources:
        _check_hresult(ole.CoInitializeEx(None, _COINIT_APARTMENTTHREADED))
        resources.callback(ole.CoUninitialize)

        dialog = _POINTER()
        created = ole.CoCreateInstance(
            ct.byref(clsid),
            None,
            _CLSCTX_INPROC_SERVER,
            ct.byref(dialog_iid),
            ct.byref(dialog),
        )
        _check_hresult(created)
        resources.callback(_release_com, dialog)

        _configure_file_dialog(
            dialog,
            shell,
            initial,
            title,
            select_file,
            resources,
        )

        owner = _create_dialog_owner(user)
        resources.callback(user.DestroyWindow, owner)

        show = _com_method(dialog, 3, wintypes.HWND)  # IModalWindow::Show
        result = show(dialog, owner)
        
        if result & 0xFFFFFFFF == _ERROR_CANCELLED_HRESULT:
            return None

        _check_hresult(result)
        selected = _POINTER()
        get_result = _com_method(dialog, 20, _POINTER_OUT)
        _check_hresult(get_result(dialog, ct.byref(selected)))
        resources.callback(_release_com, selected)

        name = _POINTER()
        get_display_name = _com_method(selected, 5, ct.c_uint32, _POINTER_OUT)
        _check_hresult(
            get_display_name(selected, _SIGDN_FILESYSPATH, ct.byref(name)),
        )
        resources.callback(ole.CoTaskMemFree, name)

        return ct.wstring_at(name)


def tk_picker(initial: str, title: str, select_file: bool) -> str | None:
    from tkinter import Tk, filedialog

    owner = Tk()
    owner.withdraw()

    try:
        owner.attributes('-topmost', True)
        owner.update_idletasks()

        options = {'parent': owner, 'title': title, 'initialdir': initial}
        if select_file:
            path = filedialog.askopenfilename(
                **options,
                filetypes=[('Python adapters', '*.py')],
            )
        else:
            path = filedialog.askdirectory(**options, mustexist=True)

        return str(Path(path)) if path else None
    finally:
        owner.destroy()


if __name__ == '__main__':
    choose = windows_picker if os.name == 'nt' else tk_picker
    print(json.dumps(choose(sys.argv[1], sys.argv[2], len(sys.argv) > 3)))
