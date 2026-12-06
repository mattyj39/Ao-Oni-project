"""Extract a RGSSAD version 1 archive (RPG Maker XP, Game.rgssad).

Format (per rpgmtool / community docs):
  header: "RGSSAD\0" + uint32 version (=1)
  per file:
    uint32 name_len   (XOR key, then key = key*7+3)
    name bytes        (each byte XOR (key & 0xFF), key rotates EVERY byte)
    uint32 file_size  (XOR key, then key rotates)
    file data         (4-byte LE key cycles over bytes, key rotates every 4 bytes)
Key starts at 0xDEADCAFE. Metadata key and per-file data key are independent streams.
"""

import os
import struct
import sys

MAGIC: bytes = b"RGSSAD\x00"  # 7-byte magic + 1-byte version = 8-byte header
DEFAULT_KEY: int = 0xDEADCAFE


def u32(x: int) -> int:
    """Mask to 32 bits (archive keys are uint32)."""
    return x & 0xFFFFFFFF


def rot(key: int) -> int:
    """Advance the XOR key: key = key*7 + 3 (mod 2^32)."""
    return u32(key * 7 + 3)


def main() -> None:
    """Extract every entry of the archive into <outdir>."""
    if len(sys.argv) < 3:
        print(f"usage: {sys.argv[0]} <archive.rgssad> <outdir>")
        sys.exit(1)

    archive_path: str = sys.argv[1]
    outdir: str = sys.argv[2]

    with open(archive_path, "rb") as f:
        header: bytes = f.read(8)
        if header[:7] != MAGIC or header[7] != 1:
            raise SystemExit(f"bad header: {header!r}")

        key: int = DEFAULT_KEY
        count: int = 0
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
            data_key: int = key  # data decryption uses its own stream from here

            data: bytes = f.read(size)
            if len(data) < size:
                raise SystemExit(f"truncated data for {filename!r}")

            # decrypt data: XOR with 4-byte LE key cycling, rotate every 4 bytes
            kb: bytearray = bytearray(struct.pack("<I", data_key))
            out: bytearray = bytearray(size)
            for i, b in enumerate(data):
                out[i] = b ^ kb[i % 4]
                if i % 4 == 3:
                    data_key: int = rot(data_key)
                    kb: bytearray = bytearray(struct.pack("<I", data_key))

            rel: str = filename.replace("\\", os.sep).lstrip("/\\")
            dest: str = os.path.join(outdir, rel)
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            with open(dest, "wb") as o:
                o.write(out)
            count += 1

    print(f"extracted {count} files to {outdir}")


if __name__ == "__main__":
    main()
