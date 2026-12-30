"""Tolerant encoding and decoding of RSCP items.

pye3dc cannot decode an answer once it contains a single tag that is missing in its tag
table, so one new tag in a firmware update makes the complete answer unreadable. The
items in here keep unknown tags as well as the exact bytes of each value. This way, data
read from the E3DC can be changed at one spot and written back otherwise untouched.

This module must not import Home Assistant, so that it can be used stand-alone.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, replace
from datetime import UTC, datetime
import math
import struct
from typing import Any, Final

from e3dc._rscpTags import RscpError, RscpTag, RscpType

from .rscp_tags import EXTRA_TAGS, VALUE_TYPES

_HEADER: Final = struct.Struct("<IBH")
_FRAME_HEADER_SIZE: Final = 18
_FRAME_CRC_SIZE: Final = 4
_TIMESTAMP: Final = struct.Struct("<qi")
_NUMBERS: Final[dict[int, struct.Struct]] = {
    RscpType.Bool.value: struct.Struct("<?"),
    RscpType.Char8.value: struct.Struct("<b"),
    RscpType.UChar8.value: struct.Struct("<B"),
    RscpType.Int16.value: struct.Struct("<h"),
    RscpType.Uint16.value: struct.Struct("<H"),
    RscpType.Int32.value: struct.Struct("<i"),
    RscpType.Uint32.value: struct.Struct("<I"),
    RscpType.Int64.value: struct.Struct("<q"),
    RscpType.Uint64.value: struct.Struct("<Q"),
    RscpType.Float32.value: struct.Struct("<f"),
    RscpType.Double64.value: struct.Struct("<d"),
}
_FLOATS: Final = (RscpType.Float32.value, RscpType.Double64.value)
_BYTES: Final = (RscpType.ByteArray.value, RscpType.Bitfield.value)

_TAG_NAMES: Final[dict[int, str]] = {**EXTRA_TAGS, **{t.value: t.name for t in RscpTag}}
_TAG_VALUES: Final[dict[str, int]] = {name: tag for tag, name in _TAG_NAMES.items()}
_TYPE_NAMES: Final[dict[int, str]] = {t.value: t.name for t in RscpType}
_TYPES: Final = {t.name.upper(): t for t in RscpType} | {"NONE": RscpType.NoneType}
_ERROR_NAMES: Final[dict[int, str]] = {e.value: e.name for e in RscpError}

# Words that turn a request into a command, even if it is sent without a value.
_ACTION_WORDS: Final = frozenset(
    """ABORT ACTIVATE ADD ADJUST APPEND APPLY ASSEMBLY ASSOCIATE BOOST BROADCAST
    CALIBRATE CALIBRATION CANCEL CHANGE CHECK CHK CLEAN CLEAR CLOSE COMMAND CONFIGURE
    CONFIRM CONNECT COPY COUPLE CREATE DEACTIVATE DEBUG DELETE DETECT DIAGNOSE DISABLE
    DISCONNECT DOWNLOAD ENABLE EXEC EXECUTE FIND FINISH FLASH FORCE HANDLE IDENTIFY
    INIT INJECT INSERT INSTALL INSTANT LEARN LEAVE LOCK MAKE MARK MOVE OPEN OVERRIDE
    PAIR PING PROC PUSH REBOOT RECOVERY REGISTER REMOVE RENAME RESET RESTART RESYNC
    RETRY RM RUN SCRIPT SEARCH SEND SET SHELL SHOW SHUTDOWN START STOP STORE SUBMIT
    SWITCH SYNC TEST TRAINING TRANSFER TRIGGER UNICAST UNLOCK UNPAIR UNREGISTER UPDATE
    UPLOAD VACUUM VERIFY WIPE WRITE""".split()
)


class RscpRequestError(Exception):
    """The E3DC answered a request with an RSCP error."""

    def __init__(self, tag: int, code: str) -> None:
        """Remember the RSCP error code."""
        super().__init__(f"{tag_name(tag)}: {code}")
        self.code = code


def tag_name(tag: int) -> str:
    """Return the name of a tag or its number if it is unknown."""
    return _TAG_NAMES.get(tag, f"0x{tag:08X}")


def parse_tag(tag: int | str) -> int:
    """Convert a tag given as number, hex number or name to its number."""
    if isinstance(tag, str):
        name = tag.strip().upper().removeprefix("TAG_")
        if name in _TAG_VALUES:
            return _TAG_VALUES[name]
        try:
            tag = int(name, 0)
        except ValueError:
            raise ValueError(f"unknown RSCP tag {tag}") from None
    if isinstance(tag, bool) or not 0 <= tag <= 0xFFFFFFFF:
        raise ValueError(f"invalid RSCP tag {tag}")
    return tag


def frame_size(data: bytes) -> int | None:
    """Return the size of the frame at the beginning of data, None if not yet known."""
    if len(data) < _FRAME_HEADER_SIZE:
        return None
    # Magic number and control flags are the only big endian values in RSCP
    magic, ctrl = struct.unpack_from(">HH", data)
    if magic != 0xE3DC:
        raise ValueError("received data is no RSCP frame")
    size = _FRAME_HEADER_SIZE + struct.unpack_from("<H", data, 16)[0]
    return size + _FRAME_CRC_SIZE if ctrl & 0x0010 else size


@dataclass(frozen=True)
class RscpItem:
    """A single RSCP item: either a container with children or a plain value."""

    tag: int
    type: int = RscpType.NoneType.value
    raw: bytes = b""
    children: tuple[RscpItem, ...] = ()

    @classmethod
    def container(cls, tag: int, children: Iterable[RscpItem]) -> RscpItem:
        """Create a container."""
        return cls(tag, RscpType.Container.value, children=tuple(children))

    @classmethod
    def plain(cls, tag: int, rscp_type: int, value: Any) -> RscpItem:
        """Create an item from a Python value, raises ValueError if it doesn't fit."""
        return cls(tag, rscp_type, _encode_value(rscp_type, value))

    @classmethod
    def decode(cls, data: bytes | memoryview) -> RscpItem:
        """Decode a single item, additional data behind it is ignored."""
        if len(data) < _HEADER.size:
            raise ValueError("truncated RSCP item")
        tag, rscp_type, length = _HEADER.unpack_from(data)
        content = memoryview(data)[_HEADER.size : _HEADER.size + length]
        if len(content) < length:
            raise ValueError(f"truncated RSCP item {tag_name(tag)}")
        if rscp_type != RscpType.Container.value:
            return cls(tag, rscp_type, bytes(content))

        children: list[RscpItem] = []
        while content:
            children.append(cls.decode(content))
            content = content[children[-1].size :]
        return cls.container(tag, children)

    def encode(self) -> bytes:
        """Encode the item including all of its children."""
        content = self.raw + b"".join(child.encode() for child in self.children)
        if len(content) > 0xFFFF:
            raise ValueError(f"{tag_name(self.tag)} is too long")
        return _HEADER.pack(self.tag, self.type, len(content)) + content

    @property
    def size(self) -> int:
        """Return the encoded size in bytes."""
        return _HEADER.size + len(self.raw) + sum(c.size for c in self.children)

    def find(self, tag: int) -> RscpItem | None:
        """Return the first direct child with the given tag."""
        return next((child for child in self.children if child.tag == tag), None)

    def with_child(self, new: RscpItem) -> RscpItem:
        """Return a copy in which the direct child with the same tag is replaced."""
        return replace(
            self,
            children=tuple(new if c.tag == new.tag else c for c in self.children),
        )

    @property
    def error(self) -> str | None:
        """Return the error code if the E3DC answered with an error."""
        return self.value if self.type == RscpType.Error.value else None

    @property
    def value(self) -> Any:
        """Return the value in a form that can be serialized to JSON."""
        if self.type in _NUMBERS:
            number = _NUMBERS[self.type]
            if len(self.raw) != number.size:
                return self.raw.hex()
            value = number.unpack(self.raw)[0]
            if self.type not in _FLOATS:
                return value
            if not math.isfinite(value):
                return None
            # Float32 has 7 significant digits: 54.3 instead of 54.29999923706055
            return float(f"{value:.7g}") if number.size == 4 else value
        if self.type == RscpType.NoneType.value:
            return None
        if self.type == RscpType.CString.value:
            return self.raw.decode("utf-8", "replace").rstrip("\x00")
        if self.type == RscpType.Container.value:
            return [child.as_dict() for child in self.children]
        if self.type == RscpType.Error.value:
            code = int.from_bytes(self.raw, "little")
            return _ERROR_NAMES.get(code, f"RSCP_ERR_0x{code:X}")
        if self.type == RscpType.Timestamp.value and len(self.raw) == _TIMESTAMP.size:
            seconds = _TIMESTAMP.unpack(self.raw)[0]
            if not 0 <= seconds < 253402300800:  # not set or beyond the year 9999
                return None
            return datetime.fromtimestamp(seconds, UTC).isoformat()
        return self.raw.hex()

    def as_dict(self) -> dict[str, Any]:
        """Return the item including all of its children as nested dictionaries."""
        return {
            "tag": tag_name(self.tag),
            "type": _TYPE_NAMES.get(self.type, f"0x{self.type:02X}"),
            "value": self.value,
        }


def _encode_value(rscp_type: int, value: Any) -> bytes:
    """Encode a plain value, raises ValueError if it doesn't match the type."""
    try:
        if rscp_type == RscpType.NoneType.value:
            if value is not None:
                raise ValueError("no value allowed")
            return b""
        if rscp_type == RscpType.Bool.value:
            if value not in (True, False):
                raise ValueError("true or false expected")
            return bytes([value])
        if rscp_type in _FLOATS:
            if not math.isfinite(float(value)):
                raise ValueError("finite number expected")
            return _NUMBERS[rscp_type].pack(float(value))
        if rscp_type in _NUMBERS:
            if isinstance(value, float) and not value.is_integer():
                raise ValueError("integer expected")
            return _NUMBERS[rscp_type].pack(int(value))
        if rscp_type == RscpType.CString.value:
            return str(value).encode("utf-8")
        if rscp_type in _BYTES:
            return bytes.fromhex(value)
        if rscp_type == RscpType.Timestamp.value:
            return _TIMESTAMP.pack(int(value), 0)
    except (TypeError, ValueError, OverflowError, struct.error) as ex:
        name = _TYPE_NAMES[rscp_type]
        raise ValueError(f"{value!r} is no valid {name} value: {ex}") from ex
    raise ValueError(f"values of type 0x{rscp_type:02X} cannot be sent")


def build_request(tag: int | str, rscp_type: str | None, value: Any) -> RscpItem:
    """Create a request from user input, raises ValueError if it is invalid.

    The value of a container is a list of dictionaries with the keys tag, type and
    value. The type can be omitted if there is no value or if the type is known.
    """
    number = parse_tag(tag)
    if rscp_type is None:
        rscp_type = "None" if value is None else VALUE_TYPES.get(number)
    if rscp_type is None:
        raise ValueError(f"the data type of {tag_name(number)} is unknown, specify it")
    if rscp_type.upper() not in _TYPES:
        raise ValueError(f"unknown RSCP data type {rscp_type}")
    parsed_type = _TYPES[rscp_type.upper()]

    if parsed_type != RscpType.Container:
        return RscpItem.plain(number, parsed_type.value, value)
    if not isinstance(value, list) or not all(isinstance(c, dict) for c in value):
        raise ValueError(f"{tag_name(number)} needs a list of tags as value")
    children: list[RscpItem] = []
    for child in value:
        if "tag" not in child or not child.keys() <= {"tag", "type", "value"}:
            raise ValueError(f"expected tag, type and value, got {child}")
        children.append(
            build_request(child["tag"], child.get("type"), child.get("value"))
        )
    return RscpItem.container(number, children)


def is_base_namespace(item: RscpItem) -> bool:
    """Check for tags of the RSCP base namespace (authentication and encryption).

    These must never be sent by the user. The undocumented tag 0x00000014 for example
    wipes the RSCP password of the E3DC although it is sent without a value, see
    https://github.com/volkerrichert/aioe3dc#requests-that-can-damage-the-device
    """
    return item.tag >> 24 == 0 or any(is_base_namespace(c) for c in item.children)


def is_plain_query(item: RscpItem) -> bool:
    """Check whether a request obviously only reads data.

    This is a safety net against mistakes, based on the names of the tags. If in doubt,
    a request is not considered to be a plain query.
    """
    return (
        "_REQ_" in tag_name(item.tag)
        and item.type in (RscpType.NoneType.value, RscpType.Container.value)
        and not _has_action(item)
    )


def _has_action(item: RscpItem) -> bool:
    """Check an item and its children for commands and unknown tags."""
    return (
        item.tag not in _TAG_NAMES
        or not _ACTION_WORDS.isdisjoint(tag_name(item.tag).split("_"))
        or any(_has_action(child) for child in item.children)
    )
