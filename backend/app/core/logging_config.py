"""Налаштування логування з YAML-файлу + зміна рівнів у рантаймі.

Файл: settings.log_config (за замовчуванням backend/logging.yaml). Шлях
шукається відносно поточної директорії, кореня репозиторію та директорії
backend/ — тож працює і в контейнері (/app), і локально (cd backend).
Якщо файл не знайдено або він некоректний — fallback на basicConfig +
кільцевий буфер (логи в UI працюють завжди).
"""

from __future__ import annotations

import logging
import logging.config
import os
from pathlib import Path
from typing import Any

from app.config import settings
from app.core.log_buffer import RingBufferHandler

log = logging.getLogger(__name__)

BACKEND_DIR = Path(__file__).resolve().parents[2]  # .../backend
REPO_ROOT = BACKEND_DIR.parent

LEVELS = ("CRITICAL", "ERROR", "WARNING", "INFO", "DEBUG")
# Логери, рівень яких показуємо в GET /api/logs/level навіть якщо ще не створені
KNOWN_LOGGERS = (
    "app",
    "app.loader",
    "app.application",
    "app.services.mongodb_service",
    "app.services.elasticsearch_service",
    "app.services.neo4j_service",
    "app.services.redis_service",
    "app.request",
    "uvicorn.access",
)

_configured_from: str | None = None


def resolve_path(path_str: str) -> Path | None:
    """Знайти файл: як є, відносно кореня репо, відносно backend/."""
    p = Path(path_str)
    candidates = [p] if p.is_absolute() else [Path.cwd() / p, REPO_ROOT / p, BACKEND_DIR / p, BACKEND_DIR / p.name]
    for c in candidates:
        if c.is_file():
            return c
    return None


def resolve_log_dir() -> Path:
    p = Path(settings.log_dir)
    if not p.is_absolute():
        p = REPO_ROOT / p
    return p


def _prepare(config: dict[str, Any], log_dir: Path) -> dict[str, Any]:
    """Підставити log_dir у файлові handler-и; прибрати ті, що не можуть відкрити файл."""
    handlers = config.get("handlers", {}) or {}
    broken: list[str] = []
    for name, h in handlers.items():
        filename = h.get("filename")
        if not filename:
            continue
        fp = Path(os.path.expandvars(str(filename)))
        if not fp.is_absolute():
            fp = log_dir / fp
        try:
            fp.parent.mkdir(parents=True, exist_ok=True)
            with open(fp, "a", encoding="utf-8"):
                pass
            h["filename"] = str(fp)
        except OSError as e:
            broken.append(name)
            print(f"[logging] файл логів {fp} недоступний ({e}) — handler '{name}' вимкнено")
    for name in broken:
        handlers.pop(name, None)
    if broken:
        for section in [config.get("root", {})] + list((config.get("loggers") or {}).values()):
            if isinstance(section, dict) and "handlers" in section:
                section["handlers"] = [x for x in section["handlers"] if x not in broken]
    env_level = (settings.log_level or "").upper()
    if env_level in LEVELS:
        config.setdefault("root", {})["level"] = env_level
    return config


def setup_logging(force: bool = False) -> str:
    """Налаштувати логування. Ідемпотентно (повторний виклик нічого не робить без force).

    Повертає опис джерела конфігурації (шлях до YAML або "basicConfig").
    """
    global _configured_from
    if _configured_from and not force:
        return _configured_from

    log_dir = resolve_log_dir()
    cfg_path = resolve_path(settings.log_config)
    if cfg_path is not None:
        try:
            import yaml

            with open(cfg_path, encoding="utf-8") as f:
                config = yaml.safe_load(f) or {}
            logging.config.dictConfig(_prepare(config, log_dir))
            _configured_from = str(cfg_path)
            log.info("Логування налаштовано з %s (каталог логів %s)", cfg_path, log_dir)
            return _configured_from
        except Exception as e:  # некоректний YAML / клас handler-а
            print(f"[logging] не вдалося застосувати {cfg_path}: {e!r} — fallback на basicConfig")

    level = getattr(logging, (settings.log_level or "INFO").upper(), logging.INFO)
    logging.basicConfig(
        level=level,
        format="%(asctime)s.%(msecs)03d %(levelname)-7s [%(name)s] %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
        force=True,
    )
    root = logging.getLogger()
    if not any(isinstance(h, RingBufferHandler) for h in root.handlers):
        root.addHandler(RingBufferHandler())
    logging.getLogger("uvicorn.access").setLevel(logging.WARNING)
    _configured_from = "basicConfig"
    log.warning("Файл конфігурації логування %s не знайдено — basicConfig", settings.log_config)
    return _configured_from


def configured_from() -> str | None:
    return _configured_from


def get_levels() -> dict[str, Any]:
    """{"root": "INFO", "loggers": {name: effective_level}} для app.* та відомих логерів."""
    names = set(KNOWN_LOGGERS)
    for name in list(logging.Logger.manager.loggerDict.keys()):
        if name == "app" or name.startswith("app.") or name.startswith("uvicorn"):
            obj = logging.Logger.manager.loggerDict.get(name)
            if isinstance(obj, logging.Logger):
                names.add(name)
    loggers = {n: logging.getLevelName(logging.getLogger(n).getEffectiveLevel()) for n in sorted(names)}
    return {"root": logging.getLevelName(logging.getLogger().level), "loggers": loggers}


def set_level(level: str, logger_name: str | None = None) -> dict[str, Any]:
    """Змінити рівень root (logger_name=None/""/"root") або конкретного логера."""
    lvl = level.upper()
    if lvl not in LEVELS:
        raise ValueError(f"Невідомий рівень {level!r}; допустимі: {', '.join(LEVELS)}")
    if not logger_name or logger_name == "root":
        logging.getLogger().setLevel(lvl)
        target = "root"
    else:
        logging.getLogger(logger_name).setLevel(lvl)
        target = logger_name
    # Через WARNING, щоб зміну було видно навіть коли рівень підвищено
    logging.getLogger("app.core.logging").warning("Рівень логування %s → %s", target, lvl)
    return get_levels()
