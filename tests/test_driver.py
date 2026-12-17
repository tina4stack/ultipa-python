"""Live, no-mock tests for the Ultipa driver against a real gqldb server.

    TINA4_TEST_ULTIPA_URL=ultipa://admin:C8e1234!@192.168.88.99:60071 python tests/test_driver.py

Uses the existing `default` graph (the community edition caps graph count), with a
dedicated `Tina4Test` label it inserts and deletes, so it never mutates real data.
"""
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
from tina4_ultipa import UltipaClient, UltipaError, UltipaConnectError  # noqa: E402

URL = os.environ.get("TINA4_TEST_ULTIPA_URL", "ultipa://admin:C8e1234!@192.168.88.99:60071")
GRAPH = os.environ.get("TINA4_TEST_ULTIPA_GRAPH", "default")
LABEL = "Tina4Test"


def _cleanup(db):
    try:
        db.execute(f"MATCH (n:{LABEL}) DETACH DELETE n")
    except UltipaError:
        pass


def test_scalar_roundtrip(db):
    r = db.query("RETURN 1 AS n, 'hi' AS s, 3.14 AS f, true AS b")
    assert r.columns == ["n", "s", "f", "b"], r.columns
    assert r.rows[0] == [1, "hi", 3.14, True], r.rows[0]
    print(f"PASS scalar-roundtrip  (server {db.server_version})")


def test_node_write_read(db):
    w = db.execute(
        f"INSERT (:{LABEL} {{name: 'Alice', age: 30}}), (:{LABEL} {{name: 'Bob', age: 25}})"
    )
    assert w.dml_stats["inserted_nodes"] == 2, w.dml_stats
    r = db.query(
        f"MATCH (n:{LABEL}) WHERE n.name = $name RETURN n.name AS name, n.age AS age",
        params={"name": "Alice"},
    )
    assert r.dicts() == [{"name": "Alice", "age": 30}], r.dicts()
    print("PASS node-write-read   (INSERT 2 nodes, matched Alice/30 by param)")


def test_map_decode(db):
    # db.overview() returns a MAP (PropertyType 16) — wire-identical to a prop block.
    r = db.query("RETURN db.overview()")
    ov = r.rows[0][0]
    assert isinstance(ov, dict), type(ov)
    lc = ov.get("labelCounts")
    assert isinstance(lc, list) and lc, ov.keys()
    first = lc[0]
    assert {"label", "count", "type"} <= set(first), first
    assert isinstance(first["count"], int), first
    ep = ov.get("edgePatterns")
    assert isinstance(ep, list), ov.keys()
    if ep:
        assert {"fromLabel", "edgeLabel", "toLabel", "edgeCount"} <= set(ep[0]), ep[0]
    print(f"PASS map-decode        (db.overview: {len(lc)} labels, {len(ep)} edge patterns)")


def test_date_decimal_decode(db):
    r = db.query("RETURN date('2026-08-21') AS d, cast(3.14 AS decimal) AS m")
    d, m = r.rows[0]
    assert d == "2026-08-21", d
    assert m == "3.14", m               # decimal kept as a precision-safe string
    print(f"PASS date/decimal      (date={d}, decimal={m})")


def test_all_types_decode(db):
    # temporal / spatial / interval / vector — the full authoritative type set
    r = db.query(
        "RETURN time('10:30:00') AS t, zoned_datetime('2026-08-21T10:30:00+02:00') AS zdt, "
        "point({x: 1.5, y: 2.5}) AS p, vector([1.0, 2.0, 3.0]) AS v, "
        "duration('P1Y2M') AS ym, duration('PT1H30M') AS ds"
    )
    row = r.dicts()[0]
    assert row["t"] == "10:30:00", row["t"]
    assert row["zdt"] == "2026-08-21 10:30:00+02:00", row["zdt"]
    assert row["p"]["x"] == 1.5 and row["p"]["y"] == 2.5 and row["p"]["srid"] == 7203, row["p"]
    assert row["v"] == [1.0, 2.0, 3.0], row["v"]
    assert row["ym"] == {"months": 14}, row["ym"]
    assert row["ds"] == {"seconds": 5400, "nanoseconds": 0}, row["ds"]
    print("PASS all-types         (time/zoned-dt/point/vector/year-month/day-second)")


def test_path_decode(db):
    # its own two nodes and edge under the test label, so it needs no seeded data
    db.execute(f"INSERT (:{LABEL} {{name: 'P1'}})-[:KNOWS]->(:{LABEL} {{name: 'P2'}})")
    r = db.query(f"MATCH p = (n:{LABEL})-[e:KNOWS]->(m:{LABEL}) RETURN p LIMIT 1")
    p = r.rows[0][0]
    assert p["_kind"] == "path", p
    assert len(p["nodes"]) == 2 and len(p["edges"]) == 1, p
    assert p["nodes"][0]["_kind"] == "node" and p["edges"][0]["_kind"] == "edge", p
    assert p["nodes"][0]["uuid"], "node should carry the 8-byte internal-id trailer"
    print(f"PASS path-decode       ({len(p['nodes'])} nodes, {len(p['edges'])} edge, uuid trailer present)")


def test_blob_image_roundtrip(db):
    # a real 1x1 PNG stored as a BLOB property and read back byte-for-byte
    import base64
    png = base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+M8AAAMBAQDJ/pLvAAAAAElFTkSuQmCC")
    db.execute("MATCH (n:Tina4Blob) DETACH DELETE n")
    db.execute("INSERT (:Tina4Blob {name: 'pic', photo: $img})", params={"img": png})
    got = db.query("MATCH (n:Tina4Blob) RETURN n").rows[0][0]["properties"]["photo"]
    db.execute("MATCH (n:Tina4Blob) DETACH DELETE n")
    assert isinstance(got, (bytes, bytearray)) and bytes(got) == png, "BLOB roundtrip"
    print(f"PASS blob-roundtrip     (stored+read a {len(png)}-byte PNG intact)")


def test_write_fails_loud(db):
    try:
        db.execute("THIS IS NOT GQL")
        raise AssertionError("a bad statement must raise, not return")
    except UltipaError as e:
        assert e.message
    print("PASS write-fails-loud")


def test_large_read(db):
    # 6.3.x refuses a result this size on the plain Gql call ("result set too large,
    # use streaming API"); query() reads it through GqlStream instead, and stream()
    # yields it a batch at a time.
    n = 25000
    r = db.query(f"UNWIND range(1, {n}) AS x RETURN x")
    assert len(r) == n and r.rows[0] == [1] and r.rows[-1] == [n], (len(r), r.rows[:1], r.rows[-1:])
    seen = sum(1 for _ in db.stream(f"UNWIND range(1, {n}) AS x RETURN x"))
    assert seen == n, seen
    print(f"PASS large-read        ({n} rows by query() and by stream())")


def test_connect_timeout():
    started = time.monotonic()
    try:
        UltipaClient("10.255.255.1", 60061, "admin", "x", connect_timeout=2).connect()
        raise AssertionError("expected UltipaConnectError")
    except UltipaConnectError as e:
        elapsed = time.monotonic() - started
        assert e.host == "10.255.255.1" and e.port == 60061
        assert elapsed < 5, f"timeout not honoured: {elapsed:.2f}s"
        print(f"PASS connect-timeout   ({e}, elapsed {elapsed:.2f}s)")


if __name__ == "__main__":
    db = UltipaClient.from_url(URL, connect_timeout=8).connect()
    db.graph = GRAPH  # data queries need a graph in RBAC mode
    _cleanup(db)
    try:
        test_scalar_roundtrip(db)
        test_node_write_read(db)
        test_map_decode(db)
        test_date_decimal_decode(db)
        test_all_types_decode(db)
        test_path_decode(db)
        test_blob_image_roundtrip(db)
        test_write_fails_loud(db)
        test_large_read(db)
    finally:
        _cleanup(db)
        db.close()
    test_connect_timeout()
    print("\nALL DRIVER TESTS PASSED")
