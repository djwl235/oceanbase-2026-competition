import asyncio
import hashlib
import json
from pathlib import Path
import sys
from unittest import TestCase

sys.path.insert(0, str(Path(__file__).parent))
from game import Game, fresh, resolve
from powercontext.builtin.persistence.sqlite import SQLiteConfig
from powercontext.builtin.runtime import BuiltinConfig, open_builtin_contexts
from powercontext.builtin.artifacts.memory import MemoryEntryInput


def test_branching_rules():
    state = fresh()
    for answer in ("2", "3", "1"):
        state, response = resolve(state, answer)
    assert response["score"] == 3 and response["case"] == 3
    _, archive = resolve(state, "档案")
    assert "消失的余额" in archive["answer"]
    state, response = resolve(state, "重新开局")
    assert state["round"] == 2 and state["case"] == 0 and state["score"] == 0


def test_native_memory_restart_isolation_and_idempotency(tmp_path):
    async def scenario():
        config = BuiltinConfig(database=SQLiteConfig(url=f"sqlite+aiosqlite:///{tmp_path / 'game.db'}"))
        async with open_builtin_contexts(config) as contexts:
            game = Game(contexts)
            first = await game.turn("alice", "2", "first")
            duplicate = await game.turn("alice", "2", "first")
            assert duplicate["replayed"] and first["memory_ref"] == duplicate["memory_ref"]
            assert (await game.turn("bob", "开局", "first"))["score"] == 0
            a, b = await asyncio.gather(game.turn("alice", "3", "second"), game.turn("alice", "1", "third"))
            assert b["score"] == 3
            delayed = await game.turn("alice", "2", "first")
            assert delayed == {**first, "replayed": True}
            assert (await game.turn("alice", "3", "second"))["memory_ref"] == a["memory_ref"]
        async with open_builtin_contexts(config) as contexts:
            game = Game(contexts)
            result = await game.turn("alice", "档案", "fourth")
            assert result["score"] == 3 and "错认的证据" in result["answer"]
            assert await game.turn("alice", "2", "first") == {**first, "replayed": True}
            assert (await game.turn("bob", "开局", "second"))["case"] == 0
            with TestCase().assertRaises(ValueError):
                await game.turn("alice", "1", "first")
    asyncio.run(scenario())


def test_legacy_receipts_keep_original_reference_after_upgrade(tmp_path):
    async def scenario():
        config = BuiltinConfig(database=SQLiteConfig(url=f"sqlite+aiosqlite:///{tmp_path / 'legacy.db'}"))
        scope = "detective-" + hashlib.sha256(b"legacy").hexdigest()
        references = []
        async with open_builtin_contexts(config) as contexts:
            context = await contexts.get(scope)
            memory = context.artifacts.memory
            head, entry, state = None, None, fresh()
            # Write the exact pre-upgrade receipt format with the real SDK.
            for request_id, action in (("first", "2"), ("second", "3"), ("third", "1")):
                state, response = resolve(state, action)
                state["requests"].append({"request_id": request_id, "action": action, "response": response})
                head = await memory.remember(memory=head, entries=(MemoryEntryInput(kind="game-state",
                    text=json.dumps(state, ensure_ascii=False), entry=entry),), mode="append")
                references.append(head.as_ref().model_dump(mode="json"))
                entry = (await memory.entries(head))[0]
            game = Game(contexts)
            for index, (request_id, action) in enumerate((("first", "2"), ("second", "3"), ("third", "1"))):
                result = await game.turn("legacy", action, request_id)
                assert result["replayed"] and result["memory_ref"] == references[index]
            assert (await memory.head(context.artifacts.memory_artifact_id)).revision == 3
            await game.turn("legacy", "档案", "fourth")
        async with open_builtin_contexts(config) as contexts:
            game = Game(contexts)
            assert (await game.turn("legacy", "2", "first"))["memory_ref"] == references[0]
            assert (await game.turn("legacy", "1", "third"))["memory_ref"] == references[2]
    asyncio.run(scenario())
