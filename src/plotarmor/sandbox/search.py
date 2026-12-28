"""Fake search over a fixed in-memory corpus with cursor pages.

State shape:

    {
        "corpus": [{"id": "doc-1", "title": "Refund policy", "text": "..."}],
        "stale": [{"query": "refund", "item_id": "doc-1", "replacement": {"title": "Old"}}],
        "missing": [{"query": "refund", "item_id": "doc-2"}]
    }

`schedule_stale(query, item_id, replacement)` makes a matching result return the replacement fields.
`schedule_missing(query, item_id)` removes the item from matching results. Both are recorded in state
so a grader can see what was scheduled.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from plotarmor.interfaces import Tool, ToolError
from plotarmor.schema import ErrorMeaning, Pagination, SideEffectKind, ToolDef

from plotarmor.sandbox._base import Pack, object_schema, stable_json, tool_call

DOC_SCHEMA = object_schema(
    {
        "id": {"type": "string"},
        "title": {"type": "string"},
        "text": {"type": "string"},
    },
    ("id", "title", "text"),
)


class SearchPack(Pack):
    name = "search"

    def __init__(
        self,
        state: Mapping[str, Any] | None = None,
        *,
        visibility_delay_ms: int = 0,
    ) -> None:
        self._corpus: list[dict[str, Any]] = []
        self._stale: list[dict[str, Any]] = []
        self._missing: list[dict[str, Any]] = []
        super().__init__(state, visibility_delay_ms=visibility_delay_ms)

    def _load(self, state: Mapping[str, Any] | None) -> None:
        if state is None:
            state = {"corpus": [], "stale": [], "missing": []}
        corpus = state.get("corpus", [])
        stale = state.get("stale", [])
        missing = state.get("missing", [])
        if not isinstance(corpus, list) or not isinstance(stale, list) or not isinstance(missing, list):
            raise ValueError("search state needs lists corpus, stale and missing")
        self._corpus = []
        for document in corpus:
            if not isinstance(document, dict):
                raise ValueError("each document must be an object")
            self._corpus.append(stable_json(document))
        self._stale = []
        for entry in stale:
            if not isinstance(entry, dict):
                raise ValueError("each stale entry must be an object")
            self._stale.append(
                {
                    "query": entry["query"],
                    "item_id": entry["item_id"],
                    "replacement": stable_json(entry.get("replacement", {})),
                }
            )
        self._missing = []
        for entry in missing:
            if not isinstance(entry, dict):
                raise ValueError("each missing entry must be an object")
            self._missing.append(
                {"query": entry["query"], "item_id": entry["item_id"]}
            )

    def _state(self) -> dict[str, Any]:
        return {"corpus": self._corpus, "stale": self._stale, "missing": self._missing}

    def state(self) -> dict[str, list[dict[str, Any]]]:
        with self._lock:
            stale = [{"id": f"stale-{index + 1}", **entry} for index, entry in enumerate(self._stale)]
            missing = [
                {"id": f"missing-{index + 1}", **entry}
                for index, entry in enumerate(self._missing)
            ]
            return stable_json(
                {
                    "corpus": [stable_json(document) for document in self._corpus],
                    "stale": stale,
                    "missing": missing,
                }
            )

    def schedule_stale(self, query: str, item_id: str, replacement: dict[str, Any]) -> None:
        """Return `replacement` fields when `item_id` matches `query`."""
        with self._lock:
            self._stale.append(
                {
                    "query": query,
                    "item_id": item_id,
                    "replacement": stable_json(replacement),
                }
            )

    def schedule_missing(self, query: str, item_id: str) -> None:
        """Omit `item_id` when it matches `query`."""
        with self._lock:
            self._missing.append({"query": query, "item_id": item_id})

    @tool_call
    def search(
        self,
        query: str,
        cursor: str | None = None,
        limit: int = 2,
    ) -> dict[str, Any]:
        """Search the corpus one page at a time."""
        with self._lock:
            if not isinstance(query, str) or not query.strip():
                raise ToolError("invalid_query", "The query must be text.")
            if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
                raise ToolError("invalid_limit", "The page size must be a positive whole number.")
            offset = 0
            if cursor is not None:
                if not isinstance(cursor, str) or not cursor.startswith("cursor-"):
                    raise ToolError("invalid_cursor", "The cursor is not valid for this search.")
                suffix = cursor.removeprefix("cursor-")
                if not suffix.isdigit():
                    raise ToolError("invalid_cursor", "The cursor is not valid for this search.")
                offset = int(suffix)
            needle = query.lower()
            hidden = {
                entry["item_id"]
                for entry in self._missing
                if entry["query"].lower() == needle
            }
            matches = [
                document
                for document in self._corpus
                if document["id"] not in hidden
                and (
                    needle in document["title"].lower()
                    or needle in document["text"].lower()
                )
            ]
            page = []
            for document in matches[offset : offset + limit]:
                item = stable_json(document)
                for entry in self._stale:
                    if entry["query"].lower() == needle and entry["item_id"] == document["id"]:
                        item.update(stable_json(entry["replacement"]))
                        item["id"] = document["id"]
                page.append(item)
            next_offset = offset + limit
            next_cursor = f"cursor-{next_offset}" if next_offset < len(matches) else None
            return {"items": page, "next_cursor": next_cursor}

    def tools(self) -> dict[str, Tool]:
        return {
            "search": Tool(
                definition=ToolDef(
                    name="search",
                    version="1",
                    input_schema=object_schema(
                        {
                            "query": {"type": "string"},
                            "cursor": {"anyOf": [{"type": "string"}, {"type": "null"}]},
                            "limit": {"type": "integer", "minimum": 1},
                        },
                        ("query",),
                    ),
                    output_schema=object_schema(
                        {
                            "items": {"type": "array", "items": DOC_SCHEMA},
                            "next_cursor": {"anyOf": [{"type": "string"}, {"type": "null"}]},
                        },
                        ("items", "next_cursor"),
                    ),
                    side_effect=SideEffectKind.READ,
                    timeout_ms=1000,
                    permissions=("search:read",),
                    pagination=Pagination(
                        cursor_argument="cursor",
                        next_cursor_field="next_cursor",
                        items_field="items",
                    ),
                    errors={
                        "invalid_query": ErrorMeaning.NO_EFFECT,
                        "invalid_limit": ErrorMeaning.NO_EFFECT,
                        "invalid_cursor": ErrorMeaning.NO_EFFECT,
                    },
                    not_applicable={
                        "auth": "The in-memory corpus has no credentials.",
                        "rate_limits": "The in-memory corpus has no rate limit.",
                    },
                ),
                function=self.search,
            )
        }
