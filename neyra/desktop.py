"""Best-effort text insertion into the previously focused application."""
import os
import shutil
import subprocess
import pyperclip
from pynput.keyboard import Controller, Key


def is_wayland():
    return bool(os.environ.get("WAYLAND_DISPLAY")) and os.environ.get("XDG_SESSION_TYPE") == "wayland"


def foreground_app():
    """Process name of the focused window, lowercased; "" when it cannot be determined."""
    try:
        if os.name == "nt":
            # shortcut: Store apps report applicationframehost.exe; walk child windows if users need them apart.
            import ctypes
            from ctypes import wintypes
            user32 = ctypes.WinDLL("user32")
            kernel32 = ctypes.WinDLL("kernel32")
            user32.GetForegroundWindow.restype = wintypes.HWND
            user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
            kernel32.OpenProcess.restype = wintypes.HANDLE
            kernel32.QueryFullProcessImageNameW.argtypes = [
                wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
            kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
            pid = wintypes.DWORD()
            user32.GetWindowThreadProcessId(user32.GetForegroundWindow(), ctypes.byref(pid))
            process = kernel32.OpenProcess(0x1000, False, pid.value)  # PROCESS_QUERY_LIMITED_INFORMATION
            if not process:
                return ""
            try:
                buffer = ctypes.create_unicode_buffer(32768)
                size = wintypes.DWORD(len(buffer))
                if not kernel32.QueryFullProcessImageNameW(process, 0, buffer, ctypes.byref(size)):
                    return ""
                return os.path.basename(buffer.value).lower()
            finally:
                kernel32.CloseHandle(process)
        if is_wayland():
            return ""
        from Xlib import X, display  # installed with pynput on Linux
        connection = display.Display()
        try:
            def read(window, name):
                return window.get_full_property(connection.intern_atom(name), X.AnyPropertyType).value[0]
            active = read(connection.screen().root, "_NET_ACTIVE_WINDOW")
            pid = read(connection.create_resource_object("window", active), "_NET_WM_PID")
            return os.path.basename(os.readlink(f"/proc/{pid}/exe")).lower()
        finally:
            connection.close()
    except Exception:
        return ""


def insert_text(text):
    if not text.strip(" \t"):
        return "Nothing to insert"
    if is_wayland():
        # Wayland blocks synthetic keystrokes from ordinary apps by design.
        if not (shutil.which("wl-copy") and shutil.which("wtype")):
            raise RuntimeError("Wayland insertion requires wl-clipboard and wtype (and compositor support). Text remains in the widget for copying.")
        subprocess.run(["wl-copy"], input=text, text=True, check=True)
        subprocess.run(["wtype", "-M", "ctrl", "v", "-m", "ctrl"], check=True)
        return "Pasted via Wayland tools (clipboard now contains transcription)"
    pyperclip.copy(text)
    kb = Controller()
    with kb.pressed(Key.ctrl):
        kb.press("v")
        kb.release("v")
    return "Pasted (clipboard now contains transcription)"
