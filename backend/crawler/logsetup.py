"""Logging setup shared by every crawler entry point."""

import logging


def configure_logging(level: str | int = "INFO") -> None:
    """Set up logging so no request URL (account names, webhook) reaches the logs.

    `setup_logging` keeps httpx at WARNING; httpcore is set here as well, because it logs
    connection details at DEBUG.
    """
    from backend.common.logging import setup_logging

    setup_logging(level)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
