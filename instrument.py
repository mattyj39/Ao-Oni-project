"""Win32 instrumentation for the Ao Oni TAS tool (pure ctypes, no deps).

Capabilities:
  - locate Game.exe process + its window
  - capture the window to PNG (PrintWindow -> GetDIBits -> zlib PNG)
  - send keyboard/mouse input via SendInput
  - read/write process memory + int32/float scanning
"""

import ctypes
import ctypes.wintypes as wt
from collections.abc import Iterator
import os
import struct
import subprocess
import sys
import time
import zlib
from ctypes import c_wchar, c_ulong, c_long, c_ushort, c_byte, c_char, c_void_p
from typing import Any

from ctypes import Array

user32: Any = ctypes.windll.user32
kernel32: Any = ctypes.windll.kernel32
gdi32: Any = ctypes.windll.gdi32

# noinspection PyTypeChecker
DWORD: c_ulong = wt.DWORD
# noinspection PyTypeChecker
WORD: c_ushort = wt.WORD
# noinspection PyTypeChecker
BYTE: c_byte = wt.BYTE
ULONG_PTR: type = ctypes.c_size_t

PROCESS_VM_OPERATION: int = 0x0008
PROCESS_VM_READ: int = 0x0010
PROCESS_VM_WRITE: int = 0x0020
PROCESS_QUERY_INFORMATION: int = 0x0400

MEM_COMMIT: int = 0x1000
MEM_PRIVATE: int = 0x20000
MEM_IMAGE: int = 0x1000000
MEM_MAPPED: int = 0x40000

PAGE_NOACCESS: int = 0x01
PAGE_GUARD: int = 0x100
_READABLE: set[int] = {0x02, 0x04, 0x08, 0x20, 0x40, 0x80}  # incl. execute-read variants

TH32CS_SNAPPROCESS: int = 0x2
INVALID_HANDLE_VALUE: int | None = ctypes.c_void_p(-1).value


# ---------------------------------------------------------------- processes

class PROCESSENTRY32W(ctypes.Structure):
    _fields_: tuple[tuple[str, Any | c_wchar | type | c_long]] = (
        ("dwSize", DWORD), ("cntUsage", DWORD), ("th32ProcessID", DWORD),
        ("th32DefaultHeapID", ULONG_PTR), ("th32ModuleID", DWORD),
        ("cntThreads", DWORD), ("th32ParentProcessID", DWORD),
        ("pcPriClassBase", ctypes.c_long), ("dwFlags", DWORD),
        ("szExeFile", ctypes.c_wchar * 260)
    )


# noinspection PyUnresolvedReferences
def find_pid(exe_name: str = "Game.exe") -> list[Any]:
    """Return list of PIDs running exe_name (case-insensitive)."""
    snap: int = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if snap == INVALID_HANDLE_VALUE:
        raise OSError("CreateToolhelp32Snapshot failed")
    try:
        pe: PROCESSENTRY32W = PROCESSENTRY32W()
        pe.dwSize = ctypes.sizeof(pe)
        pids: list[Any] = []
        if kernel32.Process32FirstW(snap, ctypes.byref(pe)):
            while True:
                if pe.szExeFile.lower() == exe_name.lower():
                    pids.append(pe.th32ProcessID)
                if not kernel32.Process32NextW(snap, ctypes.byref(pe)):
                    break
        return pids
    finally:
        kernel32.CloseHandle(snap)


# ------------------------------------------------------ elevation/priority

PROCESS_SET_INFORMATION: int = 0x0200
PROCESS_QUERY_LIMITED_INFORMATION: int = 0x1000

PRIORITY_NORMAL: int = 0x20
PRIORITY_ABOVE_NORMAL: int = 0x8000
PRIORITY_HIGH: int = 0x80
PRIORITY_REALTIME: int = 0x100

PRIORITY_NAMES: dict[int, str] = {
    PRIORITY_NORMAL: "normal",
    PRIORITY_ABOVE_NORMAL: "above normal",
    PRIORITY_HIGH: "high",
    PRIORITY_REALTIME: "realtime"
}


# noinspection PyUnresolvedReferences,PyBroadException
def is_admin() -> bool:
    """True when this process runs elevated (UAC admin token)."""
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def set_priority(pid: int, priority_class: int = PRIORITY_HIGH) -> bool:
    """SetPriorityClass on `pid`. Returns False when the process can't
    be opened (e.g. target is elevated, and we are not) — non-fatal."""
    h: Any = kernel32.OpenProcess(
        PROCESS_SET_INFORMATION | PROCESS_QUERY_LIMITED_INFORMATION,
        False, pid)
    if not h:
        return False
    try:
        return bool(kernel32.SetPriorityClass(h, priority_class))
    finally:
        kernel32.CloseHandle(h)


# noinspection PyUnresolvedReferences
def relaunch_elevated() -> bool:
    """Relaunch the current script/process elevated via ShellExecute
    'runas' (one UAC prompt). True = elevated copy launched and the
    caller should exit; False = declined/failed, caller may continue
    unelevated."""
    frozen: bool = bool(getattr(sys, "frozen", False))
    if frozen:
        params: str = subprocess.list2cmdline(sys.argv[1:])
        cwd: str = os.getcwd()
    else:
        script: str = os.path.abspath(sys.argv[0])
        params: str = subprocess.list2cmdline([script] + sys.argv[1:])
        cwd: str = os.path.dirname(script)
    rc: Any = ctypes.windll.shell32.ShellExecuteW(
        None, "runas", sys.executable, params, cwd, 1)
    return int(rc) > 32


# ------------------------------------------------------------------- window

class RECT(ctypes.Structure):
    """Win32 RECT (left/top/right/bottom, screen coords)."""
    _fields_: tuple[tuple[str]] = (("left", ctypes.c_long), ("top", ctypes.c_long),
                ("right", ctypes.c_long), ("bottom", ctypes.c_long))

    @property
    def width(self) -> int:
        """Window width in pixels."""
        return self.right - self.left

    @property
    def height(self) -> int:
        """Window height in pixels."""
        return self.bottom - self.top


_WNDENUMPROC: type = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)


# noinspection PyUnresolvedReferences
def _enum_windows(pid: int | None = None, title_contains: str | None = None) -> list[tuple[int, Any, Any, RECT]]:
    """Enumerate visible top-level windows, optionally filtered by pid
    and/or case-insensitive title substring. Skips tiny windows.
    Returns list of (hwnd, pid, title, RECT)."""
    out: list[tuple[int, Any, Any, RECT]] = []

    # noinspection PyArgumentList,PyUnresolvedReferences
    @_WNDENUMPROC
    def cb(hwnd: int, _: Any) -> bool:
        """EnumWindows callback: collect matching visible windows."""
        if not user32.IsWindowVisible(hwnd):
            return True
        wpid: Any = wt.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(wpid))
        if pid is not None and wpid.value != pid:
            return True
        length: Any = user32.GetWindowTextLengthW(hwnd)
        buf: Array[c_wchar] = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        title: Any = buf.value
        if title_contains is not None and title_contains.lower() not in title.lower():
            return True
        r: RECT = RECT()
        user32.GetWindowRect(hwnd, ctypes.byref(r))
        if r.width < 16 or r.height < 16:
            return True
        out.append((hwnd, wpid.value, title, r))
        return True

    user32.EnumWindows(cb, 0)
    return out


def find_game_window(pid: int | None = None, exe_name: str = "Game.exe") -> tuple[int, Any, Any, RECT] | None:
    """Locate the game window. Returns (hwnd, pid, title, rect) or None."""
    pids: list[int] = [pid] if pid else find_pid(exe_name)
    best: tuple[int, Any, Any, RECT] | None  = None
    for p in pids:
        wins: list[tuple[int, Any, Any, RECT]] = _enum_windows(pid=p)
        # prefer the largest visible window
        wins.sort(key=lambda w: w[3].width * w[3].height, reverse=True)
        if wins:
            best = wins[0]
            break
    if best is None:
        return None
    hwnd, wpid, title, rect = best
    return hwnd, wpid, title, rect


# ------------------------------------------------------------------ capture

def _png_chunk(tag: bytes, data: bytes) -> bytes:
    """One PNG chunk: length + tag + data + CRC32(tag+data)."""
    c: bytes = struct.pack(">I", len(data)) + tag + data
    return c + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)


# noinspection PyShadowingNames
def pixels_to_png(pixels: bytes, width: int, height: int) -> bytes:
    """pixels: top-down BGRA rows (as from GetDIBits with biHeight < 0)."""
    stride: int = width * 4
    raw: bytearray = bytearray()
    for y in range(height):
        row: bytes = pixels[y * stride:(y + 1) * stride]
        raw.append(0)  # filter: none
        for x in range(width):
            b, g, r, a = row[x * 4:x * 4 + 4]
            raw += bytes((r, g, b))
    ihdr: bytes = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)  # 8-bit RGB
    return (b"\x89PNG\r\n\x1a\n" + _png_chunk(b"IHDR", ihdr)
            + _png_chunk(b"IDAT", zlib.compress(bytes(raw), 6))
            + _png_chunk(b"IEND", b""))


# noinspection PyUnresolvedReferences,PyTypeChecker
def capture_window(hwnd: int, out_path: str = None) -> tuple[int, int, bytes]:
    """PrintWindow -> BGRA pixels -> PNG bytes/file. Returns (w, h, png_bytes)."""
    r: RECT = RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(r))
    w: int = r.width
    h: int = r.height

    hdc_screen: Any = user32.GetDC(0)
    hdc_mem: Any = gdi32.CreateCompatibleDC(hdc_screen)
    hbmp: Any = gdi32.CreateCompatibleBitmap(hdc_screen, w, h)
    gdi32.SelectObject(hdc_mem, hbmp)

    ok: Any = user32.PrintWindow(hwnd, hdc_mem, 2)  # PW_RENDERFULLCONTENT
    if not ok:
        user32.PrintWindow(hwnd, hdc_mem, 0)

    class BITMAPINFOHEADER(ctypes.Structure):
        _fields_: tuple[tuple[str, Any]] = (("biSize", DWORD), ("biWidth", ctypes.c_long),
                    ("biHeight", ctypes.c_long), ("biPlanes", WORD),
                    ("biBitCount", WORD), ("biCompression", DWORD),
                    ("biSizeImage", DWORD), ("biXPelsPerMeter", ctypes.c_long),
                    ("biYPelsPerMeter", ctypes.c_long),
                    ("biClrUsed", DWORD), ("biClrImportant", DWORD))

    class BITMAPINFO(ctypes.Structure):
        _fields_: tuple[tuple[str, BITMAPINFOHEADER | int]] = (("bmiHeader", BITMAPINFOHEADER), ("bmiColors", DWORD * 3))

    bmi: BITMAPINFO = BITMAPINFO()
    bmi.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
    bmi.bmiHeader.biWidth = w
    bmi.bmiHeader.biHeight = -h  # top-down
    bmi.bmiHeader.biPlanes = 1
    bmi.bmiHeader.biBitCount = 32
    bmi.bmiHeader.biCompression = 0  # BI_RGB

    buf: Array[c_char] = ctypes.create_string_buffer(w * h * 4)
    gdi32.GetDIBits(hdc_mem, hbmp, 0, h, buf, ctypes.byref(bmi), 0)

    gdi32.DeleteObject(hbmp)
    gdi32.DeleteDC(hdc_mem)
    user32.ReleaseDC(0, hdc_screen)

    png: bytes = pixels_to_png(buf.raw, w, h)
    if out_path:
        with open(out_path, "wb") as f:
            f.write(png)
    return w, h, png


# -------------------------------------------------------------------- input

KEYEVENTF_EXTENDEDKEY: int = 0x0001
KEYEVENTF_KEYUP: int = 0x0002
KEYEVENTF_SCANCODE: int = 0x0008

INPUT_KEYBOARD: int = 1
INPUT_MOUSE: int = 0


class KEYBDINPUT(ctypes.Structure):
    _fields_: tuple[tuple[str, c_ushort | c_ulong | type]] = (("wVk", WORD), ("wScan", WORD), ("dwFlags", DWORD),
                ("time", DWORD), ("dwExtraInfo", ULONG_PTR))


class MOUSEINPUT(ctypes.Structure):
    _fields_: tuple[tuple[str, c_long | c_ulong | type]] = (("dx", ctypes.c_long), ("dy", ctypes.c_long),
                ("mouseData", DWORD), ("dwFlags", DWORD),
                ("time", DWORD), ("dwExtraInfo", ULONG_PTR))


class HARDWAREINPUT(ctypes.Structure):
    _fields_: tuple[tuple[str, c_ulong | c_ushort]] = (("uMsg", DWORD), ("wParamL", WORD), ("wParamH", WORD))


class _INPUT_UNION(ctypes.Union):
    _fields_: tuple[tuple[str, MOUSEINPUT | KEYBDINPUT | HARDWAREINPUT]] = (("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT))


class INPUT(ctypes.Structure):
    _fields_: tuple[tuple[str, c_ulong | _INPUT_UNION]] = (("type", DWORD), ("union", _INPUT_UNION))


VK: dict[str, int] = {name: code for name, code in [
    ("backspace", 0x08), ("tab", 0x09), ("enter", 0x0D), ("shift", 0x10),
    ("ctrl", 0x11), ("alt", 0x12), ("pause", 0x13), ("capslock", 0x14),
    ("esc", 0x1B), ("space", 0x20), ("pageup", 0x21), ("pagedown", 0x22),
    ("end", 0x23), ("home", 0x24), ("left", 0x25), ("up", 0x26),
    ("right", 0x27), ("down", 0x28), ("printscreen", 0x2C), ("insert", 0x2D),
    ("delete", 0x2E), ("lwin", 0x5B), ("rwin", 0x5C), ("apps", 0x5D),
    ("numlock", 0x90), ("scrolllock", 0x91),
    ("lshift", 0xA0), ("rshift", 0xA1), ("lctrl", 0xA2), ("rctrl", 0xA3),
    ("lalt", 0xA4), ("ralt", 0xA5)
] + [(f"f{i}", 0x6F + i) for i in range(1, 13)]}
for i in range(10):
    VK[f"num{i}"] = 0x60 + i
for i in range(26):
    VK[chr(ord("a") + i)] = ord("A") + i
for i in range(10):
    VK[str(i)] = ord("0") + i
VK["semicolon"] = 0xBA
VK["equal"] = 0xBB
VK["comma"] = 0xBC
VK["minus"] = 0xBD
VK["period"] = 0xBE
VK["slash"] = 0xBF
VK["grave"] = 0xC0
VK["lbracket"] = 0xDB
VK["backslash"] = 0xDC
VK["rbracket"] = 0xDD
VK["quote"] = 0xDE

# keys whose scancode is "extended"
_EXTENDED_VKS: set[int] = {0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28, 0x2D, 0x2E,
                 0x5B, 0x5C, 0x5D, 0xA3, 0xA5}


# noinspection PyUnresolvedReferences
def _send(inputs: list) -> None:
    """Send one or more INPUT structs via SendInput; raises on short send."""
    arr: Array[INPUT] = (INPUT * len(inputs))(*inputs)
    sent: Any = user32.SendInput(len(inputs), arr, ctypes.sizeof(INPUT))
    if sent != len(inputs):
        raise OSError(f"SendInput sent {sent}/{len(inputs)}")


def key_event(vk: int, down: bool) -> None:
    """Inject one keyboard event (scancode-based) for virtual-key `vk`."""
    scan: Any = user32.MapVirtualKeyW(vk, 0)
    flags: int = KEYEVENTF_SCANCODE
    if vk in _EXTENDED_VKS:
        flags |= KEYEVENTF_EXTENDEDKEY
    if not down:
        flags |= KEYEVENTF_KEYUP
    inp: INPUT = INPUT()
    inp.type = INPUT_KEYBOARD
    inp.union.ki = KEYBDINPUT(0, scan, flags, 0, 0)
    _send([inp])


def vk_of(name: str) -> int:
    """Resolve a key name ('c', 'enter', 'f5', ...) to a virtual-key code."""
    name: str = name.lower()
    if name in VK:
        return VK[name]
    if len(name) == 1:
        o: int = ord(name.upper())
        if 0x30 <= o <= 0x5A:
            return o
    raise KeyError(f"unknown key name: {name}")


def focus_window(hwnd: int) -> bool:
    """Best-effort foreground focus (works around foreground-lock)."""
    if user32.GetForegroundWindow() == hwnd:
        return True  # already focused — skip the 50ms settle sleep
    fore: int | Any = user32.GetForegroundWindow()
    cur: Any = kernel32.GetCurrentThreadId()
    ftid: Any = user32.GetWindowThreadProcessId(fore, None)
    if ftid and ftid != cur:
        user32.AttachThreadInput(cur, ftid, True)
    try:
        user32.ShowWindow(hwnd, 9)  # SW_RESTORE
        user32.SetForegroundWindow(hwnd)
        user32.SetActiveWindow(hwnd)
        user32.SetFocus(hwnd)
    finally:
        if ftid and ftid != cur:
            user32.AttachThreadInput(cur, ftid, False)
    time.sleep(0.025)
    return user32.GetForegroundWindow() == hwnd


def tap_key(name: str, hold_ms: int = 120) -> None:
    """Press and release a key with a short hold (default 120 ms)."""
    vk: int = vk_of(name)
    key_event(vk, True)
    time.sleep(hold_ms / 1000)
    key_event(vk, False)


def key_down(name: str) -> None:
    """Press (and hold) a named key."""
    key_event(vk_of(name), True)


def key_up(name: str) -> None:
    """Release a named key."""
    key_event(vk_of(name), False)


MOUSEEVENTF_MOVE: int = 0x0001
MOUSEEVENTF_LEFTDOWN: int = 0x0002
MOUSEEVENTF_LEFTUP: int = 0x0004
MOUSEEVENTF_RIGHTDOWN: int = 0x0008
MOUSEEVENTF_RIGHTUP: int = 0x0010
MOUSEEVENTF_ABSOLUTE: int = 0x8000


def mouse_move(x: int, y: int) -> None:
    """Move the cursor to absolute screen coords (0..screen w/h)."""
    sw: Any = user32.GetSystemMetrics(0)
    sh: Any = user32.GetSystemMetrics(1)
    nx: int = int(x * 65535 / (sw - 1))
    ny: int = int(y * 65535 / (sh - 1))
    inp: INPUT = INPUT()
    inp.type = INPUT_MOUSE
    inp.union.mi = MOUSEINPUT(nx, ny, 0, MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE, 0, 0)
    _send([inp])


def mouse_click(x: int, y: int, right: bool = False) -> None:
    """Move to (x, y) and click left (or right if right=True)."""
    mouse_move(x, y)
    time.sleep(0.02)
    flags: int = MOUSEEVENTF_RIGHTDOWN | MOUSEEVENTF_RIGHTUP if right else \
        MOUSEEVENTF_LEFTDOWN | MOUSEEVENTF_LEFTUP
    inp: INPUT = INPUT()
    inp.type = INPUT_MOUSE
    inp.union.mi = MOUSEINPUT(0, 0, 0, flags, 0, 0)
    _send([inp])


# ------------------------------------------------------------------ memory

class Game:
    """Handle on the running game: process id, window, memory access.

    Finds Game.exe, locates its main window, and opens a process handle
    with VM read/write + query rights. Call .close() when done.
    """

    def __init__(self, exe_name: str = "Game.exe") -> None:
        """Locate Game.exe, its window, and open a memory handle."""
        pids: list[Any] = find_pid(exe_name)
        if not pids:
            raise RuntimeError(f"{exe_name} not running")
        self.exe_name: str = exe_name
        self.pid: Any = pids[0]
        found: tuple[int, Any, Any, RECT] | None = find_game_window(pid=self.pid, exe_name=exe_name)
        if found is None:
            raise RuntimeError(f"no window for pid {self.pid}")
        self.hwnd, self.pid, self.title, self.rect = found
        self.handle: Any | None = kernel32.OpenProcess(
            PROCESS_VM_OPERATION | PROCESS_VM_READ | PROCESS_VM_WRITE |
            PROCESS_QUERY_INFORMATION, False, self.pid)
        if not self.handle:
            raise OSError(f"OpenProcess failed: {ctypes.get_last_error()}")

    def close(self) -> None:
        """Close the process handle (idempotent)."""
        if getattr(self, "handle", None):
            kernel32.CloseHandle(self.handle)
            self.handle = None

    # -- memory --
    # noinspection PyTypeChecker,PyUnresolvedReferences
    def read(self, addr: int, size: int) -> bytes:
        """Read `size` bytes at `addr`; raises OSError on failure."""
        buf: Array[c_char] = ctypes.create_string_buffer(size)
        n: type = ctypes.c_size_t(0)
        ok: Any = kernel32.ReadProcessMemory(
            self.handle, ctypes.c_void_p(addr), buf, size, ctypes.byref(n))
        if not ok:
            raise OSError(f"ReadProcessMemory failed @ {addr:#x}: "
                          f"{ctypes.get_last_error()}")
        return buf.raw[:n.value]

    # noinspection PyTypeChecker
    def write(self, addr: int, data: bytes) -> None:
        """Write `data` bytes at `addr`; raises OSError on failure."""
        n: type = ctypes.c_size_t(0)
        ok: Any = kernel32.WriteProcessMemory(
            self.handle, ctypes.c_void_p(addr), data, len(data), ctypes.byref(n))
        if not ok:
            raise OSError(f"WriteProcessMemory failed @ {addr:#x}: "
                          f"{ctypes.get_last_error()}")

    def read_i32(self, addr: int) -> int:
        """Read a little-endian int32 at `addr`."""
        return struct.unpack("<i", self.read(addr, 4))[0]

    def read_u32(self, addr: int) -> int:
        """Read a little-endian uint32 at `addr`."""
        return struct.unpack("<I", self.read(addr, 4))[0]

    def read_f32(self, addr: int) -> float:
        """Read a little-endian float32 at `addr`."""
        return struct.unpack("<f", self.read(addr, 4))[0]

    def write_i32(self, addr: int, value: int) -> None:
        """Write a little-endian int32 at `addr`."""
        self.write(addr, struct.pack("<i", value))

    # -- scan --
    def _regions(self) -> Iterator[tuple[int, type, c_ulong, c_ulong, c_ulong]]:
        """Yield (base, size, state, protect, type) for every committed
        memory region in the process via VirtualQueryEx."""
        class MBI(ctypes.Structure):
            _fields_: tuple[tuple[str, c_void_p | c_ulong | c_ushort | type]] = (("BaseAddress", ctypes.c_void_p),
                        ("AllocationBase", ctypes.c_void_p),
                        ("AllocationProtect", DWORD), ("__pad", WORD),
                        ("RegionSize", ctypes.c_size_t),
                        ("State", DWORD), ("Protect", DWORD), ("Type", DWORD),
                        ("__pad2", DWORD))
        assert ctypes.sizeof(MBI) == 48, ctypes.sizeof(MBI)
        addr: int = 0
        while addr < 0x7FFFFFFFFFFF:
            mbi: MBI = MBI()
            r: Any = kernel32.VirtualQueryEx(
                self.handle, ctypes.c_void_p(addr), ctypes.byref(mbi),
                ctypes.sizeof(mbi))
            if not r:
                break
            yield mbi.BaseAddress or 0, mbi.RegionSize, mbi.State, mbi.Protect, mbi.Type
            addr = (mbi.BaseAddress or 0) + mbi.RegionSize
            if mbi.RegionSize == 0:
                break

    def scan_i32(self, value: int, max_results: int = 10000) -> list[int]:
        """Find addresses holding int32 `value`."""
        needle: bytes = struct.pack("<i", value)
        return self._scan(needle, max_results)

    def scan_u32(self, value: int, max_results: int = 10000) -> list[int]:
        """Find addresses holding uint32 `value`."""
        needle: bytes = struct.pack("<I", value)
        return self._scan(needle, max_results)

    def scan_f32(self, value: float, max_results: int = 10000) -> list[int]:
        """Find addresses holding float32 `value`."""
        needle: bytes = struct.pack("<f", value)
        return self._scan(needle, max_results)

    # noinspection PyTypeChecker
    def _scan(self, needle: bytes, max_results: int) -> list[int]:
        """Scan all readable committed regions for `needle`; returns a
        list of matching addresses (capped at max_results)."""
        results: list[int] = []
        CHUNK: int = 1 << 20
        for base, size, state, protect, mtype in self._regions():
            if state != MEM_COMMIT:
                continue
            if mtype not in (MEM_PRIVATE, MEM_IMAGE, MEM_MAPPED):
                continue
            if protect in (PAGE_NOACCESS,) or (int(protect) & PAGE_GUARD):
                continue
            if (int(protect) & 0xFF) not in _READABLE:
                continue
            pos: int = 0
            overlap: int = len(needle) - 1
            while pos < size:
                want: int = min(CHUNK, size - pos)
                try:
                    data: bytes = self.read(base + pos, want)
                except OSError:
                    break
                start: int = 0
                while True:
                    i: int = data.find(needle, start)
                    if i < 0:
                        break
                    results.append(base + pos + i)
                    if len(results) >= max_results:
                        return results
                    start = i + 1
                pos += want - overlap if want > overlap else want
                if want <= overlap:
                    break
        return results


if __name__ == "__main__":
    g: Game = Game()
    print(f"pid={g.pid} hwnd={g.hwnd:#x} title={g.title!r} "
          f"rect={g.rect.left},{g.rect.top} {g.rect.width}x{g.rect.height}")
    g.close()
