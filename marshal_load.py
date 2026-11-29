"""Minimal Ruby Marshal 4.8 reader (pure Python).

Supports the subset used by RPG Maker XP .rxdata files:
  nil/true/false, fixnum, bignum, float, string, symbol, symbol-link,
  object-link, array, hash, struct, object, ivar wrapper, extended,
  uclass, userdef/usermarshal/data, regexp, module, class.
"""

import struct
import zlib


class Sym(str):
    "A Ruby symbol (kept distinct from String)."
    __slots__ = ()

    def __repr__(self):
        return f":{self}"


class BStr(bytes):
    """A Ruby String kept as raw bytes (may hold binary/zlib data)."""
    __slots__ = ()

    def __repr__(self):
        try:
            return repr(self.decode("utf-8"))
        except UnicodeDecodeError:
            return f"BStr({bytes(self)!r})"

    def text(self):
        return _decode(bytes(self))


class MarshalError(Exception):
    pass


def _decode(data: bytes) -> str:
    for enc in ("utf-8", "cp1252"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", "replace")


class Unpacked:
    """Wrapper for user-defined marshal payloads (_load/_dump)."""

    __slots__ = ("klass", "data")

    def __init__(self, klass, data):
        self.klass = klass
        if isinstance(data, RPGObj):
            self.data = data
        else:
            self.data = self._decode_known(klass, data)

    @staticmethod
    def _decode_known(klass, data: bytes):
        name = str(klass).split("::")[-1]
        if name == "Tone" and len(data) == 32:
            r, g, b, gray = struct.unpack("<4d", data)
            return f"Tone(r={r:g}, g={g:g}, b={b:g}, gray={gray:g})"
        return data

    def __repr__(self):
        if isinstance(self.data, RPGObj):
            return repr(self.data)
        if isinstance(self.data, str):
            return self.data
        return f"<{self.klass} {_decode(self.data)!r}>"


class StructObj:
    __slots__ = ("name", "members")

    def __init__(self, name, members):
        self.name = name
        self.members = members  # list of (Sym, value) in order

    def __repr__(self):
        return f"{self.name}({dict(self.members)!r})"


class RPGObj:
    """A Ruby object dumped as 'o' (or wrapped by 'I'/'e'/'C')."""

    __slots__ = ("klass", "ivars")

    def __init__(self, klass):
        self.klass = klass
        self.ivars = []  # list of (Sym, value)

    def __repr__(self):
        return f"{self.klass}({dict(self.ivars)!r})"

    def get(self, name):
        for k, v in self.ivars:
            if k == name:
                return v
        return None


_HANDLERS = {}


class Reader:
    def __init__(self, data: bytes):
        if data[:2] != b"\x04\x08":
            raise MarshalError(f"bad marshal header: {data[:2]!r}")
        self.buf = data
        self.pos = 2
        self.symbols = []   # 0-indexed symbol table
        self.objects = []   # 1-indexed object table

    # ---- low level ----
    def byte(self):
        if self.pos >= len(self.buf):
            raise MarshalError("unexpected EOF")
        b = self.buf[self.pos]
        self.pos += 1
        return b

    def read(self, n):
        if self.pos + n > len(self.buf):
            raise MarshalError("unexpected EOF")
        s = self.buf[self.pos:self.pos + n]
        self.pos += n
        return s

    def long(self):
        """Marshal 'long' (signed 32-bit, packed)."""
        c = self.byte()
        if c == 0:
            return 0
        if 1 <= c <= 4:
            return int.from_bytes(self.read(c), "little", signed=False)
        if 0xFC <= c <= 0xFF:
            n = 0x100 - c
            return int.from_bytes(self.read(n), "little", signed=True)
        s8 = c if c < 0x80 else c - 0x100
        return s8 - 5 if s8 > 0 else s8 + 5

    def bytes_seq(self):
        n = self.long()
        if n < 0:
            # string with instance variables follows: -(n) ivars then raw? rare;
            # treat magnitude as length
            raise MarshalError("negative string length (ivar-string) unsupported")
        return self.read(n)

    # ---- object table helpers ----
    def link_object(self, obj):
        self.objects.append(obj)
        return obj

    def link_symbol(self, sym):
        self.symbols.append(sym)
        return sym

    # ---- main dispatch ----
    def value(self):
        t = self.byte()
        h = self._handlers.get(t)
        if h is None:
            raise MarshalError(f"unknown type byte {t:#04x} at offset {self.pos - 1}")
        return h(self)

    _handlers = _HANDLERS

    @staticmethod
    def _reg(code):
        def deco(fn):
            _HANDLERS[code] = fn
            return fn
        return deco

    @_reg(ord("0"))
    def _nil(self):
        return None

    @_reg(ord("T"))
    def _true(self):
        return True

    @_reg(ord("F"))
    def _false(self):
        return False

    @_reg(ord("i"))
    def _fixnum(self):
        return self.long()

    @_reg(ord("l"))
    def _bignum(self):
        sign = self.byte()
        n = self.long() * 2
        data = self.read(n)
        v = int.from_bytes(data, "little", signed=False)
        return -v if sign == ord("-") else v

    @_reg(ord("f"))
    def _float(self):
        data = self.bytes_seq()
        try:
            return float(_decode(data))
        except ValueError:
            return struct.unpack(">d", data[:8])[0] if len(data) >= 8 else 0.0

    @_reg(ord('"'))
    def _string(self):
        obj = self.link_object(BStr(self.bytes_seq()))
        return obj

    @_reg(ord(":"))
    def _symbol(self):
        s = Sym(_decode(self.bytes_seq()))
        return self.link_symbol(s)

    @_reg(ord(";"))
    def _sym_link(self):
        idx = self.long()
        return self.symbols[idx]

    @_reg(ord("@"))
    def _obj_link(self):
        idx = self.long()
        return self.objects[idx - 1]

    @_reg(ord("["))
    def _array(self):
        obj = self.link_object([])
        for _ in range(self.long()):
            obj.append(self.value())
        return obj

    @_reg(ord("{"))
    def _hash(self):
        obj = self.link_object({})
        for _ in range(self.long()):
            k = self.value()
            v = self.value()
            obj[k] = v
        return obj

    @_reg(ord("S"))
    def _struct(self):
        name = self.value()
        obj = self.link_object(StructObj(name, []))
        for _ in range(self.long()):
            m = self.value()
            v = self.value()
            obj.members.append((m, v))
        return obj

    @_reg(ord("o"))
    def _object(self):
        klass = self.value()
        obj = self.link_object(RPGObj(klass))
        n = self.long()
        for _ in range(n):
            k = self.value()
            v = self.value()
            obj.ivars.append((k, v))
        return obj

    def _read_ivars(self):
        n = self.long()
        pairs = []
        for _ in range(n):
            k = self.value()
            v = self.value()
            pairs.append((k, v))
        return pairs

    @_reg(ord("I"))
    def _ivar(self):
        obj = self.value()
        pairs = self._read_ivars()
        if isinstance(obj, RPGObj):
            obj.ivars.extend(pairs)
            return obj
        if isinstance(obj, StructObj):
            obj.members.extend(pairs)
            return obj
        # generic: wrap in dict-like RPGObj
        wrap = RPGObj(Sym("__ivar_wrapper__"))
        wrap.ivars = [(Sym("__wrapped__"), obj)] + pairs
        return wrap

    @_reg(ord("e"))
    def _extended(self):
        obj = self.value()
        mod = self.value()
        # ignore singleton extension; keep object
        return obj

    @_reg(ord("E"))
    def _extended_old(self):
        return self._extended()

    @_reg(ord("C"))
    def _uclass(self):
        klass = self.value()
        obj = self.value()
        if isinstance(obj, RPGObj):
            obj.klass = klass
        return obj

    @_reg(ord("u"))
    def _userdef(self):
        klass = self.value()
        data = self.bytes_seq()
        return self.link_object(Unpacked(klass, data))

    @_reg(ord("U"))
    def _usermarshal(self):
        klass = self.value()
        obj = self.value()
        return Unpacked(klass, obj)

    @_reg(ord("d"))
    def _data(self):
        klass = self.value()
        data = self.bytes_seq()
        return self.link_object(Unpacked(klass, data))

    @_reg(ord("/"))
    def _regexp(self):
        data = self.bytes_seq()
        opts = self.long()
        return self.link_object(f"/{_decode(data)}/#{opts}")

    @_reg(ord("M"))
    def _module(self):
        return Sym(f"module:{self.value()}")

    @_reg(ord("c"))
    def _class(self):
        return Sym(f"class:{self.value()}")

    @_reg(ord("m"))
    def _module_old(self):
        return self._module()


def load(data: bytes):
    r = Reader(data)
    obj = r.value()
    return obj


def load_file(path):
    with open(path, "rb") as f:
        return load(f.read())
