"""First full TAS run for Ao Oni.

Sequence: launch/find game -> Scene_Title -> c -> Scene_Map ->
hold q (skip) -> Scene_Name -> up -> c -> hold q -> map 10
(first playable moment).

Usage: python run_tas.py
"""

import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from taslib import TAS, ensure_game  # noqa: E402


def main():
    g = ensure_game()
    tas = TAS()

    # 1. boot -> title
    tas.wait_scene("Scene_Title", timeout=120)
    print(">>> at title")

    # 2. confirm (new game) -> opening scene
    if tas.cmd_index() == 1:
        tas.tap("up")
    elif tas.cmd_index() == 2:
        tas.tap("down")
    tas.tap("c")
    print(">>> title confirm")

    # 3. opening cutscene (Scene_Map) -> skip with q -> name entry
    tas.wait_scene("Scene_Map", timeout=60)
    print(">>> cutscene started, skipping with q")
    tas.hold_until("q", lambda s: s.get("scene") == "Scene_Name",
                   timeout=180, what="Scene_Name")
    print(">>> name entry")

    # 4. cursor up, confirm name
    tas.tap("up")
    tas.tap("c")
    print(">>> name confirm")

    # 5. back to cutscene -> skip -> first playable map
    tas.hold_until("q", lambda s: s.get("map_id") == 10,
                   timeout=300, what="map 10")
    tas.hold_until("right", lambda s: s.get("map_id") == 11,
                   timeout=300, what="map 11")
    tas.walk(direction="up", tiles=6)
    tas.walk(direction="right", tiles=2)
    tas.tap("c")
    tas.wait_dialog_open()
    tas.skip_dialog()
    # 6. plate found
    tas.walk(direction="left", tiles=2)
    tas.walk(direction="down", tiles=6)
    tas.hold_until("left", lambda s: s.get("map_id") == 4,
                   timeout=300, what="map 4")
    tas.wait_dialog_open()
    tas.skip_dialog()
    tas.wait_dialog_open()
    tas.skip_dialog()
    tas.walk(direction="right", tiles=3)
    tas.hold_until("up", lambda s: s.get("map_id") == 13,
                   timeout=300, what="map 13")
    tas.walk(direction="up", tiles=2)
    tas.walk(direction="right", tiles=2)
    tas.tap("up")
    tas.wait_map(6)
    tas.walk(direction="up", tiles=7)
    tas.walk(direction="right", tiles=2)
    tas.spam("c", lambda s: tas.switch(16), timeout=60) # chair right
    tas.walk(direction="right", tiles=1)
    tas.tap("up")
    tas.tap("c")
    tas.wait_dialog_open()
    tas.skip_dialog()
    tas.walk(direction="left", tiles=3)
    tas.hold_until("down", lambda s: s.get("map_id") == 13,
                   timeout=300, what="map 13")
    tas.walk(direction="left", tiles=2)
    tas.hold_until("down", lambda s: s.get("map_id") == 4,
                   timeout=300, what="map 4")
    tas.hold_until("right", lambda s: s.get("map_id") == 10,
                   timeout=300, what="map 10")
    tas.walk(direction="right", tiles=3)
    tas.tap("up")
    tas.wait_dialog_open()
    tas.skip_dialog()
    tas.wait_map(1)
    tas.walk(direction="up", tiles=2)
    tas.walk(direction="left", tiles=10)
    tas.walk(direction="up", tiles=5)
    tas.tap("left")

    st = tas.state()
    print(">>> DONE: scene=%s map=%s pos=%s" % (
        st.get("scene"), st.get("map_id"), tas.pos()))


if __name__ == "__main__":
    main()
