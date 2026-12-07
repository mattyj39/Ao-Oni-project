"""Dump RPG Maker XP .rxdata files (Ruby Marshal) to readable text.

Usage:
  python rxdata_dump.py <file.rxdata> [out.txt]
  python rxdata_dump.py --scripts <Scripts.rxdata> <outdir>
"""

import os
import sys
import zlib
from typing import Any

from marshal_load import BStr, RPGObj, StructObj, load_file


def fmt_value(v: object | list[Any] | list[tuple[Any, Any | BStr, Any | BStr | bytes]] | tuple[Any] | tuple[tuple[Any, Any | BStr, Any | BStr | bytes]] | RPGObj | StructObj | BStr | bytes, indent: int = 0) -> str:
    """Format a parsed Marshal object as indented, readable text."""
    pad: str = "  " * indent
    if isinstance(v, RPGObj):
        lines: list[str] = [f"{pad}{v.klass} {{"]
        for k, val in v.ivars:
            lines.append(f"{pad}  {k} = {fmt_inline(val, indent + 2)}")
        lines.append(f"{pad}}}")
        return "\n".join(lines)
    if isinstance(v, StructObj):
        inner: str = ", ".join(f"{k}={fmt_inline(val, indent + 1)}" for k, val in v.members)
        return f"{pad}{v.name}({inner})"
    if isinstance(v, (list, tuple)):
        if not v:
            return "[]"
        lines: list[str] = [f"{pad}["]
        for item in v:
            lines.append(f"{pad}  {fmt_value(item, indent + 1)}")
        lines.append(f"{pad}]")
        return "\n".join(lines)
    if isinstance(v, dict):
        if not v:
            return "{}"
        lines: list[str] = [f"{pad}{{"]
        for k, val in v.items():
            lines.append(f"{pad}  {fmt_inline(k, indent + 1)} => {fmt_inline(val, indent + 1)}")
        lines.append(f"{pad}}}")
        return "\n".join(lines)
    return fmt_inline(v, indent)


def fmt_inline(v: RPGObj | StructObj | list[Any] | tuple[Any] | dict[Any, Any] | BStr | bytes, indent: int = 0) -> str:
    """Format a value on one line where possible (nested structures
    get minimal indentation for their continuation lines)."""
    pad: str = "  " * indent
    if isinstance(v, (RPGObj, StructObj)):
        s: str = fmt_value(v, 0)
        if "\n" not in s:
            return s
        # multiline: indent subsequent lines
        first, *rest = s.split("\n")
        return first + "\n" + "\n".join(pad + l for l in rest)
    if isinstance(v, (list, tuple)):
        if not v:
            return "[]"
        inner: str = ", ".join(fmt_inline(x, indent + 1) for x in v)
        return f"[{inner}]"
    if isinstance(v, dict):
        if not v:
            return "{}"
        inner: str = ", ".join(f"{fmt_inline(k, indent + 1)} => {fmt_inline(val, indent + 1)}"
                          for k, val in v.items())
        return f"{{{inner}}}"
    if isinstance(v, BStr):
        return repr(v.text())
    return repr(v)


def is_scripts_db(obj: object | list[Any] | tuple[Any]) -> bool:
    """Heuristic: obj looks like Scripts.rxdata ([id, title, payload])."""
    return (isinstance(obj, (list, tuple)) and len(obj) > 0
            and all(isinstance(e, (list, tuple)) and len(e) == 3 for e in obj[:5]))


def extract_scripts(path: str, outdir: str) -> None:
    """Inflate every zlib-compressed script in Scripts.rxdata into
    <outdir>/<id>_<title>.rb plus an _index.txt."""
    obj: object | list[Any] | list[tuple[Any, Any | BStr, Any | BStr | bytes]] | tuple[Any] | tuple[tuple[Any, Any | BStr, Any | BStr | bytes]] | RPGObj | StructObj | BStr | bytes | dict[Any, Any] = load_file(path)
    if not is_scripts_db(obj):
        print("warning: doesn't look like Scripts.rxdata", file=sys.stderr)
    os.makedirs(outdir, exist_ok=True)
    index: list[tuple[int, str, str, int]] = []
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
    args: list[str] = sys.argv[1:]
    if args and args[0] == "--scripts":
        extract_scripts(args[1], args[2])
        return
    if not args:
        print(__doc__)
        sys.exit(1)
    path: str = args[0]
    out: str | None = args[1] if len(args) > 1 else None
    obj: object | list[Any] | list[tuple[Any, Any | BStr, Any | BStr | bytes]] | tuple[Any] | tuple[tuple[Any, Any | BStr, Any | BStr | bytes]] | RPGObj | StructObj | BStr | bytes | dict[Any, Any] = load_file(path)
    text: str = fmt_value(obj)
    if out:
        with open(out, "w", encoding="utf-8") as f:
            f.write(text + "\n")
        print(f"wrote {out}")
    else:
        print(text)


if __name__ == "__main__":
    main()
