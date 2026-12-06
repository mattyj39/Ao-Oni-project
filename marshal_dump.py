"""Minimal Ruby Marshal 4.8 writer for the subset used by Scripts.rxdata:
arrays, fixnums, strings. No symlinks emitted (always valid).
"""

from typing import Any


def enc_long(v: int) -> bytes:
    """Marshal 'long' (signed 32-bit packed) encoding."""
    if v == 0:
        return b"\x00"
    if 0 < v <= 122:
        return bytes([v + 5])
    if -123 <= v < 0:
        return bytes([(v - 5) & 0xFF])
    if 123 <= v <= 0xFF:
        return b"\x01" + bytes([v])
    if 0x100 <= v <= 0xFFFF:
        return b"\x02" + v.to_bytes(2, "little")
    if 0x10000 <= v <= 0xFFFFFF:
        return b"\x03" + v.to_bytes(3, "little")
    if 0 <= v <= 0xFFFFFFFF:
        return b"\x04" + v.to_bytes(4, "little")
    if -256 <= v <= -124:
        return b"\xff" + (v & 0xFF).to_bytes(1, "little")
    if -32768 <= v <= -257:
        return b"\xfe" + (v & 0xFFFF).to_bytes(2, "little")
    if -0x800000 <= v <= -32769:
        return b"\xfd" + (v & 0xFFFFFF).to_bytes(3, "little")
    return b"\xfc" + (v & 0xFFFFFFFF).to_bytes(4, "little")


def enc_int(v: int) -> bytes:
    """Encode an int as a Marshal fixnum ('i' + packed long)."""
    return b"i" + enc_long(v)


def enc_string(data: bytes) -> bytes:
    """Encode raw bytes as a Marshal string ('"' + len + data)."""
    return b'"' + enc_long(len(data)) + data


def enc_array(items: list[None | bool | int | bytes | bytearray | str | list[Any] | tuple[Any] | dict[Any, Any]] |
                     tuple[None | bool | int | bytes | bytearray | str | list[Any] | tuple[Any] | dict[Any, Any]]) -> bytes:
    """Encode a list/tuple as a Marshal array ('[' + count + items)."""
    out: bytearray = bytearray(b"[")
    out += enc_long(len(items))
    for it in items:
        out += enc_value(it)
    return bytes(out)


def enc_value(v: None | bool | int | bytes | bytearray | str | list[Any] | tuple[Any] | dict[Any, Any]) -> bytes:
    """Encode one Python value as a Marshal 4.8 value (no links)."""
    if v is None:
        return b"0"
    if isinstance(v, bool) and v:
        return b"T"
    if isinstance(v, bool) and not v:
        return b"F"
    if isinstance(v, int):
        return enc_int(v)
    if isinstance(v, (bytes, bytearray)):
        return enc_string(bytes(v))
    if isinstance(v, str):
        return enc_string(v.encode("utf-8"))
    if isinstance(v, (list, tuple)):
        return enc_array(list(v))
    if isinstance(v, dict):
        out: bytearray = bytearray(b"{")
        out += enc_long(len(v))
        for k, val in v.items():
            out += enc_value(k)
            out += enc_value(val)
        return bytes(out)
    raise TypeError(f"cannot marshal {type(v)}")


def marshal_dump(obj: None | bool | int | bytes | bytearray | str | list[Any] | tuple[Any] | dict[Any, Any]) -> bytes:
    """Serialize `obj` to a complete Marshal 4.8 blob."""
    return b"\x04\x08" + enc_value(obj)
