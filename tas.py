"""TAS control CLI for Ao Oni (RPG Maker XP).

Usage:
  python tas.py find                      locate game process/window
  python tas.py cap [out.png]             capture game window
  python tas.py tap <key> [key...]        tap keys (e.g. tap z enter)
  python tas.py down <key> / up <key>     hold/release a key
  python tas.py click <x> <y> [right]     mouse click (screen coords)
  python tas.py mem read <addr> [size]    hex dump process memory
  python tas.py mem i32 <addr>            read int32
  python tas.py mem f32 <addr>            read float32
  python tas.py mem scan <int|0xhex|f:float>   scan memory, print addrs
  python tas.py mem poke <addr> <hexbytes>    write bytes
  python tas.py mem set <addr> <int>      write int32
"""

import ctypes
import os
import struct
import sys
import time
# noinspection PyProtectedMember
from typing import Any, Iterable

from instrument import (Game, tap_key, key_down, key_up, mouse_click,
                        focus_window, is_admin, relaunch_elevated,
                        set_priority, PRIORITY_HIGH)
from marshal_load import BStr, load as marshal_load


def _norm(o: dict[Any, Any] | list[Any] | tuple[Any] | BStr | object | Any) -> dict[Any, Any] | list[Any] | BStr | object | Any:
    """Recursively convert BStr dict keys/values to plain str."""
    if isinstance(o, dict):
        return {_norm_key(k): _norm(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [_norm(v) for v in o]
    if isinstance(o, BStr):
        return o.text()
    return o


def _norm_key(k: BStr | Any) -> str | object | Any:
    """Convert a BStr dict key to plain str; pass others through."""
    return k.text() if isinstance(k, BStr) else k

GAME_DIR: str = os.path.join(os.path.dirname(os.path.abspath(__file__)), "game")

# user-facing key name -> engine symbol tracked in the state dump.
# Verified on this install (custom key config, no NUMBER*/ESC constants):
#   physical z -> A,  x -> B,  q -> L   (enter/space -> C assumed)
KEYMAP: dict[str, str] = {
    "up": "UP", "down": "DOWN", "left": "LEFT", "right": "RIGHT",
    "shift": "SHIFT", "ctrl": "CTRL", "alt": "ALT",
    "f5": "F5", "f6": "F6", "f7": "F7", "f8": "F8",
    "f9": "F9", "f10": "F10", "f11": "F11", "f12": "F12",
    # verified physical->engine on this install:
    "z": "A", "x": "B", "esc": "B", "q": "L",
    # assumed decision aliases:
    "enter": "C", "return": "C", "space": "C"
}


def engine_key(name: str) -> str:
    """Map a user key name ('c', 'enter', 'space', '0', ...) to the engine
    symbol used in the dump's trig/down tables."""
    return KEYMAP.get(str(name).lower(), str(name).upper())


def trig_frame(st: dict[Any, Any] | dict[str, str], key: str) -> int | None:
    """Input-tick stamp of the last trigger for `key`, or None."""
    return ((st or {}).get("trig") or {}).get(engine_key(key))


def input_n(st: dict[Any, Any] | dict[str, str]) -> int:
    """Monotonic input-tick counter (Input.update count)."""
    return (st or {}).get("in") or 0


def down_keys(st: dict[Any, Any] | dict[str, str]) -> list[str]:
    """Engine symbols currently held."""
    return list((st or {}).get("down") or [])


# --- shared-memory state channel -------------------------------------
# The injected script maps 'Local\\TAS_Shared' (8 MiB) and pushes a Marshal
# blob every rendered frame. Layout: 16-byte header + payload.
#   header: u32 magic, u32 seq, u32 len, u32 reserved  (little-endian)
# seq is a seqlock: odd while the game is mid-write, even when stable.
SHM_NAME: str = "Local\\TAS_Shared"
SHM_MAGIC: int = 0x5F534154
SHM_SIZE: int = 8 * 1024 * 1024
FILE_MAP_ALL_ACCESS: int = 0xF001F
_HDR: struct.Struct = struct.Struct("<IIII")

_shm: dict[str, None | bool | int | float | Any] = {"addr": None, "tried": False, "seq": -1, "mtime": 0.0}
SHM_STALE: float = 2.0  # seq unchanged this long -> treat channel as dead


# noinspection PyBroadException
def _shm_connect() -> int | None:
    """Open and map the 'Local\\TAS_Shared' section once.

    Returns the mapped base address, or None if the game hasn't created
    the section (old script / game not running). Result is cached.
    """
    if _shm["tried"]:
        return _shm["addr"]
    _shm["tried"] = True
    try:
        k32: Any = ctypes.windll.kernel32
        k32.OpenFileMappingW.restype = ctypes.c_void_p
        k32.OpenFileMappingW.argtypes = [ctypes.c_ulong, ctypes.c_int,
                                         ctypes.c_wchar_p]
        k32.MapViewOfFile.restype = ctypes.c_void_p
        k32.MapViewOfFile.argtypes = [ctypes.c_void_p, ctypes.c_ulong,
                                      ctypes.c_ulong, ctypes.c_ulong,
                                      ctypes.c_size_t]
        h: Any = k32.OpenFileMappingW(FILE_MAP_ALL_ACCESS, False, SHM_NAME)
        if not h:
            # game hasn't created the section yet — retry next call
            _shm["tried"] = False
            return None
        addr: Any = k32.MapViewOfFile(h, FILE_MAP_ALL_ACCESS, 0, 0, 0)
        _shm["addr"] = addr or None
        if not addr:
            _shm["tried"] = False
    except Exception:
        _shm["addr"] = None
        _shm["tried"] = False
    return _shm["addr"]


# noinspection PyBroadException
def shared_state(retries: int = 100) -> dict[Any, Any] | list[Any] | BStr | object | Any | None:
    """Read the latest pushed state from shared memory, or None.

    Returns None when the channel is unavailable (old script, game not
    running) or the seq hasn't advanced within SHM_STALE seconds (paused
    or dead game). There is no file-protocol fallback — a stale channel
    means the game isn't ticking, so callers should just keep polling.
    """
    addr: int = _shm_connect()
    if not addr:
        return None
    now: float = time.time()
    if _shm["seq"] >= 0 and now - _shm["mtime"] > SHM_STALE:
        # Channel looks dead — but probe the header once before giving
        # up: the game may have restarted (seq restarts low) or simply
        # resumed after a pause. Without this probe the early return
        # makes staleness permanent — mtime could never refresh.
        try:
            magic, seq, ln, _r = _HDR.unpack(
                ctypes.string_at(addr, 16))
        except Exception:
            return None
        if (magic != SHM_MAGIC or (seq & 1) or ln <= 0
                or ln > SHM_SIZE - 16 or seq == _shm["seq"]):
            return None
        _shm["seq"] = seq
        _shm["mtime"] = time.time()
    for _ in range(retries):
        try:
            magic, seq, ln, _r = _HDR.unpack(
                ctypes.string_at(addr, 16))
        except Exception:
            return None
        if magic != SHM_MAGIC:
            return None
        if seq & 1 or ln <= 0 or ln > SHM_SIZE - 16:
            time.sleep(0.001)
            continue
        try:
            payload: bytes = ctypes.string_at(addr + 16, ln)
            m2, s2, l2, _ = _HDR.unpack(ctypes.string_at(addr, 16))
        except Exception:
            return None
        if m2 == SHM_MAGIC and s2 == seq and l2 == ln and not (s2 & 1):
            try:
                obj: dict[Any, Any] | list[Any] | BStr | object | Any = _norm(marshal_load(payload))
            except Exception:
                return None
            if seq != _shm["seq"]:
                _shm["seq"] = seq
                _shm["mtime"] = time.time()
            return obj
        time.sleep(0.001)
    return None


def wait_state(timeout: float = 2.0) -> dict[Any, Any] | list[Any] | BStr | object | Any | None:
    """Poll shared_state() until a fresh state arrives or timeout.

    Returns the state dict, or None. Replaces the old blocking
    get_state() file-protocol fallback — shm-only now."""
    t0: float = time.time()
    while time.time() - t0 < timeout:
        st: dict[Any, Any] | list[Any] | BStr | object | Any | None = shared_state()
        if st is not None:
            return st
        time.sleep(0.05)
    return None


# ---------- virtual input (Python -> game, TASv15+) ----------
# The game reads a 24-byte command block at shm offset 4MiB once per
# Input.update and ORs it into Input.press?/trigger?/dir4/dir8 — input
# injected directly, no OS key events, immune to focus/timing races.
# Layout: <IIIIII> = magic, seq, hold_lo, hold_hi, dir4, dir8
# hold is an u64 bitmask over the 'keynames' order in the state dump.
CMD_OFF: int = 4 * 1024 * 1024
_CMD_MAGIC: int = 0x4D434154
_CMD: struct.Struct = struct.Struct("<IIIIII")
_vseq: list[int] = [0]
_vkeynames: list[None | list[None | str]] = [None]
_vheld: list[set] = [set()]   # engine labels currently held
_vdir4: list[int] = [0]
_vdir8: list[int] = [0]


def Anyas_ok() -> bool:
    """True when the running build understands the virtual-input cmd
    block (TASv15+). Without this gate, writes to a TASv14- game are
    silently ignored while suppressing OS-key fallbacks."""
    st: dict[Any, Any] | list[Any] | BStr | object | Any | None = shared_state()
    tl: str = (st or {}).get("tl") or ""
    try:
        return int(tl.lstrip("TASv")) >= 15
    except (TypeError, ValueError):
        return False


def _keynames() -> list[str]:
    """TAS_KEYS label order — bit positions for the hold mask."""
    st: dict[Any, Any] | list[Any] | BStr | object | Any | None = shared_state()
    kn: str | None = (st or {}).get("keynames")
    if kn:
        _vkeynames[0] = list(kn)
    return _vkeynames[0] or []


def _vmask(labels: Iterable) -> int:
    """u64 hold-mask for a set of engine key labels."""
    kn: list[str] = _keynames()
    m: int = 0
    for lbl in labels:
        try:
            m |= 1 << kn.index(lbl)
        except ValueError:
            pass
    return m


# direction key label -> dir4 int (2=down 4=left 6=right 8=up).
# Held direction keys must drive dir4: movement reads Input.dir4,
# which does NOT consult Input.press? — virtual dir taps/holds would
# otherwise never move the player.
_DIR4_OF: dict[str, int] = {"UP": 8, "DOWN": 2, "LEFT": 4, "RIGHT": 6}
_DIR_PRIORITY: tuple[str, ...] = ("UP", "DOWN", "LEFT", "RIGHT")


def _dir4_from_held() -> int:
    """dir4 implied by currently-held virtual direction keys."""
    for lbl in _DIR_PRIORITY:
        if lbl in _vheld[0]:
            return _DIR4_OF[lbl]
    return 0


# noinspection PyBroadException
def vwrite(hold_mask: int = None, dir4: int = None, dir8: int = None) -> bool:
    """Write the virtual-input command block into shared memory.
    Returns False when the channel or TASv15+ build is absent so
    callers can fall back to OS key events."""
    addr: int = _shm_connect()
    if not addr or not Anyas_ok():
        return False
    if hold_mask is None:
        hold_mask = _vmask(_vheld[0])
    # explicit vdir4 wins; otherwise derive from held direction keys
    d4: int = _vdir4[0] if dir4 is None else dir4
    if not d4:
        d4 = _dir4_from_held()
    d8: int = _vdir8[0] if dir8 is None else dir8
    _vseq[0] += 1
    buf: bytes = _CMD.pack(_CMD_MAGIC, _vseq[0],
                    hold_mask & 0xFFFFFFFF, (hold_mask >> 32) & 0xFFFFFFFF,
                    d4, d8)
    try:
        ctypes.memmove(addr + CMD_OFF, buf, 24)
        return True
    except Exception:
        return False


def vpress(name: str) -> bool:
    """Virtually hold an engine key (label) until vrelease."""
    _vheld[0].add(engine_key(name))
    return vwrite()


def vrelease(name: str) -> bool:
    """Release a virtually-held key."""
    _vheld[0].discard(engine_key(name))
    return vwrite()


def vtap(name: str, hold: float = 0.06) -> bool:
    """Virtual tap: hold ~`hold` seconds (a few frames at 40fps).
    Falls back to an OS key tap when virtual input isn't live."""
    if vpress(name):
        time.sleep(hold)
        vrelease(name)
    else:
        tap_key(name, hold_ms=int(hold * 1000))
    return True


# ---------- runtime var/switch writes (TASv19+) ----------
# Second command block at CMD_OFF+24, sampled once per input_tick.
# Layout: <IIIII> = magic, seq, kind, id, value
#   kind 1 -> $game_variables[id] = value
#   kind 2 -> $game_switches[id]  = (value != 0)
# Applied once per seq change (edge), so repeated ticks don't
# re-apply; at most ~one write per frame is effective.
VSET_OFF: int = CMD_OFF + 24
_VSET_MAGIC: int = 0x56534554   # 'VSET'
_VSET: struct.Struct = struct.Struct("<IIIII")
# Seed per-process: the game's $tas_vset_seq persists across Python
# runs, so a fresh counter at 1 can collide with the last-applied
# seq and the 'write' is silently skipped. pid^time gives every
# process a distinct seq space.
_vset_seq: list[int] = [((os.getpid() << 20) ^ int(time.time())) & 0xFFFFFFFF]


def _vset_ok() -> bool:
    """True when the running build reads the vset block (TASv19+)."""
    st: dict[Any, Any] | list[Any] | BStr | object | Any | None = shared_state()
    tl: str = (st or {}).get("tl") or ""
    try:
        return int(tl.lstrip("TASv")) >= 19
    except (TypeError, ValueError):
        return False


# noinspection PyBroadException
def vset(kind: int, ident: int, value: int) -> bool:
    """Queue a one-shot var/switch write (kind: 1=variable, 2=switch,
    ident: 1-based game id, value: int). Returns False without a
    TASv19+ channel."""
    addr: int = _shm_connect()
    if not addr or not _vset_ok():
        return False
    _vset_seq[0] += 1
    try:
        ctypes.memmove(addr + VSET_OFF,
                       _VSET.pack(_VSET_MAGIC, _vset_seq[0], kind,
                                  ident, value & 0xFFFFFFFF), 20)
        return True
    except Exception:
        return False


def vset_var(ident: int, value: int) -> bool:
    """Set $game_variables[ident] = int(value) at runtime (TASv19+)."""
    return vset(1, int(ident), int(value))


def vset_switch(ident: int, value: bool = True) -> bool:
    """Set $game_switches[ident] = bool(value) at runtime (TASv19+)."""
    return vset(2, int(ident), 1 if value else 0)


def vdir4(d: int) -> bool:
    """Set virtual dir4 (0/2/4/6/8 = none/down/left/right/up)."""
    _vdir4[0] = d
    return vwrite()


def vdir8(d: int) -> bool:
    """Set virtual dir8 (0-9 numpad layout)."""
    _vdir8[0] = d
    return vwrite()


def vclear() -> bool:
    """Release everything virtual (keys + directions)."""
    _vheld[0].clear()
    _vdir4[0] = 0
    _vdir8[0] = 0
    return vwrite()


# every key taslib/instrument can hold — released on cleanup so a
# dead/killed TAS can't leave keys latched in either input channel
HELD_KEYS: list[str] = ["up", "down", "left", "right", "q", "x", "z", "c",
             "enter", "space", "shift", "ctrl", "alt"] + \
            [f"f{i}" for i in range(1, 13)]


# noinspection PyBroadException
def release_all() -> None:
    """Release every key the TAS might be holding, on both channels:
    vclear() zeroes the virtual hold mask in shm (a killed process
    can't send its own vrelease), then OS key_ups cover physical
    input. Safe to call when the game/channel is gone."""
    try:
        vclear()
    except Exception:
        pass
    for k in HELD_KEYS:
        try:
            key_up(k)
        except Exception:
            pass


def get_game() -> Game:
    """Return a Game handle for the running Game.exe (raises if absent)."""
    return Game()


def _pos(st: dict[Any, Any] | list[Any] | BStr | object | Any) -> tuple[Any | None, Any | None]:
    """Player tile position (x, y) from a state dict."""
    p: dict[Any, Any] | list[Any] | BStr | object | Any = (st or {}).get("player") or {}
    return p.get("x"), p.get("y")


# noinspection PyTypeHints
def press_until(name: str, changed: callable, timeout: float = 4.0, min_hold: float = 0.0, poll: float = 0.08) -> tuple[dict[Any, Any] | list[Any] | BStr | object | Any, bool]:
    """Hold a key until changed(state) is true or timeout expires.

    `changed` is a callable taking the normalized state dict.
    Returns (last_state_or_None, success_bool). Key is always released.
    """
    g: Game = get_game()
    focus_window(g.hwnd)
    key_down(name)
    t0: float = time.time()
    last: dict[Any, Any] | list[Any] | BStr | object | Any | None = None
    ok: bool = False
    try:
        while time.time() - t0 < timeout:
            st: dict[Any, Any] | list[Any] | BStr | object | Any | None = shared_state()
            if st is not None:
                last = st
                if time.time() - t0 >= min_hold and changed(st):
                    ok = True
                    break
            time.sleep(poll)
    finally:
        key_up(name)
        g.close()
    return last, ok


def walk_to(direction: str, timeout: float = 3.0) -> tuple[dict[Any, Any] | list[Any] | BStr | object | Any | None, bool]:
    """Hold direction until player tile position changes once."""
    st0: dict[Any, Any] | list[Any] | BStr | object | Any | None = wait_state(2.0)
    if st0 is None:
        return None, False
    x0, y0 = _pos(st0)

    def moved(st: dict[Any, Any] | list[Any] | BStr | object | Any) -> bool:
        """True once the player tile differs from the start tile."""
        x, y = _pos(st)
        return (x, y) != (x0, y0)

    return press_until(direction, moved, timeout=timeout)


def walk(direction: str, tiles: int = 1) -> tuple[int, dict[Any, Any] | list[Any] | BStr | object | Any]:
    """Walk `tiles` tiles in `direction`; stops early on bump/obstacle.

    Returns (tiles_actually_moved, last_state).
    """
    moved: int = 0
    last: dict[Any, Any] | list[Any] | BStr | object | Any | None = None
    for _ in range(tiles):
        last, ok = walk_to(direction)
        if not ok:
            break
        moved += 1
        time.sleep(0.025)
    return moved, last


# noinspection PyTypeHints
def main() -> None:
    """CLI entry point — dispatches on argv[1]; see module docstring."""
    args: list[str] = sys.argv[1:]
    if not args:
        print(__doc__)
        sys.exit(1)
    cmd: str = args[0]
    if not is_admin() and relaunch_elevated():
        return  # elevated copy is taking over
    set_priority(os.getpid(), PRIORITY_HIGH)

    if cmd == "state":
        from rxdata_dump import fmt_value
        st: dict[Any, Any] | list[Any] | BStr | object | Any | None = wait_state(2.0)
        if st is None:
            print("no state (game not running / channel dead)")
        else:
            print(fmt_value(st))
        return

    g: Game = get_game()

    if cmd == "find":
        print(f"pid={g.pid} hwnd={g.hwnd:#x} title={g.title!r} "
              f"rect={g.rect.left},{g.rect.top} {g.rect.width}x{g.rect.height}")
        g.close()
        return

    try:
        match cmd:
            case "cap":
                out: str = args[1] if len(args) > 1 else "capture.png"
                width, height, png = __import__("instrument").capture_window(g.hwnd, out)
                print(f"captured {width}x{height} -> {out} ({len(png)} bytes)")
            case "focus":
                print("focused" if focus_window(g.hwnd) else "focus failed")
            case "tap":
                focus_window(g.hwnd)
                for k in args[1:]:
                    tap_key(k)
                    time.sleep(0.025)
            case "down":
                focus_window(g.hwnd)
                key_down(args[1])
            case "up":
                key_up(args[1])
            case "click":
                mouse_click(int(args[1]), int(args[2]),
                            right=(len(args) > 3 and args[3] == "right"))
            case "walk":
                # walk <dir|left|right|up|down> [tiles]
                d: str = args[1]
                n: int = int(args[2]) if len(args) > 2 else 1
                t0: float = time.time()
                moved, st = walk(d, n)
                print(f"walked {moved}/{n} tiles in {time.time()-t0:.2f}s")
            case "hold":
                # hold <key> [timeout] — press until any visible state change
                key: str = args[1]
                timeout: float = float(args[2]) if len(args) > 2 else 3.0
                st0: dict[Any, Any] | list[Any] | BStr | object | Any | None = wait_state(2.0)
                if st0 is None:
                    print("no state (game not running / channel dead)")
                    return
                snap0: tuple[Any | None, Any | None, Any | None, Any | None, Any | None, Any | None, Any | None, Any | None] =\
                         (st0.get("scene"), st0.get("map_id"),
                         (st0.get("player") or {}).get("x"),
                         (st0.get("player") or {}).get("y"),
                         st0.get("vars"), st0.get("switches"),
                         st0.get("gold"), st0.get("steps"))

                def changed(ist: dict[Any, Any] | list[Any] | BStr | object | Any) -> bool:
                    """True when any watched field differs from snap0."""
                    return (ist.get("scene"), ist.get("map_id"),
                            (ist.get("player") or {}).get("x"),
                            (ist.get("player") or {}).get("y"),
                            ist.get("vars"), ist.get("switches"),
                            ist.get("gold"), ist.get("steps")) != snap0

                st, ok = press_until(key, changed, timeout=timeout, min_hold=0.25)
                print(("changed" if ok else "timeout"),
                      f"pos={_pos(st)} scene={st.get('scene') if st else '?'}")
            case "mem":
                sub: str = args[1]
                match sub:
                    case "read":
                        addr: int = int(args[2], 0)
                        size: int = int(args[3], 0) if len(args) > 3 else 64
                        data: bytes = g.read(addr, size)
                        for i in range(0, len(data), 16):
                            chunk: bytes = data[i:i + 16]
                            hexs: str = " ".join(f"{b:02x}" for b in chunk)
                            asc: str = "".join(chr(b) if 32 <= b < 127 else "." for b in chunk)
                            print(f"{addr + i:#010x}  {hexs:<47}  {asc}")
                    case "i32":
                        addr: int = int(args[2], 0)
                        print(f"{addr:#x} = {g.read_i32(addr)} ({g.read_i32(addr):#x})")
                    case "f32":
                        addr: int = int(args[2], 0)
                        print(f"{addr:#x} = {g.read_f32(addr)}")
                    case "set":
                        addr: int = int(args[2], 0)
                        g.write_i32(addr, int(args[3], 0))
                        print(f"wrote {int(args[3], 0)} -> {addr:#x}")
                    case "poke":
                        addr: int = int(args[2], 0)
                        data: bytes = bytes.fromhex(args[3].replace(" ", ""))
                        g.write(addr, data)
                        print(f"wrote {len(data)} bytes -> {addr:#x}")
                    case "scan":
                        spec: str = args[2]
                        if spec.startswith("f:"):
                            hits: list[int] = g.scan_f32(float(spec[2:]))
                        else:
                            hits: list[int] = g.scan_i32(int(spec, 0))
                        print(f"{len(hits)} hit(s)")
                        for h in hits[:200]:
                            print(f"  {h:#x}")
                    case _:
                        print(__doc__)
            case _:
                print(__doc__)
                sys.exit(1)
    finally:
        g.close()


if __name__ == "__main__":
    main()
