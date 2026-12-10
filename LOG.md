# Progress log — Ao Oni TAS

## Done

- [x] Located game files; identified RGSSAD **v1** archive, `RGSS104E.dll`
      (Ruby 1.8, 32-bit), DirectInput-based input.
- [x] Wrote `rgssad_extract.py` — extracted all **417 files** to `extracted/`
      (Data/*.rxdata, Graphics/, Audio references external).
- [x] Wrote `marshal_load.py` — pure-Python Ruby Marshal 4.8 reader
      (fixnum/bignum/float/string/symbol/symlink/object/ivar/struct/userdef).
- [x] Wrote `marshal_dump.py` — Marshal writer; **byte-identical roundtrip**
      on `Scripts.rxdata`.
- [x] Wrote `rxdata_dump.py`; dumped all **91 `.rxdata` files** to `dumps/`
      incl. `_map_index.txt` (76 maps, Japanese names) and `scripts/`
      (103 inflated Ruby scripts + index). Decoded `RPG::Tone` (4×f64).
- [x] Found key data: `System.rxdata` has all **47 variable names** and
      **~200 switch names** (Japanese) — `dumps/System.txt`.
- [x] Wrote `instrument.py` — pure-ctypes Win32: process/window discovery,
      `PrintWindow`→PNG capture, `SendInput` keyboard/mouse, focus handling,
      `ReadProcessMemory` + region scan (`scan_i32/f32/u32`, `read/write`).
- [x] Wrote `tas.py` CLI (`find/cap/tap/down/up/click/mem/state`).
- [x] Verified live: window capture (fixed x-axis flip bug — `GetDIBits`
      top-down + removed extra flip), focused key injection works
      (DirectInput requires foreground).
- [x] Memory recon: found `"Hiroshi"` RString objects + `gen_ivtbl`-like
      tables (`ruby.py` helpers for pointer chasing) — kept as fallback.
- [x] Backed up pristine game dir → `game_original/`.
- [x] Wrote `rgssad_repack.py` — repacker, verified byte-identical rebuild.
- [x] **Script injection breakthrough**: `build_tas_scripts.py` appends
      `TAS_State` to `Scripts.rxdata` and repacks `Game.rgssad`.
      - Discovered `Main` script starts the game loop → inject **before**
        `Main` (appended/last entries never run during gameplay).
      - Hooked `Graphics.update` (runs every frame in every scene).
      - Request/dump protocol: `tas_request` → `tas_state.marshal`.
- [x] `tas.py state` returns live state in any scene: scene name, map_id,
      map_name, player x/y/rx/ry/direction/moving, gold, steps, vars,
      switches, actors — verified in `Scene_Title`, `Scene_Map` (map 75,
      spawn 9,8), `Scene_Name`.
- [x] Organized repo: `screenshots/`, `artifacts/`, `README.md`, `LOG.md`.
- [x] Added `frame` counter ($tas_n = Graphics.update count) to dump.
- [x] Wrote `tas_gui.py` — Tkinter dashboard polling `get_state()`:
      scene/frame/map+name/player pos+dir+moving/gold/steps/actors,
      active switches & non-zero vars **with Japanese names** (from
      System.rxdata), key buttons + `q` hold toggle for cutscene skip.
- [x] Verified route `c, c, up, c` reaches map 3 (opening cutscene);
      vars/switches populate correctly during cutscene.
- [x] **Token protocol**: requests are `tas_req/<token>` files, replies are
      `tas_state.marshal.<token>` — concurrent pollers can't collide
      (was: shared request/response files → ~50% timeouts, empty GUI).
- [x] **Input.update hook** added alongside Graphics.update: state channel
      survives scenes/waits that don't call Graphics.update.
- [x] **Frame counter fixed**: `frame` = true rendered frames
      (Graphics.update only; Input hook no longer double-counts).
- [x] **BStr normalization** in `get_state()`: Ruby hash keys/values are
      bytes-subclass objects — every dict lookup was silently failing
      (root cause of "GUI shows empty values").
- [x] **GUI focus fix**: `WS_EX_NOACTIVATE` on the Tk window — clicking
      buttons never de-focuses the game (game pauses when unfocused).
- [x] **translations.json**: 260 JP→EN entries (vars/switches/maps);
      GUI + taslib show English names, fallback to Japanese.
- [x] **State-verified input**: `press_until(key, pred)` holds a key until
      a state predicate holds; `walk_to`/`walk` move tile-exact and stop
      early on bumps. GUI buttons + `tas.py walk/hold` use it.
- [x] **`taslib.py`**: `TAS` class — `pos/map_id/scene/direction/moving/
      gold/steps/frame/var/switch/vars_set/switches_on`, `wait_*`
      predicates (pos/map/scene/switch/var/frames/moving/custom),
      `tap/press/walk/hold/seq`, English `var_name/switch_name/map_name`.
      Verified live: walk 2 tiles, wait_frames, name lookups.
- [x] **FPS counter**: `frame_tick` computes rendered-fps over integer
      `Time.now.to_i` second boundaries (`Time.now.to_f` produced
      denormal garbage in this RGSS build). Dumped as `fps`; GUI shows it
      with a frame-delta fallback.
- [x] **Game-side input log**: `input_tick` (Input.update hook) records
      `Input.trigger?`/`press?` for every `Input.constants` entry,
      stamped with `$tas_in` (input-tick counter). Dumped as `in`,
      `trig`, `down`, `keynames`, `keyerr`.
- [x] **Verified key config** (custom, not defaults): physical
      `z`→`A`, `x`→`B`, `q`→`L` (the skip key!), decision `C`.
      `KEYMAP` in `tas.py` maps verified physical→engine aliases;
      unknown names fall back to uppercase engine symbol.
- [x] **`tap_until(key, pred)`** in taslib: single tap + wait, classified
      via the input log — `ok` / `no-effect` (press seen, nothing
      changed → don't spam) / `unseen` (press never registered → auto
      retry). Verified live: `x` on title → `no-effect`.
- [x] **GUI**: fps in header, `input:` line (held keys + last trigger),
      non-arrow buttons use `tap_until` instead of hold-press.
- [x] **Dialog/event detection**: dump gains `dlg` (open, showing, wait
      = ▼ pause-sprite, text, choice, cancel, idx, mid, num, skip),
      `event` (map interpreter running via `$game_system.map_interpreter`),
      `player.msgmove`, `tl` build marker, `dlgerr` error trap.
      taslib: `dlg()/in_dialog()/event_running()/msgmove()` +
      `wait_dialog_open/closed`, `wait_text_ready`, `wait_choice`.
- [x] **First full run** (`run_tas.py`): title → c → Scene_Map →
      hold q → Scene_Name → up,c → hold q → **map 10 @ (6,8)**,
      ~13s total, verified controllable. `ensure_game()` +
      `TAS.hold_until()` moved into taslib.
- [x] **Deploy gotcha**: `Data\Scripts.rxdata` loose file in the game
      dir is IGNORED by RGSS — only the repacked `Game.rgssad` counts.
      Stale-archive deploys caused a confusing "fields missing" debug
      session; `tl` dump marker now proves which build is live.
- [x] **Shared-memory state channel** (`Local\TAS_Shared`, 8 MiB): game
      pushes the Marshal blob every rendered frame via Win32API
      `CreateFileMappingA`/`MapViewOfFile`/`memcpy`; 16-byte header with
      seqlock `seq` (odd=writing). `tas.shared_state()` reads it in
      ~0.03 ms (was ~31 ms file round-trip); `TAS.state()` and the GUI
      use it with automatic fallback to the file protocol when the
      channel is missing or stale (>2 s seq stall = paused/dead game).
      Gotchas hit: Win32API prototypes are positional (`IIIIIP` for
      CreateFileMappingA, `IIIII` for MapViewOfFile, `PPI` for memcpy);
      ctypes `MapViewOfFile` needs `restype=c_void_p` or the 64-bit
      pointer truncates and `string_at` AVs. fps stayed 40 with
      per-frame Marshal.dump.
- [x] **`spam()`/`switch_by_name()`** in taslib for "tap c until
      switch N" loops; `switch()` accepts string ids.
- [x] **`walk()` reworked to absolute target**: computes
      `target = start_pos + direction*tiles` and holds the key until the
      player reaches that tile (was: count position transitions). Still
      bump-safe; now also aborts if map_id/scene changes mid-walk.
- [x] **`player.can_move` dump field**: this build's Game_Player has no
      `movable?` — replicated the input gate from `Game_Player#update`
      instead (`map_interpreter.running? || @move_route_forcing ||
      message_window_showing`; transient `moving?` excluded). tl marker
      TASv7; `TAS.can_move()` accessor + GUI pos-line display.
- [x] **`killbox.py`**: always-on-top emergency-stop window — KILL GAME
      (taskkill Game.exe), KILL TAS (taskkills python procs running
      tas*/run_* scripts), release-keys, live pid status. Launch
      alongside any run: `python killbox.py`.
- [x] **Docstrings everywhere**: every function/method in tas.py,
      taslib.py, tas_gui.py, instrument.py, marshal_load.py,
      marshal_dump.py, rgssad_extract.py, rgssad_repack.py,
      rxdata_dump.py, ruby.py, build_tas_scripts.py documented
      (run_tas.py intentionally left as-is).
- [x] **Oni state dump (TASv8)**: `build_state` now dumps `events` (every
      map event: id/name/x/y/d/moving/opacity/through/erased/run/attack/
      page trigger+move_type+graphic/battler hp) + `timer` (system timer).
      taslib: `events()`, `timer()`, `oni_events()/oni()/oni_active()`
      (name/graphic/battler/attack heuristics, dist-to-player),
      `oni_clock()` (var15 elapsed-since-encounter, var42 threshold,
      var11 last-encounter). Oni = map-event marker moved by parallel
      events; presence = switch 49 青出現 (+48/121/153/157/158/160).
      Deployed `artifacts/Game_tas_v8.rgssad`; live-verified on map 10
      (oni marker id=6 detected via `oni_events()`).
- [x] **GUI oni/clock line**: `oni:` label shows nearest candidate
      (pos/dir/dist/flags + `+N more`), `clk:` encounter clock
      (elapsed/thr/last + Ao appears switch), `timer=` in misc line.
      `cmd_index()` now refreshes state before reading (was a cached
      one-shot snapshot — cursor index never updated when polled).
- [x] **marshal_load '@'-link fix**: Ruby's object-link table is
      **0-indexed** (`num_entries++` post-increment in `w_remember`),
      reader used `objects[idx-1]` → every back-reference resolved to
      the *previous* object. Also added missing `link_object` for
      floats/bignums (Ruby memoizes them; desyncs later indices).
      Invisible until TASv8: `events` reuses string literals across 9
      dicts → first `'@'` link resolved to an event dict used as a
      hash key → `TypeError` → all state reads returned None (GUI
      stall). Verified: all dump files parse; Scripts.rxdata has zero
      `'@'` links so rxdata parsing unaffected.
- [x] **GUI translation pass**: last hardcoded Japanese label
      (`青出現=`) now goes through `_t()` → "Ao appears=".
- [x] **Oni var/switch accessors** in taslib: `_ONI_VARS`/`_ONI_SWITCHES`
      role→id maps (pattern/id/rand/lib_fix/last_encounter/elapsed/
      annex_pos/id2/threshold/rand2; disabled/appears/rat/appears2/
      appears3/reappear/ruins2f) + `oni_var()`, `oni_vars()`,
      `oni_switch()`, `oni_switches()`, `oni_present()` (sw49),
      `oni_reappearing()` (sw157|158). `oni_clock()` now reads via
      `oni_var()`. `oni_pos()` returns `Pos(x, y)` namedtuple (module
      level, also unpackable) or None — short path to oni tile pos.
      `oni_distance()` (user-added) = Manhattan dist to player.
- [x] **run_tas.py segmented**: boot functions `new_game()`/`load_game()`
      + 4 segments (`plate` 10→6, `library_key` 6→1, `library` 1→9,
      `bathroom` 9→15→9) in `SEGMENTS` registry. CLI: `--list`,
      `--from NAME`, `--only NAME`, `--boot new|load|none` — test a
      single section by loading a save manually then
      `--only <seg> --boot none`. Each segment hard-waits its start
      map (`_expect_map`, 20 s → TimeoutError) and logs end state
      (`_done`: scene/map/pos/gold) for audit.
- [x] **Number-input (combination) dump (TASv9)**: dlg gains
      `numval`/`numidx`/`numdigits`/`numvar` from
      `Window_Message#@input_number_window` (Window_InputNumber:
      left/right = digit cursor, up/down = digit value). taslib
      `num_input(st=None)` -> {value,index,digits,var,seq};
      GUI dlg line shows `NUMINPUT [d]1[2]3 idx=1/4 var=N`.
      Built+deployed `artifacts/Game_tas_v9.rgssad`.
      `num_input()` no-arg path now refreshes state (same stale-cache
      fix as `cmd_index()`) — GUI passes fresh `st` so unaffected.
- [x] **All accessors self-refresh**: `_ensure()` now calls
      `state()` on every invocation (shm ~0.03 ms, falls back to
      last-known on channel failure) — pos/map/var/switch/dlg/events/
      oni_*/num_input etc. are all live when polled in a loop.
      `cmd_index()`/`num_input()` manual refresh removed (redundant).
      Hot paths unaffected: walk/spam/tap_until use `_pos_of`/`_sw_of`/
      `_var_of` on the passed state, not accessors.
- [x] **Scene_File cursor dump (TASv10)**: when `$scene` is a
      Scene_File (Scene_Load/Scene_Save), state gains `file` =
      `{index: @file_index 0-3, slots: [{exists, sec(playtime),
      mtime}]}` from the Window_SaveFile ivars. taslib `save_file()`;
      GUI input line appends `file=N/4 [h:mm per slot]`.
      Built+deployed `artifacts/Game_tas_v10.rgssad`.
      `run_tas.py --slot N` (1-4): `_select_save_slot()` navigates the
      Scene_File cursor via `save_file()` feedback (shortest up/down
      path, verified per step) before confirming the load.
- [x] **walk() transfer-drift fix (TASv11)**: settle trace showed the
      +1 tile after door transfers is a fresh input step — the injected
      key-up sits in the input queue across the map-load CPU spike and
      the new map samples stale 'pressed' on its first movable frame
      (commits the moment `can_move` unlocks). Fixes: state dumps
      `transferring` ($game_temp.player_transferring, set by
      command_201 pre-swap); `_map_watchdog` releases on it ~10+ frames
      early + re-sends key_up for 300ms; settle now scoped to recent
      map changes (<90 frames, tracked via `_map_change_frame` in
      `state()`) or `can_move=False` — kills the per-walk ~0.2s stutter;
      `last` updates on target reach (verify false-positive fixed).
      Built+deployed `artifacts/Game_tas_v11.rgssad`.
- [x] **Phantom post-transfer step root-caused (TASv12)**: still
      happened on v11 — Scene_Map#update's inner loop runs
      `transfer_player` + first `$game_player.update` on the new map
      in the SAME frame, reusing the `Input.update` snapshot taken
      while the key was held. Unwinnable externally → game-side fix:
      `Scene_Map#transfer_player` aliased to set `$tas_mask_input=3`;
      `Game_Player` prepended `TASInputMask` swallows
      move_up/down/left/right while masked (`@move_route_forcing`
      exempt). Also `focus_window()` early-returns when already
      foreground — removes unconditional 50ms sleep per walk/press.
      Built+deployed `artifacts/Game_tas_v12.rgssad`.
- [x] **Detection-latency investigation (TASv13)**: user reported
      ~0.6-0.7s waits at map/dialog/oni checks. Added `+Nf` frame
      delta to `wait()` logs → showed only 3-8 frames elapse during
      ~0.65s map waits = game blocked inside synchronous map load,
      not channel lag. TASv13 instruments `push_state` with `tickms`
      → measured ≤3ms/frame (typically <1ms) vs 25ms frame budget
      at the 40fps cap → per-frame dump exonerated. `Dir.glob` now
      runs once/frame (Input.update's tick skips it). Stale
      `tas_req`/`tas_state.marshal.*` debris (piles up when Python
      polls while game is paused/closed) cleaned. Conclusion:
      remaining latency is engine-side event processing; fps swings
      19-40 observed are game hitches, not instrumentation.
      Built+deployed `artifacts/Game_tas_v13.rgssad`.
- [x] **File protocol removed entirely (TASv14)**: the marshal
      req/response channel (tas_req → tas_state.marshal.*) is gone —
      shm-only now. Rationale: a >2s shm stall means the game isn't
      ticking anyway, and the fallback made things worse (blocking
      get_state timeouts per poll + req-file storms + AV churn).
      Python: `get_state`/`_sweep_stale` deleted; `state()` returns
      None on stale (accessors keep last-good via `_last`); new
      `wait_state()` helper; `_poll_state` in GUI caches last-good.
      Game: `tick` is push-only (no Dir.glob at all), Input.update
      hook keeps only `input_tick`. Also fixed latent bug:
      `_shm_connect` cached failure permanently — Python starting
      before the game's shm_setup meant shm never engaged all
      session; now retries until the section appears.
      Built+deployed `artifacts/Game_tas_v14.rgssad`.
- [x] **Virtual input channel (TASv15)**: direct in-game input
      injection, bypassing OS key events entirely. Game reads a
      24-byte cmd block at shm offset 4MiB each `input_tick`
      (magic/seq/hold_mask u64/dir4/dir8); mask bits index
      TAS_KEYS order (= state `keynames`). `Input.press?/trigger?/
      dir4/dir8` alias-wrapped to OR virtual state; trigger? gets
      edge semantics via mask diff. Python: `vwrite/vpress/vrelease/
      vtap/vdir4/vdir8/vclear` in tas.py; taslib migrated — `tap`,
      `tap_until`, `spam`, `hold_until` use virtual keys, `walk`'s
      `_hold_dir` uses virtual dir4 (OS key_down only as fallback
      when shm is down). Deterministic frame-exact input, no
      focus/timing races.
      Built+deployed `artifacts/Game_tas_v15.rgssad`.
- [x] **Input.repeat? wrap (TASv16)**: menu cursors move on
      `Input.repeat?` (Window_Selectable#update_cursor, custom
      Scene_File) which TASv15 didn't override — virtual taps could
      never move title/load/save cursors. Emulates engine repeat:
      fires on first held frame, then every 6 frames after a
      20-frame delay.
- [x] **Scene_Item state export (TASv17)**: `item` block dumps the item
      menu — list cursor `iidx`, active window `iact`, entry count
      `imax`, target cursor `tidx`/`tact`, last-used `use`, full `list`
      (id/name/type/num/count/ok) and `tactors`. taslib:
      `item_state()/item_find()/item_goto()/item_use()/open_item_menu()`.
      The list is a 2-column grid (±1 col, ±2 row, no wrap) — `item_goto`
      fixes column parity first then steps rows, verified per tap.
- [x] **num_set repeat? fix (TASv18)**: virtual `repeat?` never fired
      inside `Window_InputNumber` (it calls repeat? multiple times per
      frame) — per-position batched cursor+digit taps with per-position
      seq/index verification, `_num_set_slow` per-step fallback.
      `reverse=True` mode: pos0 first, then last_nonzero→first_nonzero
      right-to-left, leading/trailing zeros skipped (`_num_positions`).
- [x] **Runtime var/switch writes (TASv19)**: `set_var(i, v)` /
      `set_switch(i, v)` write through a cmd-block slot the game applies
      on the next input tick; both confirm by read-back.
- [x] **Common-event context in `ev` export (TASv20)**: `running_event()`
      now reports `ce`/`cename` when a common event is the active
      context (command_117 call, autorun, parallel trigger).
- [x] **Event rx/ry real-position export (TASv21)**: events dump gains
      real pixel position `rx`/`ry` alongside tile `x`/`y`;
      `oni_events()` dicts gain `pos`/`rpos` — the cell_dodge gate
      heuristic branches on rx/ry/d.
- [x] **walk() overshoot fixes**: termination is signed progress along
      the walk axis (`prog >= tiles`), not exact `p == target` —
      state reads can skip tiles during event locks. The lock-wait
      (`can_move=False`) now evaluates the reached-condition every poll
      and releases the held key *inside* the lock, closing the
      "stops for event then walks one tile too far" bug. `d`/`dlg`
      shadowing bug fixed in the same loop.
- [x] **Self-switches export (TASv22)**: `ssw` = `{event_id: ['A'..'D']}`
      of ON self-switches, current map only (via
      `$game_self_switches.instance_variable_get(:@data)`). taslib
      `self_switch(event_id, ch)` — the reliable "safe code accepted"
      signal (command_123 is inverted in this build: `['A',0]` → ON;
      wrong codes keep var12, unlike maps 8/17 which reset it).
- [x] **Scene_Name export (TASv23)**: `namein` = `{name, nidx, max,
      iidx, ch}` from Window_NameEdit/Window_NameInput. taslib
      `name_input()` + `name_set(name)` — BFS-routes the 90-cell char
      grid (indices 90-139 = OK zone with distinct exits), clears the
      default buffer with B, verifies each char lands, confirms OK.
- [x] **Actors export fix (TASv24)**: `gp.members` doesn't exist in this
      build (`attr_reader :actors` only) — the block silently exported
      `[]` forever; GUI `name=` showed `-`. Now reads `gp.actors`.
- [x] **run_tas.py complete run**: 24 segments plate→blue_piece_3 +
      `seg_credits` (`--credits` flag, requires selection reaching the
      last segment). `--name <arg>` types a custom hero name on
      `--boot new`; six SECRET_NAMES (JMU/BLOCKMAN/SOUTHPARK/GODMODE/
      HIROSI/TIMER) gated behind `--cheat on`. Segments include safes
      (piano var16, basement 5376, doll var31 3-digit, studio 3045
      reverse), item-driven puzzles (screwdriver/doorknob, crate+statue,
      doll stones), and the intentional high-risk/high-reward oni
      dodges (`seq_mika_oni_dodge` <1% fail by design).
- [x] **killbox.py upgrades**: `WS_EX_NOACTIVATE` via EnumWindows
      toplevel pass (same as GUI — clicks never steal game focus),
      KILL TAS auto-calls `release_all()` (moved to tas.py: `vclear()`
      + OS key_ups — clears latched virtual hold masks a dead TAS
      leaves behind), KILL GAME chains kill_tas→release_all→kill_game.
      `run_tas.main` wraps the run in try/finally → `release_all()`.
- [x] **tas_gui.py upgrades**: `name=` replaces unused `gold=` (actor
      2 = hero), 3-column SWITCHES|VARIABLES|SELF-SWITCHES layout,
      var31 forced-visible with `!` prefix (`always={31}` — 0 is a
      valid value for it).
- [x] **Project-wide docstring/type-annotation pass**: every function
      in all 11 .py files now has a docstring + signature annotations
      (`-> bool`, `-> int | None`, etc.).
- [x] **Restored `rgssad_extract.py` + `ruby.py`** (deleted in the
      unused-file cleanup, brought back): extractor kept for re-unpacking
      `extracted/` from scratch; `ruby.py` kept as the memory-channel
      fallback (`RubyMem` typed readers, fixnum decode, RString info).
      Both docstring/annotation-clean.
- [x] **Local-variable type annotations**: ~580 `name: type = ...` /
      `self.x: type = ...` annotations across all 13 .py files via
      `_annotate_vars.py` (literal/signature/builtin inference — keeps
      canonical types internally, renders import aliases like `tk.Tk`,
      `deque`). Also fixed signatures that silently returned None:
      `shared_state`/`wait_state`/`_poll_state` -> `dict | None`,
      `map_id`/`trig`/`cmd_index`/`item_find`/`oni`/`oni_pos`/
      `oni_distance`/`trig_frame`/`find_game_window`/`switch_by_name`/
      `_name_route`/`fixnum`/`_shm_connect` -> `| None` where applicable.

- [x] **Self-contained game dir (TASv25)**: the live install moved from
      `Desktop\Giochi\aooni` into `game/` — `GAME_DIR` in `tas.py` and
      `build_tas_scripts.py` now resolve relative to the repo, the
      injected Ruby uses cwd-relative `tas_loaded.txt`/`tas_shm.txt`
      (`DIR = Dir.pwd`), `Audio/` + `Save*.rxdata` copied in, stale
      `Game.exe.lnk` removed. Deploy target is now `game/Game.rgssad`.

- [x] **run_tas.py CLI changes**: `--cheat` is now a bare flag (presence
      = on, absence = off; `on|off` value and `--no-cheat` removed).
      New `--speedrun`: sends a real OS `s` keypress (SendInput via
      `instrument.tap_key`, not the virtual-input channel) right after
      OK in the name-entry menu and at the end of every segment
      (credits excluded). Gated to `--boot new` + a full untruncated
      run (`sel == SEGMENTS` — no `--only`, no `--from`/`--to`
      truncation). New `--help` prints usage for all options.

- [x] **--speedrun LiveSplit integration**: `--speedrun` now launches the
      `.lss` run in `splits/` via `os.startfile` (shell association — no
      hardcoded LiveSplit path), kills any already-running LiveSplit
      first, waits for its window and pins it to 0,0 with `MoveWindow`
      (SetWindowPos fails on LiveSplit's window; it re-reads/re-pins
      until the rect holds at 0,0). After launch the game window is
      refocused so the title sequence isn't starved. `_os_tap` sends
      the OS `s` via SendInput without focusing the game so LiveSplit's
      global hotkeys receive it. `TAS` gained `on_watchdog_death` —
      run_tas passes `_kill_livesplit` so the timer dies with the TAS
      (os._exit bypasses finally blocks).

- [x] **--dev mode + window placement**: `--dev` spawns `tas_gui.py`
      docked to the right third of the screen (full height) and
      `killbox.py` top-center, then runs the TAS normally. Every
      `run_tas.py` invocation now centers the Game.exe window on the
      primary monitor (`MoveWindow`, size preserved). Watchdog death
      hook is now a composed cleanup: `_kill_livesplit` only under
      `--speedrun`, `_kill_dev_tools` (kills tas_gui/killbox by window
      pid) only under `--dev` — unrelated helper windows are ignored.

- [x] **--fullscreen flag**: after `ensure_game()` returns, sends a
      real OS `alt+enter` (SendInput — the RGSS player reads the combo
      at OS/DirectInput layer, not via virtual input), then polls ~5s
      for the window rect to cover the monitor. No-ops when the window
      already covers the screen (`--boot none` + already fullscreen).
      Skips `_center_game` when active. Incompatible with `--dev` and
      `--speedrun` (the game's odd aspect ratio makes the LiveSplit
      window cover half the screen in fullscreen).

- [x] **admin + high-priority launching**: `instrument.py` gained an
      elevation/priority block — `is_admin()` (IsUserAnAdmin),
      `set_priority(pid, class)` (OpenProcess + SetPriorityClass,
      non-fatal when the target is elevated, and we are not),
      `relaunch_elevated()` (ShellExecuteW 'runas' UAC relaunch of the
      current script, argv passthrough), plus PRIORITY_* constants and
      PRIORITY_NAMES. Entry points self-elevate then boost themselves:
      `run_tas.main` relaunches elevated unless `--no-admin` (warns and
      continues unelevated on UAC decline) and sets its own pid high;
      `tas_gui.main`, `killbox.main`, and `tas.py` do the same.
      `taslib.ensure_game` launches Game.exe and `set_priority`s it to
      high — needs this process elevated when the game is — and warns
      when it can't. Net effect: Game.exe and all TAS tooling run as
      admin at high priority by default.

- [x] **`TAS.oni_dodge(start, target)`**: the cell-corridor dodge moved
      out of `seg_cell_dodge`'s inline loop into taslib. `target` must
      be diagonally adjacent to `start`; the method waits for the
      player on `start`, then runs the gate/choose heuristic over the
      2x2 block until `pos() == target`. The rx/ry/d thresholds turned
      out to be block pixel boundaries (rx/ry = tile*128), so the
      rules are expressed relative to start/target in a normalized
      frame (target down-left of start); other diagonal orientations
      are handled by reflecting tile coords, oni rx/ry/d, and the
      chosen direction — only the canonical (8,6)->(7,7) corridor is
      verified live (3/3 slot-3 runs). `seg_cell_dodge` now does
      `walk up 2`, `walk right 1` onto start, `oni_dodge`, `walk down 5`.

- [x] **`oni_dodge` pred parameter**: `oni_dodge(start, target, pred=None,
      timeout=120)` — on reaching `target` it returns only when
      `pred(state)` also holds; a failing pred keeps the dodge alive
      and the dance resumes from `target` (which now has its own
      gate/choose rule — the previously unused {up,right}-style exit
      pair). `pred=None` is byte-for-byte the old behavior (verified
      1/1 slot-3 run). The target-tile gate/choose is reasoned, not
      corridor-verified — check live before relying on it.

- [x] **`oni_dodge` target-gate fix (live-tested with `pred=False`)**:
      the first `_gate_t`/`_choose_t` guess never fired in the
      endgame corridor state — the dodge stood still on `target`
      until the oni caught the player, then `wait` raised
      TimeoutError. `_gate_t` is now a pure safety gate (oni
      `dist >= 2`, leave only when not adjacent), `_choose_t` prefers
      the right column unless threatened, and a per-step gate
      TimeoutError logs + retries instead of aborting (bounded by the
      overall deadline). Verified live: the dodge now keeps cycling
      off `target` — a never-true pred still dies eventually (the
      corridor oni covers the block; inherent), but it moves and
      exits cleanly when the catch event shoves the player out.

- [x] **cell_dodge torn-read fix**: the gate predicate called
      `tas.oni()` (fresh shm read) while `choose` used the wait's
      older snapshot — the oni moves ~every 8 frames vs ~0.12s poll,
      so the gate could pass a tile ahead of the direction pick
      (rare death). `oni_dodge` evaluates gate and choose on the SAME
      snapshot. `walk()` also crashed on `st0=None` during shm stalls
      — now retries ~5s before raising.

- [x] **cell_dodge rewritten as `TAS.oni_dodge` (opposite-corner
      model)**: replaces the rx/ry/d corridor heuristic (which kept
      dying at the start tile — gate fired too late on the
      left-column approach lane). The oni stays diagonally opposed
      inside the 2x2 block; each tile maps to the two `d` values that
      bring it toward the player through the shared intermediates
      ({6,8}/{4,8}/{2,6}/{2,4} per corner). The dodge waits on
      `oni_dist <= 1` to engage (oni_pos commits at move start, so
      dist reads optimistic mid-slide), then per tile waits for
      `oni_dir in opposites[pos]` and walks `-d + 10` — the opposite
      exit. Gate and choose read the SAME wait-returned snapshot
      (torn-read fix kept). Optional `pred(state)` keeps the dodge
      alive on `target` until it holds; left-block/shoved-out exits
      cleanly; `timeout` raises TimeoutError. Verified live: 523
      gate cycles over the full 120s timeout with zero deaths.
      Helpers: `dir_s_to_i`/`dir_i_to_s` (RPG Maker dir int<->str),
      `oni_dist`/`oni_dir` (None-safe snapshot accessors).

- [x] **tas_gui --quiet under --dev**: `_place_dev_tools` now spawns
      `tas_gui.py --quiet` with stdout/stderr to DEVNULL; `tas_gui.main`
      honors `--quiet` by repointing sys.stdout/sys.stderr at devnull
      before the elevated relaunch check, so the flag propagates through
      `relaunch_elevated` (sys.argv passthrough) and silences `[poll]`/
      `[act]`/`[gui]` prints even in the elevated copy.

## Todo / next

- [ ] TAS movie recorder: log inputs + frame numbers per segment for
      replay/verification.
- [ ] Optional: richer dump fields (event positions, $game_temp, interpreter
      state, screen shake/fade) — edit `TAS_RUBY` + rebuild.
- [ ] Optional fallback: finish memory-offset mapping (`ruby.py`) in case
      injection ever needs bypassing.
