# Ao Oni TAS

Tool-assisted speedrun tooling for **Ao Oni** (Ao Oni / "Ao Oni" v6.23, an
RPG Maker XP fangame, Italian translation by TheDekulink). Target: complete
the game with frame-accurate inputs and live game-state readback.

The real game lives at `C:\Users\demon\Desktop\Giochi\aooni\` (the `.lnk` in
`game/` points there; `Audio/` must sit next to `Game.exe`).

## Architecture

Two independent channels into the running game:

1. **Injected Ruby (primary, state)** — `build_tas_scripts.py` inserts a
   `TAS_State` script section into `Data/Scripts.rxdata` **before `Main`**,
   repacked into `Game.rgssad` by `rgssad_repack.py`. The script hooks
   `Graphics.update` (true frame counter, every rendered frame in *every*
   scene) and `Input.update` (request servicing, survives `Graphics.update`
   stalls in event wait-loops).

   **Primary channel — shared memory push**: the script creates a named
   section `Local\TAS_Shared` (8 MiB) via Win32API
   (`CreateFileMappingA`/`MapViewOfFile`) and pushes the Marshal blob
   **every rendered frame** (~0.03 ms reads, state as fresh as the last
   frame). Layout: 16-byte header (`magic`, `seq` seqlock — odd while
   writing, `len`) + payload. `tas.shared_state()` reads it; returns
   None when unavailable/stale (>2 s without a seq bump = paused/dead
   game) so callers fall back.

   **Fallback — file request/dump**:
   - external tool creates empty file `tas_req/<token>` in the game dir
   - within a few frames the game writes `tas_state.marshal.<token>`
     (Ruby `Marshal.dump` of a plain-data hash) or `tas_error.txt.<token>`;
     token replies make concurrent pollers (GUI + scripts) collision-free
   - `tas.py state` / `taslib.TAS.state()` use shared memory first and
     fall back to this

   Dumped fields: `scene` (current scene class), `frame` (rendered-frame
   counter), `in` (Input.update tick counter — monotonic, survives
   Graphics.update stalls), `fps` (rendered frames/sec, integer-second
   windows), `trig` (engine key → input-tick of last trigger), `down`
   (engine keys currently held), `keynames`/`keyerr` (tracked Input::
   constants / first per-key error), `map_id`, `map_name`, `player`
   (x, y, rx, ry, direction, moving, msgmove), `gold`, `steps`,
   `vars` ($game_variables @data), `switches` ($game_switches @data),
   `actors` (id/name/hp/maxhp/sp per party member), `events` (every map
   event: id/name/x/y/d/moving/opacity/through/erased/run/attack +
   active page trigger/move_type/graphic + battler hp — the oni is a
   map-event marker, see `taslib.oni_events()`), `timer` (RPG Maker
   system timer, seconds), `dlg` (dialog
   state: open/showing/wait/text/choice/cancel/idx/mid/num/skip),
   `event` (map interpreter running), `tl`/`dlgerr` (build marker /
   dialog-block error). While a number-input (combination) prompt is
   up, `dlg` also carries `numval`/`numidx`/`numdigits`/`numvar` —
   see `taslib.num_input()`. On the load/save screens, `file` carries
   the slot cursor `index` (0-3) and per-slot `exists`/`sec`/`mtime` —
   see `taslib.save_file()`.

   Dialog fields come from `$game_temp` + the live `Window_Message`
   ivars (`@contents_showing`, `@pause` sprite = ▼ wait indicator,
   `@mid_stop`, `@input_number_window`). This install's custom
   XRXS9msg system: `q`→`L` = high-speed skip (`skippable_now?`),
   `x`→`B` = typing skip. `$game_temp` is nil in `Scene_Title`.

   Key tracking enumerates `Input.constants` at load (this install's
   custom config: physical `z`→`A`, `x`→`B`, `q`→`L`, decision `C`;
   see `KEYMAP` in `tas.py` for verified physical→engine aliases).

2. **Win32 instrumentation (secondary, pixels/input)** — `instrument.py`
   (pure ctypes, no deps): find `Game.exe` process + window, `PrintWindow`
   capture to PNG, `SendInput` keyboard/mouse with foreground-focus handling,
   `ReadProcessMemory`/`WriteProcessMemory`/`VirtualQueryEx` scanning.
   `tas.py` is the CLI.

## File map

| Path | Purpose |
|---|---|
| `rgssad_extract.py` | RGSSAD v1 extractor (XOR key `0xDEADCAFE`, `k*7+3` rotation) |
| `rgssad_repack.py` | RGSSAD v1 repacker; verified byte-identical roundtrip |
| `marshal_load.py` | Ruby Marshal 4.8 reader → Python objects (`BStr`, `Sym`, `RPGObj`, `StructObj`, `Unpacked`) |
| `marshal_dump.py` | Marshal writer for arrays/ints/strings/hashes (no symlinks) |
| `rxdata_dump.py` | `.rxdata` → readable text; `--scripts` mode extracts+inflates script sources |
| `build_tas_scripts.py` | builds patched `Scripts.rxdata` with `TAS_State` injected before `Main` |
| `instrument.py` | Win32 layer (process/window/capture/input/memory) |
| `ruby.py` | Ruby 1.8 heap helpers (fixnum decode, pointer chase, dumps) |
| `tas.py` | CLI: `find cap state tap down up click walk hold mem ...`; `get_state()` token protocol |
| `tas_gui.py` | Tkinter live dashboard (NOACTIVATE window): scene/frame/map/player/gold/vars/switches translated to English + state-verified key buttons |
| `taslib.py` | **TAS scripting API** — `TAS` class: state queries, `wait_*` predicates, `walk`/`tap`/`tap_until`/`press`/`hold`, `seq()`, English names |
| `killbox.py` | always-on-top panic window: kill Game.exe / TAS python procs, release held keys |
| `translations.json` | 263 JP→EN entries for variable/switch/map names |
| `extracted/` | all 417 files unpacked from `Game.rgssad` |
| `dumps/` | readable dumps of every `.rxdata` + `_map_index.txt` |
| `scripts/` | 103 zlib-inflated Ruby scripts + `_index.txt` |
| `game/` | local copy of game files + `.lnk` to real install |
| `game_original/` | pristine backup of `Desktop\Giochi\aooni` |
| `screenshots/` | captured frames |
| `artifacts/` | one-off test files (marker rxdata, test archives) |
| `LOG.md` | chronological progress log + TODO |

## Key facts learned

- **RGSSAD v1**: 8-byte header (`RGSSAD\0` + version byte `0x01`), then per
  file: `name_len`, `name`, `size`, `data` — all XOR-obfuscated, key starts
  `0xDEADCAFE`, rotates `key = key*7+3` after every metadata element and every
  4 data bytes. Encryption is symmetric → repack is trivial.
- **Scripts.rxdata eval order matters**: `Main` contains the game main loop
  (`$scene.main`); it is the *last* script. Anything appended after it never
  runs during gameplay — inject **before** `Main` (and after `Scene_Map` if
  aliasing it).
- **RGSS ignores `Data\` on disk** for archive members — patch the `.rgssad`.
- **Controls** (README.txt, Italian): move = arrows (numpad 2/4/6/8),
  select/inspect = `c`/`enter`/`space`, cancel/menu = `x`/`esc`/`0`,
  title = `f12`, fullscreen = `alt+enter`.
- Input is **DirectInput** (`DINPUT.DLL`) → `SendInput` + foreground focus is
  required; `PostMessage` will not work.
- Game is 32-bit (`RGSS104E.dll` @ `0x10000000`, Ruby 1.8 embedded, fixnums
  stored as `(n<<1)|1`).
- `System.rxdata` `@variables`/`@switches` give all 47 variable and ~200
  switch names (Japanese) — see `dumps/System.txt`.

## Usage

```bash
# one-time extraction (already done)
python rgssad_extract.py game/Game.rgssad extracted

# rebuild readable dumps (already done)
for f in extracted/Data/*.rxdata; do python rxdata_dump.py "$f" "dumps/$(basename $f .rxdata).txt"; done
python rxdata_dump.py --scripts extracted/Data/Scripts.rxdata scripts

# after editing TAS_RUBY in build_tas_scripts.py:
python build_tas_scripts.py --out=artifacts/Scripts_tas.rxdata
python rgssad_repack.py game_original/Game.rgssad artifacts/Game_tas.rgssad "Data\Scripts.rxdata" artifacts/Scripts_tas.rxdata
cp artifacts/Game_tas.rgssad "C:\Users\demon\Desktop\Giochi\aooni\Game.rgssad"
# restart Game.exe

# live queries
python tas.py find          # locate process/window
python tas.py state         # dump live game state
python tas.py cap out.png   # screenshot window (screenshots/)
python tas.py tap c enter   # send keys
python tas.py walk right 3  # hold until 3 tiles moved (bump-safe)
python tas.py hold c 3      # hold key until any state change / timeout
python tas.py mem scan 1234 # memory scan (fallback channel)

# TAS scripts
python tas_gui.py           # live dashboard
python -c "from taslib import TAS; TAS().walk('right',3)"
```

## Git / repo usage

Repo: `github.com/mattyj39/Ao-Oni-project`, branch `main`.

- **Tracked**: all tooling (`*.py`), `translations.json`, `LOG.md`,
  `README.md`, `artifacts/` (built `Scripts_tas*.rxdata` +
  `Game_tas*.rgssad`), `extracted/` + `dumps/` + `scripts/` (unpacked
  game data), `game_original/` (pristine game backup). `__pycache__`
  and `.idea/` are tracked too — ignore them in diffs.
- **Not tracked / local-only**: the live game install at
  `Desktop\Giochi\aooni\` — never commit anything from there.
- **Workflow**: edit → `python -m py_compile <file>` sanity check →
  update `LOG.md` (chronological `[x]` entries) → commit → push.
  Commit messages are short imperative summaries.
- **Deploying a new TAS build**: bump the `tl` marker in
  `build_tas_scripts.py`, rebuild `artifacts/Scripts_tas_vN.rxdata`,
  repack into `artifacts/Game_tas_vN.rgssad`, copy over the live
  `Game.rgssad`, restart `Game.exe`, verify `python tas.py state`
  shows the new `tl` value. Commit the new artifacts afterwards.

## Status / next steps

Toolchain complete: extraction, dumping, injection, capture, input, live
state readback (token protocol, stall-proof), translated GUI dashboard, and
the `taslib.TAS` scripting API. Remaining: write actual TAS run scripts
(`run_*.py`) segment by segment — title → name entry → free-roam → first
objectives — using `wait_*` decision points; optionally a TAS movie
recorder (log inputs+frames per segment for replay/verification). See
`LOG.md`.
