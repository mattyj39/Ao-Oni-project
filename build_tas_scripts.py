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

with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "inject.rb"), "r") as file:
    TAS_RUBY: str = file.read()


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
