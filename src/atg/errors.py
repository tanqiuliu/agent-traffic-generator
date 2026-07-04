"""Shared exception types."""


class TargetError(Exception):
    """A target interaction failed (non-2xx, transport error, protocol violation)."""
