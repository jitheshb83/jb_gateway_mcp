"""Base types for errors the gateway raises on purpose."""


class ClientSafeError(Exception):
    """Marker: the message holds no secrets, so it may be sent to the MCP client."""


class InvalidInputError(ClientSafeError, ValueError):
    """A tool argument failed one of the gateway's own checks."""
