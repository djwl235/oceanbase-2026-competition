"""A small branching detective game whose player state lives in PowerContext."""
from __future__ import annotations

import asyncio
import hashlib
import json
from weakref import WeakValueDictionary

from powercontext.builtin.artifacts.memory import MemoryEntryInput
from powercontext.errors import ArtifactNotFoundError
from rules import CASES, fresh, resolve



class RevisionConflict(ValueError):
    """A newer turn committed after the Dify snapshot was read."""


class Game:
    def __init__(self, contexts):
        self.contexts = contexts
        self._locks: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()

    @staticmethod
    async def _original_reference(memory, head, receipt):
        """Recover pre-upgrade receipts from actual immutable Memory snapshots."""
        candidate = None
        candidate_was_last = False
        upper = head.revision
        while upper:
            lower = max(0, upper - 32)
            snapshots = await memory.revisions(head, since_revision=lower, through_revision=upper)
            for snapshot in reversed(snapshots):
                entries = await memory.entries(snapshot)
                if len(entries) != 1:
                    raise ValueError("invalid historical game state")
                requests = json.loads(entries[0].text)["requests"]
                original = next((item for item in requests
                                 if item["request_id"] == receipt["request_id"]), None)
                if original is None:
                    if candidate is not None and candidate_was_last:
                        return candidate
                    raise ValueError("original request snapshot is unavailable")
                if original["action"] != receipt["action"] or original["response"] != receipt["response"]:
                    raise ValueError("request history conflicts with saved response")
                candidate = snapshot.as_ref().model_dump(mode="json")
                candidate_was_last = requests[-1]["request_id"] == receipt["request_id"]
            upper = lower
        if candidate is None or not candidate_was_last:
            raise ValueError("original request snapshot is unavailable")
        return candidate

    @staticmethod
    def _identity(player, action, request_id):
        if not all(isinstance(value, str) and value.strip() for value in (player, action, request_id)):
            raise ValueError("player, action and request_id are required strings")
        if len(player) > 256 or len(action) > 2000 or len(request_id) > 128:
            raise ValueError("request field exceeds limit")
        return "detective-" + hashlib.sha256(player.encode()).hexdigest()

    @staticmethod
    def _public_state(state):
        return {key: state[key] for key in ("case", "score", "round", "history")}

    async def _load(self, scope):
        context = await self.contexts.get(scope)
        memory = context.artifacts.memory
        try:
            head, entries = await memory.head_entries(context.artifacts.memory_artifact_id)
            if len(entries) != 1:
                raise ValueError("invalid game state: expected one state entry")
            entry = entries[0]
            previous = json.loads(entry.text)
        except ArtifactNotFoundError:
            head, entry, previous = None, None, fresh()
        return memory, head, entry, previous

    async def snapshot(self, player: str, action: str, request_id: str):
        scope = self._identity(player, action, request_id)
        lock = self._locks.setdefault(scope, asyncio.Lock())
        async with lock:
            _, head, _, previous = await self._load(scope)
            return {"state": self._public_state(previous),
                    "revision": head.revision if head is not None else 0,
                    "memory_ref": head.as_ref().model_dump(mode="json") if head is not None else None}

    async def commit(self, player: str, action: str, request_id: str,
                     base_revision: int, state: dict, response: dict):
        if type(base_revision) is not int or base_revision < 0:
            raise ValueError("invalid base revision")
        if not isinstance(state, dict) or not isinstance(response, dict):
            raise ValueError("invalid proposed turn")
        return await self._transition(player, action, request_id,
                                      (base_revision, state, response))

    async def turn(self, player: str, action: str, request_id: str):
        """Compatibility API; the submitted Chatflow uses snapshot and commit."""
        return await self._transition(player, action, request_id)

    async def _transition(self, player, action, request_id, proposal=None):
        scope = self._identity(player, action, request_id)
        lock = self._locks.setdefault(scope, asyncio.Lock())
        async with lock:
            memory, head, entry, previous = await self._load(scope)
            if previous["requests"] and "memory_ref" not in previous["requests"][-1]:
                previous["requests"][-1]["memory_ref"] = head.as_ref().model_dump(mode="json")
            # A retried commit returns its original receipt even when a newer
            # snapshot exists. It never writes a second revision.
            for receipt in previous["requests"]:
                if receipt["request_id"] == request_id:
                    if receipt["action"] != action:
                        raise ValueError("request_id replay conflicts with original action")
                    reference = receipt.get("memory_ref")
                    if reference is None:
                        reference = await self._original_reference(memory, head, receipt)
                    return {**receipt["response"], "replayed": True, "memory_ref": reference}
            state, response = resolve(previous, action)
            if proposal is not None:
                revision, candidate_state, candidate_response = proposal
                if revision != (head.revision if head is not None else 0):
                    raise RevisionConflict("player state advanced; read a new snapshot")
                # Compare canonical JSON as well as structure so bools cannot
                # masquerade as numeric game fields during validation.
                canonical = lambda value: json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
                if (canonical(candidate_state) != canonical(self._public_state(state))
                        or canonical(candidate_response) != canonical(response)):
                    raise ValueError("Dify candidate does not match the case rules")
            state["requests"] = (previous["requests"] + [{"request_id": request_id, "action": action,
                                                           "response": response}])[-32:]
            saved = await memory.remember(memory=head, entries=(MemoryEntryInput(kind="game-state",
                text=json.dumps(state, ensure_ascii=False, separators=(",", ":")), entry=entry),), mode="append")
            if saved is None:
                raise RuntimeError("PowerContext did not persist the turn")
            return {**response, "replayed": False, "memory_ref": saved.as_ref().model_dump(mode="json")}
