"""tina4-ultipa - a thin gRPC client for the Ultipa (gqldb) graph database.

Used by Tina4's graph data layer, and usable standalone:

    from tina4_ultipa import UltipaClient
    db = UltipaClient.from_url("ultipa://admin:pass@host:60061/mygraph")
    for row in db.query("MATCH (n) RETURN n LIMIT 10"):
        print(row)
"""
from .client import UltipaClient, UltipaResult, DEFAULT_PORT
from .errors import UltipaError, UltipaConnectError

__all__ = ["UltipaClient", "UltipaResult", "UltipaError", "UltipaConnectError", "DEFAULT_PORT"]
__version__ = "0.2.1"
