"""Ao Oni TAS run — segmented.

Boot options (--boot):
  new    title -> new game -> name entry -> map 10   (default)
  load   title -> load -> in-game (top save slot)
  none   assume the game is already running in-game

Segments (post-boot), in order:
  plate         map 10 -> map 6   (plate + hall transit)
  library_key   map 6  -> map 1   (chair/switch16 + transit)
  library       map 1  -> map 9   (door + oni-distance dodging)
  bathroom      map 9  -> map 15 -> map 9
  ...

Usage:
  python run_tas.py                      # boot new + all segments
  python run_tas.py --list               # show segments
  python run_tas.py --from library_key   # run library_key..blue_piece_3
  python run_tas.py --from library_key --to library   # stop after library
  python run_tas.py --to piano           # plate..piano (from the start)
  python run_tas.py --only plate         # just one segment
  python run_tas.py --only plate --boot none   # game already in-game
  python run_tas.py --boot load --slot 2       # load File2 specifically
  python run_tas.py --cheat                    # pass cheat=True to segments
  python run_tas.py --name HIRO                 # custom hero name (new boot)
  python run_tas.py --name GODMODE --cheat      # secret name (cheat only)
  python run_tas.py --credits                  # full run + ending credits
  python run_tas.py --speedrun                 # OS 's' key after name OK +
                                             # at each segment end (full run
                                             # only: new boot, all segments)
  python run_tas.py --dev                      # + tas_gui right-third,
                                             # killbox top-center
  python run_tas.py --fullscreen               # game fullscreen (alt+enter)
  python run_tas.py --windowed              # game windowed (alt+enter)
"""

import ctypes
import inspect
import os
import subprocess
import sys
import time
from time import sleep
from typing import Any, Callable
from warnings import deprecated

import taslib

HERE: str = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from tas import release_all  # noqa: E402
from taslib import TAS, ensure_game  # noqa: E402
from instrument import (tap_key, key_down, key_up, focus_window,
                        user32, _enum_windows, find_pid,
                        is_admin, relaunch_elevated, set_priority,
                        PRIORITY_HIGH, Game, RECT)  # noqa: E402
from marshal_load import BStr


USAGE: str = """\
usage: python run_tas.py [options]

run the Ao Oni TAS (24 segments, plate -> blue_piece_3, + optional credits)

options:
  --list                show segment names/descriptions and exit
  --boot new|load|none  how to reach the game (default: new)
                        new   = title -> new game -> name entry -> map 10
                        load  = title -> load -> in-game (top save slot)
                        none  = game already running in-game
  --only SEG            run just one segment
  --from SEG            run SEG..last (or --to)
  --to SEG              run from start/--from .. SEG
  --slot N              save slot 1-4 for --boot load (default: newest)
  --name NAME           custom hero name at name entry (new boot);
                        secret names (JMU, BLOCKMAN, SOUTHPARK, GODMODE,
                        HIROSI, TIMER) require --cheat
  --cheat               enable cheat mode (var-driven safe codes, secret
                        names); off when absent
  --credits             after the last segment, skip through the ending
                        to the credits (requires full run)
  --speedrun            launch LiveSplit with the .lss run from splits/
                        (window pinned top-left), then send a real OS
                        's' keypress right after OK in the name menu and
                        at the end of every segment (not credits).
                        Requires --boot new and a full run: no --only,
                        and --from/--to must not truncate the segments
  --dev                 open tas_gui docked to the right third of the
                        screen (full height) and killbox top-center,
                        then run the TAS normally
  --fullscreen          switch the game to fullscreen (alt+enter) right
                        after its window appears; no-op if already
                        fullscreen. Incompatible with --dev/--speedrun
  --windowed            switch the game to windowed (alt+enter) right
                        after its window appears; no-op if already
                        windowed.
  --no-admin            skip the UAC elevation relaunch (default: the
                        script re-runs itself as administrator so
                        Game.exe launches elevated and both processes
                        run at high priority)
  --help                show this message and exit
"""


def _expect_map(tas: TAS, mid: int, timeout: float = 20.0) -> None:
    """Segment precondition: hard-wait for start map `mid`. Raises
    TimeoutError if the game isn't in the expected state (e.g. wrong
    save loaded) instead of drifting through the segment."""
    tas.wait_map(mid, timeout=timeout)


def _done(tas: TAS, name: str) -> None:
    """Log end-of-segment state for audit/replay."""
    st: dict[Any, Any] | list[Any] | BStr | object | None | Any = tas.state()
    print(f">>> {name} DONE: scene={st.get('scene')} "
          f"map={st.get('map_id')} pos={tas.pos()} "
          f"gold={st.get('gold')}", flush=True)


# ---------- boot ----------

# Secret hero names checked by Map003 EV001 at new game (actor 2's
# name, entered at Scene_Name). Each flips switches then renames the
# actor back to 'Hiroshi'. Effect per dumps/Map003.txt:
#   JMU       -> switch 189
#   BLOCKMAN  -> switch 187 (also picks easier oni vars 42/43 when
#                switch 187 was already off: 30/5 vs 180/2)
#   SOUTHPARK -> switches 76, 27
#   GODMODE   -> switch 150
#   HIROSI    -> switch 47
#   TIMER     -> switch 43
SECRET_NAMES: set[str] = {"JMU", "BLOCKMAN", "SOUTHPARK",
                          "GODMODE", "HIROSI", "TIMER"}

SPEEDRUN_KEY: str = "s"
SPLITS_DIR: str = os.path.join(HERE, "splits")


def _kill_livesplit() -> None:
    """Force-close every running LiveSplit.exe so the .lss loads
    into a fresh instance."""
    for pid in find_pid("LiveSplit.exe"):
        subprocess.run(["taskkill", "/F", "/PID", str(pid)],
                       capture_output=True)
    for _ in range(50):
        if not _enum_windows(title_contains="livesplit"):
            return
        time.sleep(0.1)


def _launch_speedrun_timer() -> None:
    """--speedrun setup: open the .lss run from splits/ in LiveSplit,
    wait for its window, and pin it to the top-left corner. The OS
    's' taps then reach it through LiveSplit's global hotkeys."""
    lss: str | None = None
    if os.path.isdir(SPLITS_DIR):
        lss = next((os.path.join(SPLITS_DIR, f) for f in
                    sorted(os.listdir(SPLITS_DIR))
                    if f.lower().endswith(".lss")), None)
    if not lss:
        print(">>> speedrun: WARN no .lss run in splits/ — "
              "timer not launched", flush=True)
        return
    if find_pid("LiveSplit.exe") or _enum_windows(
            title_contains="livesplit"):
        print(">>> speedrun: closing existing LiveSplit", flush=True)
        _kill_livesplit()
    # shell file association: .lss opens with whatever LiveSplit
    # install the OS has registered — no hardcoded exe path
    os.startfile(lss)
    print(f">>> speedrun: launched {os.path.basename(lss)}", flush=True)
    # wait for the LiveSplit window (cold start can take a while)
    hwnd: int | None = None
    for _ in range(300):
        wins: list[tuple[int, Any, Any, RECT]] = _enum_windows(title_contains="livesplit")
        if wins:
            hwnd = max(wins, key=lambda w: w[3].width * w[3].height)[0]
            break
        time.sleep(0.1)
    if hwnd is None:
        print(">>> speedrun: WARN no LiveSplit window appeared", flush=True)
        return
    # MoveWindow, not SetWindowPos — SetWindowPos fails on LiveSplit's
    # window (returns 0) while MoveWindow works. LiveSplit restores
    # its own position/size while loading the run, so re-pin until
    # the rect actually reports 0,0 (size re-read each pass).
    pinned: bool = False
    for _ in range(20):
        r: RECT = _win_rect(hwnd)
        _move(hwnd, 0, 0, r.right - r.left, r.bottom - r.top)
        time.sleep(0.25)
        r = RECT()
        user32.GetWindowRect(hwnd, ctypes.byref(r))
        if r.left == 0 and r.top == 0:
            pinned = True
            break
    if pinned:
        print(">>> speedrun: LiveSplit pinned top-left", flush=True)
    else:
        print(">>> speedrun: WARN LiveSplit window would not stay "
              "at 0,0", flush=True)


def _os_tap(key: str = SPEEDRUN_KEY) -> None:
    """Send a real OS key event (SendInput) — bypasses the virtual
    input channel used by tas.tap/vtap. Deliberately does NOT focus
    the game window: the event goes to the OS input stream so an
    external program (global hotkey listener, splitter, etc.) sees
    it, not the game."""
    tap_key(key)


# ---------- window placement ----------

def _screen_wh() -> tuple[int, int]:
    """Primary monitor size in pixels."""
    return user32.GetSystemMetrics(0), user32.GetSystemMetrics(1)


def _win_rect(hwnd: int) -> RECT:
    """Current screen rect of a window."""
    r: RECT = RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(r))
    return r


def _move(hwnd: int, x: int, y: int, w: int, h: int) -> None:
    """Move/resize a window. MoveWindow, not SetWindowPos — the latter
    fails on some of these windows (e.g. LiveSplit's)."""
    user32.MoveWindow(hwnd, x, y, w, h, True)


def _wait_window(title_contains: str, timeout: float = 30.0) -> int | None:
    """Poll for a visible top-level window whose title contains
    `title_contains` (case-insensitive); returns its hwnd or None."""
    deadline: float = time.time() + timeout
    while time.time() < deadline:
        wins: list[tuple[int, Any, Any, RECT]] = _enum_windows(title_contains=title_contains)
        if wins:
            return max(wins, key=lambda w: w[3].width * w[3].height)[0]
        time.sleep(0.1)
    return None


def _center_game(hwnd: int) -> None:
    """Center the game window on the primary monitor, keeping its
    current size."""
    r: RECT = _win_rect(hwnd)
    w: int = r.right - r.left
    h: int = r.bottom - r.top
    sw, sh = _screen_wh()
    _move(hwnd, (sw - w) // 2, (sh - h) // 2, w, h)


def _kill_dev_tools() -> None:
    """Force-kill the tas_gui/killbox processes spawned by --dev,
    matched by their window titles (pid comes from the enum)."""
    pids: set[int] = set()
    for title in ("ao oni tas", "tas killbox"):
        for _, pid, _, _ in _enum_windows(title_contains=title):
            pids.add(pid)
    for pid in pids:
        subprocess.run(["taskkill", "/F", "/PID", str(pid)],
                       capture_output=True)


def _is_fullscreen(hwnd: int) -> bool:
    """True when the window's rect covers the whole primary monitor
    (fullscreen borderless), vs. a windowed/maximized rect."""
    r: RECT = _win_rect(hwnd)
    sw, sh = _screen_wh()
    return r.left <= 0 and r.top <= 0 and r.right >= sw and r.bottom >= sh


def _toggle_fullscreen(hwnd: int) -> None:
    """OS-level alt+enter — the game's fullscreen toggle. Real key
    events (not virtual input): the RGSS player reads this combo at
    the OS/DirectInput layer."""
    focus_window(hwnd)
    key_down("alt")
    time.sleep(0.05)
    tap_key("enter", hold_ms=60)
    time.sleep(0.05)
    key_up("alt")


def _place_dev_tools() -> None:
    """--dev: spawn tas_gui docked to the right third of the screen
    (full height) and killbox at top-center, then leave them running."""
    sw, sh = _screen_wh()
    _: subprocess.Popen = subprocess.Popen(
        [sys.executable, os.path.join(HERE, "tas_gui.py"), "--quiet"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    hwnd: int | None = _wait_window("ao oni tas")
    if hwnd is not None:
        _move(hwnd, sw - sw // 3, 0, sw // 3, sh)
        print(">>> dev: tas_gui docked right", flush=True)
    else:
        print(">>> dev: WARN tas_gui window not found", flush=True)
    _: subprocess.Popen = subprocess.Popen(
        [sys.executable, os.path.join(HERE, "killbox.py")])
    hwnd = _wait_window("tas killbox")
    if hwnd is not None:
        r: RECT = _win_rect(hwnd)
        _move(hwnd, (sw - (r.right - r.left)) // 2, 0,
              r.right - r.left, r.bottom - r.top)
        print(">>> dev: killbox top-center", flush=True)
    else:
        print(">>> dev: WARN killbox window not found", flush=True)


def new_game(tas: TAS, name: str | None = None, cheat: bool = False,
             speedrun: bool = False) -> None:
    """Scene_Title -> new game -> skip opening -> name entry -> map 10.
    `name` types a custom hero name via tas.name_set; secret names
    (SECRET_NAMES) require cheat=True."""
    # 1. boot -> title
    tas.wait_scene("Scene_Title", timeout=120)
    print(">>> at title")

    # 2. confirm (new game) -> opening scene
    while True:
        if tas.cmd_index() == 1:
            tas.tap("up")
        elif tas.cmd_index() == 2:
            tas.tap("down")
        else:
            break
    tas.spam("c", lambda _: tas.scene() == "Scene_Map")
    print(">>> title confirm")

    # 3. opening cutscene (Scene_Map) -> skip with q -> name entry
    tas.hold_until("q", lambda _: tas.scene() == "Scene_Name",
                   timeout=10, what="Scene_Name")
    print(">>> name entry")

    # 4. name entry: --name types a custom name, else keep default
    if name:
        if name.upper() in SECRET_NAMES and not cheat:
            raise SystemExit(
                f"--name {name} is a secret name — needs --cheat")
        if not tas.name_set(name):
            raise RuntimeError(f"name_set({name!r}) failed")
    else:
        tas.tap("up")
        tas.tap("c")
    print(">>> name confirm")
    if speedrun:
        _os_tap()
        print(f">>> speedrun: OS '{SPEEDRUN_KEY}' after name OK")

    # 5. back to cutscene -> skip -> first playable map
    print(">>> cutscene started, skipping with q")
    tas.hold_until("q", lambda _: tas.map_id() == 10,
                   timeout=300, what="map 10")
    tas.wait(lambda _: tas.can_move())
    _done(tas, "new_game")


def _select_save_slot(tas: TAS, target: int) -> None:
    """Move the Scene_File cursor to slot `target` (0-3) using
    save_file() feedback — shortest up/down path, verified per step."""
    for _ in range(8):
        fv: dict[str | Any, int | list[dict[str, bool | int | float | Any]] | Any] = tas.save_file()
        cur: int | None = fv.get("index")
        if cur is None or cur == target:
            return
        diff: int = (target - cur) % 4
        tas.tap("down" if diff <= 2 else "up")
        sleep(0.15)
    print(f">>> WARN: could not reach save slot {target + 1}", flush=True)


def load_game(tas: TAS, slot: int | None = None) -> None:
    """Scene_Title -> load -> in-game. `slot` is 1-4 (File1-4); the
    cursor is navigated there before confirming. None = whatever the
    scene pre-selects (newest save)."""
    # 1. boot -> title
    tas.wait_scene("Scene_Title", timeout=120)
    print(">>> at title")

    # 2. confirm (load game)
    while True:
        if tas.cmd_index() == 0:
            tas.tap("down")
        elif tas.cmd_index() == 2:
            tas.tap("up")
        else:
            break
    tas.spam("c", lambda _: tas.scene() == "Scene_Load",
             timeout=60, what="load menu")
    print(">>> title confirm")
    if slot is not None:
        _select_save_slot(tas, slot - 1)
        print(f">>> save slot {slot} selected: {tas.save_file()}",
              flush=True)
    tas.spam("c", lambda _: tas.can_move(), timeout=180, what="Loading")
    _done(tas, "load_game")


# ---------- segments ----------

def seg_plate(tas: TAS) -> None:
    """map 10 -> map 6: grab the plate, cross the hall."""
    _expect_map(tas, 10)
    tas.wait(lambda _: tas.can_move())
    tas.walk("right", 8)
    tas.wait_map(11)
    tas.walk(direction="up", tiles=6)
    tas.walk(direction="right", tiles=2)
    tas.spam("c", lambda _: tas.in_dialog(), timeout=60, what="plate")
    tas.skip_dialog()
    # plate found
    tas.walk(direction="left", tiles=2)
    tas.walk(direction="down", tiles=6)
    tas.hold_until("left", lambda _: tas.in_dialog(),
                   timeout=180, what="map 4")
    tas.skip_dialog()
    tas.wait_dialog_open()
    tas.skip_dialog()
    tas.walk(direction="right", tiles=3)
    tas.walk(direction="up", tiles=2)
    tas.wait_map(13)
    tas.walk(direction="up", tiles=2)
    tas.walk(direction="right", tiles=2)
    tas.walk(direction="up", tiles=1)
    _done(tas, "plate")


def seg_library_key(tas: TAS) -> None:
    """map 6 -> map 1: chair puzzle (switch16) + transit to library."""
    _expect_map(tas, 6)
    tas.walk(direction="up", tiles=7)
    tas.walk(direction="right", tiles=2)
    if not tas.spam("c", lambda _: tas.switch(16), timeout=60,
                    what="switch16 chair-right", max_taps=200):
        print(">>> WARN: chair-right interaction never triggered")
    tas.walk(direction="right", tiles=1)
    tas.turn("up")
    tas.spam("c", lambda _: tas.in_dialog(), timeout=10, what="pick library key")
    tas.skip_dialog()
    tas.walk(direction="left", tiles=3)
    tas.walk(direction="down", tiles=8)
    tas.wait_map(13)
    tas.walk(direction="left", tiles=2)
    tas.walk(direction="down", tiles=3)
    tas.wait_map(4)
    tas.walk(direction="right", tiles=3)
    tas.wait_map(10)
    tas.walk(direction="right", tiles=3)
    tas.walk(direction="up", tiles=1)
    tas.wait_dialog_open()
    tas.skip_dialog()
    tas.wait_map(1)
    _done(tas, "library_key")


def seg_library_dodge(tas: TAS) -> None:
    """map 1 -> map 9: library door + oni-distance dodging."""
    _expect_map(tas, 1)
    tas.wait(lambda _: tas.can_move(), timeout=60)
    tas.walk(direction="up", tiles=2)
    tas.walk(direction="left", tiles=10)
    tas.walk(direction="up", tiles=5)
    tas.turn("left")
    # object pages arm only while switch 49 (oni-appears) is OFF.
    # Soft-wait so a wrong guess can't deadlock the segment.
    try:
        tas.wait(lambda _: not tas.switch(49), timeout=20, # shouldn't happen
                 what="switch49 clear")
    except TimeoutError:
        pass
    tas.spam("c", lambda _: tas.in_dialog(), diag_every=5,
             what="map1 object")
    tas.skip_dialog()
    tas.wait(lambda _: not tas.can_move(), timeout=60)
    tas.wait(lambda _: tas.can_move(), timeout=60)
    tas.walk(direction="down", tiles=5)
    tas.walk(direction="right", tiles=10)
    tas.walk(direction="down", tiles=2)
    tas.wait(lambda _: tas.oni_dist() == 1, timeout=60,
             what="oni close")
    tas.walk(direction="down", tiles=1)
    tas.wait_map(10)
    tas.walk(direction="left", tiles=3)
    tas.wait(lambda _: tas.oni_dist() == 1, timeout=60,
             what="oni close")
    tas.walk(direction="left", tiles=1)
    tas.wait_map(4)
    tas.walk(direction="left", tiles=10)
    tas.wait(lambda _: tas.oni_dist() == 4, timeout=60,
             what="oni close")
    tas.walk(direction="left", tiles=1)
    tas.wait_map(9)
    tas.walk(direction="left", tiles=6)
    tas.walk(direction="up", tiles=1)
    tas.wait_map(15)
    tas.walk(direction="left", tiles=4)
    try:
        tas.wait(lambda _: not tas.switch(49), timeout=20,
                 what="switch49 clear")
    except TimeoutError:
        pass
    tas.spam("c", lambda _: tas.in_dialog(), timeout=60, what="bathtub",
             diag_every=5)
    tas.skip_dialog()
    tas.walk(direction="right", tiles=4)
    tas.walk(direction="down", tiles=1)
    tas.wait_map(9)
    _done(tas, "library")


def seg_doorknob(tas: TAS) -> None:
    """map 9 -> map 4 -> map 13 -> map 20 -> map 26 -> map 19
    -> map 8: doorknob puzzle — use the screwdriver (item 4,
    CE15) in the bedroom to get the doorknob, move
    the bed, exit to map 8."""
    _expect_map(tas, 9)
    tas.walk(direction="right", tiles=7)
    tas.wait_map(4)
    tas.walk(direction="right", tiles=7)
    tas.walk(direction="up", tiles=1)
    tas.wait_map(13)
    tas.walk(direction="up", tiles=1)
    tas.walk(direction="left", tiles=1)
    tas.walk(direction="down", tiles=9)
    tas.walk(direction="right", tiles=4)
    tas.walk(direction="up", tiles=1)
    tas.wait_map(20)
    tas.walk(direction="up", tiles=7)
    tas.wait_map(26)
    tas.walk(direction="left", tiles=1)
    tas.walk(direction="up", tiles=8)
    tas.wait_dialog_open()
    tas.skip_dialog()
    tas.wait(lambda _: tas.can_move(), timeout=60, what="cutscene")
    tas.turn("up")
    tas.open_item_menu(timeout=20)
    # Screwdriver (item 4, CE15 '+driver'): at (8,9) it yields
    # the doorknob + dialog — the segment's namesake.
    # Navigate the item list by id, not blind taps (TASv17+ state).
    if not tas.item_use(4):
        raise RuntimeError("item_use(4) failed in Scene_Item")
    tas.wait_dialog_open()
    tas.skip_dialog()
    tas.walk(direction="right", tiles=1)
    tas.walk(direction="down", tiles=9)
    tas.wait_map(20)
    tas.walk(direction="down", tiles=4)
    tas.walk(direction="left", tiles=1)
    tas.wait_dialog_open()
    tas.skip_dialog()
    tas.wait_map(19)
    tas.walk(direction="left", tiles=5)
    tas.walk(direction="down", tiles=3)
    tas.turn("left")
    tas.spam("c", lambda _: tas.switch(13), timeout=60, what="bed moved")
    tas.walk(direction="left", tiles=1)
    tas.wait_map(8)
    _done(tas, "doorknob")


def seg_piano(tas: TAS, cheat: bool = False) -> None:
    """map 8 -> map 13: piano-room safe. cheat=True picks the code
    from var16 directly; otherwise tries the 5 codes in tap-cost
    order (9761, 6799, 1416, 6392, 5156), using var12==0 as the
    wrong-code signal (this safe resets var12 on failure)."""
    _expect_map(tas, 8)
    tas.walk(direction="right", tiles=8)
    tas.walk(direction="up", tiles=7)
    tas.spam("c", lambda _: tas.switch(22), timeout=60, what="piano room shelf")
    tas.spam("c", lambda _: tas.in_dialog(), timeout=60, what="piano room safe")
    if cheat:
        code: str = ("9761", "6392", "1416", "6799", "5156")[tas.var(16) - 1]
        if not tas.num_set(code):
            raise RuntimeError(f"num_set({code}) failed")
        tas.tap_until("c", lambda _: not tas.in_dialog(), timeout=20)
    else:
        # up/down direction per digit (TASv18 repeat? fix required)
        # num_set walks cursor + picks shortest
        # codes not in order of id, but fastest to slowest
        # code 1: 9761 (9 taps)
        if not tas.num_set("9761"):
            raise RuntimeError("num_set(9761) failed")
        tas.tap_until("c", lambda _: not tas.in_dialog(), timeout=20)
        if tas.var(12) == 0:
            tas.tap_until("c", lambda _: tas.in_dialog(), timeout=20)
            # code 2: 6799 (9 taps)
            if not tas.num_set("6799",):
                raise RuntimeError("num_set(6799) failed")
            tas.tap_until("c", lambda _: not tas.in_dialog(), timeout=20)
            if tas.var(12) == 0:
                tas.tap_until("c", lambda _: tas.in_dialog(), timeout=20)
                # code 3: 1416 (10 taps)
                if not tas.num_set("1416"):
                    raise RuntimeError("num_set(1416) failed")
                tas.tap_until("c", lambda _: not tas.in_dialog(), timeout=20)
                if tas.var(12) == 0:
                    tas.tap_until("c", lambda _: tas.in_dialog(), timeout=20)
                    # code 4: 6392 (10 taps)
                    if not tas.num_set("6392"):
                        raise RuntimeError("num_set(6392) failed")
                    tas.tap_until("c", lambda _: not tas.in_dialog(), timeout=20)
                    if tas.var(12) == 0:
                        tas.tap_until("c", lambda _: tas.in_dialog(), timeout=20)
                        # code 5: 5156 (15 taps)
                        if not tas.num_set("5156"):
                            raise RuntimeError("num_set(5156) failed")
                        tas.tap_until("c", lambda _: not tas.in_dialog(), timeout=20)
                        if tas.var(12) == 0:
                            raise RuntimeError("no code worked")
    tas.spam("c", lambda _: tas.in_dialog(), timeout=20, what="pick child bedroom key")
    tas.skip_dialog()
    tas.walk(direction="down", tiles=8)
    tas.walk(direction="left", tiles=4)
    tas.walk(direction="down", tiles=1)
    tas.wait_dialog_open()
    tas.skip_dialog()
    tas.wait_map(13)
    _done(tas, "piano")


def seg_lighter_fuel(tas: TAS) -> None:
    """map 13 -> map 25 -> map 13 -> map 72 -> map 5: push the
    chairs in the storeroom, pick up the lighter fuel, back out
    through the hall to map 5."""
    _expect_map(tas, 13)
    tas.walk(direction="right", tiles=2)
    tas.walk(direction="up", tiles=10)
    tas.walk(direction="left", tiles=2)
    tas.walk(direction="up", tiles=1)
    tas.wait_dialog_open()
    tas.skip_dialog()
    tas.wait_map(25)
    tas.walk(direction="right", tiles=2)
    taslib.key_down("up")
    for _ in range(5):
        tas.spam("c", lambda _: tas.event_running(), timeout=10, what="push chair")
        tas.wait(lambda _: tas.moving(), timeout=10, what="move to chair")
    taslib.key_up("up")
    tas.spam("c", lambda _: tas.event_running(), timeout=10, what="push chair")
    tas.walk(direction="right", tiles=1)
    tas.walk(direction="up", tiles=2)
    tas.turn("left")
    tas.spam("c", lambda _: tas.event_running(), timeout=10, what="push chair")
    tas.walk(direction="down", tiles=1)
    tas.walk(direction="left", tiles=2)
    tas.turn("up")
    tas.spam("c", lambda _: tas.in_dialog(), timeout=10, what="pick lighter fuel")
    tas.skip_dialog()
    tas.tap_until("c", lambda _: not tas.event_running(), timeout=10)
    tas.walk(direction="left", tiles=1)
    tas.walk(direction="down", tiles=7)
    tas.wait_map(13)
    tas.walk(direction="right", tiles=4)
    tas.walk(direction="down", tiles=3)
    tas.wait_map(4)
    tas.walk(direction="left", tiles=3)
    tas.walk(direction="up", tiles=5)
    tas.wait_map(72)
    tas.walk(direction="right", tiles=4)
    tas.wait_map(5)
    _done(tas, "lighter_fuel")


@deprecated("faster route but unviable")
def alt_seg_tatami_dodge(tas: TAS) -> None:
    """map 5 -> map 72 -> map 5: exhaustion dodging"""
    _expect_map(tas, 5)
    tas.walk(direction="up", tiles=7)
    tas.walk(direction="down", tiles=5)
    tas.walk(direction="left", tiles=1)
    tas.wait_map(72)
    tas.walk(direction="left", tiles=1)
    tas.wait(lambda _: not tas.moving(), timeout=10, what="wait oni")
    steps: int | None = tas.steps()
    if steps is None:
        raise RuntimeError("no steps available")
    # if start was viable 27 would have had to be tweaked further
    tas.oni_dodge((11, 7), (12, 8), lambda _: tas.steps() - steps >= 27, timeout=30)
    tas.walk(direction="right", tiles=1)
    tas.wait_map(5)
    _done(tas, "tatami_dodge")


def seg_tatami_dodge(tas: TAS) -> None:
    """map 5 -> map 72 -> map 4 -> map 13 -> map 25 -> map 13
    -> map 4 -> map 72 -> map 5: timed run through the tatami
    corridor dodging the oni (one tight-timing step)."""
    _expect_map(tas, 5)
    tas.walk(direction="up", tiles=7)
    tas.walk(direction="down", tiles=5)
    tas.walk(direction="left", tiles=1)
    tas.wait_map(72)
    tas.walk(direction="left", tiles=3)
    tas.walk(direction="down", tiles=3)
    tas.wait_map(4)
    tas.walk(direction="down", tiles=4)
    tas.walk(direction="right", tiles=3)
    tas.walk(direction="up", tiles=1)
    tas.wait_map(13)
    tas.walk(direction="up", tiles=2)
    tas.walk(direction="left", tiles=4)
    tas.walk(direction="up", tiles=1)
    tas.wait_map(25)
    tas.walk(direction="right", tiles=2)
    tas.walk(direction="left", tiles=2)
    tas.walk(direction="down", tiles=1)  # extremely tight timing
    tas.wait_map(13)
    tas.walk(direction="right", tiles=4)
    tas.walk(direction="down", tiles=3)
    tas.wait_map(4)
    tas.walk(direction="left", tiles=3)
    tas.walk(direction="up", tiles=5)
    tas.wait_map(72)
    tas.walk(direction="right", tiles=4)
    tas.wait_map(5)
    _done(tas, "tatami_dodge")


def seg_dark_room(tas: TAS) -> None:
    """map 5 -> map 7 -> map 12: use lighter/fuel items to light
    the dark room, move the shelf (switch 23), enter the cell room."""
    _expect_map(tas, 5)
    tas.walk(direction="right", tiles=2)
    tas.walk(direction="up", tiles=11)
    tas.spam("c", lambda _: tas.in_dialog(), timeout=10, what="pick lighter")
    tas.skip_dialog()
    tas.walk(direction="down", tiles=9)
    tas.walk(direction="right", tiles=9)
    tas.turn("up")
    tas.open_item_menu()
    tas.item_use(6)
    tas.open_item_menu()
    tas.item_use(7)
    tas.open_item_menu()
    tas.item_use(8)
    tas.wait(lambda _: tas.scene() == "Scene_Map", timeout=10, what="use item")
    tas.wait_dialog_open()
    tas.skip_dialog()
    tas.walk(direction="up", tiles=1)
    tas.wait_map(7)
    tas.open_item_menu()
    tas.item_use(12)
    tas.wait(lambda _: tas.scene() == "Scene_Map", timeout=10, what="use item")
    tas.walk(direction="left", tiles=3)
    tas.walk(direction="up", tiles=7)
    tas.spam("c", lambda _: tas.switch(23), timeout=10, what="move shelf")
    tas.walk(direction="up", tiles=1)
    tas.wait_map(12)
    _done(tas, "dark_room")


# noinspection PyTypeHints
def seg_cell_dodge(tas: TAS) -> None:
    """map 12 -> map 7 -> map 5 -> map 72 -> map 17: cell room —
    open/close the cell door, grab the key, then dodge the oni
    through the corridor gates (rx/ry/d heuristic per tile)."""
    _expect_map(tas, 12)
    tas.walk(direction="up", tiles=1)
    tas.spam("c", lambda _: tas.switch(24), timeout=10, what="open cell door")
    tas.walk(direction="up", tiles=2)
    tas.walk(direction="right", tiles=1)
    tas.turn("down")
    tas.spam("c", lambda _: not tas.switch(24), timeout=10, what="close cell door")
    tas.walk(direction="up", tiles=1)
    tas.turn("right")
    tas.spam("c", lambda _: tas.in_dialog(), timeout=10, what="pick up key")
    tas.skip_dialog()
    tas.walk(direction="left", tiles=1)
    tas.walk(direction="down", tiles=1)
    tas.spam("c", lambda _: tas.switch(24), timeout=10, what="open cell door")
    tas.walk(direction="up", tiles=2)
    tas.walk(direction="right", tiles=1)   # step onto the dodge start tile
    tas.oni_dodge((8, 6), (7, 7))
    tas.walk(direction="down", tiles=5)
    tas.wait_map(7)
    tas.walk(direction="down", tiles=7)
    tas.walk(direction="right", tiles=3)
    tas.walk(direction="down", tiles=1)
    tas.wait_map(5)
    tas.walk(direction="left", tiles=12)
    tas.wait_map(72)
    tas.walk(direction="left", tiles=7)
    tas.walk(direction="up", tiles=1)
    tas.wait_dialog_open()
    tas.skip_dialog()
    tas.wait_map(17)
    _done(tas, "cell_dodge")


def seg_basement(tas: TAS) -> None:
    """map 17 -> map 41 -> map 17 -> map 22: basement — push the
    chair maze, move shelves (switches 35/36/38), use items 14/15,
    open the safe (fixed code 5376), exit to map 22."""
    _expect_map(tas, 17)
    tas.walk(direction="up", tiles=11)
    tas.walk(direction="left", tiles=3)
    tas.wait_map(41)
    tas.walk(direction="left", tiles=6)
    tas.walk(direction="down", tiles=2)
    taslib.key_down("right")
    tas.spam("c", lambda _: tas.event_running(), timeout=10, what="push chair")
    tas.wait(lambda _: tas.moving(), timeout=10, what="move to chair")
    tas.spam("c", lambda _: tas.event_running(), timeout=10, what="push chair")
    taslib.key_up("right")
    tas.walk(direction="up", tiles=1)
    tas.walk(direction="right", tiles=3)
    tas.walk(direction="down", tiles=2)
    tas.walk(direction="left", tiles=1)
    taslib.key_down("up")
    for _ in range(2):
        tas.spam("c", lambda _: tas.event_running(), timeout=10, what="push chair")
        tas.wait(lambda _: tas.moving(), timeout=10, what="move to chair")
    taslib.key_up("up")
    tas.spam("c", lambda _: tas.event_running(), timeout=10, what="push chair")
    tas.walk(direction="right", tiles=1)
    tas.walk(direction="up", tiles=2)
    taslib.key_down("left")
    tas.spam("c", lambda _: tas.event_running(), timeout=10, what="push chair")
    tas.wait(lambda _: tas.moving(), timeout=10, what="move to chair")
    tas.spam("c", lambda _: tas.event_running(), timeout=10, what="push chair")
    taslib.key_up("left")
    tas.walk(direction="down", tiles=1)
    tas.walk(direction="left", tiles=2)
    tas.turn("up")
    tas.spam("c", lambda _: tas.in_dialog(), timeout=10, what="push chair")
    tas.skip_dialog()
    tas.spam("c", lambda _: not tas.event_running(), timeout=10, what="push chair")
    tas.walk(direction="right", tiles=6)
    tas.wait_map(17)
    tas.walk(direction="right", tiles=8)
    tas.walk(direction="up", tiles=1)
    tas.spam("c", lambda _: tas.switch(35), timeout=20, what="left shelf")
    tas.walk(direction="right", tiles=2)
    tas.turn("up")
    tas.spam("c", lambda _: tas.switch(36), timeout=20, what="right shelf")
    tas.walk(direction="up", tiles=1)
    tas.open_item_menu()
    tas.item_use(14)
    tas.wait_dialog_open()
    tas.skip_dialog()
    tas.open_item_menu()
    tas.item_use(15)
    tas.spam("c", lambda _: tas.switch(38), timeout=20, what="unscrew lid")
    tas.spam("c", lambda _: tas.in_dialog(), timeout=60, what="basement safe")
    if not tas.num_set("5376"):
        raise RuntimeError("num_set(5376) failed")
    tas.tap_until("c", lambda _: not tas.in_dialog(), timeout=20)
    tas.spam("c", lambda _: tas.in_dialog(), timeout=60, what="pick annex key")
    tas.skip_dialog()
    tas.walk(direction="down", tiles=2)
    tas.walk(direction="right", tiles=2)
    tas.wait_map(22)
    _done(tas, "basement")


def seg_mika_oni_dodge(tas: TAS) -> None:
    """map 22 -> map 17 -> map 22 -> map 14 -> map 16: Mika's oni
    chase — fully deterministic."""
    _expect_map(tas, 22)
    _expect_map(tas, 22)
    tas.walk(direction="right", tiles=4)
    tas.walk(direction="up", tiles=3)
    tas.spam("c", lambda _: tas.switch(51), timeout=20, what="mika oni appears")
    tas.walk(direction="down", tiles=3)
    tas.walk(direction="left", tiles=4)
    tas.wait(lambda _: not tas.moving(), timeout=10, what="wait mika oni")
    steps1: int | None = tas.steps()
    if steps1 is None:
        raise RuntimeError("no steps available")
    tas.oni_dodge((5, 7), (6, 6))
    tas.wait(lambda _: not tas.moving(), timeout=10, what="wait mika oni")
    steps1 = (tas.steps() or 0) - steps1
    if steps1 <= 0:
        raise RuntimeError("no steps available")
    steps2: int | None = tas.steps()
    if steps2 is None:
        raise RuntimeError("no steps available")
    tas.oni_dodge((6, 6), (5, 7), lambda _: tas.steps() - steps2 >= 22 - steps1)
    tas.walk(direction="left", tiles=1)
    tas.wait_map(17)
    tas.walk(direction="right", tiles=1)
    tas.wait_map(22)
    tas.walk(direction="right", tiles=4)
    tas.walk(direction="up", tiles=4)
    tas.wait_map(14)
    tas.walk(direction="up", tiles=8)
    tas.wait_dialog_open()
    tas.skip_dialog()
    tas.wait_map(16)
    _done(tas, "mika_oni_dodge")


@deprecated("old strategy")
def old_seg_mika_oni_dodge(tas: TAS) -> None:
    """map 22 -> map 17 -> map 22 -> map 14 -> map 16: Mika's oni
    chase — high-risk/high-reward dodge (fail probability <1%)."""
    _expect_map(tas, 22)
    tas.walk(direction="right", tiles=4)
    tas.walk(direction="up", tiles=3)
    tas.spam("c", lambda _: tas.switch(51), timeout=20, what="mika oni appears")
    tas.walk(direction="left", tiles=4)
    tas.walk(direction="down", tiles=5)
    tas.walk(direction="right", tiles=8)
    tas.walk(direction="down", tiles=2)
    tas.walk(direction="left", tiles=8)
    tas.walk(direction="up", tiles=4)
    tas.walk(direction="left", tiles=1)
    tas.wait_map(17)
    tas.walk(direction="left", tiles=1)
    tas.walk(direction="right", tiles=2)
    tas.wait_map(22)
    tas.walk(direction="right", tiles=4)
    tas.walk(direction="up", tiles=4)
    tas.wait_map(14)
    tas.walk(direction="up", tiles=8)
    tas.wait_dialog_open()
    tas.skip_dialog()
    tas.wait_map(16)
    _done(tas, "mika_oni_dodge")


def seg_doll(tas: TAS) -> None:
    """map 16 -> map 46 -> map 53 -> map 46 -> map 16 -> map 47
    -> map 56: doll room — pick up the doll on map 53."""
    _expect_map(tas, 16)
    tas.walk(direction="up", tiles=9)
    tas.wait_map(46)
    tas.walk(direction="up", tiles=1)
    tas.walk(direction="left", tiles=6)
    tas.walk(direction="down", tiles=1)
    tas.wait_map(53)
    tas.walk(direction="down", tiles=6)
    tas.walk(direction="left", tiles=2)
    tas.spam("c", lambda _: tas.in_dialog(), timeout=15, what="pick doll")
    tas.skip_dialog()
    tas.walk(direction="right", tiles=2)
    tas.walk(direction="up", tiles=7)
    tas.wait_map(46)
    tas.walk(direction="right", tiles=6)
    tas.walk(direction="down", tiles=2)
    tas.wait_map(16)
    tas.walk(direction="down", tiles=4)
    tas.walk(direction="left", tiles=2)
    tas.walk(direction="up", tiles=1)
    tas.wait_map(47)
    tas.walk(direction="up", tiles=1)
    tas.walk(direction="right", tiles=6)
    tas.wait_map(56)
    _done(tas, "doll")


def seg_fireplace_oni_dodge(tas: TAS) -> None:
    """map 56 -> map 47 -> map 52 -> map 59: fireplace room —
    dodge the oni (waits for oni_distance==1), exit to map 59."""
    _expect_map(tas, 56)
    tas.walk(direction="right", tiles=1)
    tas.wait(lambda _: not tas.can_move(), timeout=10, what="oni event")
    tas.wait(lambda _: tas.can_move(), timeout=10, what="oni event")
    tas.walk(direction="left", tiles=2)
    tas.wait_map(47)
    tas.walk(direction="down", tiles=8)
    tas.walk(direction="left", tiles=3)
    tas.wait(lambda _: tas.oni_dist() == 2, timeout=30, what="oni wait")
    tas.walk(direction="up", tiles=1)
    tas.wait_map(52)
    tas.walk(direction="up", tiles=1)
    tas.walk(direction="right", tiles=4)
    tas.walk(direction="down", tiles=5)
    tas.walk(direction="right", tiles=1)
    tas.wait_map(59)
    _done(tas, "fireplace_oni_dodge")


def seg_crate_statue(tas: TAS) -> None:
    """map 59 -> map 56 -> map 24 -> map 47 -> map 16 -> map 14
    -> map 16: push crates/statues, collect items (lighter fuel,
    red stone, light bulb), talk to Takeshi, get the blue stone."""
    _expect_map(tas, 59)
    tas.walk(direction="up", tiles=4)
    taslib.key_down("right")
    for _ in range(2):
        tas.spam("c", lambda _: tas.event_running(), timeout=10, what="push crate")
        tas.wait(lambda _: tas.moving(), timeout=10, what="move to crate")
    taslib.key_up("right")
    tas.spam("c", lambda _: tas.event_running(), timeout=10, what="push crate")
    tas.walk(direction="down", tiles=1)
    tas.walk(direction="right", tiles=2)
    taslib.key_down("up")
    for _ in range(3):
        tas.spam("c", lambda _: tas.event_running(), timeout=10, what="push crate")
        tas.wait(lambda _: tas.moving(), timeout=10, what="move to crate")
    taslib.key_up("up")
    tas.walk(direction="up", tiles=2)
    tas.spam("c", lambda _: tas.in_dialog(), timeout=10, what="pick lighter fuel")
    tas.skip_dialog()
    tas.walk(direction="down", tiles=6)
    tas.walk(direction="left", tiles=1)
    tas.walk(direction="down", tiles=2)
    tas.walk(direction="left", tiles=4)
    tas.wait_map(52)
    tas.walk(direction="up", tiles=5)
    tas.walk(direction="left", tiles=3)
    tas.walk(direction="down", tiles=2)
    tas.wait_map(47)
    tas.walk(direction="right", tiles=2)
    tas.walk(direction="up", tiles=8)
    tas.walk(direction="right", tiles=1)
    tas.wait_map(56)
    tas.walk(direction="right", tiles=3)
    tas.walk(direction="up", tiles=2)
    tas.open_item_menu()
    tas.item_use(8)
    tas.wait_dialog_open()
    tas.skip_dialog()
    tas.open_item_menu()
    tas.item_use(12)
    tas.wait_dialog_open()
    tas.skip_dialog()
    tas.open_item_menu()
    tas.item_use(28)
    tas.spam("c", lambda _: tas.in_dialog(), timeout=10, what="pick red stone")
    tas.skip_dialog()
    tas.walk(direction="down", tiles=2)
    tas.walk(direction="left", tiles=4)
    tas.wait_map(47)
    tas.walk(direction="left", tiles=7)
    tas.wait_map(24)
    tas.walk(direction="left", tiles=7)
    tas.walk(direction="up", tiles=2)
    tas.spam("c", lambda _: tas.in_dialog(), timeout=10, what="pick light bulb")
    tas.skip_dialog()
    tas.walk(direction="down", tiles=2)
    tas.walk(direction="right", tiles=8)
    tas.wait_map(47)
    tas.walk(direction="down", tiles=2)
    tas.wait_map(16)
    tas.walk(direction="down", tiles=1)
    tas.walk(direction="left", tiles=3)
    tas.wait_map(45)
    tas.open_item_menu()
    tas.item_use(12)
    tas.walk(direction="up", tiles=1)
    tas.spam("c", lambda _: tas.in_dialog(), timeout=10, what="talk to takeshi")
    tas.skip_dialog()
    tas.wait_dialog_open()
    tas.skip_dialog()
    tas.walk(direction="left", tiles=1)
    tas.walk(direction="up", tiles=3)
    tas.walk(direction="right", tiles=1)
    taslib.key_down("down")
    for _ in range(2):
        tas.spam("c", lambda _: tas.event_running(), timeout=10, what="push statue")
        tas.wait(lambda _: tas.moving(), timeout=10, what="move to statue")
    taslib.key_up("down")
    tas.spam("c", lambda _: tas.event_running(), timeout=10, what="push statue")
    tas.walk(direction="left", tiles=1)
    tas.walk(direction="down", tiles=2)
    tas.turn("right")
    tas.spam("c", lambda _: tas.event_running(), timeout=10, what="push statue")
    taslib.key_down("right")
    tas.wait_map(16)
    for _ in range(3):
        tas.spam("c", lambda _: tas.event_running(), timeout=10, what="push statue")
        tas.wait(lambda _: tas.moving(), timeout=10, what="move to statue")
    taslib.key_up("right")
    tas.spam("c", lambda _: tas.event_running(), timeout=10, what="push statue")
    tas.walk(direction="up", tiles=1)
    tas.walk(direction="right", tiles=2)
    taslib.key_down("down")
    for _ in range(4):
        tas.spam("c", lambda _: tas.event_running(), timeout=10, what="push statue")
        tas.wait(lambda _: tas.moving(), timeout=10, what="move to statue")
    taslib.key_up("down")
    tas.walk(direction="down", tiles=1)
    tas.wait_map(14)
    tas.spam("c", lambda _: tas.event_running(), timeout=10, what="push statue")
    tas.walk(direction="down", tiles=6)
    tas.turn("right")
    tas.spam("c", lambda _: tas.in_dialog(), timeout=10, what="blue stone")
    tas.skip_dialog()
    tas.walk(direction="up", tiles=7)
    tas.wait_map(16)
    _done(tas, "crate_statue")


def seg_takeshi_oni_dodge(tas: TAS, cheat: bool = False) -> None:
    """map 16 -> map 54 -> map 53 -> map 46 -> map 53 -> map 46
    -> map 42 -> map 23 -> map 2: place the red/blue stones and
    light bulb in the doll, open the doll safe (var31-selected
    3-digit code; cheat=True reads var31 directly, otherwise tries
    all codes verified via self_switch(6, "A")), Takeshi falls."""
    _expect_map(tas, 16)
    tas.walk(direction="up", tiles=9)
    tas.wait_map(46)
    tas.walk(direction="up", tiles=1)
    tas.walk(direction="right", tiles=5)
    tas.walk(direction="down", tiles=1)
    tas.wait_map(54)
    tas.walk(direction="down", tiles=5)
    tas.walk(direction="right", tiles=2)
    tas.open_item_menu()
    tas.item_use(30)
    tas.spam("c", lambda _: tas.in_dialog(), timeout=15, what="red stone in doll")
    tas.skip_dialog()
    tas.open_item_menu()
    tas.item_use(31)
    tas.spam("c", lambda _: tas.in_dialog(), timeout=20, what="blue stone in doll")
    tas.skip_dialog()
    tas.open_item_menu()
    tas.item_use(32)
    tas.spam("c", lambda _: not tas.can_move(), timeout=15, what="light bulb in doll")
    tas.spam("c", lambda _: tas.can_move(), timeout=15, what="light bulb in doll")
    tas.walk(direction="left", tiles=3)
    tas.walk(direction="up", tiles=5)
    tas.spam("c", lambda _: tas.var(28) == 2, timeout=10, what="light off")
    tas.walk(direction="right", tiles=1)
    tas.walk(direction="up", tiles=1)
    tas.wait_map(46)
    tas.walk(direction="left", tiles=11)
    tas.walk(direction="down", tiles=1)
    tas.wait_map(53)
    tas.walk(direction="left", tiles=3)
    tas.turn("up")
    tas.open_item_menu()
    tas.item_use(29)
    tas.spam("c", lambda _: tas.can_move(), timeout=15, what="doll puzzle")
    tas.spam("c", lambda _: tas.in_dialog(), timeout=10, what="doll safe")
    # the input window lags the message window by a few frames —
    # num_set reads it once at entry, so wait for it explicitly
    tas.wait(lambda _: tas.num_input(), timeout=10,
             what="safe input window")
    # doll safe = map 53 event 6 (EV006); a correct code flips
    # self-switch 'A' ON (command_123 is inverted in this build:
    # ['A',0] -> true). var12 keeps the wrong code on failure — the
    # fail branch doesn't reset it like maps 8/17 do — so
    # self_switch is the only reliable accept signal.
    if cheat:
        code: str = ("528", "290", "361")[tas.var(31)]
        if not tas.num_set(code):
            raise RuntimeError(f"num_set({code}) failed")
        tas.tap_until("c", lambda _: not tas.in_dialog(), timeout=20)
        tas.wait(lambda _: tas.self_switch(6, "A"), timeout=10,
                 what="doll safe open")
    else:
        for code in ("290", "361", "528"):
            if not tas.num_set(code):
                raise RuntimeError(f"num_set({code}) failed")
            tas.tap_until("c", lambda _: not tas.in_dialog(), timeout=20)
            if tas.self_switch(6, "A"):
                break
            # wrong code: C re-triggers the safe -> dialog -> input
            tas.tap_until("c", lambda _: tas.in_dialog(), timeout=20)
            tas.wait(lambda _: tas.num_input(), timeout=10,
                     what="safe input window")
        else:
            raise RuntimeError("no doll-safe code worked")
    tas.tap_until("c", lambda _: not tas.in_dialog(), timeout=20)
    tas.spam("c", lambda _: tas.in_dialog(), timeout=10, what="doll safe")
    tas.skip_dialog()
    tas.walk(direction="right", tiles=3)
    tas.wait(lambda _: tas.switch(95), timeout=20, what="takeshi fell")
    tas.walk(direction="up", tiles=1)
    tas.wait_map(46)
    tas.walk(direction="right", tiles=6)
    tas.walk(direction="down", tiles=2)
    tas.wait_map(16)
    tas.walk(direction="down", tiles=4)
    tas.walk(direction="right", tiles=6)
    tas.wait_map(42)
    tas.walk(direction="right", tiles=4)
    tas.wait_map(23)
    tas.walk(direction="up", tiles=8)
    tas.wait_dialog_open()
    tas.skip_dialog()
    tas.wait_map(2)
    _done(tas, "takeshi_oni_dodge")


def seg_double_oni_dodge(tas: TAS) -> None:
    """map 2 -> map 32 -> map 2 -> map 27 -> map 40 -> map 43
    -> map 40 -> map 43: push the plant, open the numpad lock
    (1237), dodge both oni's through maps 40/43."""
    _expect_map(tas, 2)
    tas.open_item_menu()
    tas.item_use(12)
    tas.walk(direction="up", tiles=1)
    tas.walk(direction="left", tiles=9)
    tas.walk(direction="down", tiles=1)
    tas.wait_map(32)
    tas.walk(direction="left", tiles=2)
    tas.spam("c", lambda _: tas.event_running(), timeout=10, what="push plant")
    tas.walk(direction="left", tiles=1)
    tas.turn("up")
    tas.spam("c", lambda _: tas.event_running(), timeout=10, what="lights on")
    tas.walk(direction="right", tiles=3)
    tas.walk(direction="up", tiles=1)
    tas.wait_map(2)
    tas.walk(direction="right", tiles=13)
    tas.wait_map(27)
    tas.walk(direction="right", tiles=4)
    tas.walk(direction="up", tiles=5)
    tas.spam("c", lambda _: tas.in_dialog(), timeout=10, what="numpad lock")
    if not tas.num_set("1237", timeout=20):
        raise RuntimeError("num_set(1237) failed")
    tas.spam("c", lambda _: not tas.in_dialog(), timeout=10, what="numpad lock")
    tas.walk(direction="right", tiles=1)
    tas.walk(direction="up", tiles=1)
    tas.wait_map(40)
    tas.walk(direction="up", tiles=11)  # statistically good, non-deterministic
    tas.walk(direction="left", tiles=3)
    tas.walk(direction="right", tiles=1)
    tas.walk(direction="up", tiles=6)
    tas.walk(direction="left", tiles=2)
    tas.wait_map(43)
    tas.walk(direction="up", tiles=3)
    tas.wait(lambda _: tas.oni_dist() == 1, timeout=20, what="oni wait")
    tas.walk(direction="left", tiles=7)
    tas.walk(direction="down", tiles=5)
    tas.walk(direction="right", tiles=7)
    tas.walk(direction="up", tiles=2)
    tas.walk(direction="right", tiles=1)
    tas.wait_map(40)
    tas.walk(direction="left", tiles=1)
    tas.wait_map(43)
    _done(tas, "double_oni_dodge")


def seg_secret_key(tas: TAS) -> None:
    """map 43 -> map 40 -> map 69 -> map 40 -> map 27 -> map 2
    -> map 38 -> map 39 -> map 27 -> map 2 -> map 38 -> map 70:
    secret key — talk to Takuro, the disk, pictures/iron door
    puzzle, iron bar + secret key, exit to map 70."""
    _expect_map(tas, 43)
    tas.walk(direction="left", tiles=8)
    tas.walk(direction="up", tiles=3)
    tas.spam("c", lambda _: tas.in_dialog(), timeout=20, what="talk to takuro")
    tas.skip_dialog()
    tas.wait_dialog_open()
    tas.skip_dialog()
    tas.walk(direction="down", tiles=3)
    tas.walk(direction="right", tiles=9)
    tas.wait_map(40)
    tas.walk(direction="down", tiles=6)
    tas.walk(direction="left", tiles=2)
    tas.wait_map(69)
    print("nice ;)")
    tas.walk(direction="left", tiles=4)
    tas.walk(direction="down", tiles=1)
    tas.spam("c", lambda _: tas.in_dialog(), timeout=10, what="pick disk")
    tas.skip_dialog()
    tas.walk(direction="up", tiles=1)
    tas.walk(direction="right", tiles=5)
    tas.wait_map(40)
    tas.walk(direction="right", tiles=4)
    tas.walk(direction="down", tiles=12)
    tas.wait_map(27)
    tas.walk(direction="down", tiles=5)
    tas.walk(direction="left", tiles=6)
    tas.wait_map(2)
    tas.walk(direction="left", tiles=12)
    tas.walk(direction="up", tiles=3)
    tas.wait_map(38)
    tas.walk(direction="left", tiles=3)
    tas.walk(direction="up", tiles=3)
    tas.spam("c", lambda _: tas.event_running(), timeout=10, what="pull curtain")
    tas.walk(direction="up", tiles=3)
    tas.walk(direction="left", tiles=1)
    tas.turn("down")
    tas.spam("c", lambda _: tas.in_dialog(), timeout=20, what="empty bathtub")
    tas.skip_dialog()
    tas.spam("c", lambda _: tas.event_running(), timeout=20, what="move bathtub")
    tas.walk(direction="down", tiles=1)
    tas.wait_map(39)
    tas.walk(direction="up", tiles=3)
    tas.open_item_menu()
    tas.item_use(23)
    tas.wait_dialog_open()
    tas.skip_dialog()
    tas.wait_dialog_open()
    tas.skip_dialog()
    tas.spam("c", lambda _: tas.in_dialog(), timeout=10, what="iron door")
    tas.skip_dialog()
    tas.walk(direction="up", tiles=11)
    tas.spam("c", lambda _: tas.in_dialog(), timeout=10, what="red picture")
    tas.skip_dialog()
    tas.walk(direction="right", tiles=2)
    tas.turn("up")
    tas.spam("c", lambda _: tas.in_dialog(), timeout=10, what="yellow picture")
    tas.skip_dialog()
    tas.spam("c", lambda _: tas.in_dialog(), timeout=10, what="yellow picture")
    tas.skip_dialog()
    tas.walk(direction="left", tiles=4)
    tas.turn("up")
    tas.spam("c", lambda _: tas.in_dialog(), timeout=10, what="blue picture")
    tas.skip_dialog()
    tas.walk(direction="right", tiles=4)
    tas.turn("up")
    tas.spam("c", lambda _: tas.in_dialog(), timeout=10, what="yellow picture")
    tas.skip_dialog()
    tas.walk(direction="left", tiles=2)
    tas.turn("up")
    tas.spam("c", lambda _: tas.in_dialog(), timeout=10, what="red picture")
    tas.skip_dialog()
    tas.spam("c", lambda _: tas.in_dialog(), timeout=10, what="pick iron bar")
    tas.skip_dialog()
    tas.walk(direction="down", tiles=14)
    tas.walk(direction="right", tiles=1)
    tas.wait_map(38)
    tas.open_item_menu()
    tas.item_use(24)
    tas.wait_dialog_open()
    tas.skip_dialog()
    tas.wait(lambda _: not tas.can_move(), timeout=10, what="secret key")
    tas.spam("c", lambda _: tas.in_dialog(), timeout=20, what="secret key")
    tas.skip_dialog()
    tas.walk(direction="right", tiles=3)
    tas.walk(direction="down", tiles=6)
    tas.wait_map(2)
    tas.walk(direction="down", tiles=2)
    tas.walk(direction="right", tiles=13)
    tas.wait_map(27)
    tas.walk(direction="right", tiles=5)
    tas.walk(direction="down", tiles=1)
    tas.spam("c", lambda _: tas.in_dialog(), timeout=20, what="secret door")
    tas.skip_dialog()
    tas.wait_map(70)
    _done(tas, "secret_key")


def seg_takuro_death(tas: TAS) -> None:
    """map 70 -> map 71 -> map 27 -> map 40 -> map 43 -> map 40
    -> map 27 -> map 70 -> map 27 -> map 70 -> map 71: Takuro
    death sequence — climb the ladder, skip the cutscene."""
    _expect_map(tas, 70)
    tas.walk(direction="down", tiles=7)
    tas.walk(direction="right", tiles=8)
    tas.wait_map(71)
    tas.walk(direction="right", tiles=7)
    tas.walk(direction="up", tiles=4)
    tas.spam("c", lambda _: tas.in_dialog(), timeout=20, what="rope ladder")
    tas.skip_dialog()
    tas.walk(direction="down", tiles=4)
    tas.walk(direction="left", tiles=8)
    tas.wait_map(70)
    tas.walk(direction="left", tiles=7)
    tas.walk(direction="up", tiles=8)
    tas.wait_map(27)
    tas.walk(direction="up", tiles=7)
    tas.wait_map(40)
    tas.walk(direction="up", tiles=12)
    tas.walk(direction="left", tiles=1)
    tas.walk(direction="up", tiles=5)
    tas.walk(direction="left", tiles=3)
    tas.wait_map(43)
    tas.walk(direction="left", tiles=8)
    tas.walk(direction="up", tiles=3)
    tas.spam("c", lambda _: tas.in_dialog(), timeout=10, what="talk to takuro")
    tas.skip_dialog()
    tas.wait_dialog_open()
    tas.skip_dialog()
    tas.walk(direction="down", tiles=3)
    tas.walk(direction="right", tiles=9)
    tas.wait_map(40)
    tas.walk(direction="right", tiles=2)
    tas.walk(direction="down", tiles=5)
    tas.walk(direction="right", tiles=1)
    tas.walk(direction="down", tiles=13)
    tas.wait_map(27)
    tas.walk(direction="down", tiles=7)
    tas.wait_map(70)
    tas.walk(direction="down", tiles=7)
    tas.walk(direction="right", tiles=8)
    tas.hold_until("q", lambda _: tas.map_id() == 27, timeout=60, what="cutscene")
    tas.walk(direction="left", tiles=1)
    tas.walk(direction="up", tiles=1)
    tas.wait(lambda _: not tas.moving(), timeout=10, what="oni wait")
    steps: int | None = tas.steps()
    if steps is None:
        raise RuntimeError("no steps available")
    tas.oni_dodge((15, 15), (16, 16), lambda _: tas.steps() - steps >= 10)
    overhead: int = (tas.steps() or 0) - steps - 10
    if overhead < 0:
        raise RuntimeError("no steps available")
    tas.walk(direction="down", tiles=1)
    tas.wait_map(70)
    tas.walk(direction="down", tiles=7)
    tas.walk(direction="right", tiles=7)
    tas.wait(lambda _: tas.oni_dist() == 2 + overhead, timeout=20, what="oni wait")
    tas.walk(direction="right", tiles=1)
    tas.wait_map(71)
    _done(tas, "takuro_death")


def seg_last_building(tas: TAS) -> None:
    """map 71 -> map 70 -> map 27 -> map 2 -> map 23 -> map 55
    -> map 42 -> map 16 -> map 46 -> map 54 -> map 34 -> map 48
    -> map 49: backdoor key, uncover the door with item 6,
    descend into the last building."""
    _expect_map(tas, 71)
    tas.walk(direction="up", tiles=1)
    tas.walk(direction="right", tiles=6)
    tas.spam("c", lambda _: tas.in_dialog(), timeout=10, what="pick backdoor key")
    tas.skip_dialog()
    tas.walk(direction="left", tiles=7)
    tas.wait_map(70)
    tas.walk(direction="left", tiles=7)
    tas.walk(direction="up", tiles=8)
    tas.wait_map(27)
    tas.walk(direction="up", tiles=1)
    tas.walk(direction="left", tiles=6)
    tas.wait_map(2)
    tas.walk(direction="left", tiles=3)
    tas.walk(direction="down", tiles=2)
    tas.wait_map(23)
    tas.walk(direction="down", tiles=5)
    tas.walk(direction="right", tiles=5)
    tas.walk(direction="up", tiles=1)
    tas.wait_map(55)
    tas.walk(direction="up", tiles=1)
    tas.walk(direction="left", tiles=8)
    tas.walk(direction="down", tiles=7)
    tas.wait_dialog_open()
    tas.skip_dialog()
    tas.wait_map(42)
    tas.walk(direction="left", tiles=2)
    tas.wait_map(16)
    tas.walk(direction="left", tiles=3)
    tas.walk(direction="up", tiles=5)
    tas.wait_map(46)
    tas.walk(direction="up", tiles=1)
    tas.walk(direction="right", tiles=3)
    tas.walk(direction="down", tiles=1)
    tas.wait_map(54)
    tas.walk(direction="right", tiles=3)
    tas.turn("up")
    tas.open_item_menu()
    tas.item_use(6)
    tas.wait(lambda _: tas.scene() == "Scene_Map", timeout=10, what="uncover door")
    tas.walk(direction="up", tiles=1)
    tas.wait_dialog_open()
    tas.skip_dialog()
    tas.wait_map(34)
    tas.walk(direction="right", tiles=13)
    tas.wait_map(48)
    tas.walk(direction="right", tiles=6)
    tas.walk(direction="down", tiles=15)
    tas.wait_map(49)
    _done(tas, "last_building")


def seg_altar(tas: TAS) -> None:
    """map 49 -> map 58 -> map 65 -> map 66 -> map 44: the altar —
    press the sequence of buttons around the room."""
    _expect_map(tas, 49)
    tas.walk(direction="down", tiles=11)
    tas.walk(direction="right", tiles=11)
    tas.walk(direction="up", tiles=1)
    tas.wait_map(58)
    tas.walk(direction="up", tiles=6)
    tas.walk(direction="right", tiles=1)
    tas.spam("c", lambda _: tas.in_dialog(), timeout=10, what="press button")
    tas.skip_dialog()
    tas.walk(direction="left", tiles=2)
    tas.spam("c", lambda _: tas.in_dialog(), timeout=10, what="press button")
    tas.skip_dialog()
    tas.walk(direction="down", tiles=2)
    tas.turn("left")
    tas.spam("c", lambda _: tas.in_dialog(), timeout=10, what="press button")
    tas.skip_dialog()
    tas.walk(direction="up", tiles=4)
    tas.turn("left")
    tas.spam("c", lambda _: tas.in_dialog(), timeout=10, what="press button")
    tas.skip_dialog()
    tas.walk(direction="down", tiles=5)
    tas.walk(direction="right", tiles=4)
    tas.turn("up")
    tas.spam("c", lambda _: tas.in_dialog(), timeout=10, what="pick stick")
    tas.skip_dialog()
    tas.walk(direction="left", tiles=2)
    tas.walk(direction="up", tiles=1)
    tas.turn("right")
    tas.spam("c", lambda _: tas.in_dialog(), timeout=10, what="press button")
    tas.skip_dialog()
    tas.walk(direction="up", tiles=4)
    tas.turn("right")
    tas.spam("c", lambda _: tas.in_dialog(), timeout=10, what="press button")
    tas.skip_dialog()
    tas.wait(lambda _: not tas.can_move(), timeout=20, what="altar moving")
    tas.wait(lambda _: tas.can_move(), timeout=20, what="altar moving")
    tas.walk(direction="left", tiles=1)
    tas.walk(direction="up", tiles=5)
    tas.wait_map(65)
    tas.walk(direction="down", tiles=7)
    tas.wait_map(66)
    tas.walk(direction="down", tiles=1)
    tas.walk(direction="left", tiles=6)
    tas.walk(direction="down", tiles=3)
    tas.wait_map(44)
    _done(tas, "altar")


def seg_blue_piece_1(tas: TAS) -> None:
    """map 44 -> map 66 -> map 73 -> map 66 -> map 65 -> map 58
    -> map 49 -> map 74 -> map 49: first blue piece — candle,
    curtain, rope ladder, retrieve the piece."""
    _expect_map(tas, 44)
    tas.open_item_menu()
    tas.item_use(12)
    tas.walk(direction="down", tiles=8)
    tas.walk(direction="left", tiles=8)
    tas.turn("up")
    tas.spam("c", lambda _: tas.in_dialog(), timeout=10, what="light candle")
    tas.skip_dialog()
    tas.walk(direction="left", tiles=3)
    tas.walk(direction="up", tiles=1)
    tas.open_item_menu()
    tas.item_use(37)
    tas.wait_dialog_open()
    tas.skip_dialog()
    tas.walk(direction="down", tiles=1)
    tas.walk(direction="right", tiles=11)
    tas.walk(direction="up", tiles=9)
    tas.wait_map(66)
    tas.walk(direction="left", tiles=3)
    tas.walk(direction="up", tiles=3)
    tas.wait_map(73)
    tas.walk(direction="right", tiles=4)
    tas.walk(direction="up", tiles=5)
    tas.spam("c", lambda _: tas.in_dialog(), timeout=20, what="pull curtain")
    tas.skip_dialog()
    tas.walk(direction="left", tiles=4)
    tas.walk(direction="down", tiles=6)
    tas.wait_map(66)
    tas.walk(direction="right", tiles=9)
    tas.walk(direction="up", tiles=2)
    tas.wait_map(65)
    tas.walk(direction="up", tiles=7)
    tas.wait_map(58)
    tas.walk(direction="down", tiles=13)
    tas.wait_map(49)
    tas.walk(direction="down", tiles=1)
    tas.walk(direction="right", tiles=4)
    tas.open_item_menu()
    tas.item_use(39)
    tas.wait(lambda _: tas.scene() == "Scene_Map", timeout=10, what="rope ladder")
    tas.walk(direction="right", tiles=1)
    tas.wait_map(74)
    tas.open_item_menu()
    tas.item_use(12)
    tas.walk(direction="down", tiles=7)
    tas.walk(direction="left", tiles=3)
    tas.turn("down")
    tas.spam("c", lambda _: tas.in_dialog(), timeout=20, what="first blue piece")
    tas.skip_dialog()
    tas.walk(direction="right", tiles=3)
    tas.walk(direction="up", tiles=8)
    tas.wait_map(49)
    _done(tas, "blue_piece_1")


def seg_block_oni_dodge(tas: TAS) -> None:
    """map 49 -> map 50 -> map 62 -> map 50 -> map 49 -> map 51
    -> map 49 -> map 50 -> map 62: dodge the block oni — glass breaks,
    unscrew, cat run, block-oni appearance."""
    _expect_map(tas, 49)
    tas.walk(direction="left", tiles=18)
    tas.walk(direction="up", tiles=1)
    tas.wait_map(50)
    tas.walk(direction="up", tiles=1)
    tas.walk(direction="right", tiles=1)
    tas.walk(direction="down", tiles=8)
    tas.walk(direction="right", tiles=5)
    tas.walk(direction="up", tiles=1)
    tas.wait_dialog_open()
    tas.skip_dialog()
    tas.wait_map(62)
    tas.walk(direction="right", tiles=7)
    tas.walk(direction="up", tiles=6)
    tas.wait(lambda _: not tas.can_move(), timeout=10, what="glass breaks")
    tas.wait(lambda _: tas.can_move(), timeout=10, what="glass breaks")
    tas.walk(direction="up", tiles=3)
    tas.open_item_menu()
    tas.item_use(15)
    tas.spam("c", lambda _: not tas.can_move(), timeout=20, what="unscrew")
    tas.spam("c", lambda _: tas.can_move(), timeout=20, what="unscrew")
    tas.walk(direction="down", tiles=5)
    tas.walk(direction="left", tiles=6)
    tas.wait(lambda _: not tas.can_move(), timeout=20, what="cat runs")
    tas.wait(lambda _: tas.can_move(), timeout=20, what="cat runs")
    tas.walk(direction="left", tiles=1)
    tas.wait(lambda _: not tas.can_move(), timeout=10, what="block oni appears")
    tas.wait(lambda _: tas.can_move(), timeout=10, what="block oni appears")
    tas.walk(direction="down", tiles=5)
    tas.wait_map(50)
    tas.walk(direction="left", tiles=3)
    tas.walk(direction="up", tiles=8)
    tas.walk(direction="left", tiles=3)
    tas.walk(direction="down", tiles=2)
    tas.wait_map(49)
    tas.walk(direction="right", tiles=6)
    tas.walk(direction="up", tiles=1)
    tas.wait_map(51)
    tas.walk(direction="down", tiles=1)
    tas.wait_map(49)
    tas.walk(direction="left", tiles=6)
    tas.walk(direction="up", tiles=1)
    tas.wait_map(50)
    tas.walk(direction="up", tiles=1)
    tas.walk(direction="right", tiles=1)
    tas.walk(direction="down", tiles=8)
    tas.walk(direction="right", tiles=5)
    tas.walk(direction="up", tiles=1)
    tas.wait_map(62)
    _done(tas, "block_oni_dodge")


def seg_blue_piece_2(tas: TAS) -> None:
    """map 62 -> map 50 -> map 61 -> map 50 -> map 49 -> map 58
    -> map 65 -> map 66 -> map 44 -> map 68: push chair, open
    the studio safe (3045, reverse order), second blue piece."""
    _expect_map(tas, 62)
    tas.walk(direction="right", tiles=2)
    tas.walk(direction="up", tiles=6)
    taslib.key_down("left")
    for _ in range(4):
        tas.spam("c", lambda _: tas.event_running(), timeout=10, what="push chair")
        tas.wait(lambda _: tas.moving(), timeout=10, what="move to chair")
    taslib.key_up("left")
    tas.spam("c", lambda _: tas.event_running(), timeout=10, what="push chair")
    tas.walk(direction="down", tiles=1)
    tas.walk(direction="left", tiles=2)
    tas.turn("up")
    tas.spam("c", lambda _: tas.event_running(), timeout=10, what="push chair")
    tas.walk(direction="up", tiles=1)
    tas.spam("c", lambda _: tas.in_dialog(), timeout=10, what="studio safe")
    if not tas.num_set("3045", reverse=True):
        raise RuntimeError("num_set(3045) failed")
    tas.spam("c", lambda _: not tas.in_dialog(), timeout=10, what="studio safe")
    tas.spam("c", lambda _: tas.in_dialog(), timeout=10, what="pick canteen key")
    tas.skip_dialog()
    tas.spam("c", lambda _: not tas.event_running(), timeout=10, what="studio safe")
    tas.walk(direction="right", tiles=4)
    tas.walk(direction="down", tiles=7)
    tas.wait_map(50)
    tas.walk(direction="left", tiles=3)
    tas.walk(direction="up", tiles=7)
    tas.walk(direction="right", tiles=1)
    tas.wait_map(61)
    tas.walk(direction="right", tiles=8)
    tas.walk(direction="down", tiles=2)
    tas.spam("c", lambda _: tas.in_dialog(), timeout=10, what="second blue piece")
    tas.skip_dialog()
    tas.walk(direction="up", tiles=2)
    tas.walk(direction="left", tiles=9)
    tas.wait_map(50)
    tas.walk(direction="up", tiles=1)
    tas.walk(direction="left", tiles=3)
    tas.walk(direction="down", tiles=2)
    tas.wait_map(49)
    tas.walk(direction="right", tiles=13)
    tas.walk(direction="up", tiles=1)
    tas.wait_map(58)
    tas.walk(direction="up", tiles=13)
    tas.wait_map(65)
    tas.walk(direction="down", tiles=7)
    tas.wait_map(66)
    tas.walk(direction="down", tiles=1)
    tas.walk(direction="left", tiles=6)
    tas.walk(direction="down", tiles=3)
    tas.wait_map(44)
    tas.walk(direction="down", tiles=9)
    tas.walk(direction="left", tiles=12)
    tas.walk(direction="down", tiles=1)
    tas.wait_dialog_open()
    tas.skip_dialog()
    tas.wait_map(68)
    _done(tas, "blue_piece_2")


def seg_blue_piece_3(tas: TAS) -> None:
    """map 68 -> map 44 -> map 68 -> map 44 -> map 66 -> map 67
    -> map 66 -> map 67 -> map 77 -> map 29: third blue piece,
    place all three pieces (items 40/41/42), end-game trigger."""
    _expect_map(tas, 68)
    tas.walk(direction="right", tiles=11)
    tas.wait(lambda _: not tas.can_move(), timeout=20, what="oni breach")
    tas.wait(lambda _: tas.can_move(), timeout=20, what="oni breach")
    tas.walk(direction="left", tiles=11)
    tas.turn("up")
    tas.spam("c", lambda _: tas.map_id() == 44, timeout=60, what="oni wait")
    tas.walk(direction="down", tiles=1)
    tas.wait_map(68)
    tas.walk(direction="right", tiles=15)
    tas.walk(direction="down", tiles=10)
    tas.walk(direction="left", tiles=15)
    tas.turn("down")
    tas.spam("c", lambda _: tas.in_dialog(), timeout=10, what="third blue piece")
    tas.skip_dialog()
    tas.wait_dialog_open()
    tas.skip_dialog()
    tas.walk(direction="right", tiles=15)
    tas.walk(direction="up", tiles=10)
    tas.walk(direction="left", tiles=15)
    tas.walk(direction="up", tiles=1)
    tas.wait_map(44)
    tas.walk(direction="right", tiles=12)
    tas.walk(direction="up", tiles=10)
    tas.wait_map(66)
    tas.walk(direction="up", tiles=2)
    tas.walk(direction="right", tiles=11)
    tas.wait_map(67)
    tas.walk(direction="right", tiles=1)
    tas.turn("down")
    tas.spam("x", lambda _: tas.scene() == "Scene_Menu", timeout=10, what="takuro oni appears")
    tas.spam("x", lambda _: tas.scene() == "Scene_Map", timeout=10, what="takuro oni appears")
    tas.walk(direction="left", tiles=2)
    tas.wait_map(66)
    tas.walk(direction="left", tiles=1)
    tas.walk(direction="up", tiles=1)
    tas.wait(lambda _: not tas.moving(), timeout=10, what="oni wait")
    steps: int | None = tas.steps()
    if steps is None:
        raise RuntimeError("no steps available")
    tas.oni_dodge((18, 6), (19, 7), lambda _: tas.steps() - steps >= 32)
    tas.walk(direction="right", tiles=1)
    tas.wait_map(67)
    tas.walk(direction="right", tiles=1)
    tas.turn("down")
    for piece, iid in enumerate(range(40, 43)):
        tas.open_item_menu()
        tas.item_use(iid)
        tas.spam("c", lambda _: tas.scene() == "Scene_Map", timeout=10, what=f"blue piece {piece}")
        tas.spam("c", lambda _: not tas.can_move(), timeout=10, what=f"blue piece {piece}")
        tas.spam("c", lambda _: tas.can_move(), timeout=10, what=f"blue piece {piece}")
    tas.walk(direction="up", tiles=11)
    tas.wait_map(77)
    tas.walk(direction="up", tiles=2)
    tas.walk(direction="right", tiles=18)
    tas.walk(direction="up", tiles=2)
    tas.wait_map(29)
    tas.walk(direction="left", tiles=1)
    tas.walk(direction="down", tiles=12)
    _done(tas, "blue_piece_3")



SEGMENTS: tuple[tuple[str, Callable, str], tuple[str, Callable, str], tuple[str, Callable, str],
                tuple[str, Callable, str], tuple[str, Callable, str], tuple[str, Callable, str],
                tuple[str, Callable, str], tuple[str, Callable, str], tuple[str, Callable, str],
                tuple[str, Callable, str], tuple[str, Callable, str], tuple[str, Callable, str],
                tuple[str, Callable, str], tuple[str, Callable, str], tuple[str, Callable, str],
                tuple[str, Callable, str], tuple[str, Callable, str], tuple[str, Callable, str],
                tuple[str, Callable, str], tuple[str, Callable, str], tuple[str, Callable, str],
                tuple[str, Callable, str], tuple[str, Callable, str], tuple[str, Callable, str]] = (
    ("plate", seg_plate, "map 10 -> map 6 (plate)"),
    ("library_key", seg_library_key, "map 6 -> map 1 (chair)"),
    ("library_dodge", seg_library_dodge, "map 1 -> map 9 (oni dodge)"),
    ("doorknob", seg_doorknob, "map 9 -> map 26 -> map 8 (doorknob)"),
    ("piano", seg_piano, "map 8 -> map 13 (piano puzzle)"),
    ("lighter_fuel", seg_lighter_fuel, "map 13 -> map 25 -> map 5 (lighter fuel)"),
    ("tatami_dodge", seg_tatami_dodge, "map 5 -> map 5 (oni dodge)"),
    ("dark_room", seg_dark_room, "map 5 -> map 7 -> map 12 (to cell room)"),
    ("cell_dodge", seg_cell_dodge, "map 12 -> map 17 (oni cell dodge)"),
    ("basement", seg_basement, "map 17 -> map 41 -> map 17 -> map 22"),
    ("mika_oni_dodge", seg_mika_oni_dodge, "map 22 -> map (mika oni dodge)"),
    ("doll", seg_doll, "map 16 -> map 46 -> map 53 -> map 46 -> map 16 -> map 47 -> map 56 (doll)"),
    ("fireplace_oni_dodge", seg_fireplace_oni_dodge, "map 56 -> map 47 -> map 52 -> map 59 (oni dodge)"),
    ("crate_statue", seg_crate_statue,
     "map 59 --> map 56 --> map 24 --> map 45 --> map 14 -> map 16 (crate and statue)"),
    ("takeshi_oni_dodge", seg_takeshi_oni_dodge, "map 16 --> map 54 --> map 53 --> map 2 (takeshi oni dodge)"),
    ("double_oni_dodge", seg_double_oni_dodge, "map 2 -> map 32 --> map 27 --> map 43 (double oni dodge)"),
    ("secret_key", seg_secret_key, "map 43 --> map 69 --> map 38 -> map 39 --> map 27 -> map 70 (secret key)"),
    ("takuro_death", seg_takuro_death, "map 70 -> map 71 --> map 43 --> map 71 --> map 27 --> map 71 (takuro death)"),
    ("last_building", seg_last_building,
     "map 71 --> map 23 -> map 55 --> map 54 -> map 34 -> map 48 -> map 49 (last building)"),
    ("altar", seg_altar, "map 49 -> map 58 -> map 65 -> map 66 -> map 44 (altar)"),
    ("blue_piece_1", seg_blue_piece_1, "map 44 --> map 73 --> map 74 -> map 49 (blue piece 1)"),
    ("block_oni_dodge", seg_block_oni_dodge, "map 49 -> map 50 -> map 62 --> map 51 --> map 62 (block oni dodge)"),
    ("blue_piece_2", seg_blue_piece_2, "map 62 --> map 68 (blue piece 2)"),
    ("blue_piece_3", seg_blue_piece_3,
     "map 68 --> map 67 --> map 67 -> map 77 -> map 29 -> map 30 (blue piece 3 - end game)")
)


def seg_credits(tas: TAS) -> None:
    """Post-run: hold skip through the ending cutscene until
    map 35 (credits)."""
    tas.hold_until("q", lambda _: tas.map_id() == 35, timeout=300, what="cutscene")


def _parse(argv: list[str]) -> tuple[str, list[str], int | None, bool, str | None, bool, bool, bool, bool, bool]:
    """Parse CLI args -> (boot, segment names, save slot or None,
    cheat flag or None, name or None, credits flag, speedrun flag,
    dev flag, fullscreen flag)."""
    boot: str = "new"
    only: str | None = None
    start: str | None = None
    end: str | None = None
    slot: int | None = None
    cheat: bool = False
    name: str | None = None
    cred: bool = False
    speedrun: bool = False
    dev: bool = False
    fullscreen: bool = False
    windowed: bool = False
    i: int = 0
    while i < len(argv):
        a: str = argv[i]
        if a == "--help":
            print(USAGE)
            sys.exit(0)
        elif a == "--list":
            for n, _, d in SEGMENTS:
                print(f"  {n:14s} {d}")
            sys.exit(0)
        elif a == "--boot" and i + 1 < len(argv):
            boot = argv[i + 1]
            i += 1
        elif a == "--only" and i + 1 < len(argv):
            only = argv[i + 1]
            i += 1
        elif a == "--from" and i + 1 < len(argv):
            start = argv[i + 1]
            i += 1
        elif a == "--to" and i + 1 < len(argv):
            end = argv[i + 1]
            i += 1
        elif a == "--slot" and i + 1 < len(argv):
            slot = int(argv[i + 1])
            i += 1
        elif a == "--name" and i + 1 < len(argv):
            name = argv[i + 1]
            i += 1
        elif a == "--cheat":
            cheat = True
        elif a == "--credits":
            cred = True
        elif a == "--speedrun":
            speedrun = True
        elif a == "--dev":
            dev = True
        elif a == "--fullscreen":
            fullscreen = True
        elif a == "--windowed":
            windowed = True
        elif a == "--no-admin":
            pass
        else:
            raise SystemExit(f"unknown flag: '{a}'")
        i += 1
    if slot is not None and not 1 <= slot <= 4:
        raise SystemExit("--slot must be 1-4")
    if windowed and fullscreen:
        raise SystemExit("--windowed and --fullscreen are incompatible")
    if fullscreen and dev:
        raise SystemExit("--fullscreen is incompatible with --dev")
    if fullscreen and speedrun:
        raise SystemExit("--fullscreen is incompatible with --speedrun")
    if speedrun and boot != "new":
        raise SystemExit("--speedrun requires --boot new")
    names: list[str] = [n for n, _, _ in SEGMENTS]
    if only:
        sel: list[str] = [only] if only in names else (_ for _ in ()).throw(
            SystemExit(f"unknown segment '{only}' — try --list"))
    elif start:
        if start not in names:
            raise SystemExit(f"unknown segment '{start}' — try --list")
        sel: list[str] = names[names.index(start):]
    else:
        sel: list[str] = names
    if end is not None:
        if end not in names:
            raise SystemExit(f"unknown segment '{end}' — try --list")
        if end not in sel:
            raise SystemExit(
                f"--to '{end}' is not reachable from the selection "
                f"(starts at '{sel[0]}')")
        sel = sel[:sel.index(end) + 1]
    if speedrun and sel != names:
        raise SystemExit(
            "--speedrun requires a full run — first segment "
            f"('{names[0]}') through last ('{names[-1]}') "
            "inclusive; drop --only/--from/--to or extend them")
    if cred and sel[-1] != names[-1]:
        raise SystemExit(
            "--credits requires the run to reach the last segment "
            f"('{names[-1]}') — selection ends at '{sel[-1]}'; "
            "drop --to/--only or extend it")
    return boot, sel, slot, cheat, name, cred, speedrun, dev, fullscreen, windowed


# noinspection PyTypeHints,PyProtectedMember
def main(argv: list[str] | None = None) -> None:
    """Entry point: parse args, ensure the game is running, boot,
    run the selected segments (+ optional credits), always release
    held keys on exit."""
    args: list[str] = sys.argv[1:] if argv is None else argv
    no_admin: bool = "--no-admin" in args
    if no_admin:
        args = [a for a in args if a != "--no-admin"]
    boot, sel, slot, cheat, name, cred, speedrun, dev, fullscreen, windowed = _parse(args)
    if not no_admin and not is_admin():
        if relaunch_elevated():
            return  # elevated copy is taking over this run
        print(">>> WARN: running unelevated (UAC declined) — Game.exe "
              "will not be admin/high-priority", flush=True)
    set_priority(os.getpid(), PRIORITY_HIGH)
    g: Game = ensure_game()
    if fullscreen:
        # window already covers the screen -> nothing to do (e.g.
        # --boot none with the game already fullscreen)
        if _is_fullscreen(g.hwnd):
            print(">>> fullscreen: already fullscreen", flush=True)
        else:
            _toggle_fullscreen(g.hwnd)
            for _ in range(50):
                if _is_fullscreen(g.hwnd):
                    break
                time.sleep(0.1)
            else:
                print(">>> fullscreen: WARN still windowed after "
                      "alt+enter", flush=True)
    elif windowed or dev or speedrun:
        if not _is_fullscreen(g.hwnd):
            print(">>> windowed: already windowed", flush=True)
        else:
            _toggle_fullscreen(g.hwnd)
            for _ in range(50):
                if not _is_fullscreen(g.hwnd):
                    _center_game(g.hwnd)   # game window always centered, any command
                    break
                time.sleep(0.1)
            else:
                print(">>> windowed: WARN still fullscreen after "
                      "alt+enter", flush=True)
    elif not _is_fullscreen(g.hwnd):
        _center_game(g.hwnd)
    g.close()

    def _tas_death_cleanup() -> None:
        """Watchdog hook: kill only the helper processes this run
        actually spawned (--speedrun -> LiveSplit, --dev -> tas_gui +
        killbox); unrelated windows are left alone."""
        if speedrun:
            _kill_livesplit()
        if dev:
            _kill_dev_tools()

    tas: TAS = TAS(watchdog=True,  # die instantly on gameover/closed game
                   on_watchdog_death=_tas_death_cleanup
                   if speedrun or dev else None)

    try:
        if dev:
            try:
                _place_dev_tools()
            except Exception as e:
                print(f">>> dev: WARN tool placement failed: {e}",
                      flush=True)
        if speedrun:
            try:
                _launch_speedrun_timer()
            except Exception as e:
                print(f">>> speedrun: WARN timer launch failed: {e}",
                      flush=True)
            # LiveSplit takes foreground at launch — hand it back to
            # the game, or it sits paused/unfocused at the title
            tas._focus()
        if boot == "new":
            new_game(tas, name=name, cheat=bool(cheat),
                     speedrun=speedrun)
        elif boot == "load":
            load_game(tas, slot)
        elif boot != "none":
            raise SystemExit(f"unknown boot '{boot}' (new|load|none)")

        start: float = time.time()
        for name in sel:
            fn: Callable = dict((n, f) for n, f, _ in SEGMENTS)[name]
            print(f">>> segment {name}", flush=True)
            sstart: float = time.time()
            # pass --cheat only to segments that declare a cheat param;
            # others keep their own defaults when the flag is absent
            if cheat is not None and "cheat" in inspect.signature(fn).parameters:
                fn(tas, cheat=cheat)
            else:
                fn(tas)
            dg: float = time.time() - sstart
            print(f"Segment {name} ended in: {dg:3f} s")
            if speedrun:
                _os_tap()
                print(f">>> speedrun: OS '{SPEEDRUN_KEY}' after {name}")
        dt: float = time.time() - start

        print(">>> ALL DONE: scene=%s map=%s pos=%s" % (
            tas.scene(), tas.map_id(), tas.pos()))
        print(f"Time elapsed: {dt:3f} s")
        if cred:
            print(">>> credits", flush=True)
            seg_credits(tas)
    finally:
        # never leave a held key latched — covers clean finishes and
        # exceptions alike (watchdog os._exit bypasses this, hence
        # killbox's release path exists too)
        release_all()


if __name__ == "__main__":
    main()
