"""Verify that the served frontend was built with this backend."""
from pathlib import Path

from .constants import APP_BUILD


def frontend_build_error(dist: Path) -> str | None:
    index = dist / 'index.html'
    if not index.is_file():
        return 'Интерфейс не собран. В папке frontend выполните npm ci и npm run build.'
    try:
        html = index.read_text(encoding='utf-8')
    except (OSError, UnicodeError):
        return 'Не удалось прочитать собранный интерфейс. Пересоберите frontend.'
    if f'<meta name="korpus-build" content="{APP_BUILD}"' not in html:
        return 'Интерфейс от другой версии. В папке frontend выполните npm ci и npm run build.'
    return None
