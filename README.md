# Ao Oni TAS

Tool-assisted speedrun tooling for **Ao Oni** (Ao Oni / "Ao Oni" v6.23, an
RPG Maker XP fangame, Italian translation by TheDekulink). Target: complete
the game with frame-accurate inputs and live game-state readback.

The game install lives inside the repo at `game/` (`Game.exe` +
`Game.rgssad` + `Audio/` must sit together; saves are `Save*.rxdata`
next to the exe). `game_original/` is the pristine pre-TAS backup.

## Architecture

Two independent channels into the running game:

1. **Injected Ruby (primary, state)** — `build_tas_scripts.py` inserts a
   `TAS_State` script section into `Data/Scripts.rxdata` **before `Main`**,
   repacked into `Game.rgssad` by `rgssad_repack.py`. The script hooks
   `Graphics.update` (true frame counter, every rendered frame in *every*
   scene) and `Input.update` (request servicing, survives `Graphics.update`
   stalls in event wait-loops).

   **State channel — shared memory push (only channel since TASv14)**:
   the script creates a named section `Local\TAS_Shared` (8 MiB state
   payload + a 24-byte command block at offset 4 MiB for virtual input)
   via Win32API (`CreateFileMappingA`/`MapViewOfFile`) and pushes the
   Marshal blob **every rendered frame** (~0.03 ms reads, state as
   fresh as the last frame). Layout: 16-byte header (`magic`, `seq`
   seqlock — odd while writing, `len`) + payload. `tas.shared_state()`
   reads it; returns None when unavailable/stale (>2 s without a seq
   bump = paused/dead game).

   **Virtual input (TASv15+)**: `tas.py` holds commands at the 4 MiB
   offset — a hold bitmask (per-key), `dir4`/`dir8` direction masks.
   The game ORs them into `Input.press?/trigger?/dir4/dir8` every tick
   (`Input.repeat?` wrapped since TASv16). `vclear()` zeroes the block;
   a killed TAS leaves its hold mask latched, which is why
   `release_all()` (vclear + OS key_ups) runs on every exit path —
   killbox buttons and `run_tas.main`'s finally both call it.

   Dumped fields: `scene` (current scene class), `frame` (rendered-frame
   counter), `in` (Input.update tick counter — monotonic, survives
   Graphics.update stalls), `fps` (rendered frames/sec, integer-second
   windows), `trig` (engine key → input-tick of last trigger), `down`
   (engine keys currently held), `keynames`/`keyerr` (tracked Input::
   constants / first per-key error), `map_id`, `map_name`, `player`
   (x, y, rx, ry, direction, moving, msgmove), `gold`, `steps`,
   `vars` ($game_variables @data), `switches` ($game_switches @data),
   `ssw` (self-switches ON for the current map: `{event_id: ['A'..'D']}`),
   `actors` (id/name/hp/maxhp/sp per party member), `events` (every map
   event: id/name/x/y/rx/ry/d/moving/opacity/through/erased/run/attack +
   active page trigger/move_type/graphic + battler hp — the oni is a
   map-event marker, see `taslib.oni_events()`), `ev` (running event /
   common-event identity), `timer` (RPG Maker system timer, seconds),
   `dlg` (dialog
   state: open/showing/wait/text/choice/cancel/idx/mid/num/skip),
   `item` (Scene_Item menu: cursor, list, target window — see
   `taslib.item_state()`), `namein` (Scene_Name entry: buffer, edit
   cursor, char-grid index, selected char — see `taslib.name_input()`),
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

| Path                   | Purpose                                                                                                                                                                                                 |
|------------------------|---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------|
| `rgssad_extract.py`    | RGSSAD v1 extractor (XOR key `0xDEADCAFE`, `k*7+3` rotation) — one-time `extracted/` unpack                                                                                                             |
| `rgssad_repack.py`     | RGSSAD v1 repacker; verified byte-identical roundtrip                                                                                                                                                   |
| `marshal_load.py`      | Ruby Marshal 4.8 reader → Python objects (`BStr`, `Sym`, `RPGObj`, `StructObj`, `Unpacked`)                                                                                                             |
| `marshal_dump.py`      | Marshal writer for arrays/ints/strings/hashes (no symlinks)                                                                                                                                             |
| `rxdata_dump.py`       | `.rxdata` → readable text; `--scripts` mode extracts+inflates script sources                                                                                                                            |
| `build_tas_scripts.py` | builds patched `Scripts.rxdata` with `TAS_State` injected before `Main`                                                                                                                                 |
| `instrument.py`        | Win32 layer (process/window/capture/input/memory)                                                                                                                                                       |
| `ruby.py`              | Ruby 1.8 heap helpers (`RubyMem`: fixnum decode, pointer chase, RString info) — memory-channel fallback                                                                                                 |
| `tas.py`               | CLI + shared-memory/virtual-input layer: `find cap state tap down up click walk hold mem ...`; `shared_state()`, `vpress/vtap/vdir4/vclear`, `release_all()`                                            |
| `tas_gui.py`           | Tkinter live dashboard (NOACTIVATE window): scene/frame/map/player/name/gold/vars/switches/self-switches translated to English + state-verified key buttons                                             |
| `taslib.py`            | **TAS scripting API** — `TAS` class: state queries, `wait_*` predicates, `walk`/`tap`/`tap_until`/`press`/`hold`/`spam`, `num_set`/`name_set`/`item_use`/`set_var`/`set_switch`, `seq()`, English names |
| `run_tas.py`           | **full-game TAS run**: 24 segments plate→blue_piece_3 + `seg_credits`; CLI `--boot new\|load\|none`, `--from/--to/--only`, `--slot`, `--cheat`, `--name`, `--credits`, `--speedrun`, `--help`           |
| `killbox.py`           | always-on-top panic window (NOACTIVATE): kill Game.exe / TAS python procs, release held keys (vclear + OS key_ups)                                                                                      |
| `translations.json`    | 263 JP→EN entries for variable/switch/map names                                                                                                                                                         |
| `extracted/`           | all 417 files unpacked from `Game.rgssad`                                                                                                                                                               |
| `dumps/`               | readable dumps of every `.rxdata` + `_map_index.txt`                                                                                                                                                    |
| `scripts/`             | 103 zlib-inflated Ruby scripts + `_index.txt`                                                                                                                                                           |
| `game/`                | self-contained game install: `Game.exe`, patched `Game.rgssad`, `Audio/`, saves                                                                                                                         |
| `game_original/`       | pristine pre-TAS backup of the game install                                                                                                                                                             |
| `screenshots/`         | captured frames                                                                                                                                                                                         |
| `artifacts/`           | one-off test files (marker rxdata, test archives)                                                                                                                                                       |
| `LOG.md`               | chronological progress log + TODO                                                                                                                                                                       |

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
# rebuild readable dumps (already done; needs extracted/Data/*.rxdata)
for f in extracted/Data/*.rxdata; do python rxdata_dump.py "$f" "dumps/$(basename $f .rxdata).txt"; done
python rxdata_dump.py --scripts extracted/Data/Scripts.rxdata scripts

# after editing TAS_RUBY in build_tas_scripts.py — build from the CLEAN
# extracted/Data/Scripts.rxdata (not the game's already-patched one,
# or the TAS_State entry gets duplicated):
python build_tas_scripts.py --out=artifacts/Scripts_tas_vN.rxdata
python rgssad_repack.py game_original/Game.rgssad artifacts/Game_tas_vN.rgssad "Data\Scripts.rxdata" artifacts/Scripts_tas_vN.rxdata
cp artifacts/Game_tas_vN.rgssad game/Game.rgssad
# restart Game.exe

# live queries
python tas.py find          # locate process/window
python tas.py state         # dump live game state
python tas.py cap out.png   # screenshot window (screenshots/)
python tas.py tap c enter   # send keys
python tas.py walk right 3  # hold until 3 tiles moved (bump-safe)
python tas.py hold c 3      # hold key until any state change / timeout
python tas.py mem scan 1234 # memory scan

# TAS scripts
python tas_gui.py           # live dashboard
python killbox.py           # panic window (kill game/TAS, release keys)
python -c "from taslib import TAS; TAS().walk('right',3)"

# full run (24 segments + optional credits)
python run_tas.py --help                     # all options + usage
python run_tas.py --list                      # segment list
python run_tas.py                             # boot new + all segments
python run_tas.py --boot load --slot 2        # resume from save slot 2
python run_tas.py --from altar --to altar     # one segment
python run_tas.py --credits                   # full run + ending credits
python run_tas.py --name GODMODE --cheat      # secret name (cheat only)
python run_tas.py --cheat                     # var-driven safe codes
python run_tas.py --speedrun                  # full run + OS 's' key after
                                              # name OK and each segment end
```

## Git / repo usage

Repo: `github.com/mattyj39/Ao-Oni-project`, branch `main`.

- **Tracked**: all tooling (`*.py`), `translations.json`, `LOG.md`,
  `README.md`, `artifacts/` (built `Scripts_tas*.rxdata` +
  `Game_tas*.rgssad`), `extracted/` + `dumps/` + `scripts/` (unpacked
  game data), `game/` (runnable install), `game_original/` (pristine
  game backup).
  `__pycache__/` and `nul` are gitignored; `.idea/` is tracked.
- **Not tracked / local-only**: `game/Save*.rxdata` and runtime
  `game/tas_*` files (gitignored).
- **Workflow**: edit → `python -m py_compile <file>` sanity check →
  update `LOG.md` (chronological `[x]` entries) → commit → push.
  Commit messages are short imperative summaries.
- **Deploying a new TAS build**: bump the `tl` marker in
  `build_tas_scripts.py`, rebuild `artifacts/Scripts_tas_vN.rxdata`,
  repack into `artifacts/Game_tas_vN.rgssad`, copy over `game/Game.rgssad`,
  restart `game/Game.exe`, verify `python tas.py state`
  shows the new `tl` value. Commit the new artifacts afterward.

## Status / next steps

**The game is 100% beaten by `run_tas.py`** — 24 segments from title to
`blue_piece_3`, plus `--credits` for the ending. Some segments are
intentionally nondeterministic "high risk, high reward" dodges
(`seq_mika_oni_dodge` <1% fail, `seq_tatami_dodge` tight timing,
`seq_cell_dodge` gate heuristic) — by design, not bugs.

Remaining nice-to-haves: TAS movie recorder (inputs+frames per segment),
optional richer dump fields, memory-offset mapping fallback. See
`LOG.md`.
