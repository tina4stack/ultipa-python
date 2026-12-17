"""gRPC stubs for gqldb - no generated code, no protobuf runtime.

The stub is just `channel.unary_unary(method, request_serializer,
response_deserializer)`. grpcio never touches the payload; our _pb codec
does. That means we ship a Tina4-style thin driver: grpcio for HTTP/2 +
gRPC framing, our own bytes for the message body.
"""
from . import _pb as pb


class SessionServiceStub:
    """Auth. Login exchanges credentials for a session_id."""

    def __init__(self, channel):
        self.Login = channel.unary_unary(
            "/gqldb.SessionService/Login",
            request_serializer=pb.serialize_login_request,
            response_deserializer=pb.deserialize_login_response,
        )


class QueryServiceStub:
    """GQL execution. Gql runs a statement and returns every row in one
    response; GqlStream runs it and streams the rows back in batches (the
    server's -batch-size, 100 by default), for results the server will not
    put in one response."""

    def __init__(self, channel):
        self.Gql = channel.unary_unary(
            "/gqldb.QueryService/Gql",
            request_serializer=pb.serialize_gql_request,
            response_deserializer=pb.deserialize_gql_response,
        )
        self.GqlStream = channel.unary_stream(
            "/gqldb.QueryService/GqlStream",
            request_serializer=pb.serialize_gql_request,
            response_deserializer=pb.deserialize_gql_response,
        )
