"""Web research: Tavily (built for LLM agents) when a key is set, else DuckDuckGo."""
from __future__ import annotations

import logging
from typing import Any, Dict, List

from app.core.config import settings

logger = logging.getLogger(__name__)


def web_search(query: str, max_results: int | None = None) -> List[Dict[str, Any]]:
    n = max_results or settings.web_results
    try:
        if settings.tavily_api_key:
            from tavily import TavilyClient

            client = TavilyClient(api_key=settings.tavily_api_key)
            # a chat turn must not hang on a slow search: deep search first, then a quick one
            for depth, timeout in (("advanced", 20), ("basic", 10)):
                try:
                    res = client.search(query, max_results=n, search_depth=depth, timeout=timeout)
                    return [{"type": "web", "title": r.get("title"), "url": r.get("url"),
                             "text": (r.get("content") or "")[:1500]} for r in res.get("results", [])]
                except Exception as exc:
                    logger.warning("Tavily %s search failed (%s); %s", depth, exc,
                                   "retrying with a quick search" if depth == "advanced" else "falling back to DuckDuckGo")
        from ddgs import DDGS

        with DDGS() as ddg:
            rows = list(ddg.text(query, max_results=n))
        return [{"type": "web", "title": r.get("title"), "url": r.get("href"), "text": (r.get("body") or "")[:1500]} for r in rows]
    except Exception as exc:  # search outages must not break the chat
        logger.warning("Web search failed: %s", exc)
        return []


def web_provider() -> str:
    return "tavily" if settings.tavily_api_key else "duckduckgo"
