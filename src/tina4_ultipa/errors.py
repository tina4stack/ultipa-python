"""Driver errors. Writes and bad statements fail LOUD (raise), never a falsy
return - the framework's graph layer relies on this."""


class UltipaError(Exception):
    """A gqldb server or protocol error. `code` is the gRPC status name when known."""

    def __init__(self, message, code=None, cause=None):
        super().__init__(message)
        self.message = message
        self.code = code
        self.__cause__ = cause


class UltipaConnectError(UltipaError):
    """Could not connect within the timeout. Names host, port and elapsed seconds."""

    def __init__(self, host, port, elapsed, cause=None):
        super().__init__(
            f"could not connect to ultipa at {host}:{port} within {elapsed:.2f}s",
            code="UNAVAILABLE",
            cause=cause,
        )
        self.host, self.port, self.elapsed = host, port, elapsed
