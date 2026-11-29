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
import time

from tas import (get_state, shared_state, press_until, tap_key, key_down,
                 key_up, engine_key, GAME_DIR)
from instrument import Game, focus_window
from marshal_load import load_file, BStr

HERE = os.path.dirname(os.path.abspath(__file__))
GAME_EXE = os.path.join(GAME_DIR, "Game.exe")
_NAMES = None


def _bstr_text(v):
    return v.text() if isinstance(v, BStr) else str(v)


def _names():
    """id -> English name for vars/switches/maps (System.rxdata + translations.json)."""
    global _NAMES
    if _NAMES is not None:
        return _NAMES
    trans = {}
    try:
        with open(os.path.join(HERE, "translations.json"), encoding="utf-8") as f:
            trans = json.load(f)
    except Exception:
        pass
    out = {}
    try:
        sys_obj = load_file(os.path.join(HERE, "extracted", "Data", "System.rxdata"))
        for kind, ivar in (("var", "@variables"), ("sw", "@switches")):
            for i, v in enumerate(sys_obj.get(ivar) or []):
                if v is not None:
                    jp = _bstr_text(v)
                    out[(kind, i)] = trans.get(jp, jp)
        mi = load_file(os.path.join(HERE, "extracted", "Data", "MapInfos.rxdata"))
        for mid, m in mi.items():
            if m is not None:
                jp = _bstr_text(m.get("@name"))
                out[("map", mid)] = trans.get(jp, jp)
    except Exception:
        pass
    _NAMES = out
    return out


class TAS:
    def __init__(self, verbose=True):
        self.verbose = verbose
        self._last = {}
        self._game = None
        self._log("TAS ready")

    # ---------- logging ----------
    def _log(self, msg):
        if self.verbose:
            try:
                st = self._last or {}
                print(f"[f{st.get('frame', '?')}] {msg}", flush=True)
            except Exception:
                print(msg, flush=True)

    # ---------- state ----------
    def _focus(self):
        """Best-effort focus of the game window (game pauses when
        unfocused, which stalls the state channel)."""
        try:
            if self._game is None:
                self._game = Game()
            focus_window(self._game.hwnd)
        except Exception:
            try:
                if self._game is not None:
                    self._game.close()
            except Exception:
                pass
            self._game = None

    def state(self, timeout=2.0):
        st = shared_state()
        if st is not None:
            self._last = st
            self._shm_ok = True
            return st
        self._shm_ok = False
        try:
            st = get_state(timeout=timeout)
        except Exception:
            # likely unfocused/paused — refocus and retry once
            self._focus()
            st = get_state(timeout=timeout)
        self._last = st
        return st

    def _poll_delay(self, poll):
        """Shared-memory reads are ~free, so poll tighter when live;
        fall back to the caller's interval on the file protocol."""
        return min(poll, 0.03) if getattr(self, "_shm_ok", False) else poll

    def _ensure(self):
        if not self._last:
            try:
                self.state()
            except Exception:
                pass
        return self._last or {}

    @property
    def _p(self):
        return self._ensure().get("player") or {}

    def pos(self):
        return self._p.get("x"), self._p.get("y")

    def scene(self):
        return self._ensure().get("scene")

    def map_id(self):
        return self._ensure().get("map_id")

    def direction(self):
        return self._p.get("d")

    def moving(self):
        return self._p.get("moving")

    def frame(self):
        return self._ensure().get("frame")

    def fps(self):
        return self._ensure().get("fps")

    def input_n(self):
        """Input-tick counter; use as baseline for trig() comparisons."""
        return self._ensure().get("in") or 0

    def down(self):
        """Engine symbols currently held (e.g. ['C', 'UP'])."""
        return list(self._ensure().get("down") or [])

    def trig(self, key):
        """Input-tick stamp of `key`'s last trigger, or None."""
        return (self._ensure().get("trig") or {}).get(engine_key(key))

    def dlg(self):
        """Dialog/message-window state dict ({} when unavailable).

        Fields: open (window showing), showing (message active),
        wait (pause/▼ indicator = ready for input), text, choice,
        cancel, idx (choice cursor), mid (mid-stop marker), num
        (number input), skip (L-skip allowed).
        """
        return self._ensure().get("dlg") or {}

    def in_dialog(self):
        d = self.dlg()
        return bool(d.get("open") or d.get("showing"))

    def event_running(self):
        """True while the map interpreter is running an event."""
        return bool(self._ensure().get("event"))

    def msgmove(self):
        """True if the player may move during the current message."""
        return bool((self._ensure().get("player") or {}).get("msgmove"))

    def cmd(self):
        """Command-window cursor state {'i': index, 'items': [...]} —
        title menu and other Window_Command scenes. {} when absent."""
        return self._ensure().get("cmd") or {}

    def cmd_index(self):
        return self.cmd().get("i")

    def gold(self):
        return self._ensure().get("gold")

    def steps(self):
        return self._ensure().get("steps")

    def var(self, i):
        vs = self._ensure().get("vars") or []
        return vs[i] if i < len(vs) else None

    def switch(self, i):
        sw = self._ensure().get("switches") or []
        i = int(i)
        return bool(sw[i]) if i < len(sw) else False

    def switch_by_name(self, name):
        """Switch id whose (translated) name matches, case-insensitive."""
        nl = str(name).lower()
        for (kind, i), n in _names().items():
            if kind == "sw" and str(n).lower() == nl:
                return i
        return None

    def switches_on(self):
        sw = self._ensure().get("switches") or []
        return [i for i, v in enumerate(sw) if v]

    def vars_set(self):
        vs = self._ensure().get("vars") or []
        return {i: v for i, v in enumerate(vs) if v not in (None, 0, False)}

    # ---------- names ----------
    def var_name(self, i):
        return _names().get(("var", i), f"var{i}")

    def switch_name(self, i):
        return _names().get(("sw", i), f"sw{i}")

    def map_name(self):
        return _names().get(("map", self.map_id()), "?")

    # ---------- waits ----------
    def wait(self, pred, timeout=30.0, what="condition", poll=0.12):
        """Poll state until pred(state) is true. Returns final state."""
        t0 = time.time()
        last = None
        while time.time() - t0 < timeout:
            try:
                last = self.state(timeout=1.5)
            except Exception:
                last = None
            if last is not None and pred(last):
                self._log(f"wait {what}: ok ({time.time()-t0:.2f}s)")
                return last
            time.sleep(self._poll_delay(poll))
        self._log(f"wait {what}: TIMEOUT after {timeout}s")
        raise TimeoutError(f"wait {what} timed out")

    def wait_pos(self, x, y, timeout=30.0):
        return self.wait(lambda s: self._pos_of(s) == (x, y),
                         timeout, f"pos=({x},{y})")

    def wait_map(self, map_id, timeout=60.0):
        return self.wait(lambda s: s.get("map_id") == map_id,
                         timeout, f"map={map_id}")

    def wait_scene(self, name, timeout=30.0):
        return self.wait(lambda s: s.get("scene") == name,
                         timeout, f"scene={name}")

    def wait_switch(self, i, value=True, timeout=60.0):
        return self.wait(lambda s: self._sw_of(s, i) == value,
                         timeout, f"switch[{i}]={value}")

    def wait_var(self, i, value, timeout=60.0):
        return self.wait(lambda s: self._var_of(s, i) == value,
                         timeout, f"var[{i}]={value}")

    def wait_frames(self, n, timeout=30.0):
        st0 = self.state()
        f0 = st0.get("frame") or 0
        return self.wait(lambda s: (s.get("frame") or 0) - f0 >= n,
                         timeout, f"{n} frames")

    def wait_moving(self, flag=True, timeout=10.0):
        return self.wait(lambda s: bool((s.get("player") or {}).get("moving")) == flag,
                         timeout, f"moving={flag}")

    def wait_dialog_open(self, timeout=30.0):
        return self.wait(
            lambda s: bool(((s.get("dlg") or {}).get("open")) or
                           ((s.get("dlg") or {}).get("showing"))),
            timeout, "dialog open")

    def wait_dialog_closed(self, timeout=60.0):
        return self.wait(
            lambda s: not (((s.get("dlg") or {}).get("open")) or
                           ((s.get("dlg") or {}).get("showing"))),
            timeout, "dialog closed")

    def wait_text_ready(self, timeout=30.0):
        """Wait until text finished typing and the ▼ indicator shows
        (i.e. a `c` press will advance rather than fast-forward)."""
        return self.wait(lambda s: bool((s.get("dlg") or {}).get("wait")),
                         timeout, "text ready")

    def wait_choice(self, timeout=30.0):
        return self.wait(lambda s: bool((s.get("dlg") or {}).get("choice")),
                         timeout, "choice")

    # ---------- actions ----------
    def tap(self, key):
        self._log(f"tap {key}")
        self._focus()
        tap_key(key)
        time.sleep(0.05)

    def tap_until(self, key, pred, timeout=8.0, max_retries=3, poll=0.1):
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
        kid = engine_key(key)
        last = None
        for attempt in range(1, max_retries + 1):
            st0 = self.state()
            in0 = st0.get("in") or 0
            last = st0
            self._log(f"tap {key}#{attempt}")
            self._focus()
            tap_key(key)
            t0 = time.time()
            seen = None
            ok = False
            while time.time() - t0 < timeout:
                try:
                    st = self.state(timeout=1.5)
                except Exception:
                    st = None
                if st is not None:
                    last = st
                    tr = (st.get("trig") or {}).get(kid)
                    if tr is not None and tr > in0:
                        seen = tr
                    if pred(st):
                        ok = True
                        break
                time.sleep(self._poll_delay(poll))
            if ok:
                self._log(f"tap {key}: ok (press seen@in{seen})")
                return "ok", last
            status = "no-effect" if seen is not None else "unseen"
            self._log(f"tap {key}: {status} after {timeout}s")
            if status == "no-effect":
                return status, last
        return "unseen", last

    def press(self, key, timeout=3.0, min_hold=0.15):
        """Hold key until ANY state change (scene/map/pos/vars/switches)."""
        st0 = self.state()
        snap0 = self._snap(st0)

        def changed(st):
            return self._snap(st) != snap0

        self._log(f"press {key} until change")
        st, ok = press_until(key, changed, timeout=timeout, min_hold=min_hold)
        self._log(f"press {key}: {'changed' if ok else 'no-change/timeout'}")
        return st, ok

    def _hold_dir(self, direction):
        """Focus game + key_down(direction); returns a release() callable."""
        g = None
        try:
            g = Game()
            focus_window(g.hwnd)
        except Exception:
            pass
        key_down(direction)
        released = [False]

        def release():
            if not released[0]:
                released[0] = True
                key_up(direction)
                if g is not None:
                    g.close()
        return release

    def walk(self, direction, tiles=1, bump_timeout=0.9, poll=0.05):
        """Hold `direction` and count tile transitions; stops after
        `tiles` tiles or when the position stops changing for
        `bump_timeout` seconds (bump/obstacle/event).

        The key stays held across tiles — no release/re-press stutter.
        Returns tiles actually moved.
        """
        self._log(f"walk {direction} x{tiles}")
        release = self._hold_dir(direction)
        moved = 0
        last = None
        t_last = time.time()
        t_state = time.time()
        deadline = time.time() + tiles * 2.5 + 5.0
        try:
            while moved < tiles and time.time() < deadline:
                try:
                    st = self.state(timeout=1.5)
                except Exception:
                    st = None
                if st is not None:
                    t_state = time.time()
                    self._last = st
                    p = self._pos_of(st)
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
        self._log(f"walk {direction}: moved {moved}/{tiles}")
        return moved

    def bump(self, direction, timeout=15.0, bump_timeout=0.9, poll=0.05):
        """Hold `direction` until the player is blocked — i.e. walk into
        the obstacle/NPC and stop pressed against it. Returns tiles moved.
        """
        self._log(f"bump {direction}")
        release = self._hold_dir(direction)
        moved = 0
        last = None
        t_last = time.time()
        t_state = time.time()
        deadline = time.time() + timeout
        try:
            while time.time() < deadline:
                try:
                    st = self.state(timeout=1.5)
                except Exception:
                    st = None
                if st is not None:
                    t_state = time.time()
                    self._last = st
                    p = self._pos_of(st)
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

    def hold(self, key, seconds):
        """Hold a key for a fixed duration (e.g. q to fast-skip)."""
        self._log(f"hold {key} {seconds}s")
        self._focus()
        key_down(key)
        try:
            time.sleep(seconds)
        finally:
            key_up(key)

    def spam(self, key, pred, interval=0.4, timeout=60.0):
        """Tap `key` every `interval` seconds until pred(state) holds.

        Blind-repeat primitive for "press c until X happens" loops
        (dialog advances, object interactions). Returns True on success.
        """
        t0 = time.time()
        n = 0
        while time.time() - t0 < timeout:
            try:
                st = self.state(timeout=1.5)
            except Exception:
                st = None
            if st is not None and pred(st):
                self._log(f"spam {key}: ok after {n} taps")
                return True
            self._focus()
            tap_key(key)
            n += 1
            time.sleep(interval)
        self._log(f"spam {key}: TIMEOUT after {n} taps")
        return False

    def hold_until(self, key, pred, timeout=30.0, what="condition",
                   poll=0.25):
        """Hold `key` until pred(state) holds or timeout; always releases.

        Unlike hold(), the duration is decided by the wait predicate —
        e.g. hold q until a scene/map change. Focuses the game window
        first so the held key actually reaches it.
        """
        g = None
        try:
            g = Game()
            focus_window(g.hwnd)
        except Exception:
            pass
        self._log(f"hold {key} until {what}")
        key_down(key)
        try:
            return self.wait(pred, timeout=timeout, what=what, poll=poll)
        finally:
            key_up(key)
            if g is not None:
                g.close()

    def skip_dialog(self, timeout=60.0, key="q"):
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
            key, lambda s: not self._dlg_open(s),
            timeout=timeout, what="dialog closed")

    # ---------- scripting helpers ----------
    def seq(self, *actions):
        """Run a sequence of callables/strings. Strings are treated as
        'walk <dir>' if in dirs else 'tap <key>'."""
        dirs = ("up", "down", "left", "right")
        for a in actions:
            if callable(a):
                a(self)
            elif isinstance(a, str):
                parts = a.split()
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
    def _dlg_open(s):
        d = (s or {}).get("dlg") or {}
        return bool(d.get("open") or d.get("showing"))

    @staticmethod
    def _pos_of(s):
        p = (s or {}).get("player") or {}
        return p.get("x"), p.get("y")

    @staticmethod
    def _sw_of(s, i):
        sw = (s or {}).get("switches") or []
        return bool(sw[i]) if i < len(sw) else False

    @staticmethod
    def _var_of(s, i):
        vs = (s or {}).get("vars") or []
        return vs[i] if i < len(vs) else None

    @staticmethod
    def _snap(st):
        p = (st or {}).get("player") or {}
        return (st.get("scene"), st.get("map_id"), p.get("x"), p.get("y"),
                st.get("vars"), st.get("switches"),
                st.get("gold"), st.get("steps"))


# convenience module-level functions
_default = None


def ensure_game(timeout=120):
    """Find the Game.exe window, launching it if necessary.

    Returns a Game handle (call .close() when done)."""
    try:
        g = Game()
        focus_window(g.hwnd)
        return g
    except Exception:
        pass
    subprocess.Popen([GAME_EXE], cwd=GAME_DIR)
    deadline = time.time() + timeout
    while time.time() < deadline:
        time.sleep(1)
        try:
            g = Game()
            focus_window(g.hwnd)
            return g
        except Exception:
            pass
    raise RuntimeError("game did not start")


def tas():
    global _default
    if _default is None:
        _default = TAS()
    return _default
