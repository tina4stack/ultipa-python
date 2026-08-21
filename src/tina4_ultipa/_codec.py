"""Encode/decode gqldb TypedValue <-> Python values.

Grounded against the official `gqldb-nodejs` SDK decoder and verified live against
gqldb-grpc 6.2.130 CE. All multi-byte integers are little-endian. See PROTOCOL.md.

Inside composites (node/edge/map/list/table props) each value is a
**TypedValueEntry**: `type:u8 · isNull:u8 · dataLen:u32 · data` — note the 1-byte
type + 1-byte is-null (NOT a u16 type); a set is-null yields None regardless of data.
"""
import datetime
import json
import struct

from ._gen import gqldb_pb2 as pb

PT = pb.PropertyType

_NUMERIC = {
    PT.PROPERTY_TYPE_INT32: "<i",
    PT.PROPERTY_TYPE_UINT32: "<I",
    PT.PROPERTY_TYPE_INT64: "<q",
    PT.PROPERTY_TYPE_UINT64: "<Q",
    PT.PROPERTY_TYPE_FLOAT: "<f",
    PT.PROPERTY_TYPE_DOUBLE: "<d",
}
_STRINGY = {PT.PROPERTY_TYPE_STRING, PT.PROPERTY_TYPE_TEXT}


class _Reader:
    def __init__(self, data, p=0):
        self.d = data
        self.p = p

    def u8(self):
        v = self.d[self.p]; self.p += 1; return v

    def u16(self):
        v = struct.unpack_from("<H", self.d, self.p)[0]; self.p += 2; return v

    def i16(self):
        v = struct.unpack_from("<h", self.d, self.p)[0]; self.p += 2; return v

    def u32(self):
        v = struct.unpack_from("<I", self.d, self.p)[0]; self.p += 4; return v

    def i32(self):
        v = struct.unpack_from("<i", self.d, self.p)[0]; self.p += 4; return v

    def i64(self):
        v = struct.unpack_from("<q", self.d, self.p)[0]; self.p += 8; return v

    def u64(self):
        v = struct.unpack_from("<Q", self.d, self.p)[0]; self.p += 8; return v

    def f32(self):
        v = struct.unpack_from("<f", self.d, self.p)[0]; self.p += 4; return v

    def f64(self):
        v = struct.unpack_from("<d", self.d, self.p)[0]; self.p += 8; return v

    def s(self):
        n = self.u16(); v = self.d[self.p:self.p + n].decode("utf-8", "replace"); self.p += n; return v

    def tve(self):
        """A TypedValueEntry: type u8, isNull u8, len u32, data -> decoded value (None if null)."""
        t = self.u8(); is_null = self.u8(); n = self.u32()
        data = self.d[self.p:self.p + n]; self.p += n
        return None if is_null else _scalar(t, data)

    def props(self):
        out = {}
        for _ in range(self.u16()):
            key = self.s()
            out[key] = self.tve()
        return out


# ── temporal / spatial helpers ──────────────────────────────────────

def _date(data):
    if len(data) < 4:
        return None
    y = struct.unpack_from("<h", data, 0)[0]  # signed year (BCE round-trips)
    return "%04d-%02d-%02d" % (y, data[2], data[3])


def _time_str(h, mi, s, nanos):
    base = "%02d:%02d:%02d" % (h, mi, s)
    return base + (".%09d" % nanos).rstrip("0").rstrip(".") if nanos else base


def _local_time(data):
    if len(data) < 8:
        return None
    nanos = struct.unpack_from("<I", data, 4)[0]
    return _time_str(data[0], data[1], data[2], nanos)


def _zoned_time(data):
    if len(data) < 10:
        return None
    nanos = struct.unpack_from("<I", data, 4)[0]
    off = struct.unpack_from("<h", data, 8)[0]
    return _time_str(data[0], data[1], data[2], nanos) + _offset(off)


def _offset(minutes):
    sign = "+" if minutes >= 0 else "-"
    m = abs(minutes)
    return "%s%02d:%02d" % (sign, m // 60, m % 60)


def _local_datetime(data):
    if len(data) >= 11:
        y = struct.unpack_from("<h", data, 0)[0]
        nanos = struct.unpack_from("<I", data, 7)[0]
        s = "%04d-%02d-%02d %02d:%02d:%02d" % (y, data[2], data[3], data[4], data[5], data[6])
        return s + (".%09d" % nanos).rstrip("0").rstrip(".") if nanos else s
    return _unix(data)  # legacy 8-byte unix fallback


def _zoned_datetime(data):
    if len(data) >= 13:
        y = struct.unpack_from("<h", data, 0)[0]
        nanos = struct.unpack_from("<I", data, 7)[0]
        off = struct.unpack_from("<h", data, 11)[0]
        s = "%04d-%02d-%02d %02d:%02d:%02d" % (y, data[2], data[3], data[4], data[5], data[6])
        if nanos:
            s += (".%09d" % nanos).rstrip("0").rstrip(".")
        return s + _offset(off)
    return _unix(data)


def _timestamp(data):
    if len(data) >= 12:
        secs = struct.unpack_from("<q", data, 0)[0]
        nanos = struct.unpack_from("<I", data, 8)[0]
        try:
            dt = datetime.datetime.fromtimestamp(secs, datetime.timezone.utc)
            s = dt.strftime("%Y-%m-%d %H:%M:%S")
            return s + (".%09d" % nanos).rstrip("0").rstrip(".") if nanos else s
        except (OverflowError, OSError, ValueError):
            return secs
    return _unix(data)


def _unix(data):
    """Legacy 8-byte unix time (seconds/ms/us) -> 'YYYY-MM-DD HH:MM:SS' (UTC)."""
    if len(data) < 8:
        return None
    v = struct.unpack_from("<Q", data, 0)[0]
    secs = v / 1e6 if v > 1e14 else (v / 1e3 if v > 1e11 else v)
    try:
        return datetime.datetime.fromtimestamp(secs, datetime.timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    except (OverflowError, OSError, ValueError):
        return v


def _point(data):
    if len(data) < 16:
        return None
    x = struct.unpack_from("<d", data, 0)[0]
    y = struct.unpack_from("<d", data, 8)[0]
    srid = struct.unpack_from("<I", data, 16)[0] if len(data) >= 20 else 7203
    return {"_kind": "point", "x": x, "y": y, "srid": srid}


def _point3d(data):
    if len(data) < 24:
        return None
    x = struct.unpack_from("<d", data, 0)[0]
    y = struct.unpack_from("<d", data, 8)[0]
    z = struct.unpack_from("<d", data, 16)[0]
    srid = struct.unpack_from("<I", data, 24)[0] if len(data) >= 28 else 9757
    return {"_kind": "point3d", "x": x, "y": y, "z": z, "srid": srid}


def _vector(data):
    if len(data) < 4:
        return []
    dim = struct.unpack_from("<I", data, 0)[0]
    if len(data) < 4 + dim * 4:
        return []
    return [struct.unpack_from("<f", data, 4 + i * 4)[0] for i in range(dim)]


# ── composites ──────────────────────────────────────────────────────

def _list(data):
    r = _Reader(data)
    return [r.tve() for _ in range(r.u16())]


def _table(data):
    r = _Reader(data)
    cols = [r.s() for _ in range(r.u16())]
    rows = []
    for _ in range(r.u16()):
        rows.append([r.tve() for _ in range(r.u16())])
    return {"_kind": "table", "columns": cols, "rows": rows}


def _trailer(r):
    """Optional 8-byte little-endian uint64 internal-id trailer (gqldb 6.1.147+)."""
    return str(r.u64()) if r.p + 8 <= len(r.d) else ""


def _node(data):
    r = _Reader(data)
    nid = r.s()
    labels = [r.s() for _ in range(r.u16())]
    props = r.props()
    return {"_kind": "node", "id": nid, "labels": labels, "properties": props, "uuid": _trailer(r)}


def _edge(data):
    r = _Reader(data)
    eid = r.s(); etype = r.s(); src = r.s(); dst = r.s()
    props = r.props()
    return {"_kind": "edge", "id": eid, "type": etype, "from": src, "to": dst,
            "properties": props, "uuid": _trailer(r)}


def _path(data):
    r = _Reader(data)
    nodes = []
    for _ in range(r.u16()):
        n = r.u32(); nodes.append(_node(r.d[r.p:r.p + n])); r.p += n
    edges = []
    for _ in range(r.u16()):
        n = r.u32(); edges.append(_edge(r.d[r.p:r.p + n])); r.p += n
    return {"_kind": "path", "nodes": nodes, "edges": edges}


def _error(data):
    try:
        obj = json.loads(data.decode("utf-8", "replace"))
        return {"_kind": "error", "code": obj.get("code", 0), "message": obj.get("message", "")}
    except (ValueError, AttributeError):
        return {"_kind": "error", "code": 0, "message": data.decode("utf-8", "replace")}


# ── dispatch ────────────────────────────────────────────────────────

def _scalar(ptype, data):
    """Decode a raw property/value payload of a given PropertyType."""
    fmt = _NUMERIC.get(ptype)
    if fmt is not None:
        size = struct.calcsize(fmt)
        return struct.unpack(fmt, data[:size])[0] if len(data) >= size else None
    if ptype in _STRINGY:
        return data.decode("utf-8", "replace")
    if ptype == PT.PROPERTY_TYPE_BOOL:
        return bool(data and data[0])
    if ptype in (PT.PROPERTY_TYPE_NULL, PT.PROPERTY_TYPE_UNSET):
        return None
    if ptype == PT.PROPERTY_TYPE_BLOB:
        return bytes(data)
    if ptype == PT.PROPERTY_TYPE_DECIMAL:
        return data.decode("utf-8", "replace")  # precision-preserving string
    if ptype == PT.PROPERTY_TYPE_DATE:
        return _date(data)
    if ptype in (PT.PROPERTY_TYPE_DATETIME, PT.PROPERTY_TYPE_LOCAL_DATETIME):
        return _local_datetime(data)
    if ptype == PT.PROPERTY_TYPE_ZONED_DATETIME:
        return _zoned_datetime(data)
    if ptype == PT.PROPERTY_TYPE_TIMESTAMP:
        return _timestamp(data)
    if ptype == PT.PROPERTY_TYPE_LOCAL_TIME:
        return _local_time(data)
    if ptype == PT.PROPERTY_TYPE_ZONED_TIME:
        return _zoned_time(data)
    if ptype == PT.PROPERTY_TYPE_YEAR_TO_MONTH:
        return {"months": struct.unpack_from("<i", data, 0)[0]} if len(data) >= 4 else {"months": 0}
    if ptype == PT.PROPERTY_TYPE_DAY_TO_SECOND:
        if len(data) >= 12:
            return {"seconds": struct.unpack_from("<q", data, 0)[0],
                    "nanoseconds": struct.unpack_from("<I", data, 8)[0]}
        return {"seconds": 0, "nanoseconds": 0}
    if ptype == PT.PROPERTY_TYPE_POINT:
        return _point(data)
    if ptype == PT.PROPERTY_TYPE_POINT3D:
        return _point3d(data)
    if ptype == PT.PROPERTY_TYPE_VECTOR:
        return _vector(data)
    if ptype in (PT.PROPERTY_TYPE_LIST, PT.PROPERTY_TYPE_SET):
        return _list(data)
    if ptype in (PT.PROPERTY_TYPE_MAP, PT.PROPERTY_TYPE_RECORD):
        return _Reader(data).props()
    if ptype == PT.PROPERTY_TYPE_TABLE:
        return _table(data)
    if ptype == PT.PROPERTY_TYPE_NODE:
        return _node(data)
    if ptype == PT.PROPERTY_TYPE_EDGE:
        return _edge(data)
    if ptype == PT.PROPERTY_TYPE_PATH:
        return _path(data)
    if ptype == PT.PROPERTY_TYPE_ERROR:
        return _error(data)
    return data  # POINT variants / future types not yet mapped: raw bytes


def decode(tv):
    """gqldb.TypedValue -> a Python value (None for null; dict for node/edge/...)."""
    if tv.is_null or tv.type in (PT.PROPERTY_TYPE_NULL, PT.PROPERTY_TYPE_UNSET):
        return None
    return _scalar(tv.type, tv.data)


def encode(value):
    """A Python value -> gqldb.TypedValue, for query parameters."""
    if value is None:
        return pb.TypedValue(type=PT.PROPERTY_TYPE_NULL, is_null=True)
    if isinstance(value, bool):
        return pb.TypedValue(type=PT.PROPERTY_TYPE_BOOL, data=b"\x01" if value else b"\x00")
    if isinstance(value, int):
        return pb.TypedValue(type=PT.PROPERTY_TYPE_INT64, data=struct.pack("<q", value))
    if isinstance(value, float):
        return pb.TypedValue(type=PT.PROPERTY_TYPE_DOUBLE, data=struct.pack("<d", value))
    if isinstance(value, (bytes, bytearray)):
        return pb.TypedValue(type=PT.PROPERTY_TYPE_BLOB, data=bytes(value))
    return pb.TypedValue(type=PT.PROPERTY_TYPE_STRING, data=str(value).encode("utf-8"))
