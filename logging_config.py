"""标准库日志配置；文件日志显式启用，适用于当前单进程。"""
import logging
import os
from logging.handlers import RotatingFileHandler
from pathlib import Path


def configure_logging():
    logger = logging.getLogger("enterprise_support")
    logger.setLevel(getattr(logging, os.getenv("APP_LOG_LEVEL", "INFO").upper(), logging.INFO))
    formatter = logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s")
    if not any(getattr(h, "_enterprise_console", False) for h in logger.handlers):
        handler = logging.StreamHandler()
        handler._enterprise_console = True
        handler.setFormatter(formatter)
        logger.addHandler(handler)
    log_file = os.getenv("APP_LOG_FILE", "").strip()
    # 重复启动 / reload 不重复安装同一个文件处理器。
    existing = [h for h in logger.handlers if getattr(h, "_enterprise_file", False)]
    for handler in existing:
        if not log_file or handler.baseFilename != str(Path(log_file).resolve()):
            logger.removeHandler(handler)
            handler.close()
    if log_file and not any(getattr(h, "_enterprise_file", False) for h in logger.handlers):
        path = Path(log_file).resolve()
        path.parent.mkdir(parents=True, exist_ok=True)
        handler = RotatingFileHandler(path, maxBytes=10 * 1024 * 1024, backupCount=5, encoding="utf-8")
        handler._enterprise_file = True
        handler.setFormatter(formatter)
        logger.addHandler(handler)
