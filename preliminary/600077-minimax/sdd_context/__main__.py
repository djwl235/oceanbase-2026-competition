from __future__ import annotations

import argparse
import asyncio
from contextlib import contextmanager
import json
import os
from pathlib import Path
import shutil
from uuid import uuid4

from .context import build_context
from .diagnostics import offline_provider
from .minimax_client import MiniMaxClient
from .state import PowerContextJournal
from .store import canonical, read_manifest, seekdb_store, sqlite_diagnostic_store
from .workflow import develop


@contextmanager
def documents(args):
    if args.backend == "sqlite-diagnostic":
        yield sqlite_diagnostic_store(Path(args.diagnostic_db))
        return
    if args.embedded:
        import pylibseekdb
        path = Path(args.embedded).resolve()
        path.parent.mkdir(parents=True, exist_ok=True)
        instance = pylibseekdb.open(str(path))
        try:
            yield seekdb_store({**instance.connection_options(), "database": "test"})
        finally:
            instance.close()
        return
    yield seekdb_store({"host": os.getenv("SEEKDB_HOST", "127.0.0.1"), "port": int(os.getenv("SEEKDB_PORT", "2881")),
                        "user": os.getenv("SEEKDB_USER", "root"), "password": os.getenv("SEEKDB_PASSWORD", ""),
                        "database": os.getenv("SEEKDB_DATABASE", "test")})


async def execute(args):
    if args.action == "demo":
        outer = Path(args.output).resolve()
        outer.mkdir(parents=True, exist_ok=False)
        root = outer / "project"
        shutil.copytree(Path(__file__).resolve().parents[1] / "business", root)
        args.diagnostic_db = str(outer / "engineering-diagnostic.sqlite")
        args.state_db = str(outer / "powercontext.sqlite")
    else:
        root = Path(args.root).resolve()
    project, _, _ = read_manifest(root)
    journal = PowerContextJournal(Path(args.state_db), project)
    with documents(args) as store:
        store.initialize()
        if args.action == "init":
            return store.replace_project(root)
        if args.action == "context":
            return await build_context(store, root, args.task, args.task_id, journal)
        if args.action == "status":
            if args.set:
                return await journal.save(args.task_id, json.loads(Path(args.set).read_text(encoding="utf-8")))
            return await journal.latest(args.task_id)
        if args.action == "demo" or args.offline_test:
            # This is a local HTTP fixture, never a MiniMax use record.
            with offline_provider() as (client, requests):
                output = Path(args.output) / "evidence" if args.action == "demo" else Path(args.output)
                result = await develop(store, root, args.task, args.task_id, journal, client, output)
                result["offline_http_requests"] = len(requests)
                return result
        if args.provider == "qoder-cn":
            from .qoder_cn import QoderCNMiniMaxClient
            client = QoderCNMiniMaxClient(
                wrapper=Path(args.qoder_wrapper), artifacts=Path(args.output) / "qoder-cli", authorized=True,
            )
            return await develop(store, root, args.task, args.task_id, journal, client, Path(args.output))
        if os.getenv("MINIMAX_ALLOW_PAID") != "1":
            raise RuntimeError("obtain user authorization before setting MINIMAX_ALLOW_PAID=1")
        client = MiniMaxClient(api_key=os.environ["MINIMAX_API_KEY"], model=os.environ["MINIMAX_MODEL"],
                               base_url=os.getenv("MINIMAX_BASE_URL", "https://api.minimaxi.com/v1"), allow_paid=True)
        return await develop(store, root, args.task, args.task_id, journal, client, Path(args.output))


def main():
    parser = argparse.ArgumentParser(description="Versioned course-search engineering context")
    parser.add_argument("--root", default="business")
    parser.add_argument("--backend", choices=["seekdb", "sqlite-diagnostic"], default="seekdb")
    parser.add_argument("--embedded", help="dedicated pylibseekdb data directory (Linux only)")
    parser.add_argument("--diagnostic-db", default="data/engineering-diagnostic.sqlite")
    parser.add_argument("--state-db", default="data/powercontext.sqlite")
    parser.add_argument("--provider", choices=["minimax-http", "qoder-cn"], default="minimax-http")
    parser.add_argument("--qoder-wrapper", default=os.getenv("QODER_CN_WRAPPER", ""),
                        help="Authorized official Qoder CN wrapper; --provider qoder-cn uses its current credits")
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("init")
    for action in ("context", "status", "run", "demo"):
        child = commands.add_parser(action)
        child.add_argument("--task-id", default="course-filter-001")
        if action != "status":
            child.add_argument("--task", default="course filter 按课程精确筛选")
        if action == "status":
            child.add_argument("--set", help="JSON task state to append through PowerContext")
        if action in {"run", "demo"}:
            child.add_argument("--output", default="runs/" + uuid4().hex)
            child.add_argument("--offline-test", action="store_true")
    args = parser.parse_args()
    print(canonical(asyncio.run(execute(args))))


if __name__ == "__main__":
    main()
