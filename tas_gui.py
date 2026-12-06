"""Live game-state dashboard for the Ao Oni TAS (Tkinter, stdlib only).

Polls the injected TAS_State dump (~7x/sec) and shows scene, frame count,
map, player position, resources, active switches and non-zero variables
with their Japanese names, plus quick key buttons.

Usage: python tas_gui.py
"""

import ctypes
from ctypes import wintypes
import json
import os
import queue
import subprocess
import sys
import threading
import time
import tkinter as tk

HERE: str = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from tas import shared_state, _norm, walk_to  # noqa: E402
from taslib import TAS  # noqa: E402
from instrument import Game, key_down, key_up, focus_window, find_pid, user32 # noqa: E402
from marshal_load import load_file, BStr  # noqa: E402


_LAST_ST: list = [None]


def _poll_state() -> dict | None:
    """Shared-memory state; last good state when the channel is stale
    (keeps the dashboard frozen instead of erroring). `timeout` kept
    for call-site compat — shm-only now, never blocks."""
    st: dict | None = shared_state()
    if st is not None:
        _LAST_ST[0] = st
        return st
    return _LAST_ST[0]


# noinspection PyUnresolvedReferences,PyBroadException
def _noactivate(root: tk.Tk) -> None:
    """WS_EX_NOACTIVATE: clicking the GUI never steals foreground focus.

    RGSSXP pauses the whole game loop when its window loses focus, so a
    focus-stealing dashboard freezes the very data it displays. With this
    style clicks still reach the widgets but the game stays foreground
    and keeps ticking. Keyboard focus is sacrificed (monitoring GUI)."""
    try:
        _user32 = ctypes.windll.user32
        GWL_EXSTYLE: int = -20
        WS_EX_NOACTIVATE: int = 0x08000000
        # winfo_id may be a child HWND on some Tk builds — walk up and
        # set the style on every ancestor to be safe.
        hwnd = root.winfo_id()
        for _ in range(4):
            if not hwnd:
                break
            ex = _user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
            _user32.SetWindowLongW(hwnd, GWL_EXSTYLE,
                                   ex | WS_EX_NOACTIVATE)
            hwnd = _user32.GetParent(hwnd)
    except Exception:
        pass


def _name(v) -> str:
    """Return the text of a BStr, or str() of anything else."""
    if isinstance(v, BStr):
        return v.text()
    return str(v)


# noinspection PyBroadException
def _load_translations() -> dict:
    """Load translations.json (JP->EN); {} on any error."""
    try:
        with open(os.path.join(HERE, "translations.json"), encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


TRANS: dict = _load_translations()


def _t(s: str) -> str:
    """Japanese -> English lookup; falls back to the original string."""
    if isinstance(s, str) and s in TRANS:
        return TRANS[s]
    return s


# noinspection PyBroadException
def load_names() -> tuple:
    """variable/switch id -> Japanese name, from System.rxdata."""
    try:
        obj = _norm(load_file(os.path.join(HERE, "extracted", "Data", "System.rxdata")))
        var_names: list = obj.get("@variables") or []
        sw_names: list = obj.get("@switches") or []
        vn = {i: _t(_name(v)) for i, v in enumerate(var_names) if v is not None}
        sn = {i: _t(_name(v)) for i, v in enumerate(sw_names) if v is not None}
        return vn, sn
    except Exception:
        return {}, {}


# noinspection PyTypeChecker
class App:
    POLL_SEC: float = 0.1  # ~10 Hz — shm reads are ~0.03 ms, faster just floods the queue

    def __init__(self, root: tk.Tk) -> None:
        """Build the dashboard UI and start the state-poll thread."""
        self.root: tk.Tk = root
        root.title("Ao Oni TAS")
        root.attributes("-topmost", True)
        _noactivate(root)

        self.var_names, self.sw_names = load_names()
        self.q = queue.Queue()
        self.game = None
        self.q_held: bool = False
        self.tas: TAS = TAS(verbose=False)
        self._fps_hist: list = []

        self.top_frame = tk.Frame(root)
        top = self.top_frame
        top.pack(fill="x", padx=6, pady=4)
        self.lbl_scene = tk.Label(top, text="scene: -", font=("Consolas", 10, "bold"))
        self.lbl_scene.pack(anchor="w")
        self.lbl_map = tk.Label(top, text="map: -", font=("Consolas", 10))
        self.lbl_map.pack(anchor="w")
        self.lbl_pos = tk.Label(top, text="pos: -", font=("Consolas", 10))
        self.lbl_pos.pack(anchor="w")
        self.lbl_misc = tk.Label(top, text="-", font=("Consolas", 10))
        self.lbl_misc.pack(anchor="w")
        self.lbl_input = tk.Label(top, text="input: -", font=("Consolas", 9))
        self.lbl_input.pack(anchor="w")
        self.lbl_dlg = tk.Label(top, text="dlg: -", font=("Consolas", 9))
        self.lbl_dlg.pack(anchor="w")
        self.lbl_cmd = tk.Label(top, text="", font=("Consolas", 9))
        self.lbl_cmd.pack(anchor="w")
        self.lbl_item = tk.Label(top, text="", font=("Consolas", 9))
        self.lbl_item.pack(anchor="w")
        self.lbl_oni = tk.Label(top, text="oni: -", font=("Consolas", 9, "bold"))
        self.lbl_oni.pack(anchor="w")
        self.lbl_actors = tk.Label(top, text="actors: -", font=("Consolas", 9))
        self.lbl_actors.pack(anchor="w")

        self.btn_run = tk.Button(top, text="run game", command=self.run_game)
        self.btn_run.pack(side="right", anchor="n")
        self.btn_close = tk.Button(top, text="close all",
                                   command=self.close_all)
        self.btn_close.pack(side="right", anchor="n", padx=(0, 4))

        # bottom row packed BEFORE the text frame (side="bottom") so it
        # claims its strip first — the text absorbs all leftover space
        # and shrinks/scrolls instead of pushing the buttons off-screen
        self.keys_frame = tk.Frame(root)
        keys = self.keys_frame
        keys.pack(side="bottom", fill="x", padx=6, pady=4)
        for name in ["c", "x", "enter", "space", "up", "down", "left", "right"]:
            tk.Button(keys, text=name, width=6,
                      command=lambda n=name: self.act(n)).pack(side="left", padx=2)
        self.btn_q = tk.Button(keys, text="q (hold)", width=8,
                               command=self.toggle_q)
        self.btn_q.pack(side="left", padx=8)
        tk.Button(keys, text="reconnect", command=self.reconnect).pack(side="right")

        self.txt_frame = tk.Frame(root)
        self.txt_frame.pack(fill="both", expand=True, padx=6, pady=4)
        self.txt = tk.Text(self.txt_frame, width=110, height=10,
                           font=("Consolas", 9), state="disabled")
        self.txt.pack(side="left", fill="both", expand=True)
        self.sb = tk.Scrollbar(self.txt_frame, command=self.txt.yview)
        self.sb.pack(side="right", fill="y")
        self.txt.config(yscrollcommand=self.sb.set)

        # never let the window grow past the screen — the text pane
        # clips to the leftover space and scrolls instead
        root.maxsize(root.winfo_screenwidth(),
                     max(200, root.winfo_screenheight() - 40))

        threading.Thread(target=self.poll_loop, daemon=True).start()
        self.root.after(50, self.drain)

    # ---- game access ----
    # noinspection PyBroadException
    def ensure_game(self) -> object | Game | None:
        """Return the Game handle, (re)creating it if needed; focuses
        the window on first attach. None if the game isn't running.
        A cached handle whose window is gone (game restarted) is
        dropped and re-attached automatically."""
        if self.game is not None and not user32.IsWindow(self.game.hwnd):
            try:
                self.game.close()
            except Exception:
                pass
            self.game = None
        if self.game is None:
            try:
                self.game: Game = Game()
                focus_window(self.game.hwnd)
            except Exception:
                self.game = None
        return self.game

    def reconnect(self) -> None:
        """Drop the cached Game handle and re-attach."""
        if self.game:
            self.game.close()
        self.game = None
        self.ensure_game()

    def run_game(self) -> None:
        """Launch/focus Game.exe via taslib.ensure_game (threaded)."""
        threading.Thread(target=self._run_game, daemon=True).start()

    @staticmethod
    def _run_game() -> None:
        """Worker: launch/focus Game.exe (runs off the UI thread)."""
        try:
            from taslib import ensure_game
            ensure_game()
            print("[gui] game launched/focused", flush=True)
        except Exception as e:
            print(f"[gui] run game failed: {e}", flush=True)

    def close_all(self) -> None:
        """Kill Game.exe and close the GUI."""
        threading.Thread(target=self._close_all, daemon=True).start()

    def _close_all(self) -> None:
        """Worker: taskkill Game.exe, then destroy the Tk window."""
        try:
            for pid in find_pid("Game.exe"):
                subprocess.run(["taskkill", "/PID", str(pid), "/F"],
                               capture_output=True)
                print(f"[gui] killed Game.exe pid={pid}", flush=True)
        except Exception as e:
            print(f"[gui] close game failed: {e}", flush=True)
        self.root.after(0, self.root.destroy)

    @staticmethod
    def _snap(st: dict) -> tuple:
        """Compact state signature used to detect any visible change."""
        p: dict = (st or {}).get("player") or {}
        return (st.get("scene"), st.get("map_id"), p.get("x"), p.get("y"),
                st.get("vars"), st.get("switches"),
                st.get("gold"), st.get("steps"))

    def act(self, name: str) -> None:
        """State-verified press: arrows walk one tile; others single-tap
        with game-side press verification (ok/no-effect/unseen)."""
        threading.Thread(target=self._act, args=(name,), daemon=True).start()

    def _act(self, name: str) -> None:
        """Worker for act(): arrows walk one tile, other keys tap_until."""
        try:
            if name in ("up", "down", "left", "right"):
                st, ok = walk_to(name, timeout=1.8)
                p: dict = (st or {}).get("player") or {}
                print(f"[act] {name}: {'moved' if ok else 'bump/timeout'} "
                      f"pos=({p.get('x')},{p.get('y')})", flush=True)
                return
            st0: dict | None = _poll_state()
            snap0: tuple = self._snap(st0)

            def changed(ist: dict) -> bool:
                """True when any watched field differs from snap0."""
                return self._snap(ist) != snap0

            status, st = self.tas.tap_until(name, changed,
                                            timeout=2.5, max_retries=2)
            print(f"[act] {name}: {status} "
                  f"scene={(st or {}).get('scene')}", flush=True)
        except Exception as e:
            print(f"[act] {name}: error {e}", flush=True)

    def toggle_q(self) -> None:
        """Toggle holding the skip key (q -> engine L) for cutscenes."""
        g: Game | object = self.ensure_game()
        if not g:
            return
        focus_window(g.hwnd)
        if self.q_held:
            key_up("q")
            self.q_held: bool = False
            self.btn_q.config(text="q (hold)")
        else:
            key_down("q")
            self.q_held: bool = True
            self.btn_q.config(text="q (held)")

    # ---- polling ----
    def poll_loop(self) -> None:
        """Background thread: continuously fetch state into self.q."""
        n: int = 0
        while True:
            try:
                st: dict | None = _poll_state()
                if st is None:
                    time.sleep(0.2)  # game not up yet / channel dead
                    continue
                # keep only the newest state — stale renders are useless
                while True:
                    try:
                        self.q.get_nowait()
                    except queue.Empty:
                        break
                self.q.put(("ok", st))
                n += 1
                if n % 40 == 0:
                    print(f"[poll] #{n} ok scene={st.get('scene') if hasattr(st,'get') else '?'}", flush=True)
            except Exception as e:
                print(f"[poll] err: {e}", flush=True)
                self.q.put(("err", str(e)))
            time.sleep(self.POLL_SEC)

    # noinspection PyBroadException
    def drain(self) -> None:
        """Tk main-loop callback: render queued states, reschedule."""
        try:
            while True:
                kind, val = self.q.get_nowait()
                if kind == "ok":
                    try:
                        self.show(val)
                    except Exception:
                        import traceback
                        traceback.print_exc()
                        self.lbl_scene.config(text="scene: render error")
                else:
                    self.lbl_scene.config(text=f"scene: poll error — {val}")
        except queue.Empty:
            pass
        self.root.after(50, self.drain)

    def _dlg_text(self, s: dict) -> str:
        """One-line summary of the dialog/message-window state."""
        d: dict = s.get("dlg") or {}
        ev = s.get("event")
        evh: dict = s.get("ev") or {}
        if isinstance(ev, str):
            ev_txt: str = "event!"
        elif ev:
            ev_txt: str = "event"
        elif evh:
            ev_txt: str = "par"  # background (parallel) interpreter
        else:
            ev_txt: str = ""
        if ev_txt and ev_txt != "event!":
            parts: list = []
            if evh.get("eid"):
                parts.append(
                    f"EV{evh['eid']}:{_t(evh.get('ename')) or '?'}")
            if evh.get("ce") is not None:
                parts.append(
                    f"CE{evh['ce']}:{_t(evh.get('cename')) or '?'}")
            if parts:
                ev_txt += " " + " > ".join(parts)
        if not (d.get("open") or d.get("showing")):
            return "dlg: -" + (f"   {ev_txt}" if ev_txt else "")
        if d.get("choice"):
            state: str = f"CHOICE idx={d.get('idx')}"
        elif d.get("wait"):
            state: str = "WAIT(v)"
        elif d.get("num"):
            ni: dict = self.tas.num_input(s)
            if ni and ni.get("value") is not None:
                cur = ni.get("index")
                marks = "".join(
                    ("[" + c + "]") if i == cur else c
                    for i, c in enumerate(ni.get("seq") or ""))
                state: str = (f"NUMINPUT {marks or ni.get('value')} "
                         f"idx={cur}/{ni.get('digits')} "
                         f"var={ni.get('var')}")
            else:
                state: str = "NUMINPUT"
        else:
            state: str = "typing"
        t = d.get("text")
        txt: str = ""
        if t:
            t = " ".join(str(t).split())[:48]
            txt: str = f'  "{t}"'
        extra: list = []
        if d.get("mid"):
            extra.append("mid")
        if d.get("cancel"):
            extra.append("cancel-ok")
        if not d.get("skip"):
            extra.append("noskip")
        tail: str = (" [" + ",".join(extra) + "]") if extra else ""
        evs: str = f"   {ev_txt}" if ev_txt else ""
        return f"dlg: {state}{txt}{tail}{evs}"

    # ---- rendering ----
    def _oni_text(self, s: dict) -> str:
        """One-line Ao Oni status: nearest candidate's pos/dir/dist,
        active flags, and the encounter clock (var15/42/11)."""
        cands: list = self.tas.oni_events(s)
        if not cands:
            oni_txt: str = "oni: -"
        else:
            o = min(cands, key=lambda e: e.get("dist") or 1 << 30)
            b: dict = o.get("battler") or {}
            flags: list = []
            if o.get("graphic"):
                flags.append(f"gfx={o['graphic']}")
            if o.get("attack"):
                flags.append("atk")
            if o.get("run"):
                flags.append("run")
            if o.get("erased"):
                flags.append("erased")
            if b:
                flags.append(f"btlr eid={b.get('enemy_id')} "
                             f"hp={b.get('hp')}{'/dead' if b.get('dead') else ''}")
            oni_txt: str = (f"oni: id={o.get('id')} ({o.get('x')},{o.get('y')}) "
                       f"d={o.get('d')} dist={o.get('dist', '-')} "
                       f"mv={o.get('moving')} {' '.join(flags)}"
                       f"{'  +' + str(len(cands) - 1) + ' more' if len(cands) > 1 else ''}")
        vs: list = s.get("vars") or []

        def v(i: int) -> int:
            """Variable i from the raw state (None if out of range)."""
            return vs[i] if i < len(vs) else None

        sw: list = s.get("switches") or []
        sw49: bool = bool(sw[49]) if len(sw) > 49 else False
        clk: str = f"elapsed={v(15)} thr={v(42)} last={v(11)}"
        return f"{oni_txt}   clk: {clk}   {_t('青出現')}={int(sw49)}"

    def _fps(self, s: dict) -> str:
        """Game-reported fps; fall back to frame-counter deltas."""
        f = s.get("fps")
        if f is not None:
            return f"{f:.0f}"
        fr = s.get("frame")
        if fr is None:
            return "-"
        now: float = time.monotonic()
        h: list = self._fps_hist
        h.append((now, fr))
        while h and now - h[0][0] > 1.5:
            h.pop(0)
        if len(h) < 2 or h[-1][0] - h[0][0] < 0.2:
            return "-"
        return f"{(h[-1][1] - h[0][1]) / (h[-1][0] - h[0][0]):.0f}"

    # noinspection PyBroadException
    def show(self, s: dict) -> None:
        """Render one state dict into all dashboard labels/text."""
        scene: str = s.get("scene", "?") if hasattr(s, "get") else "?"
        self.lbl_scene.config(
            text=f"scene: {scene}   frame: {s.get('frame', '-')}"
                 f"   fps: {self._fps(s)}   tas: {s.get('tl', '-')}")

        if "map_id" in s:
            self.lbl_map.config(
                text=f"map: {s.get('map_id')} {_t(s.get('map_name', ''))}")
            p = s.get("player", {})
            self.lbl_pos.config(
                text=(f"pos: x={p.get('x')} y={p.get('y')} "
                      f"rx={p.get('rx')} ry={p.get('ry')} "
                      f"dir={p.get('d')} moving={p.get('moving')} "
                      f"can_move={p.get('can_move')}"))
            tmr = s.get("timer")
            tmr_txt: str = f"{tmr:.0f}s" if isinstance(tmr, (int, float)) else "-"
            actors: list = s.get("actors") or []
            hero = next((a for a in actors if a.get("id") == 2),
                        actors[0] if actors else {})
            self.lbl_misc.config(
                text=(f"name={hero.get('name', '-')} "
                      f"steps={s.get('steps')} "
                      f"timer={tmr_txt}"))
        else:
            self.lbl_map.config(text="map: (no game map)")
            self.lbl_pos.config(text="pos: -")
            self.lbl_misc.config(text="-")

        trig: dict = s.get("trig") or {}
        if trig:
            lk, lv = max(trig.items(), key=lambda kv: kv[1])
            last: str = f"{lk}@in{lv}"
        else:
            last: str = "-"
        fv: dict = s.get("file") or {}
        ftxt: str = ""
        if fv:
            slots: list = []
            for i, sl in enumerate(fv.get("slots") or []):
                if sl.get("exists"):
                    sec: int = sl.get("sec") or 0
                    slots.append(f"{i + 1}:{int(sec // 3600)}:"
                                 f"{int(sec % 3600 // 60):02d}")
                else:
                    slots.append(f"{i + 1}:-")
            ftxt: str = (f"  file={(fv.get('index') or 0) + 1}/4 "
                    f"[{' '.join(slots)}]")
        self.lbl_input.config(
            text=f"input: down={s.get('down') or []}  last={last}{ftxt}")
        self.lbl_dlg.config(text=self._dlg_text(s))

        cmd: dict = s.get("cmd") or {}
        items: list = cmd.get("items") or []
        if items:
            idx: int = cmd.get("i") or 0
            parts = [(">" if i == idx else " ") + _t(str(it))
                     for i, it in enumerate(items)]
            self.lbl_cmd.config(text="menu: " + " | ".join(parts))
        else:
            self.lbl_cmd.config(text="")

        it: dict = s.get("item") or {}
        ilist: list = it.get("list") or []
        if ilist:
            iidx = it.get("iidx")
            parts = [(">" if i == iidx else " ") +
                     f"{e.get('nm')}({e.get('id')})x{e.get('num')}"
                     for i, e in enumerate(ilist)]
            ttxt: str = ""
            if it.get("tact"):
                tidx = it.get("tidx")
                tacts: list = it.get("tactors") or []
                tnm: str = (tacts[tidx].get("nm") if isinstance(tidx, int)
                       and 0 <= tidx < len(tacts) else "all")
                ttxt: str = f"  -> target[{tidx}] {tnm}"
            self.lbl_item.config(
                text=f"items[{iidx}/{len(ilist)}]{ttxt}: " + " | ".join(parts))
        else:
            self.lbl_item.config(text="")

        self.lbl_oni.config(text=self._oni_text(s))

        actors: list = s.get("actors") or []
        if actors:
            parts = [f"{a.get('name')}({a.get('id')}) hp={a.get('hp')}/{a.get('maxhp')}"
                     for a in actors]
            self.lbl_actors.config(text="actors: " + "  ".join(parts))
        else:
            self.lbl_actors.config(text="actors: -")

        # three side-by-side columns: switches | variables | self-switches
        cols: list = []

        sw: list = s.get("switches") or []
        active = [(i, self.sw_names.get(i, f"#{i}"))
                  for i, v in enumerate(sw) if v is True]
        c1 = ["SWITCHES ON:"] + [f"[{i}] {n}" for i, n in active]
        if len(c1) == 1:
            c1.append("  (none)")
        cols.append(c1)

        vs: list = s.get("vars") or []
        # var31 is 0-indexed (0/1/2 -> safe codes 528/290/361), so 0 is
        # a meaningful value there — show it even when zero
        always: set = {31}
        nz = [(i, self.var_names.get(i, f"#{i}"), v)
              for i, v in enumerate(vs)
              if i in always or (v is not None and v is not False
                                 and v != 0)]
        c2: list = ["VARIABLES != 0:"]
        c2 += ([f"[{'!' if i in always else ''}{i}] {n} = {_t(v)}"
                for i, n, v in nz] or ["  (none)"])
        cols.append(c2)

        evnames = {e.get("id"): _t(e.get("name"))
                   for e in s.get("events") or []
                   if e.get("id") is not None}
        ssw: dict = s.get("ssw") or {}
        c3: list = ["SELF-SWITCHES:"]
        c3 += ([f"EV{eid} {evnames.get(eid, '')}: "
                f"{' '.join(ssw[eid])}"
                for eid in sorted(ssw)] or ["  (none)"])
        cols.append(c3)

        # pad each column to its widest cell (capped) so rows line up
        widths = [min(max(len(c) for c in col) + 2, 48) for col in cols]
        rows = max(len(c) for c in cols)
        lines: list = []
        for r in range(rows):
            parts: list = []
            for ci, col in enumerate(cols):
                cell: str = col[r] if r < len(col) else ""
                if len(cell) > widths[ci]:
                    cell = cell[:widths[ci] - 1] + "…"
                parts.append(cell.ljust(widths[ci]))
            lines.append("".join(parts).rstrip())

        # preserve scroll fraction — the text is rebuilt every poll and
        # a naive delete/insert would jump back to the top each time
        try:
            frac = self.txt.yview()[0]
        except Exception:
            frac: float = 0.0
        self.txt.config(state="normal")
        self.txt.delete("1.0", "end")
        self.txt.insert("1.0", "\n".join(lines))
        self.txt.config(state="disabled")
        # request exactly the content height — the window's maxsize cap
        # clamps overflow and the scrollbar covers the rest
        self.txt.config(height=max(1, len(lines)))
        self.txt.yview_moveto(frac)


# noinspection PyUnresolvedReferences
def _make_noactivate() -> None:
    """WS_EX_NOACTIVATE on the Tk toplevel: clickable but never steals
    focus, so the game stays foreground while pressing GUI buttons."""
    u = ctypes.windll.user32
    GWL_EXSTYLE: int = -20
    WS_EX_NOACTIVATE: int = 0x08000000
    found: list = []

    # noinspection PyUnresolvedReferences
    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def cb(ihwnd: int, _: int) -> bool:
        """EnumWindows callback: find the 'Ao Oni TAS' toplevel."""
        buf = ctypes.create_unicode_buffer(64)
        u.GetWindowTextW(ihwnd, buf, 64)
        if buf.value == "Ao Oni TAS":
            found.append(ihwnd)
        return True

    for _ in range(50):
        found.clear()
        u.EnumWindows(cb, 0)
        if found:
            break
        time.sleep(0.1)
    if not found:
        return
    hwnd = found[0]
    style = u.GetWindowLongPtrW(hwnd, GWL_EXSTYLE)
    u.SetWindowLongPtrW(hwnd, GWL_EXSTYLE, style | WS_EX_NOACTIVATE)


def main() -> None:
    """Launch the dashboard."""
    root: tk.Tk = tk.Tk()
    App(root)
    threading.Thread(target=_make_noactivate, daemon=True).start()
    root.mainloop()


if __name__ == "__main__":
    main()
