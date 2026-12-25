"""Compatibility shims for the relationship core.

The original plugin imports a few AstrBot/aiocqhttp classes directly.  Keep the
relationship features importable even if those private module paths move; the
runtime commands still check for the OneBot client before doing anything.
"""

from __future__ import annotations

from typing import Any

try:  # current AstrBot layout
    from astrbot.core.platform.sources.aiocqhttp.aiocqhttp_message_event import (
        AiocqhttpMessageEvent,
    )
except Exception:  # noqa: BLE001
    try:
        from astrbot.api.event import AstrMessageEvent as AiocqhttpMessageEvent
    except Exception:  # noqa: BLE001
        AiocqhttpMessageEvent = Any  # type: ignore[assignment,misc]

try:
    from aiocqhttp import CQHttp
except Exception:  # noqa: BLE001
    CQHttp = Any  # type: ignore[assignment,misc]

__all__ = ["AiocqhttpMessageEvent", "CQHttp"]
