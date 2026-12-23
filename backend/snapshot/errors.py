"""Errors of the snapshot builders."""


class BuildError(Exception):
    """A snapshot file cannot be built (bad input shape, failed validation, ...)."""
