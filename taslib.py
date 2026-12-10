"""TAS command library for Ao Oni.

Deterministic, state-verified primitives for scripting runs:
  - state queries: pos/map/scene/direction/switches/vars/gold/steps/frame
  - waits: wait until a predicate holds (switch, var, pos, map, frames...)
  - actions: tap, press_until, walk N tiles (bump-safe)

Every action logs `[frame] action -> result` so runs are replayable/auditable.

Example:
    from taslib import TAS
    tas = TAS()
    tas.walk("right", 3)
    tas.wait_switch(4)          # wait until "Got library key" switch is ON
    tas.tap("c")
    tas.wait_map(12)
"""

import json
import os
import subprocess
import threading
import time
from collections import deque, namedtuple
from typing import Any, Callable

from tas import (shared_state, press_until, key_down,
                 key_up, engine_key, GAME_DIR,
                 vtap, vpress, vrelease, vdir4,
                 vset_var, vset_switch)
from instrument import (Game, focus_window, user32, find_pid,
                        set_priority, PRIORITY_HIGH, PRIORITY_NAMES,
                        is_admin)
from marshal_load import load_file, BStr, RPGObj, StructObj

HERE: str = os.path.dirname(os.path.abspath(__file__))
GAME_EXE: str = os.path.join(GAME_DIR, "Game.exe")

Pos: type = namedtuple("Pos", "x y")  # tile position with .x/.y access

# Window_NameInput::CHARACTER_TABLE — 90 cells (5 cols x 9 rows x 2
# sections), index 90 = OK. Mirrors the game's cursor wrap rules.
_NAME_TABLE: list[str] = (
    list("ABCDEFGHIJKLMNOPQRSTUVWXYZ") + [" "] * 4 +
    list("+-*/!") + list("12345") + [""] * 5 +
    list("abcdefghijklmnopqrstuvwxyz") + [" "] * 4 +
    list("#$%&@") + list("67890") + [""] * 5
)
_NAME_CHAR_IDX: dict[str, int] = {}
for _i, _c in enumerate(_NAME_TABLE):
    if _c and _c not in _NAME_CHAR_IDX:
        _NAME_CHAR_IDX[_c] = _i


def _name_step(idx: int, key: str) -> int:
    """One Window_NameInput cursor move. Indices 90-139 are all the OK
    cell but keep distinct exits (down -> idx-90, up -> idx-50), so
    the raw index is preserved — the game behaves the same way."""
    if idx >= 90:  # OK zone: only up/down leave it
        if key == "down":
            return idx - 90
        if key == "up":
            return idx - 50
        return idx
    if key == "right":
        n: int = idx + 1 if idx % 5 < 4 else idx + 41
        return n - 90 if n >= 90 else n
    if key == "left":
        n: int = idx - 1 if idx % 5 > 0 else idx - 41
        return n + 90 if n < 0 else n
    if key == "down":
        return idx + 5 if idx % 45 < 40 else idx + 50
    if key == "up":
        return idx - 5 if idx % 45 >= 5 else idx + 90
    return idx


def _name_route(cur: int, tgt: int) -> list[str] | None:
    """BFS shortest direction sequence cur->tgt on the name grid."""
    prev: dict[int, tuple[None | int, None | str]] = {cur: (None, None)}
    q: deque = deque([cur])
    while q:
        u: int = q.popleft()
        if u == tgt:
            break
        for k in ("up", "down", "left", "right"):
            v: int = _name_step(u, k)
            if v not in prev:
                prev[v] = (u, k)
                q.append(v)
    if tgt not in prev:
        return None
    keys: list[str] = []
    u = tgt
    while prev[u][0] is not None:
        u, k = prev[u]
        keys.append(k)
    return keys[::-1]
_NAMES: dict[tuple[str, int], str] | None = None


def _bstr_text(v: BStr | Any) -> str:
    """Return the text of a BStr, or str() of anything else."""
    return v.text() if isinstance(v, BStr) else str(v)


# noinspection PyBroadException
def _names() -> dict[tuple[str, int], str]:
    """id -> English name for vars/switches/maps (System.rxdata + translations.json)."""
    global _NAMES
    if _NAMES is not None:
        return _NAMES
    trans: dict[str, str] = {}
    try:
        with open(os.path.join(HERE, "translations.json"), encoding="utf-8") as f:
            trans = json.load(f)
    except Exception:
        pass
    out: dict[tuple[str, int], str] = {}
    try:
        sys_obj: object | list[Any] | list[tuple[Any, BStr | Any, BStr | bytes | Any]] | tuple[Any] | tuple[tuple[Any, BStr | Any, BStr | bytes | Any]] | RPGObj | StructObj | BStr | bytes | dict[Any, Any] = load_file(os.path.join(HERE, "extracted", "Data", "System.rxdata"))
        for kind, ivar in (("var", "@variables"), ("sw", "@switches")):
            for i, v in enumerate(sys_obj.get(ivar) or []):
                if v is not None:
                    jp: str = _bstr_text(v)
                    out[(kind, i)] = trans.get(jp, jp)
        mi: object | list[Any] | list[tuple[Any, BStr | Any, BStr | bytes | Any]] | tuple[Any] | tuple[tuple[Any, BStr | Any, BStr | bytes | Any]] | RPGObj | StructObj | BStr | bytes | dict[Any, Any] = load_file(os.path.join(HERE, "extracted", "Data", "MapInfos.rxdata"))
        for mid, m in mi.items():
            if m is not None:
                jp: str = _bstr_text(m.get("@name"))
                out[("map", mid)] = trans.get(jp, jp)
    except Exception:
        pass
    _NAMES = out
    return out


class TAS:
    # noinspection PyUnresolvedReferences
    def __init__(self, verbose: bool = True, watchdog: bool = False,
                 on_watchdog_death: Callable | None = None) -> None:
        """Create a TAS session; `verbose` enables per-action logging.
        `watchdog` spawns a daemon thread that hard-kills the process
        when Game.exe disappears or the scene becomes Scene_Gameover —
        continuing a TAS run past either is pointless. Opt-in: tas_gui
        shares this class and must not be killed. `on_watchdog_death`
        is an optional callable invoked right before the hard kill
        (os._exit bypasses finally blocks, so cleanup must happen
        there)."""
        self.verbose: bool = verbose
        self._last: dict[Any, Any] | list[Any] | BStr | object | None | Any = {}
        self._game: Game | None = None
        self._map_id_seen: int | None = None
        self._map_change_frame: int | None = None
        self._shm_ok: bool = False
        self._watchdog_death_hook: Callable | None = on_watchdog_death
        self._log("TAS ready")
        if watchdog:
            threading.Thread(target=self._death_watch,
                             daemon=True).start()

    # noinspection PyBroadException
    def _death_watch(self, poll: float = 0.5) -> None:
        """Poll for a dead run: Game.exe gone or Scene_Gameover.

        shared_state() is ~free; find_pid uses a Toolhelp snapshot —
        both cheap enough at 2Hz. On trigger, print and os._exit so
        the TAS dies immediately instead of timing out segment by
        segment.

        Armed only after a live non-gameover state is seen: a dead
        game's shm keeps serving its frozen payload (a fresh process
        has no seq baseline, so the staleness probe can't reject it),
        and a just-launched Game.exe has a gap before its first push.
        Without arming, a run started right after a gameover-death
        reads the corpse's Scene_Gameover and kills itself."""
        armed: bool = False

        # noinspection PyBroadException
        def _die(code: int) -> None:
            """Run the death hook (best-effort) then hard-exit."""
            hook: Callable | None = self._watchdog_death_hook
            if hook is not None:
                try:
                    hook()
                except Exception:
                    pass
            os._exit(code)

        while True:
            try:
                st: dict[Any, Any] | list[Any] | BStr | object | None | Any = shared_state()
                if st is not None:
                    if st.get("scene") == "Scene_Gameover":
                        if armed:
                            print("[watchdog] Scene_Gameover — "
                                  "killing TAS", flush=True)
                            _die(3)
                    else:
                        armed = True
                if armed and not find_pid("Game.exe"):
                    print("[watchdog] Game.exe gone — killing TAS",
                          flush=True)
                    _die(4)
            except Exception:
                pass
            time.sleep(poll)

    # ---------- logging ----------
    # noinspection PyBroadException
    def _log(self, msg: str) -> None:
        """Print a timestamped-by-frame log line when verbose."""
        if self.verbose:
            try:
                st: dict = self._last or {}
                print(f"[f{st.get('frame', '?')}] {msg}", flush=True)
            except Exception:
                print(msg, flush=True)

    # ---------- state ----------
    # noinspection PyBroadException
    def _focus(self) -> None:
        """Best-effort focus of the game window (game pauses when
        unfocused, which stalls the state channel). A cached handle
        whose window is gone (game restarted) is dropped and re-found."""
        try:
            if self._game is None or not user32.IsWindow(self._game.hwnd):
                self._game = Game()
            focus_window(self._game.hwnd)
        except Exception:
            try:
                if self._game is not None:
                    self._game.close()
            except Exception:
                pass
            self._game = None

    def state(self) -> dict[Any, Any] | list[Any] | BStr | object | None | Any:
        """Fetch the latest state via shared memory. Returns None when
        the channel is stale — keep polling; self._last retains the
        last good state for the accessors."""
        st: dict[Any, Any] | list[Any] | BStr | object | None | Any = shared_state()
        self._shm_ok = st is not None
        if st is not None:
            self._last = st
            self._track_map(st)
        return st

    def _track_map(self, st: dict[Any, Any] | list[Any] | BStr | object | None | Any) -> None:
        """Record the frame of the last map_id change (transfer drift
        window for walk()'s settle)."""
        st: dict[Any, Any] | list[Any] | BStr | object | None | Any = st or {}
        mid: int | None = st.get("map_id")
        if mid != self._map_id_seen:
            fr: int | None = st.get("frame")
            if fr is not None:
                self._map_change_frame = fr
            self._map_id_seen = mid

    def _poll_delay(self, poll: float) -> float:
        """Shared-memory reads are ~free, so poll tighter when live;
        fall back to the caller's interval on the file protocol."""
        return min(poll, 0.025) if getattr(self, "_shm_ok", False) else poll

    # noinspection PyBroadException
    def _ensure(self) -> dict[Any, Any] | list[Any] | BStr | object | None | Any:
        """Return live state: fetch fresh every call (shared-memory
        reads are ~free), falling back to the last known state when
        the channel is down. All accessors built on this self-refresh,
        so polling them in a loop sees current values."""
        try:
            self.state()
        except Exception:
            pass
        return self._last or {}

    @property
    def _p(self) -> dict[Any, Any]:
        """The 'player' sub-dict of the last state ({} if absent)."""
        return self._ensure().get("player") or {}

    def pos(self) -> tuple[int | None, int | None]:
        """Player tile position as (x, y)."""
        return self._p.get("x"), self._p.get("y")

    def scene(self) -> str | None:
        """Current scene class name (e.g. 'Scene_Map', 'Scene_Title')."""
        return self._ensure().get("scene")

    def map_id(self) -> int | None:
        """Current map id, or None outside a map scene."""
        return self._ensure().get("map_id")

    def direction(self) -> int | None:
        """Player facing direction (RPG Maker int: 2/4/6/8)."""
        return self._p.get("d")

    def moving(self) -> bool | None:
        """True while the player sprite is mid-move."""
        return self._p.get("moving")

    def frame(self) -> int | None:
        """Rendered-frame counter (Graphics.update ticks)."""
        return self._ensure().get("frame")

    def fps(self) -> float | None:
        """Game-reported rendered fps (0/None if unknown)."""
        return self._ensure().get("fps")

    def input_n(self) -> int:
        """Input-tick counter; use as baseline for trig() comparisons."""
        return self._ensure().get("in") or 0

    def down(self) -> list[str]:
        """Engine symbols currently held (e.g. ['C', 'UP'])."""
        return list(self._ensure().get("down") or [])

    def trig(self, key: str) -> int | None:
        """Input-tick stamp of `key`'s last trigger, or None."""
        return (self._ensure().get("trig") or {}).get(engine_key(key))

    def dlg(self) -> dict[Any, Any]:
        """Dialog/message-window state dict ({} when unavailable).

        Fields: open (window showing), showing (message active),
        wait (pause/▼ indicator = ready for input), text, choice,
        cancel, idx (choice cursor), mid (mid-stop marker), num
        (number input), skip (L-skip allowed).
        """
        return self._ensure().get("dlg") or {}

    def in_dialog(self) -> bool:
        """True while a message window is open or showing text."""
        d: dict[Any, Any] = self.dlg()
        return bool(d.get("open") or d.get("showing"))

    def running_event(self) -> dict[str | Any, int | str | bool | None | Any]:
        """Info about the currently running map/common event, or {}.

        Returns {'eid': map event id, 'ename': name,
                 'ce': common event id, 'cename': name,
                 'par': True for parallel (non-blocking) contexts} —
                 whichever apply. 'ce'/'cename' is set when a common
                 event is the active context (called via command_117,
                 autorun, or parallel trigger). TASv20+ build."""
        st: dict[Any, Any] | list[Any] | BStr | object | None | Any = self._ensure()
        return st.get("ev") or {}

    def num_input(self, st: dict[Any, Any] | list[Any] | BStr | object | None | Any = None) -> dict[str | Any, int | str | None | Any]:
        """Number-input (combination entry) window state, or {}.

        Fields: value (whole number), index (digit cursor, 0 = leftmost),
        digits (width), var (target $game_variables id), seq (zero-padded
        digit string). Requires the TASv9+ build. Self-refreshes
        via _ensure() — safe to poll in a loop."""
        if st is None:
            st = self._ensure()
        d: dict[Any, Any] = (st.get("dlg") or {})
        if not d.get("num"):
            return {}
        val: int | None = d.get("numval")
        digs: int = d.get("numdigits") or 0
        seq: str = (f"{val:0{digs}d}" if isinstance(val, int) and digs
               else str(val))
        return {"value": val, "index": d.get("numidx"),
                "digits": digs, "var": d.get("numvar"), "seq": seq}

    def name_input(self, st: dict[Any, Any] | list[Any] | BStr | object | None | Any = None) -> dict[str | Any, int | str | None | Any]:
        """Scene_Name (hero name entry) state, or {} outside it.

        {'name': current buffer, 'nidx': edit cursor (0..max),
         'max': max chars, 'iidx': char-grid cursor (90 = OK),
         'ch': selected char ('' empty slot, ' ' space, None at OK)}.
        TASv23+ build; self-refreshes via _ensure()."""
        if st is None:
            st = self._ensure()
        return st.get("namein") or {}

    def _name_goto(self, tgt: int, deadline: float) -> bool:
        """Move the char-grid cursor to index `tgt` (90 = OK). BFS
        route from the live cursor, taps fired in batches and
        re-verified — a dropped press just re-routes."""
        while time.time() < deadline:
            ni: dict[str | Any, int | str | None | Any] = self.name_input()
            cur: int | None = ni.get("iidx")
            if cur is None:
                return False
            if tgt >= 90:
                if cur >= 90:
                    return True
            elif cur == tgt:
                return True
            keys: list[str] | None = _name_route(cur, tgt)
            if not keys:
                return False
            for k in keys:
                self.tap(k)
                time.sleep(0.025)
        return False

    def name_set(self, name: str | Any, timeout: float = 30.0) -> bool:
        """Type `name` into Scene_Name and confirm with OK.

        Clears the default-name buffer with B (x/esc — one char per
        press, repeat?-safe), enters each char via the grid cursor
        (BFS-routed, verified per char), then OK. Returns True once
        the scene leaves Scene_Name. Raises ValueError on chars the
        game's CHARACTER_TABLE doesn't contain."""
        name: str = str(name)
        ni: dict[str | Any, int | str | None | Any] = self.name_input()
        if not ni:
            return False
        maxc: int = ni.get("max") or 10
        name = name[:maxc]
        bad: list[str] = [c for c in name if c not in _NAME_CHAR_IDX]
        if bad:
            raise ValueError(f"name_set: unsupported chars {bad!r}")
        deadline: float = time.time() + timeout
        # clear buffer: B deletes one char per press until nidx == 0
        while time.time() < deadline:
            ni = self.name_input()
            if not ni:
                return False
            if (ni.get("nidx") or 0) == 0:
                break
            self.tap("x")
            time.sleep(0.025)
        else:
            return False
        for pos, ch in enumerate(name):
            if not self._name_goto(_NAME_CHAR_IDX[ch], deadline):
                return False
            self.tap("c")
            # the char lands at the end of the buffer — nidx must
            # advance or the press was dropped
            want: int = pos + 1
            t0: float = time.time()
            while time.time() - t0 < 2.0:
                ni = self.name_input()
                if ni and (ni.get("nidx") or 0) >= want:
                    break
                time.sleep(0.025)
            else:
                return False
        if not self._name_goto(90, deadline):
            return False
        self.tap("c")
        try:
            self.wait(lambda _: self.scene() != "Scene_Name",
                      timeout=5, what="name confirm")
            return True
        except TimeoutError:
            return False

    def num_set(self, code: str | int | Any, timeout: float = 30.0, reverse: bool = False) -> bool:
        """Enter `code` (digit string) into the open number-input window
        (safe dials, combination locks). Requires TASv18+ — earlier
        builds' virtual repeat? never fires inside
        Window_InputNumber (it calls repeat? multiple times per frame).

        Per-position batching: each digit's cursor move and digit
        presses fire together (~100ms per press), then seq/index is
        verified once per position — a dropped press only costs a
        top-up round for that digit. Falls back to the per-step
        verified loop if a position won't settle. Returns True when
        the displayed number equals `code`; the caller still has to
        confirm with C.

        The window's dials all start at 0 (@number = 0 in
        Window_InputNumber#initialize), so zero digits are already
        correct without input. Forward (default) writes positions
        0..last_nonzero, skipping trailing zeros; `reverse=True`
        sets position 0 first (the cursor's free starting tile),
        then sweeps last_nonzero..first_nonzero right-to-left —
        skipping both leading and trailing zeros."""
        code: str = str(code)
        t0: float = time.time()
        ni: dict[str | Any, int | str | None | Any] = self.num_input()
        if not ni:
            return False
        digs: int = ni.get("digits") or len(code)
        code = code.zfill(digs)[-digs:]  # left-pad/truncate to width
        positions: list[int] = self._num_positions(code, reverse)
        deadline: float = t0 + timeout
        self._focus()

        # Per-position batch: fire a position's cursor+digit presses
        # together (~100ms each), then verify once. A dropped press
        # (frame hitch shrinking a hold below one input tick) only
        # costs a top-up round for that position — never corrupts
        # later digits. Falls back to the per-step loop if a
        # position won't settle.
        for pos in positions:
            tgt: int = int(code[pos]) if code[pos].isdigit() else 0
            if not self._num_cursor_to(pos, digs, deadline):
                return self._num_set_slow(
                    code, max(1.0, deadline - time.time()),
                    reverse=reverse)
            if not self._num_digit_to(pos, tgt, deadline):
                return self._num_set_slow(
                    code, max(1.0, deadline - time.time()),
                    reverse=reverse)
        return True

    @staticmethod
    def _num_positions(code: str, reverse: bool) -> list[int]:
        """Ordered dial positions num_set should visit. Dials init at
        0, so positions whose target is '0' never need input — the
        visit list is bounded to first/last nonzero and any trailing
        zero-target positions are dropped (they'd only cost a final
        cursor trip in reverse order; forward always ends on
        last_nonzero so the trim is a no-op there)."""
        nz: list[int] = [i for i, ch in enumerate(code)
              if ch.isdigit() and ch != "0"]
        if not nz:
            return []
        if reverse:
            lo, hi = min(nz), max(nz)
            pos: list[int] = ([0] if lo == 0 else []) + \
                list(range(hi, lo - 1 if lo else 0, -1))
        else:
            pos: list[int] = list(range(max(nz) + 1))
        while pos and not (code[pos[-1]].isdigit()
                           and code[pos[-1]] != "0"):
            pos.pop()
        return pos

    @staticmethod
    def _num_tap(key: str, hold: float = 0.05) -> None:
        """One fast repeat?-edge press: 50ms hold + 50ms release —
        each phase spans >=1 input tick at 40fps so the press always
        registers as exactly one step."""
        vtap(key, hold=hold)
        time.sleep(hold)

    def _num_cursor_to(self, pos: int, digs: int, deadline: float, rounds: int = 6) -> bool:
        """Batch-tap the digit cursor to `pos`, verifying index after
        each round of taps. True when index == pos."""
        for _ in range(rounds):
            ni: dict[str | Any, int | str | None | Any] = self.num_input()
            if not ni:
                return False
            idx: int = ni.get("index") or 0
            if idx == pos:
                return True
            rd: int = (pos - idx) % digs
            ld: int = (idx - pos) % digs
            key: str = "right" if rd <= ld else "left"
            for _ in range(min(rd, ld)):
                if time.time() > deadline:
                    return False
                self._num_tap(key)
        return False

    def _num_digit_to(self, pos: int, tgt: int, deadline: float, rounds: int = 6) -> bool:
        """Batch-tap up/down until digit `pos` equals `tgt`,
        verifying seq after each round. True on match."""
        for _ in range(rounds):
            ni: dict[str | Any, int | str | None | Any] = self.num_input()
            if not ni:
                return False
            seq: str = ni.get("seq") or ""
            ch: str = seq[pos] if pos < len(seq) else ""
            cur: int = int(ch) if ch.isdigit() else 0
            if cur == tgt:
                return True
            up: int = (tgt - cur) % 10     # presses of "up"   (+1)
            dn: int = (cur - tgt) % 10     # presses of "down" (-1)
            key: str = "up" if up <= dn else "down"
            for _ in range(min(up, dn)):
                if time.time() > deadline:
                    return False
                self._num_tap(key)
        return False

    def _num_set_slow(self, code: str, timeout: float = 30.0, poll: float = 0.08, reverse: bool = False) -> bool:
        """Per-step verified num_set fallback — taps once, re-reads
        seq after every press. Slower but immune to dropped presses."""
        t0: float = time.time()
        ni: dict[str | Any, int | str | None | Any] = self.num_input()
        if not ni:
            return False
        digs: int = ni.get("digits") or len(code)
        code = code.zfill(digs)[-digs:]
        for pos in self._num_positions(code, reverse):
            # --- move cursor to `pos` (left/right wrap) ---
            while True:
                ni = self.num_input()
                if not ni:
                    return False
                idx: int = ni.get("index") or 0
                if idx == pos:
                    break
                rd: int = (pos - idx) % digs
                ld: int = (idx - pos) % digs
                self.tap("right" if rd <= ld else "left")
                if time.time() - t0 > timeout:
                    return False
                time.sleep(poll)
            # --- set digit at `pos` ---
            while True:
                ni = self.num_input()
                if not ni:
                    return False
                seq: str = ni.get("seq") or ""
                ch: str = seq[pos] if pos < len(seq) else ""
                cur: int = int(ch) if ch.isdigit() else 0
                tgt: int = int(code[pos]) if code[pos].isdigit() else 0
                if cur == tgt:
                    break
                up: int = (tgt - cur) % 10     # presses of "up"
                dn: int = (cur - tgt) % 10     # presses of "down"
                self.tap("up" if up <= dn else "down")
                if time.time() - t0 > timeout:
                    return False
                time.sleep(poll)
        return True

    def save_file(self, st: dict[str | Any, int | str | None | Any] | None = None) -> dict[str | Any, int | list[dict[str, bool | int | float | Any]] | Any]:
        """Scene_File (load/save screen) cursor + slot info, or {}.

        {'index': 0-3, 'slots': [{'exists', 'sec', 'mtime'}]} —
        index is the highlighted slot (up/down wraps 0-3), sec is the
        save's playtime in seconds, mtime the file's mtime epoch.
        Works for both Scene_Load and Scene_Save. TASv10+ build."""
        if st is None:
            st = self._ensure()
        return st.get("file") or {}

    def event_running(self) -> bool:
        """True while the map interpreter is running an event."""
        return bool(self._ensure().get("event"))

    def msgmove(self) -> bool:
        """True if the player may move during the current message."""
        return bool((self._ensure().get("player") or {}).get("msgmove"))

    def can_move(self) -> bool:
        """True unless movement is locked (map interpreter running,
        forced move route, or message window showing). Transient
        mid-step `moving?` is NOT counted — see moving(). None if the
        field is unavailable (old build)."""
        return (self._ensure().get("player") or {}).get("can_move")

    def cmd(self) -> dict[str | Any, int | list[Any] | dict[str | Any, int | bool | list[dict[Any, Any]] | list[Any] | Any] | Any]:
        """Command-window cursor state {'i': index, 'items': [...]} —
        title menu and other Window_Command scenes. {} when absent."""
        return self._ensure().get("cmd") or {}

    def cmd_index(self) -> int | None:
        """Cursor index of the command window, or None.

        Unlike snapshot readers this is meant to be polled — _ensure()
        self-refreshes, so the cursor index is always current."""
        return self.cmd().get("i")

    def item_state(self) -> dict[str | Any, int | bool | list[dict[Any, Any | None]] | list[Any | None] | Any]:
        """Scene_Item menu state, or {} outside the item scene.

        {'iidx': list cursor, 'iact': list window active,
         'imax': entry count, 'tidx': target cursor (-1 = whole party,
         >=0 = actor index), 'tact': target window active,
         'use': id of the item last chosen with C,
         'list': [{id, nm, ty('i'/'w'/'a'), num, ce, sc, ok}],
         'tactors': [{nm, hp, mhp}]}. TASv17+ build."""
        return self._ensure().get("item") or {}

    def item_find(self, item_id: int) -> int | None:
        """Index of `item_id` in the Scene_Item list, or None."""
        for i, e in enumerate(self.item_state().get("list") or []):
            if e.get("id") == item_id:
                return i
        return None

    def item_goto(self, idx: int, timeout: float = 10.0, poll: float = 0.08) -> bool:
        """Move the Scene_Item list cursor to entry `idx`.

        The list is a 2-column grid: left/right step ±1 (column),
        up/down step ±2 (row) with NO wraparound — down is blocked on
        the last row, up on the first. Each tap is verified against the
        live cursor, so a missed press just retries. Returns True when
        the cursor reaches `idx`."""
        deadline: float = time.time() + timeout
        while time.time() < deadline:
            it: dict[str | Any, int | bool | list[dict[Any, Any | None]] | list[Any | None] | Any] = self.item_state()
            cur: int | None = it.get("iidx")
            n: int = it.get("imax") or len(it.get("list") or [])
            if cur == idx:
                return True
            if cur is None or not n or idx is None or not (0 <= idx < n):
                return False
            if cur % 2 != idx % 2:
                # fix the column first (±1 keeps the row); both moves
                # land on idx's parity, prefer right when legal
                if cur < n - 1:
                    self.tap("right")
                elif cur > 0:
                    self.tap("left")
                else:
                    return False
            else:
                rcur, ridx = cur // 2, idx // 2
                if ridx > rcur:
                    self.tap("down")
                elif ridx < rcur:
                    self.tap("up")
                else:
                    return False
            time.sleep(poll)
        return False

    def item_use(self, item_id: int, timeout: float = 15.0) -> bool:
        """Select `item_id` in Scene_Item and press C.

        When the item targets actors (scope >= 3) the target window
        activates; this accepts the scene's preset cursor (-1 = whole
        party for all-scope items, 0 = first actor otherwise) and
        confirms. Returns True once C has been pressed on the item —
        caller should then wait for Scene_Map/dialog as usual."""
        idx: int | None = self.item_find(item_id)
        if idx is None:
            return False
        if not self.item_goto(idx, poll=0.0):
            return False
        self.tap("c")
        # wait for the target window (or the scene to exit on items
        # that run a common event directly)
        deadline: float = time.time() + min(timeout, 5.0)
        while time.time() < deadline:
            it: dict[str | Any, int | bool | list[dict[Any, Any | None]] | list[Any | None] | Any] = self.item_state()
            if not it:
                return True  # scene already left Scene_Item
            if it.get("tact"):
                # preset cursor is correct for a solo party; confirm
                self.tap("c")
                return True
            time.sleep(0.08)
        return True

    def open_item_menu(self, timeout: float = 10.0) -> bool:
        """Open the item list from Scene_Map: X opens Scene_Menu, C
        selects the item command -> Scene_Item. Returns True once
        Scene_Item is reached; False on timeout (spam already logs
        the failure detail)."""
        if not self.spam("x", lambda _: self.scene() == "Scene_Menu",
                         timeout=timeout, what="menu"):
            return False
        return self.spam("c", lambda _: self.scene() == "Scene_Item",
                         timeout=timeout, what="items menu")

    def gold(self) -> int | None:
        """Party gold."""
        return self._ensure().get("gold")

    def steps(self) -> int | None:
        """Step counter."""
        return self._ensure().get("steps")

    def var(self, i: int) -> int | None:
        """Value of game variable `i` (None if out of range)."""
        vs: list[Any] = self._ensure().get("vars") or []
        return vs[i] if i < len(vs) else None

    def set_var(self, i: int, value: int, timeout: float = 1.5) -> bool:
        """Set $game_variables[i] = value at runtime (TASv19+).
        Applies on the next input tick; polls until var(i) reads back
        `value` (or `timeout`) — returns False if the channel/build is
        unavailable or the game overwrote it immediately."""
        if not vset_var(i, value):
            return False
        deadline: float = time.time() + timeout
        while time.time() < deadline:
            if self.var(i) == value:
                return True
            time.sleep(0.025)
        return False

    def set_switch(self, i: int, value: bool | Any = True, timeout: float = 1.5) -> bool:
        """Set $game_switches[i] = bool(value) at runtime (TASv19+).
        Same confirm-on-readback contract as set_var."""
        if not vset_switch(i, value):
            return False
        deadline: float = time.time() + timeout
        while time.time() < deadline:
            if self.switch(i) == bool(value):
                return True
            time.sleep(0.025)
        return False

    def switch(self, i: int | str | Any) -> bool:
        """Value of game switch `i`; accepts int or numeric string."""
        sw: list[Any] = self._ensure().get("switches") or []
        i: int = int(i)
        return bool(sw[i]) if i < len(sw) else False

    def self_switch(self, event_id: int, ch: str) -> bool:
        """True if self-switch `ch` ('A'..'D') is ON for map event
        `event_id` on the current map. Safe/door events flip these on
        success — the only reliable "code accepted" signal on safes
        that don't reset var12. TASv22+ build; False otherwise."""
        ssw: dict[Any, Any] = self._ensure().get("ssw") or {}
        return ch in (ssw.get(event_id) or [])

    @staticmethod
    def switch_by_name(name: str | Any) -> int | None:
        """Switch id whose (translated) name matches, case-insensitive."""
        nl: str = str(name).lower()
        for (kind, i), n in _names().items():
            if kind == "sw" and str(n).lower() == nl:
                return i
        return None

    def switches_on(self) -> list[int | Any]:
        """List of ids of all switches currently ON."""
        sw: list[int | Any] = self._ensure().get("switches") or []
        return [i for i, v in enumerate(sw) if v]

    def vars_set(self) -> dict[int, int | None | bool | Any]:
        """Dict of {id: value} for variables that aren't 0/None/False."""
        vs: list[int | None | bool | Any] = self._ensure().get("vars") or []
        return {i: v for i, v in enumerate(vs) if v not in (None, 0, False)}

    def events(self) -> list[int | str | bool | float | dict[Any, Any] | Any]:
        """Live list of map-event dicts (empty outside a map scene).

        Each entry: id, name, x, y, d, moving, opacity, through,
        erased, run (script currently executing), attack (contact
        damage on), trigger/move_type/move_freq/graphic of the active
        page, and battler {enemy_id, hp, dead} when attached.
        Requires the TASv8+ game build."""
        return list(self._ensure().get("events") or [])

    def timer(self) -> int | None:
        """RPG Maker system timer in seconds (None if not running)."""
        return self._ensure().get("timer")

    # ---------- Ao Oni ----------
    # The oni is a map-event marker (names '青'/'青鬼'/'ao', graphic
    # 'ao*') moved by parallel events via move routes + teleports.
    # Switches: 48 青出現しない, 49 青出現, 89 青鬼ねずみ,
    # 121 青２出現, 153 青３出現, 157/158 再び出現, 160 廃墟2階出現.
    # Vars: 1 青鬼パターン, 5 青ＩＤ, 6 乱数, 7 図書室補正
    # (reused as oni state on some maps), 11 最終遭遇時刻,
    # 15 時間 (sec since last encounter), 27 別館廊下青鬼位置,
    # 33 青２ＩＤ, 42 時間180 (re-appearance threshold), 43 乱数2.
    _ONI_NAMES: tuple[str, ...] = ("青鬼", "青", "ao")
    _ONI_VARS: dict[str, int] = {
        "pattern": 1, "id": 5, "rand": 6, "lib_fix": 7,
        "last_encounter": 11, "elapsed": 15, "annex_pos": 27,
        "id2": 33, "threshold": 42, "rand2": 43
    }
    _ONI_SWITCHES: dict[str, int | tuple[int, int]] = {
        "disabled": 48, "appears": 49, "rat": 89,
        "appears2": 121, "appears3": 153,
        "reappear": (157, 158), "ruins2f": 160
    }

    def oni_events(self, st: dict[Any, Any] | list[Any] | BStr | object | None | Any = None) -> list[dict[Any, Any]]:
        """Map events that look like the Ao Oni: name/graphic match,
        a battler attachment, or contact attack enabled.

        Each returned dict is the raw event entry plus 'dist' —
        Manhattan distance to the player (None if unknown)."""
        s: dict[Any, Any] | list[Any] | BStr | object | None | Any = st if st is not None else self._ensure()
        px, py = self._pos_of(s)
        out: list[dict[Any, Any]] = []
        for ev in s.get("events") or []:
            name: str = str(ev.get("name") or "")
            gfx: str = str(ev.get("graphic") or "")
            hit: bool = (name in self._ONI_NAMES or name.startswith("ao")
                   or gfx.startswith("ao") or ev.get("battler") is not None
                   or ev.get("attack"))
            if not hit:
                continue
            e: dict[Any, Any] = dict(ev)
            if ev.get("x") is not None and ev.get("y") is not None:
                e["pos"] = (ev["x"], ev["y"])
            if ev.get("rx") is not None and ev.get("ry") is not None:
                e["rpos"] = (ev["rx"], ev["ry"])
            if px is not None and py is not None and \
                    ev.get("x") is not None and ev.get("y") is not None:
                e["dist"] = abs(ev["x"] - px) + abs(ev["y"] - py)
            out.append(e)
        return out

    def oni(self, st: dict[Any, Any] | list[Any] | BStr | object | None | Any = None) -> dict[Any, Any] | None:
        """The Ao Oni candidate closest to the player, or None."""
        cands: list[dict[Any, Any]] = self.oni_events(st)
        if not cands:
            return None
        return min(cands, key=lambda e: e.get("dist") or 1 << 30)

    def oni_active(self, st: dict[Any, Any] | list[Any] | BStr | object | None | Any = None) -> bool:
        """True when an Ao Oni candidate is present AND showing a
        sprite (non-empty graphic), has contact attack on, a live
        battler, or is mid-move — i.e. not just an invisible marker."""
        o: dict[Any, Any] | None = self.oni(st)
        if o is None:
            return False
        b: dict[Any, Any] = o.get("battler") or {}
        return bool(o.get("graphic") or o.get("attack") or o.get("moving")
                    or (b and not b.get("dead")))

    def oni_clock(self) -> dict[str, int | float | None | Any]:
        """Oni persistence clock: seconds since the last encounter
        (var15 時間 = playtime - var11), the re-appearance threshold
        (var42 時間180), and the last-encounter playtime (var11)."""
        return {"elapsed": self.oni_var("elapsed"),
                "threshold": self.oni_var("threshold"),
                "last": self.oni_var("last_encounter")}

    def oni_var(self, key: str) -> int | None:
        """Oni-related variable by role name (see _ONI_VARS):
        pattern, id, rand, lib_fix, last_encounter, elapsed,
        annex_pos, id2, threshold, rand2. None if unknown/out of range."""
        i: Any | None = self._ONI_VARS.get(key)
        return self.var(i) if i is not None else None

    def oni_vars(self) -> dict[str, int | None]:
        """{role: value} for every oni-related variable."""
        return {k: self.var(i) for k, i in self._ONI_VARS.items()}

    def oni_switch(self, key: str) -> bool:
        """Oni-related switch by role name (see _ONI_SWITCHES):
        disabled, appears, rat, appears2, appears3, reappear, ruins2f.
        Roles mapping to several ids (reappear = 157|158) are OR-ed."""
        ids: int | tuple[int, int] | tuple[None, ...] | tuple[int] = self._ONI_SWITCHES.get(key)
        if ids is None:
            return False
        if isinstance(ids, int):
            ids = (ids,)
        return any(self.switch(i) for i in ids)

    def oni_switches(self) -> dict[str, bool]:
        """{role: bool} for every oni-related switch."""
        return {k: self.oni_switch(k) for k in self._ONI_SWITCHES}

    def oni_present(self) -> bool:
        """True while switch 49 青出現 is on — the master 'oni is
        spawned' flag (complemented by 48 青出現しない)."""
        return self.oni_switch("appears")

    def oni_reappearing(self) -> bool:
        """True while a 再び出現 switch (157 or 158) is on — the oni
        re-spawns after a map change / timed absence."""
        return self.oni_switch("reappear")

    def oni_pos(self, st: dict[Any, Any] | list[Any] | BStr | object | None | Any = None) -> Pos | None:
        """Oni tile position as Pos(x, y), or None when there is no
        oni candidate on the current map."""
        o: dict[Any, Any] | None = self.oni(st)
        if o is None or o.get("x") is None or o.get("y") is None:
            return None
        return Pos(o["x"], o["y"])

    # noinspection PyTypeHints
    def oni_dodge(self, start: tuple[int, int], target: tuple[int, int],
                  pred: Any = None,
                  timeout: float = 120.0) -> None:
        """Dodge the Ao Oni across a 2x2 tile block from `start` to
        `target`. `target` must be diagonally adjacent to `start`
        (|dx| == |dy| == 1); the block's other two tiles are
        (target.x, start.y) and (start.x, target.y).

        The player is expected on `start` (waits for it first), then
        at every block tile waits for the oni gate — the same rx/ry/d
        heuristic the cell corridor used — and steps one tile. Returns
        once pos() == target AND `pred(state)` holds (immediately when
        `pred` is None); on target with a failing pred the dodge
        continues from there until it holds. Returns early if the
        player leaves the block. Raises TimeoutError on `timeout`.

        The block has 4 tiles and 4 rule pairs — including `target`'s
        own {up, right}-style exits, used only when `pred` keeps the
        dodge alive past the target tile.

        Gate/choose rules are evaluated in a normalized frame where
        `target` is down-left of `start`; the other three diagonal
        orientations are handled by reflecting tile coords, oni
        rx/ry/d, and the chosen direction back and forth. Only the
        canonical (8,6)->(7,7) corridor orientation is verified live.
        """
        sx, sy = start
        tx, ty = target
        if abs(tx - sx) != 1 or abs(ty - sy) != 1:
            raise ValueError(
                f"oni_dodge: target {target} not diagonal to {start}")
        flip_x: bool = tx > sx   # reflect so target ends up left of start
        flip_y: bool = ty < sy   # reflect so target ends up below start

        def nx(x: int) -> int:
            """Tile x in the normalized (target-down-left) frame."""
            return (sx + tx) - x if flip_x else x

        def ny(y: int) -> int:
            """Tile y in the normalized frame."""
            return (sy + ty) - y if flip_y else y

        sn: tuple[int, int] = (nx(sx), ny(sy))  # normalized start (top-right)
        tn: tuple[int, int] = (nx(tx), ny(ty))  # normalized target (bottom-left)
        pn: tuple[int, int] = (tn[0], sn[1])    # intermediate beside target col
        qn: tuple[int, int] = (sn[0], tn[1])    # intermediate beside start row

        # block pixel boundaries in normalized space (rx/ry are tile*128)
        x_left: int = tn[0] * 128    # left edge of the left column
        x_right: int = sn[0] * 128   # left edge of the right column
        y_top: int = sn[1] * 128     # top edge of the top row
        y_bot: int = tn[1] * 128     # top edge of the bottom row

        # reflection axes for oni pixel pos + direction mirroring
        xaxis: int = (sx + tx + 1) * 128
        yaxis: int = (sy + ty + 1) * 128
        dswap_x: dict[int, int] = {4: 6, 6: 4}    # left <-> right
        dswap_y: dict[int, int] = {2: 8, 8: 2}    # down <-> up

        def norm_on_i(od: dict[Any, Any] | None) -> dict[Any, Any] | None:
            """Reflect an oni event's rx/ry/d into the normalized frame."""
            if od is None:
                return None
            n: dict[Any, Any] = dict(od)
            if n.get("rx") is not None:
                n["rx"] = xaxis - n["rx"] if flip_x else n["rx"]
            if n.get("ry") is not None:
                n["ry"] = yaxis - n["ry"] if flip_y else n["ry"]
            d: int | None = n.get("d")
            if d is not None:
                if flip_x:
                    d = dswap_x.get(d, d)
                if flip_y:
                    d = dswap_y.get(d, d)
                n["d"] = d
            return n

        # gate + choose per normalized tile; `o` is a NORMALIZED oni dict
        def _gate_s(od: dict[Any, Any] | None) -> bool:
            return od is not None and \
                (od["rx"] > x_left or od["ry"] < y_bot) and od["d"] > 4

        def _gate_p(od: dict[Any, Any] | None) -> bool:
            return od is not None and \
                (od["rx"] < x_right or od["ry"] < y_bot) and od["d"] % 4 == 0

        def _gate_q(od: dict[Any, Any] | None) -> bool:
            return od is not None and \
                (od["rx"] > x_left or od["ry"] > y_top) and od["d"] % 4 == 2

        def _choose_s(od: dict[Any, Any]) -> str:
            return "down" if od["ry"] < y_bot else "left"

        def _choose_p(od: dict[Any, Any]) -> str:
            return "down" if od["ry"] < y_bot else "right"

        def _choose_q(od: dict[Any, Any]) -> str:
            return "left" if od["rx"] > x_left else "up"

        def _gate_t(od: dict[Any, Any] | None) -> bool:
            # target tile: leave only when the oni is not adjacent —
            # camping here with a failing pred is how the corridor
            # kill happens, so the gate is pure safety, not timing
            return od is not None and (od.get("dist") or 0) >= 2

        def _choose_t(od: dict[Any, Any]) -> str:
            # exits are up->pn / right->qn; prefer the right column
            # (off the oni's approach lane) unless it is threatened
            return "up" if od["rx"] > x_right else "right"

        rules: dict[tuple[int, int], tuple[callable, callable]] = {
            sn: (_gate_s, _choose_s),
            pn: (_gate_p, _choose_p),
            qn: (_gate_q, _choose_q),
            tn: (_gate_t, _choose_t)
        }

        def denorm_dir(d: str) -> str:
            """Map a normalized-frame direction back to actual."""
            if flip_x:
                d = {"left": "right", "right": "left"}.get(d, d)
            if flip_y:
                d = {"up": "down", "down": "up"}.get(d, d)
            return d

        self.wait_pos(sx, sy, timeout=30)
        self._log(f"oni_dodge ({sx},{sy}) -> ({tx},{ty})")
        deadline: float = time.time() + timeout
        while True:
            pos: tuple[int | None, int | None] = self.pos()
            if pos is None or pos[0] is None or pos[1] is None:
                return
            if pos == target and \
                    (pred is None or pred(self._ensure())):
                return
            cur_n: tuple[int, int] = (nx(pos[0]), ny(pos[1]))
            rule: tuple[callable, callable] | None = rules.get(cur_n)
            if rule is None:
                return  # left the block — same as the old `else: break`
            gate, choose = rule
            # gate and choose MUST read oni from the same snapshot `wait`
            # returns — a fresh read can be a full tile ahead (oni moves
            # ~every 8 frames, poll ~0.12s) and picks the wrong exit.
            # A gate timeout is not fatal: re-evaluate pos/pred and
            # keep waiting — the oni's state evolves, the window may
            # open later; the overall deadline still bounds the dodge.
            try:
                st: dict[Any, Any] | list[Any] | BStr | object | None | Any = \
                    self.wait(lambda s: gate(norm_on_i(self.oni(s))),
                              timeout=10, what="oni gate")
            except TimeoutError:
                self._log("oni_dodge: gate wait timed out, retrying")
                if time.time() > deadline:
                    raise
                continue
            o: dict[Any, Any] | None = norm_on_i(self.oni(st))
            if o is None:
                continue
            self.walk(denorm_dir(choose(o)), tiles=1)
            if time.time() > deadline:
                raise TimeoutError(f"oni_dodge ({sx},{sy}) -> ({tx},{ty})")

    # ---------- names ----------
    @staticmethod
    def var_name(i: int) -> str:
        """English (or Japanese fallback) name of variable `i`."""
        return _names().get(("var", i), f"var{i}")

    @staticmethod
    def switch_name(i: int) -> str:
        """English (or Japanese fallback) name of switch `i`."""
        return _names().get(("sw", i), f"sw{i}")

    def map_name(self) -> str:
        """English (or Japanese fallback) name of the current map."""
        return _names().get(("map", self.map_id()), "?")

    # ---------- waits ----------
    # noinspection PyTypeHints,PyBroadException
    def wait(self, pred: callable, timeout: float = 30.0, what: str = "condition", poll: float = 0.12) -> dict[Any, Any] | list[Any] | BStr | object | None | Any:
        """Poll state until pred(state) is true. Returns final state.
        The ok log includes frames elapsed — distinguishes game-side
        processing time (+Nf) from channel lag (~0f)."""
        t0: float = time.time()
        f0: int | None = None
        while time.time() - t0 < timeout:
            try:
                last: dict[Any, Any] | list[Any] | BStr | object | None | Any = self.state()
            except Exception:
                last: None = None
            if last is not None:
                if f0 is None:
                    f0 = last.get("frame")
                if pred(last):
                    df: int = (last.get("frame") or 0) - (f0 or 0)
                    self._log(f"wait {what}: ok "
                              f"({time.time()-t0:.2f}s, +{df}f)")
                    return last
            time.sleep(self._poll_delay(poll))
        self._log(f"wait {what}: TIMEOUT after {timeout}s")
        raise TimeoutError(f"wait {what} timed out")

    def wait_pos(self, x: int, y: int, timeout: float = 30.0) -> dict[Any, Any] | list[Any] | BStr | object | None | Any:
        """Wait until the player stands on tile (x, y)."""
        return self.wait(lambda _: self.pos() == (x, y),
                         timeout, f"pos=({x},{y})")

    def wait_map(self, map_id: int, timeout: float = 60.0) -> dict[Any, Any] | list[Any] | BStr | object | None | Any:
        """Wait until the current map id equals `map_id`."""
        return self.wait(lambda _: self.map_id() == map_id,
                         timeout, f"map={map_id}")

    def wait_scene(self, name: str, timeout: float = 30.0) -> dict[Any, Any] | list[Any] | BStr | object | None | Any:
        """Wait until the scene class name equals `name`."""
        return self.wait(lambda _: self.scene() == name,
                         timeout, f"scene={name}")

    def wait_switch(self, i: int, value: bool = True, timeout: float = 60.0) -> dict[Any, Any] | list[Any] | BStr | object | None | Any:
        """Wait until switch `i` equals `value` (default: ON)."""
        return self.wait(lambda _: self.switch(i) == value,
                         timeout, f"switch[{i}]={value}")

    def wait_var(self, i: int, value: int, timeout: float = 60.0) -> dict[Any, Any] | list[Any] | BStr | object | None | Any:
        """Wait until variable `i` equals `value`."""
        return self.wait(lambda _: self.var(i) == value,
                         timeout, f"var[{i}]={value}")

    def wait_frames(self, n: int, timeout: float = 30.0) -> dict[Any, Any] | list[Any] | BStr | object | None | Any:
        """Wait until at least `n` rendered frames have elapsed."""
        st0: dict[Any, Any] | list[Any] | BStr | object | None | Any = self.state()
        f0: int = st0.get("frame") or 0
        return self.wait(lambda _: (self.frame() or 0) - f0 >= n,
                         timeout, f"{n} frames")

    def wait_moving(self, flag: bool = True, timeout: float = 10.0) -> dict[Any, Any] | list[Any] | BStr | object | None | Any:
        """Wait until the player is (flag=True) or isn't moving."""
        return self.wait(lambda s: bool((s.get("player") or {}).get("moving")) == flag,
                         timeout, f"moving={flag}")

    def wait_dialog_open(self, timeout: float = 30.0) -> dict[Any, Any] | list[Any] | BStr | object | None | Any:
        """Wait until a message window is open or showing text."""
        return self.wait(
            lambda _: bool(((self.dlg() or {}).get("open")) or
                           ((self.dlg() or {}).get("showing"))),
            timeout, "dialog open")

    def wait_dialog_closed(self, timeout: float = 60.0) -> dict[Any, Any] | list[Any] | BStr | object | None | Any:
        """Wait until no message window is open/showing."""
        return self.wait(
            lambda _: not (((self.dlg() or {}).get("open")) or
                           ((self.dlg() or {}).get("showing"))),
            timeout, "dialog closed")

    def wait_text_ready(self, timeout: float = 30.0) -> dict[Any, Any] | list[Any] | BStr | object | None | Any:
        """Wait until text finished typing and the ▼ indicator shows
        (i.e. a `c` press will advance rather than fast-forward)."""
        return self.wait(lambda _: bool((self.dlg() or {}).get("wait")),
                         timeout, "text ready")

    def wait_choice(self, timeout: float = 30.0) -> dict[Any, Any] | list[Any] | BStr | object | None | Any:
        """Wait until the dialog shows a choice menu."""
        return self.wait(lambda _: bool((self.dlg() or {}).get("choice")),
                         timeout, "choice")

    # ---------- actions ----------
    def tap(self, key: str) -> None:
        """Single key tap (virtual press + release) after focusing."""
        self._log(f"tap {key}")
        self._focus()
        vtap(key)
        time.sleep(0.05)

    # noinspection PyTypeHints,PyBroadException
    def tap_until(self, key: str, pred: callable, timeout: float = 8.0, max_retries: int = 3, poll: float = 0.1) -> tuple[str, dict[Any, Any] | list[Any] | BStr | object | None | Any]:
        """Tap `key` ONCE and wait for pred(state) to hold.

        Uses the game-side input log to classify the outcome instead of
        spamming the key:
          'ok'         - pred held
          'no-effect'  - the game registered the press but pred never held
                         (e.g. cursor on the wrong menu item) - do NOT retry
          'unseen'     - the game never saw the press (focus/input path
                         broken) - safe to retry, done automatically
        Returns (status, last_state).
        """
        kid: str = engine_key(key)
        last: dict[Any, Any] | list[Any] | BStr | object | None | Any = None
        for attempt in range(1, max_retries + 1):
            st0: dict[Any, Any] | list[Any] | BStr | object | None | Any = self.state()
            in0: int = st0.get("in") or 0
            last = st0
            self._log(f"tap {key}#{attempt}")
            self._focus()
            vtap(key)
            t0: float = time.time()
            seen: int | None = None
            ok: bool = False
            while time.time() - t0 < timeout:
                try:
                    st: dict[Any, Any] | list[Any] | BStr | object | None | Any = self.state()
                except Exception:
                    st: None = None
                if st is not None:
                    last = st
                    tr: int | Any | None = (st.get("trig") or {}).get(kid)
                    if tr is not None and tr > in0:
                        seen = tr
                    if pred(st):
                        ok = True
                        break
                time.sleep(self._poll_delay(poll))
            if ok:
                self._log(f"tap {key}: ok (press seen@in{seen})")
                return "ok", last
            status: str = "no-effect" if seen is not None else "unseen"
            self._log(f"tap {key}: {status} after {timeout}s")
            if status == "no-effect":
                return status, last
        return "unseen", last

    def press(self, key: str, timeout: float = 3.0, min_hold: float = 0.15) -> tuple[dict[Any, Any] | list[Any] | BStr | object | Any, bool]:
        """Hold key until ANY state change (scene/map/pos/vars/switches)."""
        st0: dict[Any, Any] | list[Any] | BStr | object | None | Any = self.state()
        snap0: tuple = self._snap(st0)

        def changed(ist: dict[Any, Any] | list[Any] | BStr | object | None | Any) -> bool:
            """True when any watched field differs from the snapshot."""
            return self._snap(ist) != snap0

        self._log(f"press {key} until change")
        st, ok = press_until(key, changed, timeout=timeout, min_hold=min_hold)
        self._log(f"press {key}: {'changed' if ok else 'no-change/timeout'}")
        return st, ok

    # noinspection PyTypeHints,PyBroadException
    def _hold_dir(self, direction: str) -> callable:
        """Focus game + key_down(direction); returns a release() callable."""
        g: Game | None = None
        try:
            g = Game()
            # focus_window sleeps 50ms — skip it when already foreground
            # (it was adding a stall to every walk)
            if user32.GetForegroundWindow() != g.hwnd:
                focus_window(g.hwnd)
        except Exception:
            pass
        # virtual dir4 when the channel is up, OS key as fallback
        d4: Any | None = self._VDIR4.get(str(direction).lower())
        use_v: bool = d4 is not None and vdir4(d4)
        if not use_v:
            key_down(direction)
        released: list[bool] = [False]
        rel_lock: threading.Lock = threading.Lock()

        def release() -> None:
            """Release the held direction and close the Game handle."""
            with rel_lock:
                if released[0]:
                    return
                released[0] = True
            if use_v:
                vdir4(0)
            else:
                key_up(direction)
            if g is not None:
                g.close()
        return release

    _DIRS: dict[str, tuple[int, int]] = {"up": (0, -1), "down": (0, 1),
             "left": (-1, 0), "right": (1, 0)}
    # dir4 ints match RMXP facing values: 2=down 4=left 6=right 8=up
    _VDIR4: dict[str, int] = {"up": 8, "down": 2, "left": 4, "right": 6}

    # noinspection PyBroadException,PyTypeHints
    def walk(self, direction: str | Any, tiles: int = 1, bump_timeout: float = 0.9,
             poll: float = 0.05, lock_timeout: float = 2.0) -> int:
        """Hold `direction` until the player reaches the tile
        `tiles` steps away from the starting position.

        Target = start pos + direction*tiles, so movement is verified
        against an absolute coordinate rather than a transition count
        (immune to extra position changes from events/interactions).
        Stops early when the player is blocked (`bump_timeout` without
        a position change), the map/scene changes, or the state channel
        stalls. The key stays held across tiles — no release/re-press
        stutter. Returns tiles actually moved.
        """
        d: str = str(direction).lower()
        if d not in self._DIRS:
            raise ValueError(f"walk: bad direction {direction!r}")
        dx, dy = self._DIRS[d]

        # state() returns None while the shm channel is stale — retry
        # briefly instead of crashing on st0.get below
        st0: dict[Any, Any] | list[Any] | BStr | object | None | Any = None
        for _ in range(50):
            st0 = self.state()
            if st0 is not None:
                break
            time.sleep(0.1)
        if st0 is None:
            raise RuntimeError("walk: state channel unavailable")
        x0, y0 = self._pos_of(st0)
        map0, scene0 = st0.get("map_id"), st0.get("scene")
        if x0 is None or y0 is None:
            raise RuntimeError("walk: no player position in state")

        # settle only when movement is locked (dialog/cutscene/
        # interpreter). Post-transfer drift is handled game-side by
        # the TASv12 input mask, and tile pos commits at move start,
        # so a mid-animation baseline is already correct — no settle
        # needed on normal walks.
        pl: dict[Any, Any] = st0.get("player") or {}
        if pl.get("can_move") is False:
            t_settle: float = time.time()
            last_sig: tuple | None = None
            while time.time() - t_settle < 2.0:
                try:
                    st: dict[Any, Any] | list[Any] | BStr | object | None | Any = self.state()
                except Exception:
                    st: None = None
                if st is not None:
                    pl = st.get("player") or {}
                    sig: tuple[tuple[int | None, int | None], bool | None, bool | None, int | None, int | None, int | None] = (self._pos_of(st), pl.get("can_move"),
                           pl.get("moving"), pl.get("rx"), pl.get("ry"),
                           pl.get("d"))
                    if sig != last_sig:
                        self._log(f"settle: pos={sig[0]} "
                                  f"can_move={sig[1]} moving={sig[2]} "
                                  f"rx={sig[3]} ry={sig[4]} d={sig[5]}")
                        last_sig = sig
                    if sig[1] is not False and not sig[2]:
                        break
                time.sleep(0.05)
            settle_t: float = time.time() - t_settle
            st0 = self.state()
            x0, y0 = self._pos_of(st0)
            map0, scene0 = st0.get("map_id"), st0.get("scene")
            if x0 is None or y0 is None:
                raise RuntimeError("walk: no player position in state")
        else:
            settle_t: float = 0.0
        target: tuple[int | None, int | None] = (x0 + dx * tiles, y0 + dy * tiles)

        self._log(f"walk {direction} x{tiles}: ({x0},{y0}) -> {target}"
                  + (f" [settle {settle_t:.2f}s]" if settle_t > 0.05 else ""))
        release: callable = self._hold_dir(direction)
        stop_wd: threading.Event = threading.Event()
        wd: threading.Thread = threading.Thread(
            target=self._map_watchdog,
            args=(map0, scene0, release, stop_wd, direction),
            daemon=True)
        wd.start()
        last: tuple | tuple[object, object] = (x0, y0)
        moved: int = 0
        t_last: float = time.time()
        t_state: float = time.time()
        deadline: float = time.time() + tiles * 2.5 + 5.0
        reached: bool = False
        try:
            while time.time() < deadline:
                try:
                    st: dict[Any, Any] | list[Any] | BStr | object | None | Any = self.state()
                except Exception:
                    st: None = None
                if st is not None:
                    t_state = time.time()
                    self._last = st
                    if st.get("map_id") != map0 or st.get("scene") != scene0:
                        self._log(f"walk: map/scene changed "
                                  f"({map0}/{scene0} -> "
                                  f"{st.get('map_id')}/{st.get('scene')}), "
                                  f"aborting at {self._pos_of(st)}")
                        break
                    pl = st.get("player") or {}
                    if pl.get("can_move") is False:
                        # movement locked (event/dialog/cutscene). Don't
                        # abort on the first locked frame: the previous
                        # walk's early return can expose a lock that
                        # starts just after this walk began (e.g. a
                        # touch/spawn event on the arrival tile), and
                        # the held key bridges it — movement resumes on
                        # the first usable frame after the lock clears.
                        # Only abort if control never comes back.
                        t_lock: float = time.time()
                        recovered: bool = False
                        while time.time() - t_lock < lock_timeout:
                            time.sleep(self._poll_delay(poll))
                            try:
                                st: dict[Any, Any] | list[Any] | BStr | object | Any = self.state()
                            except Exception:
                                continue
                            if st is None:
                                continue
                            if st.get("map_id") != map0 \
                                    or st.get("scene") != scene0:
                                break
                            pl = st.get("player") or {}
                            # position is frozen while can_move is
                            # False, so reaching the target inside the
                            # lock is final — release now or the held
                            # key fires one extra step on the first
                            # usable frame after the lock clears
                            # (walk right 3 stopping at tile 4).
                            p: tuple[int | None, int | None] = self._pos_of(st)
                            if d in ("left", "right"):
                                prog: int | None = ((p[0] - x0) * dx
                                        if p[0] is not None else None)
                            else:
                                prog: int | None = ((p[1] - y0) * dy
                                        if p[1] is not None else None)
                            if prog is not None and prog >= tiles:
                                last: tuple = p
                                reached = True
                                break
                            if pl.get("can_move") is not False:
                                recovered = True
                                break
                            # a message window means the lock needs
                            # input — it can't recover on its own, so
                            # don't sit out the rest of lock_timeout
                            # (bump-into-NPC triggers land here: the
                            # dialog is already open when we return)
                            dlg: dict[Any, Any] = st.get("dlg") or {}
                            if dlg.get("open") or dlg.get("showing"):
                                break
                        if reached:
                            break
                        if not recovered:
                            self._log("walk: movement locked, aborting "
                                      f"at {self._pos_of(st)}")
                            break
                        # resume the outer loop on fresh state; reset
                        # the bump timer so the lock isn't counted as
                        # being stuck against a wall
                        t_last = time.time()
                        continue
                    p: tuple[int | None, int | None] = self._pos_of(st)
                    # reached OR passed the target along the walk axis:
                    # state reads can stall through an event and miss
                    # intermediate tiles, so p can jump over `target`
                    # between polls — an exact p == target check would
                    # then never fire and the held key walks on past
                    # the destination until the deadline.
                    if d in ("left", "right"):
                        prog: int | None = ((p[0] - x0) * dx
                                if p[0] is not None else None)
                    else:
                        prog: int | None = ((p[1] - y0) * dy
                                if p[1] is not None else None)
                    if prog is not None and prog >= tiles:
                        last = p
                        reached = True
                        break
                    if p != last:
                        self._log(f"walk {direction}: {last} -> {p}")
                        # count progress along the walk axis only
                        if d in ("left", "right"):
                            moved += abs((p[0] or 0) - (last[0] or 0))
                        else:
                            moved += abs((p[1] or 0) - (last[1] or 0))
                        last = p
                        t_last = time.time()
                    elif time.time() - t_last > bump_timeout:
                        break
                elif time.time() - t_state > 3.0:
                    break  # state channel stalled; don't walk blind
                time.sleep(self._poll_delay(poll))
        finally:
            stop_wd.set()
            release()
        # tile pos commits at move START: when `reached`, the final
        # step's ~8-frame animation is still running but can no longer
        # be blocked — return immediately so the next walk's held
        # direction is already down when the tail ends and its first
        # step fires on the first usable frame (zero-lag chaining for
        # tight dodges). Non-reached exits keep the settle wait: a
        # bumped/aborted walk leaves the caller expecting a stopped
        # player. Works for tiles=1 too — the in-flight step can't
        # satisfy p == target (different axis or one tile short), so
        # the held key simply bridges the tail until a fresh step
        # commits the target pos.
        if not reached:
            self.wait_moving(False, timeout=1.0)
        self._log(f"walk {direction}: moved {moved+1}, "
                  f"{'reached' if reached else 'stopped at ' + str(last)}")
        self._verify_walk_end(direction, map0, scene0, last)
        return moved

    # noinspection PyBroadException,PyTypeHints
    def _map_watchdog(self, map0: int, scene0: str, release: callable, stop: threading.Event, direction: str) -> None:
        """Release a held direction the instant a transfer starts.

        The main walk loop polls at ~30ms; a map transfer can complete
        and the new map start sampling input while the key is still
        down, costing an extra step in the next room. Polls shared
        memory at 5ms and releases on $game_temp.player_transferring
        (set before the swap, giving maximum lead time) or on the
        map/scene change itself. Re-sends key-up briefly afterward:
        an injected key-up can sit in the input queue across a heavy
        map load and the new map may sample the stale 'pressed' state.
        No-op on the file protocol (shared_state returns None)."""
        while not stop.is_set():
            st: dict[Any, Any] | list[Any] | BStr | object | None | Any = shared_state()
            if st is not None and (st.get("transferring")
                                   or st.get("map_id") != map0
                                   or st.get("scene") != scene0):
                self._log("watchdog: transfer/map change, key released")
                release()
                for _ in range(15):
                    if stop.is_set():
                        break
                    time.sleep(0.02)
                    try:
                        key_up(direction)
                    except Exception:
                        pass
                return
            time.sleep(0.005)

    def _verify_walk_end(self, direction: str, map0: int, scene0: str, last: tuple) -> None:
        """Background check ~0.15s after release: an in-flight step can
        carry the player past the target before key-up lands. Runs in
        a thread so the failsafe doesn't stall the next walk; logs
        only when the settled position differs from what the loop saw.
        """

        # noinspection PyBroadException
        def check() -> None:
            """Log if the settled position differs from the loop's
            last seen position (in-flight step overshoot check)."""
            try:
                time.sleep(0.15)
                st_end: dict[Any, Any] | list[Any] | BStr | object | None | Any = self.state()
                if st_end is None or st_end.get("map_id") != map0 \
                        or st_end.get("scene") != scene0:
                    return
                end: tuple[int | None, int | None] = self._pos_of(st_end)
                if end != last:
                    self._log(f"walk {direction}: settled at {end} "
                              f"(loop saw {last})")
            except Exception:
                pass
        threading.Thread(target=check, daemon=True).start()

    # noinspection PyTypeHints,PyBroadException
    def bump(self, direction: str, timeout: float = 15.0, bump_timeout: float = 0.9, poll: float = 0.05) -> int:
        """Hold `direction` until the player is blocked — i.e. walk into
        the obstacle/NPC and stop pressed against it. Returns tiles moved.
        """
        self._log(f"bump {direction}")
        release: callable = self._hold_dir(direction)
        moved: int = 0
        last: tuple | None = None
        t_last: float = time.time()
        t_state: float = time.time()
        deadline: float = time.time() + timeout
        try:
            while time.time() < deadline:
                try:
                    st: dict[Any, Any] | list[Any] | BStr | object | None | Any = self.state()
                except Exception:
                    st: None = None
                if st is not None:
                    t_state = time.time()
                    self._last = st
                    p: tuple[int | None, int | None] = self._pos_of(st)
                    if p != last:
                        if last is not None:
                            moved += 1
                        last = p
                        t_last = time.time()
                    elif time.time() - t_last > bump_timeout:
                        break
                elif time.time() - t_state > 3.0:
                    break  # state channel stalled; don't walk blind
                time.sleep(self._poll_delay(poll))
        finally:
            release()
        self._log(f"bump {direction}: moved {moved} then blocked")
        return moved

    # noinspection PyTypeHints
    def turn(self, direction: str | Any, timeout: float = 2.0, poll: float = 0.08) -> bool:
        """Turn to face `direction` (or step once if the way is clear).

        Holds the direction until player.d matches instead of tapping:
        Input.dir4 is ignored while moving?, so a tap landing inside the
        previous walk's animation tail is eaten and only registers after
        a retry — holding bridges the tail so facing commits on the
        first usable frame (deterministic ~tail-remaining, not 0.4s
        poll cycles). move_xxx sets @direction before the passable?
        check, so d flips on turn-in-place AND on step-start alike;
        releasing on the first d-match caps displacement at one step,
        same as a successful tap. Returns True once player.d matches,
        False on timeout.
        """
        dname: str = str(direction).lower()
        want: int | None = self._VDIR4.get(dname)
        if want is None:
            raise ValueError(f"turn: bad direction {direction!r}")
        if self.direction() == want:
            self._log(f"turn {dname}: already facing")
            return True
        self._log(f"turn {dname}")
        release: callable = self._hold_dir(dname)
        deadline: float = time.time() + timeout
        ok: bool = False
        try:
            while time.time() < deadline:
                if self.direction() == want:
                    ok = True
                    break
                time.sleep(self._poll_delay(poll))
        finally:
            release()
        self._log(f"turn {dname}: {'ok' if ok else 'timeout'}")
        return ok

    # noinspection PyBroadException
    def hold(self, key: str, seconds: float) -> None:
        """Hold a key for a fixed duration (e.g. q to fast-skip)."""
        self._log(f"hold {key} {seconds}s")
        self._focus()
        key_down(key)
        try:
            time.sleep(seconds)
        except Exception:
            pass
        finally:
            key_up(key)

    # noinspection PyTypeHints,PyBroadException
    def spam(self, key: str, pred: callable, interval: float = 0.0, timeout: float = 60.0,
             max_taps: int | None = None, what: str = "condition", diag_every: int = 50) -> bool:
        """Tap `key` every `interval` seconds until pred(state) holds.

        Blind-repeat primitive for "press c until X happens" loops
        (dialog advances, object interactions). Returns True on success,
        False on timeout/max_taps — CHECK THE RETURN VALUE; callers that
        ignore it will continue as if the interaction succeeded.

        Every `diag_every` taps a compact status line is logged (pos,
        dialog, event, can_move) so a non-triggering spam is diagnosable.
        """
        t0: float = time.time()
        n: int = 0
        fails: int = 0
        gated_since: float | None = None
        while time.time() - t0 < timeout:
            if max_taps is not None and n >= max_taps:
                break
            try:
                # 0.5s: shared-memory path returns instantly anyway, but
                # the file-protocol fallback needs ~2 input ticks (~50ms+)
                # — a too-small timeout makes spam tap BLIND (pred never
                # evaluated) whenever the shm channel hiccups.
                st: dict[Any, Any] | list[Any] | BStr | object | None | Any = self.state()
                fails = 0
            except Exception:
                st: None = None
                fails += 1
                if fails >= 10:
                    self._log(f"spam {key} ({what}): state channel dead "
                              f"({fails} failures) — aborting after {n} taps")
                    return False
            if st is not None and pred(st):
                self._log(f"spam {key} ({what}): ok after {n} taps")
                return True
            # don't fire taps while the player is mid-step — the engine
            # ignores check_event_trigger until moving clears, so those
            # presses are pure waste (and can skip dialog text later).
            if st is not None and (st.get("player") or {}).get("moving"):
                time.sleep(0.02)
                continue
            # same for a busy interpreter: presses during event scripts
            # (approach cutscenes, object movement) are eaten. Still tap
            # when a window is actually waiting for input (wait/choice/
            # number), and heartbeat every ~0.5s of continuous gating in
            # case a wait state isn't reflected in the dlg flags.
            if st is not None and st.get("event"):
                d: dict[Any, Any] = st.get("dlg") or {}
                if not (d.get("wait") or d.get("choice") or d.get("num")):
                    now: float = time.time()
                    if gated_since is None:
                        gated_since = now
                    elif now - gated_since < 0.5:
                        time.sleep(0.02)
                        continue
                    else:
                        gated_since = now  # heartbeat tap; restart window
                else:
                    gated_since = None
            else:
                gated_since = None
            if st is not None and diag_every and n and n % diag_every == 0:
                p: dict[Any, Any] = st.get("player") or {}
                d: dict[Any, Any] = st.get("dlg") or {}
                self._log(
                    f"spam {key} #{n}: pos=({p.get('x')},{p.get('y')}) "
                    f"dir={p.get('d')} can_move={p.get('can_move')} "
                    f"dlg={'open' if (d.get('open') or d.get('showing')) else '-'} "
                    f"ev={self.event_running()}")
            self._focus()
            vtap(key)
            n += 1
            # Virtual trigger? edges need the key UP for >=1 input_tick
            # (~25ms @40fps) or vprev never resets and consecutive taps
            # collapse into one held key — trigger? fires only on the
            # taps that happen to straddle a frame boundary. Enforce a
            # minimum release gap regardless of `interval`.
            time.sleep(max(interval, 0.04))
        self._log(f"spam {key} ({what}): "
                  f"{'max_taps' if max_taps and n >= max_taps else 'TIMEOUT'} "
                  f"after {n} taps ({time.time()-t0:.1f}s)")
        return False

    # noinspection PyBroadException,PyTypeHints
    def hold_until(self, key: str, pred: callable, timeout: float = 30.0,
                   what: str = "condition", poll: float = 0.25) -> dict[Any, Any] | list[Any] | BStr | object | None | Any:
        """Hold `key` until pred(state) holds or timeout; always releases.

        Unlike hold(), the duration is decided by the wait predicate —
        e.g. hold q until a scene/map change. Focuses the game window
        first so the held key actually reaches it.
        """
        g: Game | None = None
        try:
            g = Game()
            focus_window(g.hwnd)
        except Exception:
            pass
        self._log(f"hold {key} until {what}")
        use_v: bool = vpress(key)
        if not use_v:
            key_down(key)
        try:
            return self.wait(pred, timeout=timeout, what=what, poll=poll)
        except Exception:
            pass
        finally:
            if use_v:
                vrelease(key)
            else:
                key_up(key)
            if g is not None:
                g.close()

    def skip_dialog(self, timeout: float = 60.0, key: str = "q") -> dict[Any, Any] | list[Any] | BStr | object | None | Any:
        """Hold the skip key until the dialog/message window closes.

        `q` maps to engine L = XRXS9 high-speed skip: fast-forwards
        typing AND confirms waiting pages. During a CHOICE it confirms
        the currently selected option (default index 0) — i.e. it
        auto-picks the first choice. No-op if no dialog is open.
        """
        if not self.in_dialog():
            self._log("skip_dialog: no dialog open")
            return self._ensure()
        return self.hold_until(
            key, lambda _: not self.in_dialog(),
            timeout=timeout, what="dialog closed")

    # ---------- scripting helpers ----------
    def seq(self, *actions: tuple[Any, str | object | Any]) -> None:
        """Run a sequence of callables/strings. Strings are treated as
        'walk <dir>' if in dirs else 'tap <key>'."""
        for a in actions:
            if callable(a):
                a(self)
            elif isinstance(a, str):
                parts: list[str] = a.split()
                if parts[0] == "walk" and len(parts) > 1:
                    self.walk(parts[1], int(parts[2]) if len(parts) > 2 else 1)
                elif parts[0] == "wait_frames" and len(parts) > 1:
                    self.wait_frames(int(parts[1]))
                elif parts[0] == "press" and len(parts) > 1:
                    self.press(parts[1])
                elif parts[0] == "tap" and len(parts) > 1:
                    self.tap(parts[1])
                else:
                    self.tap(a)
            else:
                raise ValueError(f"bad seq item: {a!r}")

    # ---------- internals ----------
    @staticmethod
    def _dlg_open(s: dict[Any, Any] | list[Any] | BStr | object | None | Any) -> bool:
        """True if state `s` shows an open or showing message window."""
        d: dict[Any, Any] = (s or {}).get("dlg") or {}
        return bool(d.get("open") or d.get("showing"))

    @staticmethod
    def _pos_of(s: dict[Any, Any] | list[Any] | BStr | object | None | Any) -> tuple[int | None, int | None]:
        """Player tile position (x, y) from a raw state dict."""
        p: dict[Any, Any] = (s or {}).get("player") or {}
        return p.get("x"), p.get("y")

    @staticmethod
    def _sw_of(s: dict[Any, Any] | list[Any] | BStr | object | None | Any, i: int) -> bool:
        """Switch `i` value from a raw state dict (False if absent)."""
        sw: list[int | None] = (s or {}).get("switches") or []
        return bool(sw[i]) if i < len(sw) else False

    @staticmethod
    def _var_of(s: dict[Any, Any] | list[Any] | BStr | object | None | Any, i: int) -> int | None:
        """Variable `i` value from a raw state dict (None if absent)."""
        vs: list[int | None] = (s or {}).get("vars") or []
        return vs[i] if i < len(vs) else None

    @staticmethod
    def _snap(st: dict[Any, Any] | list[Any] | BStr | object | None | Any) -> tuple[str | None, int | None, int | None, int | None, list[int | None] | None, list[int | Any | None] | None, int | None, int | None]:
        """Compact state signature for change detection.
        :rtype: tuple[str | None, int | None, int | None, int | None, list[int | None] | None, list[int | Any | None] | None, int | None, int | None]
        """
        p: dict[Any, Any] = (st or {}).get("player") or {}
        return (st.get("scene"), st.get("map_id"), p.get("x"), p.get("y"),
                st.get("vars"), st.get("switches"),
                st.get("gold"), st.get("steps"))


# convenience module-level functions
_default: TAS | None = None


# noinspection PyBroadException
def ensure_game(timeout: int = 120,
                priority: int = PRIORITY_HIGH) -> Game:
    """Find the Game.exe window, launching it if necessary, then boost
    it to `priority` (default high). Priority changes need this
    process elevated when the game is — entry scripts self-elevate.

    Returns a Game handle (call .close() when done)."""
    g: Game | None = None
    try:
        g = Game()
        focus_window(g.hwnd)
    except Exception:
        pass
    if g is None:
        if not is_admin():
            print("[ensure_game] WARN not elevated — Game.exe will "
                  "launch without admin/high-priority", flush=True)
        subprocess.Popen([GAME_EXE], cwd=GAME_DIR)
        deadline: float = time.time() + timeout
        while time.time() < deadline:
            time.sleep(1)
            try:
                g = Game()
                focus_window(g.hwnd)
                break
            except Exception:
                pass
        else:
            raise RuntimeError("game did not start")
    if priority:
        ok: bool = set_priority(g.pid, priority)
        print(f"[ensure_game] Game.exe priority -> "
              f"{PRIORITY_NAMES.get(priority, priority)}"
              + ("" if ok else " (failed: needs admin)"), flush=True)
    return g


def tas() -> TAS:
    """Return the shared default TAS instance (created on first call)."""
    global _default
    if _default is None:
        _default = TAS()
    return _default
