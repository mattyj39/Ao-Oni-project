"""Repack a RGSSAD v1 archive, replacing one file's contents.

Usage: python rgssad_repack.py <in.rgssad> <out.rgssad> <entry-name> <new-file>
Entry name uses backslashes, e.g. Data\\Scripts.rxdata
"""

import os
import struct
import sys

MAGIC: bytes = b"RGSSAD\x00"
DEFAULT_KEY: int = 0xDEADCAFE


def u32(x: int) -> int:
    """Mask to 32 bits (archive keys are uint32)."""
    return x & 0xFFFFFFFF


def rot(key: int) -> int:
    """Advance the XOR key: key = key*7 + 3 (mod 2^32)."""
    return u32(key * 7 + 3)


def read_entries(path: str) -> list[tuple[str, bytes]]:
    """Return ordered list of (name, data_bytes)."""
    entries: list[tuple[str, bytes]] = []
    with open(path, "rb") as f:
        header: bytes = f.read(8)
        if header[:7] != MAGIC or header[7] != 1:
            raise SystemExit(f"bad header: {header!r}")
        key: int = DEFAULT_KEY
        while True:
            raw_len: bytes = f.read(4)
            if len(raw_len) < 4:
                break
            name_len: int = struct.unpack("<I", raw_len)[0] ^ key
            key: int = rot(key)
            raw_name: bytes = f.read(name_len)
            name: bytearray = bytearray()
            for b in raw_name:
                name.append(b ^ (key & 0xFF))
                key: int = rot(key)
            filename: str = bytes(name).decode("cp1252")
            raw_size: bytes = f.read(4)
            size: int = struct.unpack("<I", raw_size)[0] ^ key
            key: int = rot(key)
            data_key: int = key
            data: bytes = f.read(size)
            if len(data) < size:
                raise SystemExit(f"truncated {filename!r}")
            kb: bytearray = bytearray(struct.pack("<I", data_key))
            out: bytearray = bytearray(size)
            for i, b in enumerate(data):
                out[i] = b ^ kb[i % 4]
                if i % 4 == 3:
                    data_key: int = rot(data_key)
                    kb: bytearray = bytearray(struct.pack("<I", data_key))
            entries.append((filename, bytes(out)))
    return entries


def enc_int(v: int, key: int) -> tuple[bytes, int]:
    """XOR-encode an uint32 with `key`; returns (bytes, next_key)."""
    return struct.pack("<I", u32(v) ^ key), rot(key)


def write_entries(path: str, entries: list[tuple[str, bytes]]) -> None:
    """Write (name, data) entries to a new RGSSAD v1 archive at `path`,
    re-deriving the rolling XOR key stream."""
    key: int = DEFAULT_KEY
    with open(path, "wb") as f:
        f.write(MAGIC + b"\x01")
        for filename, data in entries:
            name_b: bytes = filename.encode("cp1252")
            e, key = enc_int(len(name_b), key)
            f.write(e)
            for b in name_b:
                f.write(bytes([b ^ (key & 0xFF)]))
                key: int = rot(key)
            e, key = enc_int(len(data), key)
            f.write(e)
            # file data: 4-byte LE key cycling, rotate every 4 bytes
            dk: int = key
            kb: bytes = struct.pack("<I", dk)
            out: bytearray = bytearray(len(data))
            for i, b in enumerate(data):
                out[i] = b ^ kb[i % 4]
                if i % 4 == 3:
                    dk: int = rot(dk)
                    kb: bytes = struct.pack("<I", dk)
            f.write(out)


def main() -> None:
    """Replace one archive entry with a local file's contents."""
    if len(sys.argv) != 5:
        print(__doc__)
        sys.exit(1)
    src, dst, entry_name, new_file = sys.argv[1:5]
    entries: list[tuple[str, bytes]] = read_entries(src)
    print(f"read {len(entries)} entries")
    new_data: bytes = open(new_file, "rb").read()
    target: str = entry_name.replace("/", "\\")
    replaced: int = 0
    for i, (name, data) in enumerate(entries):
        if name.lower() == target.lower():
            entries[i] = (name, new_data)
            replaced += 1
            print(f"replaced {name} ({len(data)} -> {len(new_data)} bytes)")
    if replaced == 0:
        raise SystemExit(f"entry {target!r} not found")
    write_entries(dst, entries)
    print(f"wrote {dst} ({os.path.getsize(dst)} bytes)")


if __name__ == "__main__":
    main()
