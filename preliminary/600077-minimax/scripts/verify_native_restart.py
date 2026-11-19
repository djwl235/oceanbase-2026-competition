"""Run after the native demo exits: reopen seekdb and reuse PowerContext state."""
import argparse
import asyncio
import json
from pathlib import Path

import pylibseekdb

from sdd_context.context import build_context
from sdd_context.state import PowerContextJournal
from sdd_context.store import canonical, seekdb_store


async def verify(args):
    run = Path(args.run).resolve()
    root = run / "project"
    journal = PowerContextJournal(run / "powercontext.sqlite", "course-search-maintenance")
    instance = pylibseekdb.open(str(Path(args.embedded).resolve()))
    checks = []
    try:
        store = seekdb_store({**instance.connection_options(), "database": "test"})
        before = await build_context(store, root, "course filter", "course-filter-001", journal)
        assert before["storage_backend"] == "seekdb"
        checks.append("real seekdb reopened and supplied SQL context")
        assert before["task_state"]["backend"] == "native-powercontext-sqlite"
        assert before["task_state"]["state"]["provider"] == "offline-http-diagnostic"
        checks.append("native PowerContext task state reused in another process")
        assert before["verification"][0]["valid"]
        checks.append("unchanged spec/source/test hash receipt remains valid")
        assert before["sources"]["spec"][0]["version"] == 2 and before["do_not_apply"][0]["version"] == 1
        checks.append("active v2 selected and deprecated v1 separated")
        evidence = run / "evidence"
        (evidence / "restart-context-v2.json").write_text(canonical(before), encoding="utf-8")
        (root / "spec-v3.md").write_text((root / "spec-v2.md").read_text(encoding="utf-8") +
                                       "\n版本3补充：course_code 精确匹配保持大小写敏感。\n", encoding="utf-8")
        manifest = json.loads((root / "sdd-manifest.json").read_text(encoding="utf-8"))
        current = next(unit for unit in manifest["units"] if unit["unit_id"] == "course-query-contract" and unit["version"] == 2)
        current["status"] = "deprecated"
        manifest["units"].append({**current, "version": 3, "status": "active", "path": "spec-v3.md"})
        (root / "sdd-manifest.json").write_text(canonical(manifest), encoding="utf-8")
        try:
            await build_context(store, root, "course filter", "course-filter-001", journal)
        except ValueError as error:
            assert "stale" in str(error)
        else:
            raise AssertionError("outdated index was not rejected")
        checks.append("changed manifest invalidates stale engineering index")
        store.replace_project(root)
        after = await build_context(store, root, "course filter", "course-filter-001", journal)
        assert after["sources"]["spec"][0]["version"] == 3
        assert "大小写敏感" in after["sources"]["spec"][0]["content"]
        checks.append("reimported v3 spec is the actual SQL-selected context")
        assert not after["verification"][0]["valid"]
        checks.append("previous passing tests are invalidated after spec update")
        (evidence / "restart-context-v3.json").write_text(canonical(after), encoding="utf-8")
        (evidence / "restart-queries.json").write_text(canonical(store.query_log), encoding="utf-8")
        result = {"status": "PASSED", "backend": "real-seekdb-and-native-powercontext",
                  "model": "offline-http-diagnostic", "formal_acceptance": "not-submitted", "checks": checks}
        (evidence / "native-restart-result.json").write_text(canonical(result), encoding="utf-8")
        print(canonical(result))
    finally:
        instance.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--run", required=True)
    parser.add_argument("--embedded", required=True)
    asyncio.run(verify(parser.parse_args()))
