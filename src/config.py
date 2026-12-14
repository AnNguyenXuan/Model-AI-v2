"""Quản lý cấu hình YAML, biến môi trường (.env) và hệ thống logging xoay vòng."""

from __future__ import annotations

import logging
import os
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any, Dict

import yaml


def load_env_file(env_path: str = ".env") -> None:
    """
    Nạp biến môi trường từ file `.env` nếu tồn tại.
    Ưu tiên dùng `python-dotenv` nếu đã cài, nếu không dùng parser chuẩn tích hợp sẵn.
    Không ghi đè biến môi trường đã tồn tại trong OS/Docker.
    """
    path = Path(env_path)
    if not path.exists():
        return

    try:
        from dotenv import load_dotenv  # type: ignore

        load_dotenv(dotenv_path=path, override=False)
        return
    except ImportError:
        pass

    with open(path, "r", encoding="utf-8") as f:
        for raw_line in f:
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            key = key.strip()
            value = value.strip().strip('"').strip("'")
            if key and key not in os.environ:
                os.environ[key] = value


def load_config(config_path: str = "config/config.yaml", env_path: str = ".env") -> Dict[str, Any]:
    """Đọc cấu hình YAML và nạp kèm biến môi trường từ `.env`."""
    load_env_file(env_path)
    with open(config_path, "r", encoding="utf-8") as f:
        cfg = yaml.safe_load(f)
    if not isinstance(cfg, dict):
        raise ValueError(f"File cấu hình không hợp lệ: {config_path}")
    return cfg


def setup_logging(cfg: Dict[str, Any]) -> logging.Logger:
    """
    Thiết lập logger gốc cho toàn bộ bot:
    - Xuất ra stdout (cho `docker logs`)
    - Xuất ra file xoay vòng RotatingFileHandler (tránh đầy ổ cứng VPS 24/7)
    """
    log_cfg = cfg.get("logging", {})
    log_dir = Path(log_cfg.get("dir", "logs"))
    log_dir.mkdir(parents=True, exist_ok=True)
    log_file = log_dir / log_cfg.get("filename", "bot.log")
    max_bytes = int(log_cfg.get("max_bytes", 5 * 1024 * 1024))
    backup_count = int(log_cfg.get("backup_count", 5))

    level_name = os.getenv("LOG_LEVEL", "INFO").upper()
    level = getattr(logging, level_name, logging.INFO)

    root = logging.getLogger("h2b_v2_bot")
    root.setLevel(level)
    root.propagate = False

    # Tránh gắn trùng handler khi setup_logging được gọi nhiều lần (vd trong test)
    for existing in list(root.handlers):
        existing.close()
        root.removeHandler(existing)

    formatter = logging.Formatter(
        fmt="%(asctime)s | %(levelname)-7s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    console_handler = logging.StreamHandler()
    console_handler.setLevel(level)
    console_handler.setFormatter(formatter)

    file_handler = RotatingFileHandler(
        filename=str(log_file),
        maxBytes=max_bytes,
        backupCount=backup_count,
        encoding="utf-8",
    )
    file_handler.setLevel(level)
    file_handler.setFormatter(formatter)

    root.addHandler(console_handler)
    root.addHandler(file_handler)
    return root
