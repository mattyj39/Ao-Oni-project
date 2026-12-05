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
    __slots__: tuple = ()

    def __repr__(self):
        """Render as :name (Ruby symbol literal)."""
        return f":{self}"


class BStr(bytes):
    """A Ruby String kept as raw bytes (may hold binary/zlib data)."""
    __slots__: tuple = ()

    def __repr__(self):
        """Render as a quoted string when decodable, else raw bytes."""
        try:
            return repr(self.decode("utf-8"))
        except UnicodeDecodeError:
            return f"BStr({bytes(self)!r})"

    def text(self) -> str:
        """Decode the raw bytes as UTF-8 (cp1252 fallback)."""
        return _decode(bytes(self))


class MarshalError(Exception):
    pass


def _decode(data: bytes) -> str:
    """Decode bytes as UTF-8, falling back to cp1252 then replace."""
    for enc in ("utf-8", "cp1252"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", "replace")


class Unpacked:
    """Wrapper for user-defined marshal payloads (_load/_dump)."""

    __slots__: tuple[str, str] = ("klass", "data")

    def __init__(self, klass: str, data) -> None:
        """Wrap a _dump/_load payload; known classes (e.g. Tone) are
        decoded to readable strings, RPGObj payloads kept as-is."""
        self.klass: str = klass
        if isinstance(data, RPGObj):
            self.data = data
        else:
            self.data = self._decode_known(klass, data)

    @staticmethod
    def _decode_known(klass: str, data: bytes) -> object:
        """Decode known _dump payloads to readable strings (Tone, ...)."""
        name = str(klass).split("::")[-1]
        if name == "Tone" and len(data) == 32:
            r, g, b, gray = struct.unpack("<4d", data)
            return f"Tone(r={r:g}, g={g:g}, b={b:g}, gray={gray:g})"
        return data

    def __repr__(self):
        """Readable repr of the decoded payload."""
        if isinstance(self.data, RPGObj):
            return repr(self.data)
        if isinstance(self.data, str):
            return self.data
        return f"<{self.klass} {_decode(self.data)!r}>"


class StructObj:
    """A Ruby Struct: named type + ordered (member, value) pairs."""
    __slots__: tuple[str, str] = ("name", "members")

    def __init__(self, name, members: list) -> None:
        """`members` is a list of (Sym, value) in declaration order."""
        self.name = name
        self.members: list = members

    def __repr__(self):
        """Render as Name(member=value, ...)."""
        return f"{self.name}({dict(self.members)!r})"


class RPGObj:
    """A Ruby object dumped as 'o' (or wrapped by 'I'/'e'/'C')."""

    __slots__: tuple[str, str] = ("klass", "ivars")

    def __init__(self, klass) -> None:
        """`klass` is a Sym (class name); ivars fill in during parsing."""
        self.klass = klass
        self.ivars: list = []  # list of (Sym, value)

    def __repr__(self):
        """Render as ClassName({ivar: value, ...})."""
        return f"{self.klass}({dict(self.ivars)!r})"

    def get(self, name: str) -> object:
        """Look up an ivar by name (string or Sym); None if absent."""
        for k, v in self.ivars:
            if k == name:
                return v
        return None


_HANDLERS: dict = {}


class Reader:
    """Cursor over a Marshal 4.8 byte stream with symbol/object tables."""

    def __init__(self, data: bytes) -> None:
        """Initialize the cursor; verifies the 4.8 version header."""
        if data[:2] != b"\x04\x08":
            raise MarshalError(f"bad marshal header: {data[:2]!r}")
        self.buf: bytes = data
        self.pos: int = 2
        self.symbols: list = []   # 0-indexed symbol table
        self.objects: list = []   # 1-indexed object table

    # ---- low level ----
    def byte(self) -> int:
        """Read one byte; raises MarshalError at EOF."""
        if self.pos >= len(self.buf):
            raise MarshalError("unexpected EOF")
        b = self.buf[self.pos]
        self.pos += 1
        return b

    def read(self, n: int) -> bytes:
        """Read n bytes; raises MarshalError at EOF."""
        if self.pos + n > len(self.buf):
            raise MarshalError("unexpected EOF")
        s = self.buf[self.pos:self.pos + n]
        self.pos += n
        return s

    def long(self) -> int:
        """Marshal 'long' (signed 32-bit, packed)."""
        c: int = self.byte()
        if c == 0:
            return 0
        if 1 <= c <= 4:
            return int.from_bytes(self.read(c), "little", signed=False)
        if 0xFC <= c <= 0xFF:
            n: int = 0x100 - c
            return int.from_bytes(self.read(n), "little", signed=True)
        s8: int = c if c < 0x80 else c - 0x100
        return s8 - 5 if s8 > 0 else s8 + 5

    def bytes_seq(self) -> bytes:
        """Read a length-prefixed byte string (Marshal string payload)."""
        n: int = self.long()
        if n < 0:
            # string with instance variables follows: -(n) ivars then raw? rare;
            # treat magnitude as length
            raise MarshalError("negative string length (ivar-string) unsupported")
        return self.read(n)

    # ---- object table helpers ----
    def link_object(self, obj) -> object:
        """Register `obj` in the object-link table (for '@' backrefs)."""
        self.objects.append(obj)
        return obj

    def link_symbol(self, sym: Sym) -> Sym:
        """Register `sym` in the symbol-link table (for ';' backrefs)."""
        self.symbols.append(sym)
        return sym

    # ---- main dispatch ----
    def value(self) -> object:
        """Read one Marshal value: dispatch on the type byte."""
        t: int = self.byte()
        h = self._handlers.get(t)
        if h is None:
            raise MarshalError(f"unknown type byte {t:#04x} at offset {self.pos - 1}")
        return h(self)

    _handlers: dict = _HANDLERS

    @staticmethod
    def _reg(code: int) -> callable:
        """Decorator: register a type-byte handler in _HANDLERS."""
        def deco(fn) -> callable:
            """Register `fn` as the handler for type byte `code`."""
            _HANDLERS[code] = fn
            return fn
        return deco

    @_reg(ord("0"))
    def _nil(self) -> None:
        """Type '0': nil."""
        return None

    @_reg(ord("T"))
    def _true(self) -> bool:
        """Type 'T': true."""
        return True

    @_reg(ord("F"))
    def _false(self) -> bool:
        """Type 'F': false."""
        return False

    @_reg(ord("i"))
    def _fixnum(self) -> int:
        """Type 'i': fixnum (packed long)."""
        return self.long()

    @_reg(ord("l"))
    def _bignum(self) -> int:
        """Type 'l': bignum (sign byte + length*2 little-endian digits)."""
        sign: int = self.byte()
        n: int = self.long() * 2
        data: bytes = self.read(n)
        v = int.from_bytes(data, "little", signed=False)
        return self.link_object(-v if sign == ord("-") else v)

    @_reg(ord("f"))
    def _float(self) -> float:
        """Type 'f': float (ASCII text, or 8-byte big-endian fallback)."""
        data: bytes = self.bytes_seq()
        try:
            v: float = float(_decode(data))
        except ValueError:
            v: float = struct.unpack(">d", data[:8])[0] if len(data) >= 8 else 0.0
        return self.link_object(v)

    @_reg(ord('"'))
    def _string(self) -> BStr:
        """Type '\"': string -> BStr (registered for '@' links)."""
        obj = self.link_object(BStr(self.bytes_seq()))
        return obj

    @_reg(ord(":"))
    def _symbol(self) -> Sym:
        """Type ':': symbol -> Sym (registered for ';' links)."""
        s: Sym = Sym(_decode(self.bytes_seq()))
        return self.link_symbol(s)

    @_reg(ord(";"))
    def _sym_link(self) -> Sym:
        """Type ';': symbol back-reference into the symbol table."""
        idx: int = self.long()
        return self.symbols[idx]

    @_reg(ord("@"))
    def _obj_link(self) -> object:
        """Type '@': object back-reference (0-indexed into objects)."""
        idx: int = self.long()
        if idx < 0 or idx >= len(self.objects):
            raise MarshalError(f"object link out of range: {idx}")
        return self.objects[idx]

    @_reg(ord("["))
    def _array(self) -> list:
        """Type '[': array of `long`-counted values."""
        obj = self.link_object([])
        for _ in range(self.long()):
            obj.append(self.value())
        return obj

    @_reg(ord("{"))
    def _hash(self) -> dict:
        """Type '{': hash of `long`-counted key/value pairs."""
        obj = self.link_object({})
        for _ in range(self.long()):
            k = self.value()
            v = self.value()
            obj[k] = v
        return obj

    @_reg(ord("S"))
    def _struct(self) -> StructObj:
        """Type 'S': Ruby Struct -> StructObj."""
        name = self.value()
        obj = self.link_object(StructObj(name, []))
        for _ in range(self.long()):
            m = self.value()
            v = self.value()
            obj.members.append((m, v))
        return obj

    @_reg(ord("o"))
    def _object(self) -> RPGObj:
        """Type 'o': plain object -> RPGObj (class + ivar pairs)."""
        klass = self.value()
        obj = self.link_object(RPGObj(klass))
        n: int = self.long()
        for _ in range(n):
            k = self.value()
            v = self.value()
            obj.ivars.append((k, v))
        return obj

    def _read_ivars(self) -> list:
        """Read n (key, value) pairs following an 'I' wrapper."""
        n: int = self.long()
        pairs: list = []
        for _ in range(n):
            k = self.value()
            v = self.value()
            pairs.append((k, v))
        return pairs

    @_reg(ord("I"))
    def _ivar(self) -> object:
        """Type 'I': object with instance variables appended."""
        obj = self.value()
        pairs: list = self._read_ivars()
        if isinstance(obj, RPGObj):
            obj.ivars.extend(pairs)
            return obj
        if isinstance(obj, StructObj):
            obj.members.extend(pairs)
            return obj
        # generic: wrap in dict-like RPGObj
        wrap: RPGObj = RPGObj(Sym("__ivar_wrapper__"))
        wrap.ivars = [(Sym("__wrapped__"), obj)] + pairs
        return wrap

    @_reg(ord("e"))
    def _extended(self) -> object:
        """Type 'e': extended module (singleton class) — ignored."""
        obj = self.value()
        mod = self.value()
        # ignore singleton extension; keep object
        return obj

    @_reg(ord("E"))
    def _extended_old(self) -> object:
        """Type 'E': legacy extended-module marker — ignored."""
        return self._extended()

    @_reg(ord("C"))
    def _uclass(self) -> object:
        """Type 'C': user class — re-tags the wrapped object's class."""
        klass = self.value()
        obj = self.value()
        if isinstance(obj, RPGObj):
            obj.klass = klass
        return obj

    @_reg(ord("u"))
    def _userdef(self) -> Unpacked:
        """Type 'u': user-defined _dump — raw bytes -> Unpacked."""
        klass = self.value()
        data: bytes = self.bytes_seq()
        return self.link_object(Unpacked(klass, data))

    @_reg(ord("U"))
    def _usermarshal(self) -> Unpacked:
        """Type 'U': user-defined marshal — nested value -> Unpacked."""
        klass = self.value()
        obj = self.value()
        return Unpacked(klass, obj)

    @_reg(ord("d"))
    def _data(self) -> Unpacked:
        """Type 'd': Data class wrapper — raw bytes -> Unpacked."""
        klass = self.value()
        data: bytes = self.bytes_seq()
        return self.link_object(Unpacked(klass, data))

    @_reg(ord("/"))
    def _regexp(self) -> str:
        """Type '/': regexp -> readable '/pat/opts' string."""
        data: bytes = self.bytes_seq()
        opts: int = self.long()
        return self.link_object(f"/{_decode(data)}/#{opts}")

    @_reg(ord("M"))
    def _module(self) -> Sym:
        """Type 'M': module reference -> Sym('module:Name')."""
        return Sym(f"module:{self.value()}")

    @_reg(ord("c"))
    def _class(self) -> Sym:
        """Type 'c': class reference -> Sym('class:Name')."""
        return Sym(f"class:{self.value()}")

    @_reg(ord("m"))
    def _module_old(self) -> Sym:
        """Type 'm': legacy module reference."""
        return self._module()


def load(data: bytes) -> object:
    """Parse a complete Marshal 4.8 blob into Python objects."""
    r: Reader = Reader(data)
    obj = r.value()
    return obj


def load_file(path: str) -> object:
    """Load and parse a .rxdata/.marshal file."""
    with open(path, "rb") as f:
        return load(f.read())
