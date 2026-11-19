"""Dialogue archives backed by native PowerContext Memory, isolated per player."""
import asyncio
import hashlib
import json
from weakref import WeakValueDictionary

from powercontext.builtin.artifacts.memory import MemoryEntryInput
from powercontext.errors import ArtifactNotFoundError
from story_rules import player_statement


class Story:
    def __init__(self, contexts):
        self.contexts = contexts
        self.locks = WeakValueDictionary()

    @staticmethod
    def identity(player, query, request_id):
        if not all(isinstance(x, str) and x.strip() for x in (player, query, request_id)):
            raise ValueError("player, query and request_id are required strings")
        if len(player) > 256 or len(query) > 500 or len(request_id) > 128:
            raise ValueError("story input exceeds the declared limits")
        return "story-" + hashlib.sha256(player.encode()).hexdigest()

    async def load(self, scope):
        context = await self.contexts.get(scope)
        memory = context.artifacts.memory
        try:
            head, entries = await memory.head_entries(context.artifacts.memory_artifact_id)
            if len(entries) != 1:
                raise ValueError("invalid story archive")
            state = json.loads(entries[0].text)
            if state["turns"] and "memory_ref" not in state["turns"][-1]:
                state["turns"][-1]["memory_ref"] = head.as_ref().model_dump(mode="json")
            return memory, head, entries[0], state
        except ArtifactNotFoundError:
            return memory, None, None, {"turns": []}

    async def search(self, player, query, request_id):
        scope = self.identity(player, query, request_id)
        lock = self.locks.setdefault(scope, asyncio.Lock())
        async with lock:
            _, head, _, state = await self.load(scope)
            facts = [x for x in state["turns"] if x["statement"]]
            # Recent explicit player statements, in chronological order. Story
            # generation is separate and never promoted to a player statement.
            chosen, remaining = [], 700
            for turn in reversed(facts[-8:]):
                excerpt = turn["query"][:min(200, remaining)]
                if not excerpt:
                    break
                chosen.append({"text": excerpt, "memory_ref": turn["memory_ref"]})
                remaining -= len(excerpt)
            chosen.reverse()
            last_story = next((x["answer"][:160] for x in reversed(state["turns"])
                               if x["statement"]), "")
            return {"facts": chosen, "grounded_count": len(chosen),
                    "memory_text": "\n".join(x["text"] for x in chosen),
                    "last_story": last_story,
                    "memory_ref": head.as_ref().model_dump(mode="json") if head else None}

    async def remember(self, player, query, request_id, answer):
        scope = self.identity(player, query, request_id)
        if not isinstance(answer, str) or not answer.strip() or len(answer) > 4000:
            raise ValueError("a nonempty bounded model answer is required")
        lock = self.locks.setdefault(scope, asyncio.Lock())
        async with lock:
            memory, head, entry, state = await self.load(scope)
            for turn in state["turns"]:
                if turn["request_id"] == request_id:
                    if turn["query"] != query:
                        raise ValueError("request_id conflicts with the original player input")
                    return {"answer": turn["answer"], "memory_ref": turn["memory_ref"],
                            "replayed": True}
            turn = {"request_id": request_id, "query": query, "answer": answer,
                    "statement": player_statement(query)}
            state["turns"] = (state["turns"] + [turn])[-32:]
            saved = await memory.remember(memory=head, entries=(MemoryEntryInput(
                kind="story-state", text=json.dumps(state, ensure_ascii=False), entry=entry),), mode="append")
            if saved is None:
                raise RuntimeError("PowerContext did not persist the story turn")
            return {"answer": answer, "memory_ref": saved.as_ref().model_dump(mode="json"),
                    "replayed": False}
