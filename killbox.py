"""Emergency kill-switch for Ao Oni TAS runs.

A tiny always-on-top window that stays alive while a TAS script fires
keystrokes. One click releases every held key and force-kills Game.exe,
so a runaway/wedged run can't leave the game (or your keyboard) stuck.

Usage: run in a separate terminal before/alongside a TAS script:
    python killbox.py
"""

import ctypes
import os
import subprocess
import sys
import threading
import time
import tkinter as tk
from ctypes import c_wchar
# noinspection PyProtectedMember
from typing import Any

from narwhals import Array

HERE: str = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from instrument import (find_pid, is_admin,  # noqa: E402
                        relaunch_elevated)
from tas import release_all  # noqa: E402


def kill_game() -> int:
    """taskkill /F every Game.exe process; returns count killed."""
    pids: list[Any] = find_pid("Game.exe")
    for pid in pids:
        subprocess.run(["taskkill", "/PID", str(pid), "/F"],
                       capture_output=True)
    return len(pids)


# noinspection PyBroadException,PyTypeHints
def kill_tas() -> int:
    """Kill python processes running TAS scripts (run_*.py, tas_gui.py,
    tas.py ...), excluding this killbox itself. Returns count killed."""
    import json
    ps: str = ("Get-CimInstance Win32_Process -Filter \"Name like 'python%'\" "
          "| Select-Object ProcessId,CommandLine | ConvertTo-Json")
    exe: str = r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe"
    if not os.path.exists(exe):
        exe: str = "powershell"
    try:
        out: str = subprocess.run(
            [exe, "-NoProfile", "-Command", ps],
            capture_output=True, text=True, timeout=15).stdout
        procs: list[Any] | dict[Any, Any] = json.loads(out) if out.strip() else []
        if isinstance(procs, dict):
            procs: list[dict[Any, Any]] = [procs]
    except Exception:
        return 0
    me: int = os.getpid()
    n: int = 0
    for p in procs:
        pid: Any | None = p.get("ProcessId")
        cmd: str = (p.get("CommandLine") or "").lower()
        if pid and pid != me and "run_" in cmd:
            subprocess.run(["taskkill", "/PID", str(pid), "/F"],
                           capture_output=True)
            n += 1
    return n


# noinspection PyBroadException
def _noactivate(root: tk.Tk) -> None:
    """WS_EX_NOACTIVATE: clicking the window never steals foreground
    focus, so the game keeps running while the killbox is used."""
    try:
        user32: Any = ctypes.windll.user32
        GWL_EXSTYLE: int = -20
        WS_EX_NOACTIVATE: int = 0x08000000
        hwnd: int = root.winfo_id()
        for _ in range(4):
            if not hwnd:
                break
            ex: Any = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
            user32.SetWindowLongW(hwnd, GWL_EXSTYLE,
                                  ex | WS_EX_NOACTIVATE)
            hwnd = user32.GetParent(hwnd)
    except Exception:
        pass


def _make_noactivate() -> None:
    """WS_EX_NOACTIVATE on the Tk toplevel: clickable but never steals
    focus, so the game stays foreground while pressing buttons.
    Retries until the window exists (title lookup, like tas_gui)."""
    from ctypes import wintypes
    u: Any = ctypes.windll.user32
    GWL_EXSTYLE: int = -20
    WS_EX_NOACTIVATE: int = 0x08000000
    found: list[int] = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def cb(handle: int, _: int) -> bool:
        """EnumWindows callback: collect the 'TAS KILLBOX' toplevel."""
        buf: Array[c_wchar] = ctypes.create_unicode_buffer(64)
        u.GetWindowTextW(handle, buf, 64)
        if buf.value == "TAS KILLBOX":
            found.append(handle)
        return True

    for _ in range(50):
        found.clear()
        u.EnumWindows(cb, 0)
        if found:
            break
        time.sleep(0.1)
    if not found:
        return
    hwnd: int = found[0]
    style: Any = u.GetWindowLongPtrW(hwnd, GWL_EXSTYLE)
    u.SetWindowLongPtrW(hwnd, GWL_EXSTYLE, style | WS_EX_NOACTIVATE)


def main() -> None:
    """Build the killbox window and run the Tk main loop.

    Self-elevates: taskkill on an elevated Game.exe needs admin."""
    if not is_admin() and relaunch_elevated():
        return  # elevated copy is taking over
    root: tk.Tk = tk.Tk()
    root.title("TAS KILLBOX")
    root.attributes("-topmost", True)
    _noactivate(root)
    threading.Thread(target=_make_noactivate, daemon=True).start()
    root.resizable(False, False)

    tk.Label(root, text="Ao Oni TAS — emergency stop",
             font=("Consolas", 10, "bold")).pack(padx=12, pady=(10, 4))
    tk.Label(root, text="Unfocusable — clicks don't pause the game\n"
                        "KILL GAME also kills TAS + releases keys",
             font=("Consolas", 8), justify="left").pack(padx=12)

    status = tk.Label(root, text="", font=("Consolas", 8), fg="gray")
    status.pack(padx=12, pady=(6, 0))

    # noinspection PyTypeChecker
    def refresh() -> None:
        """Refresh the Game.exe pid status line; reschedules itself."""
        pids: list[Any] = find_pid("Game.exe")
        status.config(
            text=f"Game.exe: {'pid ' + ', '.join(map(str, pids)) if pids else 'not running'}",
            fg="darkgreen" if pids else "gray")
        root.after(1000, refresh)

    def on_kill() -> None:
        """KILL GAME: kill TAS (+release keys), then Game.exe."""
        # kill tas first (releases stuck virtual/OS keys), then the game
        n_tas: int = kill_tas()
        release_all()
        n: int = kill_game()
        status.config(
            text=f"killed {n} game + {n_tas} tas process(es)", fg="red")

    def on_kill_tas() -> None:
        """KILL TAS: kill python TAS processes, then release keys."""
        n: int = kill_tas()
        release_all()  # a killed script can't send its own key_ups
        status.config(text=f"killed {n} tas process(es)", fg="red")

    def on_release() -> None:
        """Release every held key on both input channels."""
        release_all()
        status.config(text="keys released", fg="darkorange")

    row: tk.Frame = tk.Frame(root)
    row.pack(padx=12, pady=10)
    tk.Button(row, text="KILL GAME", width=12, bg="#c03030",
              fg="white", font=("Consolas", 10, "bold"),
              command=on_kill).pack(side="left", padx=4)
    tk.Button(row, text="KILL TAS", width=12, bg="#c03030",
              fg="white", font=("Consolas", 10, "bold"),
              command=on_kill_tas).pack(side="left", padx=4)
    tk.Button(row, text="release keys", width=12,
              command=on_release).pack(side="left", padx=4)
    tk.Button(row, text="close", width=8,
              command=root.destroy).pack(side="left", padx=4)

    refresh()
    root.mainloop()


if __name__ == "__main__":
    main()
