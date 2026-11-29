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

from instrument import (Game, tap_key, key_down, key_up, mouse_click,
                        focus_window)
from marshal_load import BStr, load as marshal_load


def _norm(o):
    """Recursively convert BStr dict keys/values to plain str."""
    if isinstance(o, dict):
        return {_norm_key(k): _norm(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [_norm(v) for v in o]
    if isinstance(o, BStr):
        return o.text()
    return o


def _norm_key(k):
    """Convert a BStr dict key to plain str; pass others through."""
    return k.text() if isinstance(k, BStr) else k

GAME_DIR = r"C:\Users\demon\Desktop\Giochi\aooni"
REQ_DIR = os.path.join(GAME_DIR, "tas_req")
STATE_FILE = os.path.join(GAME_DIR, "tas_state.marshal")
ERR_FILE = os.path.join(GAME_DIR, "tas_error.txt")

# user-facing key name -> engine symbol tracked in the state dump.
# Verified on this install (custom key config, no NUMBER*/ESC constants):
#   physical z -> A,  x -> B,  q -> L   (enter/space -> C assumed)
KEYMAP = {
    "up": "UP", "down": "DOWN", "left": "LEFT", "right": "RIGHT",
    "shift": "SHIFT", "ctrl": "CTRL", "alt": "ALT",
    "f5": "F5", "f6": "F6", "f7": "F7", "f8": "F8",
    "f9": "F9", "f10": "F10", "f11": "F11", "f12": "F12",
    # verified physical->engine on this install:
    "z": "A", "x": "B", "esc": "B", "q": "L",
    # assumed decision aliases:
    "enter": "C", "return": "C", "space": "C",
}


def engine_key(name):
    """Map a user key name ('c', 'enter', 'space', '0', ...) to the engine
    symbol used in the dump's trig/down tables."""
    return KEYMAP.get(str(name).lower(), str(name).upper())


def trig_frame(st, key):
    """Input-tick stamp of the last trigger for `key`, or None."""
    return ((st or {}).get("trig") or {}).get(engine_key(key))


def input_n(st):
    """Monotonic input-tick counter (Input.update count)."""
    return (st or {}).get("in") or 0


def down_keys(st):
    """Engine symbols currently held."""
    return list((st or {}).get("down") or [])


# --- shared-memory state channel -------------------------------------
# The injected script maps 'Local\\TAS_Shared' (8 MiB) and pushes a Marshal
# blob every rendered frame. Layout: 16-byte header + payload.
#   header: u32 magic, u32 seq, u32 len, u32 reserved  (little-endian)
# seq is a seqlock: odd while the game is mid-write, even when stable.
SHM_NAME = "Local\\TAS_Shared"
SHM_MAGIC = 0x5F534154
SHM_SIZE = 8 * 1024 * 1024
FILE_MAP_ALL_ACCESS = 0xF001F
_HDR = struct.Struct("<IIII")

_shm = {"addr": None, "tried": False, "seq": -1, "mtime": 0.0}
SHM_STALE = 2.0  # seq unchanged this long -> treat channel as dead


def _shm_connect():
    """Open and map the 'Local\\TAS_Shared' section once.

    Returns the mapped base address, or None if the game hasn't created
    the section (old script / game not running). Result is cached.
    """
    if _shm["tried"]:
        return _shm["addr"]
    _shm["tried"] = True
    try:
        k32 = ctypes.windll.kernel32
        k32.OpenFileMappingW.restype = ctypes.c_void_p
        k32.OpenFileMappingW.argtypes = [ctypes.c_ulong, ctypes.c_int,
                                         ctypes.c_wchar_p]
        k32.MapViewOfFile.restype = ctypes.c_void_p
        k32.MapViewOfFile.argtypes = [ctypes.c_void_p, ctypes.c_ulong,
                                      ctypes.c_ulong, ctypes.c_ulong,
                                      ctypes.c_size_t]
        h = k32.OpenFileMappingW(FILE_MAP_ALL_ACCESS, False, SHM_NAME)
        if not h:
            return None
        addr = k32.MapViewOfFile(h, FILE_MAP_ALL_ACCESS, 0, 0, 0)
        _shm["addr"] = addr or None
    except Exception:
        _shm["addr"] = None
    return _shm["addr"]


def shared_state(retries=100):
    """Read the latest pushed state from shared memory, or None.

    Returns None when the channel is unavailable (old script, game not
    running) or the seq hasn't advanced within SHM_STALE seconds (paused
    or dead game) — callers should fall back to the file protocol.
    """
    addr = _shm_connect()
    if not addr:
        return None
    now = time.time()
    if _shm["seq"] >= 0 and now - _shm["mtime"] > SHM_STALE:
        return None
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
            payload = ctypes.string_at(addr + 16, ln)
            m2, s2, l2, _ = _HDR.unpack(ctypes.string_at(addr, 16))
        except Exception:
            return None
        if m2 == SHM_MAGIC and s2 == seq and l2 == ln and not (s2 & 1):
            try:
                obj = _norm(marshal_load(payload))
            except Exception:
                return None
            if seq != _shm["seq"]:
                _shm["seq"] = seq
                _shm["mtime"] = time.time()
            return obj
        time.sleep(0.001)
    return None


def get_state(timeout=3.0):
    """Ask the injected script for a state dump; returns parsed object.

    Token protocol: we create tas_req/<token>; the game replies with
    tas_state.marshal.<token> (or tas_error.txt.<token>), so concurrent
    pollers each get their own dump.
    """
    import uuid
    from marshal_load import load_file
    os.makedirs(REQ_DIR, exist_ok=True)
    tok = uuid.uuid4().hex[:12]
    req_path = os.path.join(REQ_DIR, tok)
    state_path = STATE_FILE + "." + tok
    err_path = ERR_FILE + "." + tok
    try:
        os.remove(state_path)
        os.remove(err_path)
    except OSError:
        pass
    open(req_path, "w").close()
    deadline = time.time() + timeout
    while time.time() < deadline:
        if os.path.exists(state_path):
            try:
                obj = _norm(load_file(state_path))
            except Exception:
                time.sleep(0.05)  # file may still be flushing; retry
                continue
            try:
                os.remove(state_path)
            except OSError:
                pass
            _sweep_stale()
            return obj
        if os.path.exists(err_path):
            with open(err_path, encoding="utf-8", errors="replace") as f:
                raise RuntimeError("game-side error:\n" + f.read())
        time.sleep(0.03)
    raise TimeoutError("no state dump received (not in map scene?)")


def get_game():
    """Return a Game handle for the running Game.exe (raises if absent)."""
    return Game()


def _pos(st):
    """Player tile position (x, y) from a state dict."""
    p = (st or {}).get("player") or {}
    return p.get("x"), p.get("y")


def press_until(name, changed, timeout=4.0, min_hold=0.0, poll=0.08):
    """Hold a key until changed(state) is true or timeout expires.

    `changed` is a callable taking the normalized state dict.
    Returns (last_state_or_None, success_bool). Key is always released.
    """
    g = get_game()
    focus_window(g.hwnd)
    key_down(name)
    t0 = time.time()
    last, ok = None, False
    try:
        while time.time() - t0 < timeout:
            try:
                st = get_state(timeout=1.0)
            except Exception:
                st = None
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


def walk_to(direction, timeout=3.0):
    """Hold direction until player tile position changes once."""
    st0 = get_state(timeout=2.0)
    x0, y0 = _pos(st0)

    def moved(st):
        """True once the player tile differs from the start tile."""
        x, y = _pos(st)
        return (x, y) != (x0, y0)

    return press_until(direction, moved, timeout=timeout)


def walk(direction, tiles=1):
    """Walk `tiles` tiles in `direction`; stops early on bump/obstacle.

    Returns (tiles_actually_moved, last_state).
    """
    moved = 0
    last = None
    for _ in range(tiles):
        last, ok = walk_to(direction)
        if not ok:
            break
        moved += 1
        time.sleep(0.05)
    return moved, last


_LAST_SWEEP = [0.0]


def _sweep_stale(max_age=300.0):
    """Delete leftover tas_state.marshal.*/tas_error.txt.* reply files."""
    now = time.time()
    if now - _LAST_SWEEP[0] < 30:
        return
    _LAST_SWEEP[0] = now
    import glob
    for pat in (STATE_FILE + ".*", ERR_FILE + ".*",
                os.path.join(REQ_DIR, "*")):
        for p in glob.glob(pat):
            try:
                if now - os.path.getmtime(p) > max_age:
                    os.remove(p)
            except OSError:
                pass


def main():
    """CLI entry point — dispatches on argv[1]; see module docstring."""
    args = sys.argv[1:]
    if not args:
        print(__doc__)
        sys.exit(1)
    cmd = args[0]

    if cmd == "state":
        from rxdata_dump import fmt_value
        print(fmt_value(get_state()))
        return

    if cmd == "find":
        g = get_game()
        print(f"pid={g.pid} hwnd={g.hwnd:#x} title={g.title!r} "
              f"rect={g.rect.left},{g.rect.top} {g.rect.width}x{g.rect.height}")
        g.close()
        return

    g = get_game()
    try:
        if cmd == "cap":
            out = args[1] if len(args) > 1 else "capture.png"
            w, h, png = __import__("instrument").capture_window(g.hwnd, out)
            print(f"captured {w}x{h} -> {out} ({len(png)} bytes)")

        elif cmd == "focus":
            print("focused" if focus_window(g.hwnd) else "focus failed")

        elif cmd == "tap":
            focus_window(g.hwnd)
            for k in args[1:]:
                tap_key(k)
                time.sleep(0.03)

        elif cmd == "down":
            focus_window(g.hwnd)
            key_down(args[1])

        elif cmd == "up":
            key_up(args[1])

        elif cmd == "click":
            mouse_click(int(args[1]), int(args[2]),
                        right=(len(args) > 3 and args[3] == "right"))

        elif cmd == "walk":
            # walk <dir|left|right|up|down> [tiles]
            d = args[1]
            n = int(args[2]) if len(args) > 2 else 1
            t0 = time.time()
            moved, st = walk(d, n)
            print(f"walked {moved}/{n} tiles in {time.time()-t0:.2f}s")

        elif cmd == "hold":
            # hold <key> [timeout] — press until any visible state change
            key = args[1]
            timeout = float(args[2]) if len(args) > 2 else 3.0
            st0 = get_state(timeout=2.0)
            snap0 = (st0.get("scene"), st0.get("map_id"),
                     (st0.get("player") or {}).get("x"),
                     (st0.get("player") or {}).get("y"),
                     st0.get("vars"), st0.get("switches"),
                     st0.get("gold"), st0.get("steps"))

            def changed(st):
                """True when any watched field differs from snap0."""
                return (st.get("scene"), st.get("map_id"),
                        (st.get("player") or {}).get("x"),
                        (st.get("player") or {}).get("y"),
                        st.get("vars"), st.get("switches"),
                        st.get("gold"), st.get("steps")) != snap0

            st, ok = press_until(key, changed, timeout=timeout, min_hold=0.25)
            print(("changed" if ok else "timeout"),
                  f"pos={_pos(st)} scene={st.get('scene') if st else '?'}")

        elif cmd == "mem":
            sub = args[1]
            if sub == "read":
                addr = int(args[2], 0)
                size = int(args[3], 0) if len(args) > 3 else 64
                data = g.read(addr, size)
                for i in range(0, len(data), 16):
                    chunk = data[i:i + 16]
                    hexs = " ".join(f"{b:02x}" for b in chunk)
                    asc = "".join(chr(b) if 32 <= b < 127 else "." for b in chunk)
                    print(f"{addr + i:#010x}  {hexs:<47}  {asc}")
            elif sub == "i32":
                addr = int(args[2], 0)
                print(f"{addr:#x} = {g.read_i32(addr)} ({g.read_i32(addr):#x})")
            elif sub == "f32":
                addr = int(args[2], 0)
                print(f"{addr:#x} = {g.read_f32(addr)}")
            elif sub == "set":
                addr = int(args[2], 0)
                g.write_i32(addr, int(args[3], 0))
                print(f"wrote {int(args[3], 0)} -> {addr:#x}")
            elif sub == "poke":
                addr = int(args[2], 0)
                data = bytes.fromhex(args[3].replace(" ", ""))
                g.write(addr, data)
                print(f"wrote {len(data)} bytes -> {addr:#x}")
            elif sub == "scan":
                spec = args[2]
                if spec.startswith("f:"):
                    hits = g.scan_f32(float(spec[2:]))
                else:
                    hits = g.scan_i32(int(spec, 0))
                print(f"{len(hits)} hit(s)")
                for h in hits[:200]:
                    print(f"  {h:#x}")
            else:
                print(__doc__)
        else:
            print(__doc__)
            sys.exit(1)
    finally:
        g.close()


if __name__ == "__main__":
    main()
