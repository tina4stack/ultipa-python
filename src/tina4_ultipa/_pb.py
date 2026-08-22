"""Hand-rolled proto3 wire codec for the gqldb messages this driver uses.

Written directly against the proto3 wire spec so tina4-ultipa has no runtime
dependency on the `protobuf` PyPI package. We speak the same bytes on the wire
that a protoc-generated stub would - verified by round-tripping every message
against the live gqldb server in tests/test_driver.py.

The gqldb schema we consume is small enough that we can enumerate every
message and every field by hand:

  Envelopes (RPC request/response):
    LoginRequest, LoginResponse, GqlRequest, GqlResponse
  Nested:
    Parameter, TypedValue, Row, DmlStats
  Enum (int constants):
    PropertyType

Proto3 rules we honour:
  - default scalar values are NOT written to the wire
  - unknown fields on read are skipped (server may add fields; we ignore them)
  - repeated scalar strings/bytes/messages are NOT packed (one tag per element)
  - repeated numeric scalars would be packed, but this schema has none

Features we DO NOT implement because gqldb.proto does not use them:
  oneof, map<>, Any, packed scalars, groups, edition-2023 features.
  Adding any of these is a self-contained ~20-line extension when the
  server-side schema grows to need them.
"""
from __future__ import annotations
from dataclasses import dataclass, field
from typing import List


# ---- wire encoders -----------------------------------------------------------

def _varint(buf: bytearray, n: int) -> None:
    """Encode an unsigned int as a proto3 varint."""
    while n >= 0x80:
        buf.append((n & 0x7F) | 0x80)
        n >>= 7
    buf.append(n & 0x7F)


def _signed_varint(buf: bytearray, n: int) -> None:
    """int32/int64 in proto3 are transmitted as the varint of their two's-complement
    uint64 representation - NOT zigzag (that is only for sint32/sint64)."""
    if n < 0:
        n = (1 << 64) + n
    _varint(buf, n)


def _tag(buf: bytearray, field_no: int, wire_type: int) -> None:
    _varint(buf, (field_no << 3) | wire_type)


def _write_len(buf: bytearray, field_no: int, payload: bytes) -> None:
    _tag(buf, field_no, 2)
    _varint(buf, len(payload))
    buf.extend(payload)


# ---- wire decoders -----------------------------------------------------------

class _Reader:
    __slots__ = ("b", "p", "end")

    def __init__(self, b: bytes) -> None:
        self.b = b
        self.p = 0
        self.end = len(b)

    def eof(self) -> bool:
        return self.p >= self.end

    def varint(self) -> int:
        r = 0
        sh = 0
        while True:
            byte = self.b[self.p]
            self.p += 1
            r |= (byte & 0x7F) << sh
            if not (byte & 0x80):
                return r
            sh += 7

    def signed_varint(self) -> int:
        v = self.varint()
        if v >= (1 << 63):
            v -= (1 << 64)
        return v

    def read_len(self) -> bytes:
        n = self.varint()
        out = bytes(self.b[self.p:self.p + n])
        self.p += n
        return out

    def read_string(self) -> str:
        return self.read_len().decode("utf-8")

    def skip(self, wire_type: int) -> None:
        if wire_type == 0:
            self.varint()
        elif wire_type == 2:
            self.p += self.varint()
        elif wire_type == 5:
            self.p += 4
        elif wire_type == 1:
            self.p += 8
        else:
            raise ValueError(f"unknown wire type {wire_type}")


# ---- PropertyType (int constants, matches gqldb.proto) -----------------------

class PropertyType:
    """The gqldb PropertyType enum. Values are frozen by wire contract; adding
    a value requires the server-side schema to add it first."""
    PROPERTY_TYPE_UNSET = 0
    PROPERTY_TYPE_INT32 = 1
    PROPERTY_TYPE_UINT32 = 2
    PROPERTY_TYPE_INT64 = 3
    PROPERTY_TYPE_UINT64 = 4
    PROPERTY_TYPE_FLOAT = 5
    PROPERTY_TYPE_DOUBLE = 6
    PROPERTY_TYPE_STRING = 7
    PROPERTY_TYPE_DATETIME = 8
    PROPERTY_TYPE_TIMESTAMP = 9
    PROPERTY_TYPE_TEXT = 10
    PROPERTY_TYPE_BLOB = 11
    PROPERTY_TYPE_POINT = 12
    PROPERTY_TYPE_DECIMAL = 13
    PROPERTY_TYPE_LIST = 14
    PROPERTY_TYPE_SET = 15
    PROPERTY_TYPE_MAP = 16
    PROPERTY_TYPE_NULL = 17
    PROPERTY_TYPE_BOOL = 18
    PROPERTY_TYPE_LOCAL_DATETIME = 19
    PROPERTY_TYPE_ZONED_DATETIME = 20
    PROPERTY_TYPE_DATE = 21
    PROPERTY_TYPE_ZONED_TIME = 22
    PROPERTY_TYPE_LOCAL_TIME = 23
    PROPERTY_TYPE_YEAR_TO_MONTH = 24
    PROPERTY_TYPE_DAY_TO_SECOND = 25
    PROPERTY_TYPE_RECORD = 26
    PROPERTY_TYPE_POINT3D = 27
    PROPERTY_TYPE_VECTOR = 28
    PROPERTY_TYPE_TABLE = 29
    PROPERTY_TYPE_PATH = 30
    PROPERTY_TYPE_ERROR = 31
    PROPERTY_TYPE_NODE = 32
    PROPERTY_TYPE_EDGE = 33


# ---- messages ----------------------------------------------------------------

@dataclass
class TypedValue:
    type: int = 0
    data: bytes = b""
    is_null: bool = False

    def serialize(self) -> bytes:
        buf = bytearray()
        if self.type:
            _tag(buf, 1, 0); _varint(buf, self.type)
        if self.data:
            _write_len(buf, 2, self.data)
        if self.is_null:
            _tag(buf, 3, 0); _varint(buf, 1)
        return bytes(buf)

    @classmethod
    def parse(cls, b: bytes) -> "TypedValue":
        r = _Reader(b)
        o = cls()
        while not r.eof():
            tag = r.varint(); fn = tag >> 3; wt = tag & 7
            if fn == 1 and wt == 0:
                o.type = r.varint()
            elif fn == 2 and wt == 2:
                o.data = r.read_len()
            elif fn == 3 and wt == 0:
                o.is_null = bool(r.varint())
            else:
                r.skip(wt)
        return o


@dataclass
class Parameter:
    name: str = ""
    value: TypedValue = field(default_factory=TypedValue)

    def serialize(self) -> bytes:
        buf = bytearray()
        if self.name:
            _write_len(buf, 1, self.name.encode("utf-8"))
        # value is always emitted (an empty TypedValue is still a valid slot;
        # in practice the caller always supplies a real one)
        _write_len(buf, 2, self.value.serialize())
        return bytes(buf)


@dataclass
class Row:
    values: List[TypedValue] = field(default_factory=list)

    @classmethod
    def parse(cls, b: bytes) -> "Row":
        r = _Reader(b)
        o = cls()
        while not r.eof():
            tag = r.varint(); fn = tag >> 3; wt = tag & 7
            if fn == 1 and wt == 2:
                o.values.append(TypedValue.parse(r.read_len()))
            else:
                r.skip(wt)
        return o


@dataclass
class DmlStats:
    inserted_nodes: int = 0
    inserted_edges: int = 0
    deleted_nodes: int = 0
    deleted_edges: int = 0
    set_nodes: int = 0
    set_edges: int = 0

    @classmethod
    def parse(cls, b: bytes) -> "DmlStats":
        r = _Reader(b)
        o = cls()
        while not r.eof():
            tag = r.varint(); fn = tag >> 3; wt = tag & 7
            if wt != 0:
                r.skip(wt); continue
            v = r.signed_varint()
            if   fn == 1: o.inserted_nodes = v
            elif fn == 2: o.inserted_edges = v
            elif fn == 3: o.deleted_nodes = v
            elif fn == 4: o.deleted_edges = v
            elif fn == 5: o.set_nodes = v
            elif fn == 6: o.set_edges = v
        return o


@dataclass
class LoginRequest:
    username: str = ""
    password: str = ""
    default_graph: str = ""

    def serialize(self) -> bytes:
        buf = bytearray()
        if self.username:
            _write_len(buf, 1, self.username.encode("utf-8"))
        if self.password:
            _write_len(buf, 2, self.password.encode("utf-8"))
        if self.default_graph:
            _write_len(buf, 3, self.default_graph.encode("utf-8"))
        return bytes(buf)


@dataclass
class LoginResponse:
    session_id: int = 0
    server_version: str = ""
    roles: List[str] = field(default_factory=list)
    is_cluster: bool = False
    cluster_id: str = ""
    partition_count: int = 0
    capabilities: List[str] = field(default_factory=list)
    current_graph: str = ""
    time_cost_ns: int = 0
    disk_cost_ns: int = 0
    compute_cost_ns: int = 0

    @classmethod
    def parse(cls, b: bytes) -> "LoginResponse":
        r = _Reader(b)
        o = cls()
        while not r.eof():
            tag = r.varint(); fn = tag >> 3; wt = tag & 7
            if   fn == 1  and wt == 0: o.session_id = r.varint()
            elif fn == 2  and wt == 2: o.server_version = r.read_string()
            elif fn == 3  and wt == 2: o.roles.append(r.read_string())
            elif fn == 10 and wt == 0: o.is_cluster = bool(r.varint())
            elif fn == 11 and wt == 2: o.cluster_id = r.read_string()
            elif fn == 12 and wt == 0: o.partition_count = r.signed_varint()
            elif fn == 20 and wt == 2: o.capabilities.append(r.read_string())
            elif fn == 21 and wt == 2: o.current_graph = r.read_string()
            elif fn == 22 and wt == 0: o.time_cost_ns = r.signed_varint()
            elif fn == 23 and wt == 0: o.disk_cost_ns = r.signed_varint()
            elif fn == 24 and wt == 0: o.compute_cost_ns = r.signed_varint()
            else: r.skip(wt)
        return o


@dataclass
class GqlRequest:
    gql: str = ""
    graph_name: str = ""
    parameters: List[Parameter] = field(default_factory=list)
    session_id: int = 0
    transaction_id: int = 0
    timeout: int = 0
    read_only: bool = False
    max_path_results: int = 0

    def serialize(self) -> bytes:
        buf = bytearray()
        if self.gql:
            _write_len(buf, 1, self.gql.encode("utf-8"))
        if self.graph_name:
            _write_len(buf, 2, self.graph_name.encode("utf-8"))
        for p in self.parameters:
            _write_len(buf, 3, p.serialize())
        if self.session_id:
            _tag(buf, 4, 0); _varint(buf, self.session_id)
        if self.transaction_id:
            _tag(buf, 5, 0); _varint(buf, self.transaction_id)
        if self.timeout:
            _tag(buf, 6, 0); _signed_varint(buf, self.timeout)
        if self.read_only:
            _tag(buf, 7, 0); _varint(buf, 1)
        if self.max_path_results:
            _tag(buf, 8, 0); _signed_varint(buf, self.max_path_results)
        return bytes(buf)


@dataclass
class GqlResponse:
    columns: List[str] = field(default_factory=list)
    rows: List[Row] = field(default_factory=list)
    row_count: int = 0
    has_more: bool = False
    warnings: List[str] = field(default_factory=list)
    rows_affected: int = 0
    current_graph: str = ""
    time_cost_ns: int = 0
    disk_cost_ns: int = 0
    compute_cost_ns: int = 0
    dml_stats: DmlStats = field(default_factory=DmlStats)

    @classmethod
    def parse(cls, b: bytes) -> "GqlResponse":
        r = _Reader(b)
        o = cls()
        while not r.eof():
            tag = r.varint(); fn = tag >> 3; wt = tag & 7
            if   fn == 1  and wt == 2: o.columns.append(r.read_string())
            elif fn == 2  and wt == 2: o.rows.append(Row.parse(r.read_len()))
            elif fn == 3  and wt == 0: o.row_count = r.signed_varint()
            elif fn == 4  and wt == 0: o.has_more = bool(r.varint())
            elif fn == 5  and wt == 2: o.warnings.append(r.read_string())
            elif fn == 6  and wt == 0: o.rows_affected = r.signed_varint()
            elif fn == 7  and wt == 2: o.current_graph = r.read_string()
            elif fn == 8  and wt == 0: o.time_cost_ns = r.signed_varint()
            elif fn == 9  and wt == 0: o.disk_cost_ns = r.signed_varint()
            elif fn == 10 and wt == 0: o.compute_cost_ns = r.signed_varint()
            elif fn == 11 and wt == 2: o.dml_stats = DmlStats.parse(r.read_len())
            else: r.skip(wt)
        return o


# ---- gRPC serializer/deserializer entry points -------------------------------

def _ser(msg) -> bytes:
    return msg.serialize()

def _de(cls):
    def deserializer(b: bytes):
        return cls.parse(b)
    return deserializer

serialize_login_request  = _ser
deserialize_login_response = _de(LoginResponse)
serialize_gql_request    = _ser
deserialize_gql_response = _de(GqlResponse)
