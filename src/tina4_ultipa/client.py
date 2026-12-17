"""Thin gRPC client for the Ultipa `ultipa-gqldb` server.

Auth: SessionService.Login(username, password[, default_graph]) -> session_id,
then that id rides every call as the gRPC metadata header `session-id`.
Query: QueryService.Gql(GqlRequest) -> GqlResponse, or QueryService.GqlStream for
results too large for one response (the server refuses those on Gql with "result
set too large"). This is the whole surface the Tina4 graph adapter needs;
node/edge/traverse are built in GQL on top of query().
"""
import time
from urllib.parse import urlparse, parse_qs

import grpc

from . import _pb as pb
from . import _stubs as pbg
from ._codec import decode, encode
from .errors import UltipaError, UltipaConnectError

DEFAULT_PORT = 60061
# What the server says on Gql when a result is too big for one response.
TOO_LARGE = "result set too large"


class UltipaResult:
    """A gqldb result set - columns + rows, shaped like Tina4's DatabaseResult."""

    def __init__(self, resp):
        self.columns = list(resp.columns)
        self.rows = [[decode(v) for v in row.values] for row in resp.rows]
        self.row_count = resp.row_count
        self.rows_affected = resp.rows_affected
        self.warnings = list(resp.warnings)
        self.current_graph = resp.current_graph
        d = resp.dml_stats
        self.dml_stats = {
            "inserted_nodes": d.inserted_nodes, "inserted_edges": d.inserted_edges,
            "deleted_nodes": d.deleted_nodes, "deleted_edges": d.deleted_edges,
            "set_nodes": d.set_nodes, "set_edges": d.set_edges,
        }

    def extend(self, resp):
        """Add the rows of a further streamed batch."""
        self.columns = self.columns or list(resp.columns)
        self.rows += [[decode(v) for v in row.values] for row in resp.rows]
        self.row_count = len(self.rows)
        self.warnings += list(resp.warnings)
        return self

    def dicts(self):
        """Rows as dicts keyed by column name."""
        return [dict(zip(self.columns, row)) for row in self.rows]

    def scalar(self):
        """The first cell of the first row, or None."""
        return self.rows[0][0] if self.rows and self.rows[0] else None

    def __iter__(self):
        return iter(self.dicts())

    def __len__(self):
        return len(self.rows)


class UltipaClient:
    def __init__(self, host, port=DEFAULT_PORT, username=None, password=None,
                 graph=None, connect_timeout=10.0, use_tls=False):
        self.host = host
        self.port = int(port)
        self.username = username
        self.password = password
        self.graph = graph or ""
        self.connect_timeout = float(connect_timeout)
        self.use_tls = use_tls
        self._channel = None
        self._session = None
        self._session_id = None
        self._query = None

    @classmethod
    def from_url(cls, url, **kw):
        """ultipa://user:pass@host:port/graph?connect_timeout=5&tls=1"""
        u = urlparse(url)
        q = parse_qs(u.query)
        one = lambda k, d=None: q.get(k, [d])[0]
        return cls(
            host=u.hostname,
            port=u.port or DEFAULT_PORT,
            username=u.username or one("user") or kw.pop("username", None),
            password=u.password or one("password") or kw.pop("password", None),
            graph=(u.path or "/").lstrip("/") or kw.pop("graph", None),
            connect_timeout=float(one("connect_timeout", kw.pop("connect_timeout", 10.0))),
            use_tls=one("tls") in ("1", "true") or url.startswith("ultipas://") or kw.pop("use_tls", False),
        )

    # -- connection ---------------------------------------------------------
    def connect(self):
        if self._session_id is not None:
            return self
        target = f"{self.host}:{self.port}"
        if self.use_tls:
            self._channel = grpc.secure_channel(target, grpc.ssl_channel_credentials())
        else:
            self._channel = grpc.insecure_channel(target)
        started = time.monotonic()
        try:
            grpc.channel_ready_future(self._channel).result(timeout=self.connect_timeout)
        except grpc.FutureTimeoutError as e:
            self.close()
            raise UltipaConnectError(self.host, self.port, time.monotonic() - started, cause=e)
        self._session = pbg.SessionServiceStub(self._channel)
        self._query = pbg.QueryServiceStub(self._channel)
        try:
            resp = self._session.Login(pb.LoginRequest(
                username=self.username or "", password=self.password or "",
                default_graph=self.graph,
            ), timeout=self.connect_timeout)
        except grpc.RpcError as e:
            self.close()
            raise _wrap(e, "login failed")
        self._session_id = resp.session_id
        self.server_version = resp.server_version
        return self

    def _md(self):
        return (("session-id", str(self._session_id)),)

    # -- queries ------------------------------------------------------------
    def _request(self, gql, params, graph, read_only, timeout):
        return pb.GqlRequest(
            gql=gql,
            graph_name=graph if graph is not None else self.graph,
            parameters=[pb.Parameter(name=k, value=encode(v)) for k, v in (params or {}).items()],
            session_id=self._session_id or 0,
            read_only=read_only,
            timeout=int(timeout) if timeout else 0,
        )

    def query(self, gql, params=None, graph=None, read_only=True, timeout=None):
        """Run a GQL statement and return an UltipaResult. Raises on error.

        A read whose result the server will not return in one response ("result
        set too large") is run again through GqlStream and its batches joined, so
        a whole-graph read just works. A write is never run twice."""
        self.connect()
        req = self._request(gql, params, graph, read_only, timeout)
        try:
            resp = self._query.Gql(req, metadata=self._md())
        except grpc.RpcError as e:
            if read_only and TOO_LARGE in (getattr(e, "details", lambda: "")() or ""):
                return self._collect(req)
            raise _wrap(e, "gql failed")
        return UltipaResult(resp)

    def _batches(self, req):
        try:
            yield from self._query.GqlStream(req, metadata=self._md())
        except grpc.RpcError as e:
            raise _wrap(e, "gql stream failed")

    def _collect(self, req):
        result = None
        for resp in self._batches(req):
            result = result.extend(resp) if result else UltipaResult(resp)
        return result or UltipaResult(pb.GqlResponse())

    def stream(self, gql, params=None, graph=None, read_only=True, timeout=None):
        """Run a GQL statement through GqlStream and yield its rows as dicts, a
        server batch at a time - for results too big to hold at once."""
        self.connect()
        for resp in self._batches(self._request(gql, params, graph, read_only, timeout)):
            yield from UltipaResult(resp).dicts()

    def execute(self, gql, params=None, graph=None, timeout=None):
        """Run a writing GQL statement (read_only=False)."""
        return self.query(gql, params=params, graph=graph, read_only=False, timeout=timeout)

    def close(self):
        if self._channel is not None:
            self._channel.close()
        self._channel = self._session = self._query = self._session_id = None

    def __enter__(self):
        return self.connect()

    def __exit__(self, *exc):
        self.close()


def _wrap(rpc_error, prefix):
    code = getattr(rpc_error, "code", lambda: None)()
    detail = getattr(rpc_error, "details", lambda: "")() or str(rpc_error)
    return UltipaError(f"{prefix}: {detail}", code=code.name if code else None, cause=rpc_error)
