"""AI Integration Builder pipeline package.

Configures package-wide logging once on import.
"""

import logging

LOG_FORMAT = "%(asctime)s - %(levelname)s - %(module)s - %(message)s"


def _configure_logging() -> None:
    """Configure root logging once with time, level, module, and message."""
    root_logger = logging.getLogger()
    if not root_logger.handlers:
        logging.basicConfig(
            level=logging.INFO,
            format=LOG_FORMAT,
        )


_configure_logging()
