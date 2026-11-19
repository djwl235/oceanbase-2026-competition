"""Actual native PowerContext memory on SQLite; no JSON-file replacement."""
from __future__ import annotations

from contextlib import asynccontextmanager
import json
from pathlib import Path
from uuid import uuid4

from .store import canonical, sha256


class PowerContextJournal:
    def __init__(self, database: Path, project_id: str):
        self.database = database.resolve()
        self.project_id = project_id

    @asynccontextmanager
    async def _memory(self):
        from powercontext.builtin.persistence.sqlite import SQLiteConfig
        from powercontext.builtin.runtime import BuiltinConfig, open_builtin_runtime
        from powercontext.builtin.scope import ScopeDraft
        self.database.parent.mkdir(parents=True, exist_ok=True)
        config = BuiltinConfig(database=SQLiteConfig(url=f"sqlite+aiosqlite:///{self.database}"))
        async with open_builtin_runtime(config) as runtime:
            scope = await runtime.scopes.create(ScopeDraft(
                title="课程检索工程维护", summary="MiniMax SDD task progress and verification receipts",
                idempotency_key="minimax-sdd-" + sha256(self.project_id.encode())[:32],
            ))
            yield runtime.memory.for_scope(scope.scope_id)

    async def save(self, task_id: str, state: dict) -> dict:
        from powercontext.builtin.artifacts.memory.models import MemoryEntryInput
        from powercontext.builtin.runtime import RememberMemoryRequest
        if not isinstance(task_id, str) or not task_id.strip() or len(task_id) > 128:
            raise ValueError("invalid task identity")
        payload = {"schema": "minimax-sdd-task/1", "event_id": uuid4().hex,
                   "project_id": self.project_id, "task_id": task_id, "state": state}
        text = canonical(payload)
        if len(text.encode()) > 7800:
            raise ValueError("task state exceeds the PowerContext entry budget; store raw logs as artifacts")
        async with self._memory() as memory:
            current = await memory.list()
            revision = None if current.memory_ref is None else current.memory_ref.revision
            result = await memory.remember(RememberMemoryRequest(
                entries=(MemoryEntryInput(kind="sdd-task-state", text=text),), expected_revision=revision,
            ))
            return {"event_id": payload["event_id"], "memory_ref": result.memory_ref.model_dump(mode="json"),
                    "backend": "native-powercontext-sqlite"}

    async def latest(self, task_id: str) -> dict | None:
        async with self._memory() as memory:
            page = await memory.list()
            found = None
            newest_revision = -1
            for record in page.entries:
                if record.entry.kind != "sdd-task-state":
                    continue
                payload = json.loads(record.entry.text)
                if (payload.get("project_id") == self.project_id and payload.get("task_id") == task_id
                        and record.entry.created_in_revision > newest_revision):
                    newest_revision = record.entry.created_in_revision
                    found = {**payload, "citation": record.citation.model_dump(mode="json"),
                             "backend": "native-powercontext-sqlite"}
            return found
