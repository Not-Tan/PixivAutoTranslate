from __future__ import annotations

import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path


def configure_job_logger(directory: str | Path) -> logging.Logger:
    """Create a compact rotating log dedicated to job lifecycle records."""

    log_directory = Path(directory).resolve()
    log_directory.mkdir(parents=True, exist_ok=True)
    log_path = log_directory / "backend.log"
    logger = logging.getLogger(f"pixiv_translate.jobs.{log_path}")
    logger.setLevel(logging.INFO)
    logger.propagate = False
    if not logger.handlers:
        handler = RotatingFileHandler(
            log_path,
            maxBytes=5 * 1024 * 1024,
            backupCount=3,
            encoding="utf-8",
        )
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        logger.addHandler(handler)
    return logger
