"""Build a patched Data/Scripts.rxdata with the TAS state-dump script appended.

Usage: python build_tas_scripts.py [out_path]
Default out: <game dir>/Data/Scripts.rxdata
"""

import os
import sys
import zlib
from typing import Any

from marshal_load import load_file, BStr, RPGObj, StructObj
from marshal_dump import marshal_dump

GAME_DIR: str = os.path.join(os.path.dirname(os.path.abspath(__file__)), "game")
DEFAULT_OUT: str = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                "artifacts", "Scripts_tas.rxdata")

TAS_RUBY: str = r'''
# ==== TAS state dump (injected) ====
File.open('tas_loaded.txt', 'w') {|f| f.write('TASv3 scripts loaded')}
$tas_n = 0
$tas_in = 0
$tas_fps = 0
$tas_fn0 = 0
$tas_fsec = Time.now.to_i
$tas_fsec0 = nil
$tas_trig = {}
$tas_down = []
$tas_keyerr = nil
$tas_frame_dirty = false
$tas_shm_addr = nil
$tas_shm_seq = 0
$tas_shm_mcpi = nil
$tas_vk = nil
$tas_vt = nil
$tas_vprev = 0
$tas_vrep = {}
$tas_vrepres = {}
$tas_vset_seq = 0
$tas_vdir4 = 0
$tas_vdir8 = 0
TAS_KEYS = []
begin
  Input.constants.each do |c|
    label = c.to_s
    next if label =~ /\A(STICK|MOUSE)/
    begin
      TAS_KEYS << [label, Input.const_get(label)]
    rescue
    end
  end
rescue
end
module TASDump
  DIR = Dir.pwd
  SHM_NAME = 'Local\\TAS_Shared'
  SHM_SIZE = 8 * 1024 * 1024
  SHM_MAGIC = 0x5F534154
  SHM_MAXPAY = SHM_SIZE - 16
  def self.frame_tick
    $tas_n += 1
    sec = Time.now.to_i
    if sec != $tas_fsec
      if $tas_fsec0
        d = sec - $tas_fsec0
        v = d > 0 ? ($tas_n - $tas_fn0).to_f / d : 0
        $tas_fps = (v == v && v >= 0 && v <= 240) ? v : 0
      end
      $tas_fn0 = $tas_n
      $tas_fsec0 = sec
      $tas_fsec = sec
    end
    $tas_frame_dirty = true
  end
  def self.input_tick
    $tas_in += 1
    dn = []
    TAS_KEYS.each do |label, kc|
      begin
        $tas_trig[label] = $tas_in if Input.trigger?(kc)
        dn << label if Input.press?(kc)
      rescue => e
        $tas_keyerr = e.class.to_s + ': ' + e.message unless $tas_keyerr
      end
    end
    $tas_down = dn
    cmd_read
  end
  CMD_OFF = 4 * 1024 * 1024
  CMD_MAGIC = 0x4D434154
  VSET_MAGIC = 0x56534554
  def self.cmd_read
    a = $tas_shm_addr
    return if a.nil? || a == 0 || $tas_shm_mcpi.nil?
    begin
      buf = "\0" * 24
      $tas_shm_mcpi.call(buf, a + CMD_OFF, 24)
      magic, _seq, lo, hi, d4, d8 = buf.unpack('V6')
      return unless magic == CMD_MAGIC
      hold = lo + hi * 4294967296
      edge = hold & ~$tas_vprev
      $tas_vprev = hold
      keys = {}
      trigs = {}
      TAS_KEYS.each_with_index do |(label, kc), i|
        next if i >= 64
        bit = 1 << i
        keys[kc] = true if hold & bit != 0
        trigs[kc] = true if edge & bit != 0
      end
      $tas_vk = keys
      $tas_vt = trigs
      $tas_vdir4 = d4 if d4 >= 0 && d4 <= 8
      $tas_vdir8 = d8 if d8 >= 0 && d8 <= 9
      # virtual repeat?: evaluate once per input_tick so every
      # repeat? call within the frame sees the same result.
      # (Window_InputNumber calls repeat? 2-3x per update — a
      # per-call counter consumes the edge on the condition check
      # and the digit change never fires.)
      $tas_vk.each_key do |kc|
        n = ($tas_vrep[kc] || 0) + 1
        $tas_vrep[kc] = n
        $tas_vrepres[kc] = (n == 1 || (n > 20 && (n - 20) % 6 == 0))
      end
      $tas_vrepres.keys.each do |kc|
        unless $tas_vk[kc]
          $tas_vrep[kc] = 0
          $tas_vrepres.delete(kc)
        end
      end
      # var/switch write channel (TASv19+): 20-byte block at
      # CMD_OFF+24 {magic, seq, kind, id, value}; applied once per
      # seq change. kind 1=$game_variables, 2=$game_switches.
      begin
        buf2 = "\0" * 20
        $tas_shm_mcpi.call(buf2, a + CMD_OFF + 24, 20)
        m2, s2, kind, vid, vval = buf2.unpack('V5')
        if m2 == VSET_MAGIC && s2 != $tas_vset_seq
          $tas_vset_seq = s2
          vval -= 4294967296 if vval > 2147483647
          if kind == 1 && vid > 0
            $game_variables[vid] = vval
          elsif kind == 2 && vid > 0
            $game_switches[vid] = (vval != 0)
          end
        end
      rescue
      end
    rescue
    end
  end
  def self.shm_setup
    k32 = Win32API.new('kernel32', 'CreateFileMappingA', 'IIIIIP', 'I')
    mapv = Win32API.new('kernel32', 'MapViewOfFile', 'IIIII', 'I')
    mcpi = Win32API.new('msvcrt', 'memcpy', 'PPI', 'I')
    h = k32.call(-1, 0, 4, 0, SHM_SIZE, SHM_NAME)
    raise 'CreateFileMapping failed' if h.nil? || h == 0
    a = mapv.call(h, 0xF001F, 0, 0, 0)
    raise 'MapViewOfFile failed' if a.nil? || a == 0
    $tas_shm_addr = a
    $tas_shm_mcpi = mcpi
    File.open(DIR + '/tas_shm.txt', 'w') {|f| f.write("ok addr=#{$tas_shm_addr}")}
  end

  def self.push_state
    a = $tas_shm_addr
    return if a.nil? || a == 0 || $tas_shm_mcpi.nil?
    t0 = Time.now
    data = Marshal.dump(build_state)
    ln = data.size
    return if ln > SHM_MAXPAY
    seq = $tas_shm_seq
    mc = $tas_shm_mcpi
    mc.call(a, [SHM_MAGIC, seq + 1, ln, 0].pack('V4'), 16)
    mc.call(a + 16, data, ln)
    mc.call(a, [SHM_MAGIC, seq + 2, ln, 0].pack('V4'), 16)
    $tas_shm_seq = seq + 2
    $tas_tick_ms = (Time.now - t0) * 1000
  end

  def self.build_state
    s = {}
    s['tl'] = 'TASv25'
      s['frame'] = $tas_n
      s['tickms'] = $tas_tick_ms || 0
      s['in'] = $tas_in
      s['fps'] = $tas_fps
      s['trig'] = $tas_trig
      s['down'] = $tas_down
      s['keyerr'] = $tas_keyerr
      s['keynames'] = TAS_KEYS.map {|l, _| l }
      begin
        s['scene'] = $scene.class.to_s
      rescue
        s['scene'] = '?'
      end
      begin
        # set by command_201 before the map swap — earliest transfer signal
        s['transferring'] = ($game_temp && $game_temp.player_transferring) ? 1 : 0
      rescue
      end
      if $game_map != nil
        s['map_id'] = $game_map.instance_variable_get(:@map_id)
        begin
          mi = $data_mapinfos[s['map_id']]
          s['map_name'] = mi.instance_variable_get(:@name)
        rescue
        end
        pl = $game_player
        s['player'] = {}
        s['player']['x'] = pl.x
        s['player']['y'] = pl.y
        s['player']['rx'] = pl.real_x
        s['player']['ry'] = pl.real_y
        s['player']['d'] = pl.direction
        begin
          s['player']['moving'] = pl.moving?
        rescue
          s['player']['moving'] = false
        end
        begin
          s['player']['msgmove'] = pl.messaging_moving ? true : false
        rescue
        end
        begin
          # Game_Player has no movable? in this build; replicate the
          # input gate from Game_Player#update: interpreter running,
          # forced move route, or message window showing. Transient
          # moving? is excluded (already exposed as player.moving).
          interp = $game_system.map_interpreter.running? ? true : false
          forcing = pl.instance_variable_get(:@move_route_forcing) ? true : false
          msgw = $game_temp && $game_temp.message_window_showing ? true : false
          s['player']['can_move'] = !(interp || forcing || msgw)
        rescue
          s['player']['can_move'] = nil
        end
        gp = $game_party
        begin
          s['gold'] = gp.gold
          s['steps'] = gp.steps
        rescue
        end
        begin
          s['vars'] = $game_variables.instance_variable_get(:@data)
          s['switches'] = $game_switches.instance_variable_get(:@data)
        rescue
        end
        s['actors'] = []
        begin
          for a in gp.actors
            h = {}
            begin; h['id'] = a.id; rescue; end
            begin; h['name'] = a.name; rescue; end
            begin; h['hp'] = a.hp; rescue; end
            begin; h['maxhp'] = a.maxhp; rescue; end
            begin; h['sp'] = a.sp; rescue; end
            s['actors'] << h
          end
        rescue
        end
        begin
          evs = []
          $game_map.events.each_value do |ev|
            h = {}
            begin; h['id'] = ev.id; rescue; end
            begin
              h['name'] = ev.instance_variable_get(:@event).name
            rescue
            end
            begin; h['x'] = ev.x; rescue; end
            begin; h['y'] = ev.y; rescue; end
            begin; h['d'] = ev.direction; rescue; end
            begin; h['moving'] = ev.moving? ? true : false; rescue; end
            begin; h['rx'] = ev.real_x; rescue; end
            begin; h['ry'] = ev.real_y; rescue; end
            begin; h['opacity'] = ev.opacity; rescue; end
            begin; h['through'] = ev.through ? true : false; rescue; end
            begin; h['erased'] = ev.instance_variable_get(:@erased) ? true : false; rescue; end
            begin; h['run'] = ev.starting ? true : false; rescue; end
            begin; h['attack'] = ev.collision_attack ? true : false; rescue; end
            begin
              b = ev.battler
              if b != nil
                hb = {}
                begin; hb['enemy_id'] = ev.enemy_id; rescue; end
                begin; hb['hp'] = b.hp; rescue; end
                begin; hb['dead'] = b.dead? ? true : false; rescue; end
                h['battler'] = hb
              end
            rescue
            end
            begin
              pg = ev.instance_variable_get(:@page)
              if pg != nil
                h['trigger'] = pg.trigger
                h['move_type'] = pg.move_type
                h['move_freq'] = pg.move_frequency
                begin; h['graphic'] = pg.graphic.character_name; rescue; end
              end
            rescue
            end
            evs << h
          end
          s['events'] = evs
        rescue
        end
        begin
          # self-switches ON for this map only: {event_id => ['A',...]}
          # keyed [map_id, event_id, 'A'..'D'] in $game_self_switches
          ss = {}
          $game_self_switches.instance_variable_get(:@data).each do |k, v|
            if v && k[0] == s['map_id']
              (ss[k[1]] ||= []) << k[2]
            end
          end
          s['ssw'] = ss
        rescue
        end
        begin
          s['timer'] = $game_system.timer_working ?
            ($game_system.timer / Graphics.frame_rate.to_f) : nil
        rescue
        end
      end
      begin
        gt = $game_temp
        d = {}
        if gt != nil
          d['open'] = gt.message_window_showing ? true : false
          d['text'] = gt.message_text
          d['choice'] = gt.choice_max.to_i > 0
          d['cancel'] = gt.choice_cancel_type.to_i > 0
        end
        d['ver'] = 1
        mw = nil
        begin
          mw = $scene.instance_variable_get(:@message_window)
        rescue
        end
        if mw != nil
          begin
            d['showing'] = mw.instance_variable_get(:@contents_showing) ? true : false
            p = mw.instance_variable_get(:@pause)
            d['wait'] = p != nil && p.visible ? true : false
            d['mid'] = mw.instance_variable_get(:@mid_stop) ? true : false
            nw = mw.instance_variable_get(:@input_number_window)
            d['num'] = nw != nil
            if nw != nil
              begin
                d['numval'] = nw.instance_variable_get(:@number)
                d['numidx'] = nw.instance_variable_get(:@index)
                d['numdigits'] = nw.instance_variable_get(:@digits_max)
                d['numvar'] = gt.num_input_variable_id
              rescue
              end
            end
            begin
              d['idx'] = mw.index if d['choice']
            rescue
            end
            begin
              d['skip'] = mw.skippable_now?
            rescue
            end
          rescue
          end
        end
        s['dlg'] = d
        if $game_map != nil
          begin
            s['event'] = $game_system.map_interpreter.running? ? true : false
          rescue
            begin
              s['event'] = $game_map.interpreter.running? ? true : false
            rescue => e2
              s['event'] = 'err:' + e2.class.to_s
            end
          end
          # 'ev': identify the active interpreter for display. Foreground
          # map interpreter first, then parallel event interpreters,
          # then parallel common events. Parallel contexts get par=true
          # so callers don't mistake them for input-blocking events.
          begin
            itp = nil
            par = false
            mi = $game_system.map_interpreter
            if mi != nil && mi.running?
              itp = mi
            else
              $game_map.events.each_value do |pev|
                i2 = pev.instance_variable_get(:@interpreter)
                if i2 != nil && i2.running?
                  itp = i2
                  par = true
                  break
                end
              end
              if itp.nil?
                ces = $game_map.instance_variable_get(:@common_events) || {}
                ces.each_value do |gce|
                  i2 = gce.instance_variable_get(:@interpreter)
                  if i2 != nil && i2.running?
                    itp = i2
                    par = true
                    break
                  end
                end
              end
            end
            if itp != nil
              # deepest running child interpreter is the active context
              # (command_117 common-event calls spawn child interpreters)
              100.times do
                ch = itp.instance_variable_get(:@child_interpreter)
                break if ch.nil? || !ch.running?
                itp = ch
              end
              evh = {}
              evh['par'] = true if par
              begin
                eid = itp.instance_variable_get(:@event_id) || 0
                if eid > 0
                  evh['eid'] = eid
                  gev = $game_map.events[eid]
                  if gev != nil
                    begin
                      evh['ename'] = gev.instance_variable_get(:@event).name
                    rescue
                    end
                  end
                end
              rescue
              end
              # common events carry no id in the interpreter — identify
              # by command-list object identity against $data_common_events
              begin
                lst = itp.instance_variable_get(:@list)
                $data_common_events.each_with_index do |ce, i|
                  next if ce.nil?
                  if ce.list.equal?(lst)
                    evh['ce'] = i
                    begin
                      evh['cename'] = ce.name
                    rescue
                    end
                    break
                  end
                end
              rescue
              end
              s['ev'] = evh unless evh.empty?
            end
          rescue
          end
        end
      rescue => e
        begin
          s['dlgerr'] = e.class.to_s + ': ' + e.message
        rescue
        end
      end
      begin
        cw = $scene.instance_variable_get(:@command_window)
        if cw != nil
          c = {}
          begin
            c['i'] = cw.index
          rescue
          end
          begin
            c['items'] = cw.instance_variable_get(:@commands)
          rescue
          end
          s['cmd'] = c unless c.empty?
        end
      rescue
      end
      begin
        # Scene_Item state (TASv17+): item list cursor/content, target
        # window, and the item chosen with C. Lets the TAS navigate the
        # menu deterministically instead of blind taps.
        if $scene.class.to_s == 'Scene_Item'
          iw = $scene.instance_variable_get(:@item_window)
          tw = $scene.instance_variable_get(:@target_window)
          it = {}
          if iw != nil
            begin; it['iidx'] = iw.index; rescue; end
            begin; it['iact'] = iw.active ? true : false; rescue; end
            begin; it['imax'] = iw.instance_variable_get(:@item_max); rescue; end
            begin
              data = iw.instance_variable_get(:@data) || []
              it['list'] = data.map do |o|
                h = {}
                begin; h['id'] = o.id; rescue; end
                begin; h['nm'] = o.name; rescue; end
                begin
                  if o.is_a?(RPG::Item)
                    h['ty'] = 'i'
                    h['num'] = $game_party.item_number(o.id)
                    begin
                      h['ok'] = $game_party.item_can_use?(o.id) ? true : false
                    rescue
                    end
                  elsif o.is_a?(RPG::Weapon)
                    h['ty'] = 'w'
                    h['num'] = $game_party.weapon_number(o.id)
                  else
                    h['ty'] = 'a'
                    h['num'] = $game_party.armor_number(o.id)
                  end
                rescue
                end
                begin; h['ce'] = o.common_event_id; rescue; end
                begin; h['sc'] = o.scope; rescue; end
                h
              end
            rescue
            end
          end
          if tw != nil
            begin; it['tidx'] = tw.index; rescue; end
            begin; it['tact'] = tw.active ? true : false; rescue; end
            begin; it['tvis'] = tw.visible ? true : false; rescue; end
            acts = []
            begin
              $game_party.actors.each do |a|
                ah = {}
                begin; ah['nm'] = a.name; rescue; end
                begin; ah['hp'] = a.hp; rescue; end
                begin; ah['mhp'] = a.maxhp; rescue; end
                acts << ah
              end
              it['tactors'] = acts
            rescue
            end
          end
          begin
            ui = $scene.instance_variable_get(:@item)
            it['use'] = ui.id if ui != nil && ui.respond_to?(:id)
          rescue
          end
          s['item'] = it
        end
      rescue
      end
      begin
        if defined?(Scene_File) && $scene.is_a?(Scene_File)
          fv = {}
          fv['index'] = $scene.instance_variable_get(:@file_index)
          wins = $scene.instance_variable_get(:@savefile_windows) || []
          fv['slots'] = wins.map do |w|
            sl = {}
            sl['exists'] = w.instance_variable_get(:@file_exist) ? true : false
            begin
              sl['sec'] = w.instance_variable_get(:@total_sec)
            rescue
            end
            begin
              sl['mtime'] = w.instance_variable_get(:@time_stamp).to_i
            rescue
            end
            sl
          end
          s['file'] = fv
        end
      rescue
      end
      begin
        # Scene_Name state (TASv23+): name buffer + cursors so the TAS
        # can enter a custom hero name deterministically.
        # namein = {'name': str, 'nidx': edit cursor, 'max': max chars,
        #           'iidx': char-grid cursor (90 = OK), 'ch': selected
        #           char or nil at OK}
        if defined?(Scene_Name) && $scene.is_a?(Scene_Name)
          ni = {}
          ew = $scene.instance_variable_get(:@edit_window)
          iw = $scene.instance_variable_get(:@input_window)
          if ew != nil
            begin; ni['name'] = ew.name; rescue; end
            begin; ni['nidx'] = ew.index; rescue; end
            begin; ni['max'] = $game_temp.name_max_char; rescue; end
          end
          if iw != nil
            begin; ni['iidx'] = iw.instance_variable_get(:@index); rescue; end
            begin; ni['ch'] = iw.character; rescue; end
          end
          s['namein'] = ni unless ni.empty?
        end
      rescue
      end
    s
  end

  def self.tick
    if $tas_frame_dirty
      $tas_frame_dirty = false
      begin
        push_state
      rescue => e
        $tas_shm_addr = nil
        begin
          File.open(DIR + '/tas_shm.txt', 'w') {|f| f.write('push err ' + e.class.to_s + ': ' + e.message)}
        rescue
        end
      end
    end
  end

  begin
    shm_setup
  rescue => e
    begin
      File.open(DIR + '/tas_shm.txt', 'w') {|f| f.write('setup err ' + e.class.to_s + ': ' + e.message)}
    rescue
    end
  end
end
module Graphics
  class << self
    alias_method :tas_update_orig, :update
    def update
      tas_update_orig
      TASDump.frame_tick
      TASDump.tick
    end
  end
end
module Input
  class << self
    alias_method :tas_input_orig, :update
    def update
      tas_input_orig
      TASDump.input_tick
    end
    alias_method :tas_in_press_o, :press?
    def press?(kc)
      tas_in_press_o(kc) || ($tas_vk && $tas_vk[kc] ? true : false)
    end
    alias_method :tas_in_trig_o, :trigger?
    def trigger?(kc)
      tas_in_trig_o(kc) || ($tas_vt && $tas_vt[kc] ? true : false)
    end
    alias_method :tas_in_dir4_o, :dir4
    def dir4
      ($tas_vdir4 && $tas_vdir4 != 0) ? $tas_vdir4 : tas_in_dir4_o
    end
    alias_method :tas_in_dir8_o, :dir8
    def dir8
      ($tas_vdir8 && $tas_vdir8 != 0) ? $tas_vdir8 : tas_in_dir8_o
    end
    # Menu cursors (Window_Selectable#update_cursor, Scene_File) move
    # on Input.repeat? — not covered by press?/trigger? overrides.
    # cmd_read precomputes the result once per input_tick (TASv18+),
    # so all repeat? calls in a frame agree — matching the real
    # engine's frame-consistent repeat?. Emulates engine repeat:
    # fire on first held frame, then every 6 frames after a
    # 20-frame delay (~0.5s at 40fps).
    alias_method :tas_in_rep_o, :repeat?
    def repeat?(kc)
      if $tas_vk && $tas_vk[kc]
        ($tas_vrepres && $tas_vrepres[kc]) ? true : false
      else
        tas_in_rep_o(kc)
      end
    end
  end
end
# ---- post-transfer input mask (TASv12) ----
# Scene_Map#update runs transfer_player and the first
# $game_player.update on the new map inside the SAME frame, reusing
# the Input.update snapshot taken while the direction key was still
# held — a phantom +1 step into the new room that no external key
# release can prevent. Mask player-initiated move_* calls for a few
# updates after each transfer; forced move routes are exempt.
class Scene_Map
  alias_method :tas_transfer_orig, :transfer_player
  def transfer_player
    $tas_mask_input = 3
    tas_transfer_orig
  end
end
# Ruby 1.8 (RMXP) has no Module#prepend — use alias_method chains.
# move_* live on Game_Character; guard with is_a?(Game_Player) so NPCs
# are unaffected by the mask.
class Game_Character
  [:move_up, :move_down, :move_left, :move_right].each do |mm|
    orig = "tas_mask_#{mm}"
    alias_method(orig, mm)
    define_method(mm) do |*args|
      masked = is_a?(Game_Player) && $tas_mask_input.to_i > 0 &&
               !@move_route_forcing
      send(orig, *args) unless masked
    end
  end
end
class Game_Player
  alias_method :tas_gp_update_orig, :update
  def update
    $tas_mask_input -= 1 if $tas_mask_input.to_i > 0
    tas_gp_update_orig
  end
end
# ==== end TAS ====
'''


def main() -> None:
    """Load Scripts.rxdata, inject the TAS_State entry before 'Main',
    and write the result to --out=<path> (default: game Data dir)."""
    src_rxdata: str = sys.argv[1] if len(sys.argv) > 1 and not sys.argv[1].startswith("--") else \
        "extracted/Data/Scripts.rxdata"
    out: str = DEFAULT_OUT
    for a in sys.argv[1:]:
        if a.startswith("--out="):
            out = a.split("=", 1)[1]

    obj: object | list[Any] | list[tuple[Any, Any | BStr, Any | BStr | bytes]] | tuple[Any] | tuple[tuple[Any, Any | BStr, Any | BStr | bytes]] | RPGObj | StructObj | BStr | bytes | dict[Any, Any] = load_file(src_rxdata)
    entries: list[tuple[int, bytes, bytes]] = [(int(e[0]), bytes(e[1]), bytes(e[2])) for e in obj]

    existing_ids: set[int] = {e[0] for e in entries}
    new_id: int = max(existing_ids) + 1
    while new_id in existing_ids:
        new_id += 1

    payload: bytes = zlib.compress(TAS_RUBY.encode("utf-8"), 9)
    title: bytes = b"TAS_State"
    new_entry: tuple[int, bytes, bytes] = (new_id, title, payload)

    # Must insert BEFORE the 'Main' script: Main starts the game loop when
    # eval'd, so anything after it never runs during gameplay.
    insert_at: int = len(entries)
    for i, e in enumerate(entries):
        if e[1] == b"Main":
            insert_at= i
            break
    entries.insert(insert_at, new_entry)

    data: bytes = marshal_dump(entries)
    os.makedirs(os.path.dirname(out), exist_ok=True)
    with open(out, "wb") as f:
        f.write(data)
    print(f"wrote {out} ({len(data)} bytes, {len(entries)} scripts, new id {new_id})")


if __name__ == "__main__":
    main()
