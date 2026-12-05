"""Dump RPG Maker XP .rxdata files (Ruby Marshal) to readable text.

Usage:
  python rxdata_dump.py <file.rxdata> [out.txt]
  python rxdata_dump.py --scripts <Scripts.rxdata> <outdir>
"""

import os
import sys
import zlib

from marshal_load import BStr, RPGObj, StructObj, Sym, Unpacked, load_file


def fmt_value(v, indent: int = 0) -> str:
    """Format a parsed Marshal object as indented, readable text."""
    pad = "  " * indent
    if isinstance(v, RPGObj):
        lines: list = [f"{pad}{v.klass} {{"]
        for k, val in v.ivars:
            lines.append(f"{pad}  {k} = {fmt_inline(val, indent + 2)}")
        lines.append(f"{pad}}}")
        return "\n".join(lines)
    if isinstance(v, StructObj):
        inner = ", ".join(f"{k}={fmt_inline(val, indent + 1)}" for k, val in v.members)
        return f"{pad}{v.name}({inner})"
    if isinstance(v, list):
        if not v:
            return "[]"
        lines: list = [f"{pad}["]
        for item in v:
            lines.append(f"{pad}  {fmt_value(item, indent + 1)}")
        lines.append(f"{pad}]")
        return "\n".join(lines)
    if isinstance(v, dict):
        if not v:
            return "{}"
        lines: list = [f"{pad}{{"]
        for k, val in v.items():
            lines.append(f"{pad}  {fmt_inline(k, indent + 1)} => {fmt_inline(val, indent + 1)}")
        lines.append(f"{pad}}}")
        return "\n".join(lines)
    return fmt_inline(v, indent)


def fmt_inline(v, indent: int = 0) -> str:
    """Format a value on one line where possible (nested structures
    get minimal indentation for their continuation lines)."""
    pad = "  " * indent
    if isinstance(v, (RPGObj, StructObj)):
        s: str = fmt_value(v, 0)
        if "\n" not in s:
            return s
        # multiline: indent subsequent lines
        first, *rest = s.split("\n")
        return first + "\n" + "\n".join(pad + l for l in rest)
    if isinstance(v, list):
        if not v:
            return "[]"
        inner = ", ".join(fmt_inline(x, indent + 1) for x in v)
        return f"[{inner}]"
    if isinstance(v, dict):
        if not v:
            return "{}"
        inner = ", ".join(f"{fmt_inline(k, indent + 1)} => {fmt_inline(val, indent + 1)}"
                          for k, val in v.items())
        return f"{{{inner}}}"
    if isinstance(v, BStr):
        return repr(v.text())
    if isinstance(v, bytes):
        return repr(v)
    return repr(v)


def is_scripts_db(obj) -> bool:
    """Heuristic: obj looks like Scripts.rxdata ([id, title, payload])."""
    return (isinstance(obj, list) and len(obj) > 0
            and all(isinstance(e, list) and len(e) == 3 for e in obj[:5]))


def extract_scripts(path: str, outdir: str) -> None:
    """Inflate every zlib-compressed script in Scripts.rxdata into
    <outdir>/<id>_<title>.rb plus an _index.txt."""
    obj = load_file(path)
    if not is_scripts_db(obj):
        print("warning: doesn't look like Scripts.rxdata", file=sys.stderr)
    os.makedirs(outdir, exist_ok=True)
    index: list = []
    for entry in obj:
        sid, title, payload = entry
        sid: int = int(sid)
        title: str = title.text() if isinstance(title, BStr) else str(title)
        raw: bytes = bytes(payload) if isinstance(payload, (BStr, bytes)) else b""
        try:
            src: str = zlib.decompress(raw).decode("utf-8", "replace")
        except zlib.error:
            src: str = raw.decode("utf-8", "replace")
        safe: str = "".join(c if c.isalnum() or c in "-_ " else "_" for c in title).strip() or "script"
        fname: str = f"{sid:03d}_{safe}.rb"
        with open(os.path.join(outdir, fname), "w", encoding="utf-8") as f:
            f.write(f"# id={sid} title={title!r}\n")
            f.write(src)
        index.append((sid, title, fname, len(src)))
    with open(os.path.join(outdir, "_index.txt"), "w", encoding="utf-8") as f:
        for sid, title, fname, size in index:
            f.write(f"{sid:4d}  {size:7d}  {fname}  {title}\n")
    print(f"extracted {len(index)} scripts to {outdir}")


def main() -> None:
    """CLI entry point — see module docstring for usage."""
    args = sys.argv[1:]
    if args and args[0] == "--scripts":
        extract_scripts(args[1], args[2])
        return
    if not args:
        print(__doc__)
        sys.exit(1)
    path = args[0]
    out = args[1] if len(args) > 1 else None
    obj = load_file(path)
    text: str = fmt_value(obj)
    if out:
        with open(out, "w", encoding="utf-8") as f:
            f.write(text + "\n")
        print(f"wrote {out}")
    else:
        print(text)


if __name__ == "__main__":
    main()
