from __future__ import annotations

"""
Клиенты для получения данных из бирж/провайдеров.

Сейчас реализован:
- BybitDataClient

Плагины дополнительных провайдеров (Coinalyze, Santiment) можно добавлять рядом.
"""

from .bybit import BybitDataClient, BybitInstrument  # noqa: F401
from .coinalyze import CoinalyzeClient  # noqa: F401


