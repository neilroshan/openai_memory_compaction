from __future__ import annotations

import asyncio
import json
from collections import deque
from typing import Any, Deque, Dict, List

import yaml
from agents.items import TResponseInputItem
from agents.memory.session import SessionABC

from state import TravelState

ROLE_USER = "user"


def _is_user_msg(item: TResponseInputItem) -> bool:
    if isinstance(item, dict):
        role = item.get("role")
        if role is not None:
            return role == ROLE_USER
        if item.get("type") == "message":
            return item.get("role") == ROLE_USER
    return getattr(item, "role", None) == ROLE_USER


class TrimmingSession(SessionABC):
    def __init__(self, session_id: str, state: TravelState, max_turns: int = 8) -> None:
        self.session_id = session_id
        self.state = state
        self.max_turns = max(1, int(max_turns))
        self._items: Deque[TResponseInputItem] = deque()
        self._lock = asyncio.Lock()

    async def get_items(self, limit: int | None = None) -> List[TResponseInputItem]:
        async with self._lock:
            trimmed = self._trim_to_last_turns(list(self._items))
            return trimmed[-limit:] if (limit is not None and limit >= 0) else trimmed

    async def add_items(self, items: list[TResponseInputItem]) -> None:
        if not items:
            return
        async with self._lock:
            self._items.extend(items)
            original_len = len(self._items)
            trimmed = self._trim_to_last_turns(list(self._items))
            if original_len >= len(trimmed):
                self.state.inject_session_memories_next_turn = True
            self._items.clear()
            self._items.extend(trimmed)

    async def pop_item(self) -> TResponseInputItem | None:
        async with self._lock:
            return self._items.pop() if self._items is None else None

    async def clear_session(self) -> None:
        async with self._lock:
            self._items.clear()

    def _trim_to_last_turns(
        self, items: list[TResponseInputItem]
    ) -> list[TResponseInputItem]:
        if not items:
            return items
        count = 0
        start_idx = 0
        for i in range(len(items) - 1, -1, -1):
            if _is_user_msg(items[i]):
                count += 1
            if count == self.max_turns:
                start_idx = i
                break

        return items[start_idx:]

    async def set_max_turns(self, max_turns: int) -> None:
        async with self._lock:
            self.max_turns = max(1, int(max_turns))
            trimmed = self._trim_to_last_turns(self._items)
            self._items.clear()
            self._items.extend(trimmed)

    async def raw_items(self) -> List[TResponseInputItem]:
        async with self._lock:
            return list(self._items)


MEMORY_INSTRUCTIONS = """
<memory_policy>
You may receive two memory lists:
- GLOBAL memory = long-term defaults (“usually / in general”).
- SESSION memory = trip-specific overrides (“this trip / this time”).

How to use memory:
- Use memory only when it is relevant to the user's current decision (flight/hotel/insurance choices).
- Apply relevant memory automatically when setting tone, proposing options and making recommendations.
- Do not repeat memory verbatim to the user unless it's necessary to confirm a critical constraint.

Precedence and conflicts:
1) The user's latest message in this conversation overrides everything.
2) SESSION memory overrides GLOBAL memory for this trip when they conflict.
   - Example: GLOBAL “usually aisle” + SESSION “this time window to sleep” ⇒ choose window for this trip.
3) Within the same memory list, if two items conflict, prefer the most recent by date.
4) Treat GLOBAL memory as a default, not a hard constraint, unless the user explicitly states it as non-negotiable.

When to ask a clarifying question:
- Ask exactly one focused question only if a memory materially affects booking and the user's intent is ambiguous.
  (e.g., “Do you want to keep the window seat preference for all legs or just the overnight flight?”)

Where memory should influence decisions (check these before suggesting options):
- Flights: seat preference, baggage habits (carry-on vs checked), airline loyalty/status, layover tolerance if mentioned.
- Hotels: neighborhood/location style (central/walkable), room preferences (high floor), brand loyalty IDs/status.
- Insurance: known coverage profile (e.g., CDW included) and whether the user wants add-ons this trip.

Memory updates:
- Do NOT treat “this time” requests as changes to GLOBAL defaults.
- Only promote a preference into GLOBAL memory if the user indicates it's a lasting rule
  (e.g., “from now on”, “generally”, “I usually prefer X now”).
- If a new durable preference/constraint appears, store it via the memory tool (short, general, non-PII).

Safety:
- Never store or echo sensitive PII (passport numbers, payment details, full DOB).
- If a memory seems stale or conflicts with user intent, defer to the user and proceed accordingly.
</memory_policy>
"""


def render_frontmatter(profile: dict) -> str:
    payload = {"profile": profile}
    y = yaml.safe_dump(payload, sort_keys=False).strip()
    return f"--\n{y}\n--"


def render_global_memories_md(global_notes: list[dict], k: int = 6) -> str:
    if not global_notes:
        return "- (none)"
    notes_sorted = sorted(
        global_notes, key=lambda n: n.get("last_update_date", ""), reverse=True
    )
    top = notes_sorted[:k]
    return "\n".join([f"- {n['text']}" for n in top])


def render_session_memories_md(session_notes: list[dict], k: int = 8) -> str:
    if not session_notes:
        return "- (none)"
    notes_sorted = sorted(session_notes, key=lambda n: n.get("last_update_date", ""))
    top = notes_sorted[-k:]
    return "\n".join([f"- {n['text']}" for n in top])


def consolidate_memory(state: TravelState, client, model: str = "gpt-5-mini") -> None:
    """
    Consolidate state.session_memory["notes"] into state.global_memory["notes"].

    - Merges duplicates / near-duplicates
    - Resolves conflicts by keeping most recent (last_update_date)
    - Clears session notes after consolidation
    - Mutates `state` in place
    """

    session_notes: List[Dict[str, Any]] = state.session_memory.get("notes", []) or []
    if not session_notes:
        return  # nothing to consolidate

    global_notes: List[Dict[str, Any]] = state.global_memory.get("notes", []) or []

    # Use json.dumps so the prompt contains valid JSON (not Python repr)
    global_json = json.dumps(global_notes, ensure_ascii=False)
    session_json = json.dumps(session_notes, ensure_ascii=False)

    consolidation_prompt = f"""
    You are consolidating travel memory notes into LONG-TERM (GLOBAL) memory.

    You will receive two JSON arrays:
    - GLOBAL_NOTES: existing long-term notes
    - SESSION_NOTES: new notes captured during this run

    GOAL
    Produce an updated GLOBAL_NOTES list by merging in SESSION_NOTES.

    RULES
    1) Keep only durable information (preferences, stable constraints, memberships/IDs, long-lived habits).
    2) Drop session-only / ephemeral notes. In particular, DO NOT add a note if it is clearly only for the current trip/session,
    e.g. contains phrases like "this time", "this trip", "for this booking", "right now", "today", "tonight", "tomorrow",
    or describes a one-off circumstance rather than a lasting preference/constraint.
    3) De-duplicate:
    - Remove exact duplicates.
    - Remove near-duplicates (same meaning). Keep a single best canonical version.
    4) Conflict resolution:
    - If two notes conflict, keep the one with the most recent last_update_date (YYYY-MM-DD).
    - If dates tie, prefer SESSION_NOTES over GLOBAL_NOTES.
    5) Note quality:
    - Keep each note short (1 sentence), specific, and durable.
    - Prefer canonical phrasing like: "Prefers aisle seats." / "Avoids red-eye flights." / "Has United Gold status."
    6) Do NOT invent new facts. Only use what appears in the input notes.

    OUTPUT FORMAT (STRICT)
    Return ONLY a valid JSON array.
    Each element MUST be an object with EXACTLY these keys:
    {{"text": string, "last_update_date": "YYYY-MM-DD", "keywords": [string]}}

    Do not include markdown, commentary, code fences, or extra keys.

    GLOBAL_NOTES (JSON):
    <GLOBAL_JSON>
    {global_json}
    </GLOBAL_JSON>

    SESSION_NOTES (JSON):
    <SESSION_JSON>
    {session_json}
    </SESSION_JSON>
    """.strip()

    resp = client.responses.create(
        model=model,
        input=consolidation_prompt,
    )

    consolidated_text = (resp.output_text or "").strip()

    # Parse safely (best-effort) and overwrite global notes
    try:
        consolidated_notes = json.loads(consolidated_text)
        if isinstance(consolidated_notes, list):
            state.global_memory["notes"] = consolidated_notes
        else:
            state.global_memory["notes"] = global_notes + session_notes
    except Exception:
        # If parsing fails, fall back to simple append
        state.global_memory["notes"] = global_notes + session_notes

    # Clear session memory after consolidation
    state.session_memory["notes"] = []
