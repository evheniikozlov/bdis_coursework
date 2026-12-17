"""Версіоновані міграції схеми MongoDB (індекси колекції `episodes`).

Модулі `mNNNN_<назва>.py` виявляються автоматично (`runner.discover()`);
журнал застосованих версій — колекція `_migrations`. CLI: `scripts/migrate.py`.
"""

from app.migrations.runner import Migration, MigrationError, MigrationRunner, discover

__all__ = ["Migration", "MigrationError", "MigrationRunner", "discover"]
