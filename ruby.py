"""Ruby 1.8 (RGSSXP, 32-bit) heap exploration helpers."""

import struct

from instrument import Game


class RubyMem:
    """Typed memory readers over the game process (Ruby 1.8, 32-bit).

    Wraps a Game handle; addresses are raw process virtual addresses.
    """

    def __init__(self, exe_name: str = "Game.exe") -> None:
        """Attach to the running Game.exe process."""
        self.g: Game = Game(exe_name)

    def close(self) -> None:
        """Release the process handle."""
        self.g.close()

    # ---- raw ----
    def u8(self, a: int) -> int:
        """Read one unsigned byte at `a`."""
        return self.g.read(a, 1)[0]

    def u16(self, a: int) -> int:
        """Read a little-endian uint16 at `a`."""
        return struct.unpack("<H", self.g.read(a, 2))[0]

    def u32(self, a: int) -> int:
        """Read a little-endian uint32 (Ruby VALUE/pointer) at `a`."""
        return struct.unpack("<I", self.g.read(a, 4))[0]

    def i32(self, a: int) -> int:
        """Read a little-endian int32 at `a`."""
        return struct.unpack("<i", self.g.read(a, 4))[0]

    def bytes(self, a: int, n: int) -> bytes:
        """Read n raw bytes at `a`."""
        return self.g.read(a, n)

    # noinspection PyTypeHints
    def cstr(self, a: int, maxlen: int = 256) -> bytes:
        """Read a NUL-terminated C string at `a` (up to maxlen bytes)."""
        data: bytes = self.g.read(a, maxlen)
        return data.split(b"\x00")[0]

    def fixnum(self, a: int) -> int | None:
        """Decode a Ruby 1.8 fixnum VALUE at address 'a'."""
        v: int = self.u32(a)
        if v & 1:
            return (v - 1) // 2 if v < 0x80000000 else -((~v & 0xFFFFFFFF) - 1) // 2 - 1
        return None  # not a fixnum (heap ptr / flonum / special)

    # ---- pointer scan ----
    # noinspection PyProtectedMember
    def find_ptr_to(self, target: int, max_results: int = 200) -> list[int]:
        """Find all addresses containing a u32 == target."""
        needle: bytes = struct.pack("<I", target)
        return self.g._scan(needle, max_results)

    # noinspection PyTypeHints,PyProtectedMember
    def find_bytes(self, needle: bytes, max_results: int = 200) -> list[int]:
        """Find all addresses containing the byte pattern `needle`."""
        return self.g._scan(needle, max_results)

    # ---- ruby objects ----
    def dump(self, addr: int, n: int = 8, base: int = None) -> None:
        """Hex-dump n words starting at `addr`, flagging pointer-looking
        values. `base` overrides the printed start address."""
        base: int = addr if base is None else base
        data: bytes = self.g.read(addr, n * 4)
        for i in range(n):
            v = struct.unpack("<I", data[i * 4:i * 4 + 4])[0]
            note: str = ""
            if 0x10000 < v < 0x7FFFFFFF:
                note: str = " ptr?"
            print(f"  {base + i * 4:#010x}: {v:#010x}{note}")

    def string_obj_info(self, obj_addr: int) -> tuple[int, int, int, int]:
        """If obj_addr is an RString slot, return (len, ptr)."""
        flags: int = self.u32(obj_addr)
        klass: int = self.u32(obj_addr + 4)
        length: int = self.i32(obj_addr + 8)
        ptr: int = self.u32(obj_addr + 12)
        return flags, klass, length, ptr
