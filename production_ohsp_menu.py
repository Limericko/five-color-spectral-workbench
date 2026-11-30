"""Invoke the running vendor application's visible Single Test menu item on Windows."""
import ctypes as C
from ctypes import wintypes as W
from pathlib import Path
from production_ohsp import install_path


def single_test_target(database):
    user = C.WinDLL('user32', use_last_error=True)
    kernel = C.WinDLL('kernel32', use_last_error=True)
    callback = C.WINFUNCTYPE(W.BOOL, W.HWND, W.LPARAM)
    def api(dll, name, result, *args):
        fn = getattr(dll, name)
        fn.restype, fn.argtypes = result, args
        return fn
    enum = api(user, 'EnumWindows', W.BOOL, callback, W.LPARAM)
    visible = api(user, 'IsWindowVisible', W.BOOL, W.HWND)
    enabled = api(user, 'IsWindowEnabled', W.BOOL, W.HWND)
    get_menu = api(user, 'GetMenu', W.HMENU, W.HWND)
    count = api(user, 'GetMenuItemCount', C.c_int, W.HMENU)
    submenu = api(user, 'GetSubMenu', W.HMENU, W.HMENU, C.c_int)
    item = api(user, 'GetMenuItemID', W.UINT, W.HMENU, C.c_int)
    text = api(user, 'GetMenuStringW', C.c_int, W.HMENU, W.UINT, W.LPWSTR, C.c_int, W.UINT)
    state = api(user, 'GetMenuState', W.UINT, W.HMENU, W.UINT, W.UINT)
    pid_of = api(user, 'GetWindowThreadProcessId', W.DWORD, W.HWND, C.POINTER(W.DWORD))
    open_process = api(kernel, 'OpenProcess', W.HANDLE, W.DWORD, W.BOOL, W.DWORD)
    image = api(kernel, 'QueryFullProcessImageNameW', W.BOOL, W.HANDLE, W.DWORD, W.LPWSTR, C.POINTER(W.DWORD))
    close = api(kernel, 'CloseHandle', W.BOOL, W.HANDLE)
    expected = install_path(database).parent.parent / 'OHSP.exe'
    matches = []

    @callback
    def inspect(hwnd, _):
        menu = get_menu(hwnd)
        if not (menu and visible(hwnd) and enabled(hwnd)):
            return True
        for i in range(count(menu)):
            sub = submenu(menu, i)
            if not sub or state(sub, 0x8010, 0) & 3:
                continue
            for j in range(count(sub)):
                if item(sub, j) != 0x8010:
                    continue
                label = C.create_unicode_buffer(256)
                text(sub, j, label, len(label), 0x400)
                if label.value.partition('\t')[0].replace('&', '').strip().casefold() not in ('单次测试', 'single test'):
                    continue
                pid = W.DWORD()
                pid_of(hwnd, C.byref(pid))
                proc = open_process(0x1000, False, pid.value)
                if proc:
                    try:
                        buf = C.create_unicode_buffer(32768)
                        size = W.DWORD(len(buf))
                        if image(proc, 0, buf, C.byref(size)) and Path(buf.value) == expected:
                            matches.append(hwnd)
                    finally:
                        close(proc)
        return True
    enum(inspect, 0)
    if len(matches) != 1:
        raise ValueError('请打开该临时库对应的 OHSP 主窗口，关闭弹窗，或直接在 OHSP 点“单次测试”。')
    return matches[0]


def start_single_test(database):
    hwnd = single_test_target(database)
    post = C.WinDLL('user32', use_last_error=True).PostMessageW
    post.argtypes = (W.HWND, W.UINT, W.WPARAM, W.LPARAM)
    post.restype = W.BOOL
    if not post(hwnd, 0x0111, 0x8010, 0):
        raise OSError('OHSP 未接收单次测试请求，可在 OHSP 窗口手动测试。')
