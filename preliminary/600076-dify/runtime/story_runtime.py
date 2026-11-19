"""Configure the signed model plugin and run real story/Memory acceptance."""
import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import time
from uuid import uuid4

import httpx
import yaml
from instance_config import load, urls
from local_files import atomic_write_text
from verify_runtime import Console, ROOT
from model_settings import load as load_model

PROVIDER = "langgenius/openai_api_compatible/openai_api_compatible"
PLUGIN = "langgenius/openai_api_compatible:0.0.73@4cf123ffaa4556f079bed6c47f3a462cc825504b859b183239e74eb19136a4b5"
LOCAL = ROOT / "runtime/story.application.local.json"


def wait_ready(url, timeout=180):
    deadline = time.monotonic() + timeout
    with httpx.Client(timeout=3, trust_env=False) as client:
        while time.monotonic() < deadline:
            try:
                if client.get(url).status_code == 200:
                    return
            except httpx.HTTPError:
                pass
            time.sleep(2)
    raise RuntimeError("service did not become ready: " + url)


def configure_model(console, model):
    spec = json.loads((ROOT / "runtime/plugin.lock.json").read_text(encoding="utf-8"))
    package = ROOT / "runtime" / spec["package_file"]
    if (spec["plugin_unique_identifier"] != PLUGIN or package.stat().st_size != spec["bytes"]
            or hashlib.sha256(package.read_bytes()).hexdigest() != spec["sha256"]):
        raise ValueError("Bundled model plugin differs from plugin.lock.json")
    providers = console.call("GET", "/console/api/workspaces/current/model-providers",
                             params={"model_type": "llm"})
    already_installed = any(x.get("provider") == PROVIDER for x in providers.get("data", []))
    installation_confirmed = already_installed
    if not already_installed:
        with package.open("rb") as stream:
            decoded = console.call("POST", "/console/api/workspaces/current/plugin/upload/pkg",
                                   files={"pkg": (package.name, stream, "application/octet-stream")})
        if (decoded.get("unique_identifier") != PLUGIN
                or decoded.get("verification", {}).get("authorized_category") != spec["authorized_category"]):
            raise ValueError("Dify did not verify the bundled plugin as the pinned official publisher")
        installed = console.call("POST", "/console/api/workspaces/current/plugin/install/pkg",
                                 json={"plugin_unique_identifiers": [PLUGIN]})
        installation_confirmed = installed.get("all_installed") is True
    # The pinned Dify API refreshes model-provider discovery when completed
    # installation tasks are observed. Poll that supported lifecycle endpoint
    # before providers; otherwise a cold install can retain a cached empty list.
    # Provider availability remains the final criterion if old tasks are gone.
    deadline = time.monotonic() + 180
    while True:
        if not installation_confirmed:
            console.call("GET", "/console/api/workspaces/current/plugin/tasks",
                         params={"page": 1, "page_size": 100})
            plugins = console.call("GET", "/console/api/workspaces/current/plugin/list",
                                   params={"page": 1, "page_size": 100})
            if any(x.get("plugin_unique_identifier") == PLUGIN for x in plugins.get("plugins", [])):
                # Finished tasks may disappear before a poll observes them. The
                # idempotent install confirmation also invalidates stale provider
                # discovery through Dify's public API, without touching Redis.
                confirmed = console.call("POST", "/console/api/workspaces/current/plugin/install/pkg",
                                         json={"plugin_unique_identifiers": [PLUGIN]})
                installation_confirmed = confirmed.get("all_installed") is True
            if not installation_confirmed:
                if time.monotonic() >= deadline:
                    raise RuntimeError("signed model plugin installation did not complete")
                time.sleep(2)
                continue
        providers = console.call("GET", "/console/api/workspaces/current/model-providers",
                                 params={"model_type": "llm"})
        if any(x.get("provider") == PROVIDER for x in providers.get("data", [])):
            break
        if time.monotonic() >= deadline:
            raise RuntimeError("signed OpenAI-compatible plugin did not become available")
        time.sleep(2)
    path = "/console/api/workspaces/current/model-providers/" + PROVIDER + "/models"
    models = console.call("GET", path)
    binding_file = ROOT / "runtime/model-binding.local.json"
    existing = any(x.get("model") == model.binding_name for x in models.get("data", []))
    bindings = json.loads(binding_file.read_text(encoding="utf-8")) if binding_file.exists() else {}
    if existing and bindings.get(model.binding_name) != model.public():
        raise ValueError("This model name already exists without a matching deployment binding. Verify it in Dify provider settings or choose a distinct model name; existing credentials were preserved.")
    if not existing:
        console.call("POST", path + "/credentials", json={
            "model": model.binding_name, "model_type": "llm", "name": "Deployment selected model",
            "credentials": model.provider_credentials()})
        bindings[model.binding_name] = model.public()
        atomic_write_text(binding_file, json.dumps(bindings, indent=2) + "\n")
    return {"plugin": PLUGIN, "provider": PROVIDER, **model.public(), "dify_binding": model.binding_name,
            "local_cpu_only": model.mode == "local", "plugin_already_installed": already_installed,
            "plugin_package_sha256": spec["sha256"], "marketplace_download_required": False}


def main():
    model = load_model(ROOT)
    key = model.key()
    addresses = urls(load(ROOT))
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--app-state", type=Path, default=LOCAL,
                        help="Ignored application identity file; use another *.local.json to create a separate review app in the same Dify")
    args = parser.parse_args()
    state_file = args.app_state.resolve()
    if state_file.parent != (ROOT / "runtime").resolve() or not state_file.name.endswith(".local.json"):
        raise ValueError("Application state must be runtime/*.local.json")
    export_path = args.output.with_suffix(".export.yml")
    if args.output.exists() or export_path.exists():
        raise FileExistsError("choose a new output name; previous evidence is retained")
    credentials = json.loads((ROOT / "runtime/local.secrets.json").read_text(encoding="utf-8"))
    if key:
        credentials["SELECTED_MODEL_API_KEY"] = key
    console = Console(addresses["console_url"], credentials)
    evidence = {"executed_at": datetime.now(timezone.utc).isoformat(),
        "kind": "REAL_DIFY_NATIVE_LLM_WITH_POWERCONTEXT", "dify_version": "1.18.0",
        "model": model.model, "model_selection": model.public(), "status": "running", "transcript": [], "new_full_dify_initialization": False}
    try:
        wait_ready(addresses["console_url"] + "/console/api/setup")
        if model.mode == "local":
            wait_ready(addresses["memory_url"] + "/model-health")
        evidence["initial_setup_step"] = console.initialize()
        evidence["model_setup"] = configure_model(console, model)
        dsl = yaml.safe_load((ROOT / "app.dsl.yml").read_text(encoding="utf-8"))
        model.bind_dsl(dsl)
        for item in dsl["workflow"]["environment_variables"]:
            if item["name"] == "detective_url":
                item["value"] = addresses["backend_url"]
            elif item["name"] == "detective_token":
                item["value"] = credentials["DETECTIVE_TOKEN"]
        payload = {"mode": "yaml-content", "yaml_content": yaml.safe_dump(dsl, allow_unicode=True, sort_keys=False)}
        local = json.loads(state_file.read_text(encoding="utf-8")) if state_file.exists() else {}
        if local.get("app_id"):
            payload["app_id"] = local["app_id"]
        imported = console.call("POST", "/console/api/apps/imports", json=payload,
                                allow_missing_app=bool(payload.get("app_id")))
        if imported.get("status") == "failed" and imported.get("error") == "App not found":
            state_file.rename(state_file.with_name("story-application-missing-" + uuid4().hex + ".local.json"))
            local = {}
            payload.pop("app_id", None)
            imported = console.call("POST", "/console/api/apps/imports", json=payload)
        if imported.get("status") == "pending":
            imported = console.call("POST", "/console/api/apps/imports/" + imported["id"] + "/confirm", json={})
        if imported.get("status") not in {"completed", "completed-with-warnings"}:
            raise RuntimeError("story DSL import did not complete")
        app = imported["app_id"]
        local["app_id"] = app
        atomic_write_text(state_file, json.dumps(local, indent=2)+"\n")
        draft = console.call("GET", f"/console/api/apps/{app}/workflows/draft")
        evidence["node_types"] = [x["data"]["type"] for x in draft["graph"]["nodes"]]
        if "llm" not in evidence["node_types"]:
            raise RuntimeError("imported workflow has no native LLM node")
        console.call("POST", f"/console/api/apps/{app}/workflows/publish", json={"marked_name":"Story runtime", "marked_comment":"Deployment selected model and native Memory"})
        if not local.get("app_key"):
            local["app_key"] = console.call("POST", f"/console/api/apps/{app}/api-keys", json={})["token"]
            atomic_write_text(state_file, json.dumps(local, indent=2)+"\n")
        credentials["DIFY_APP_KEY"] = local["app_key"]
        site = console.call("POST", f"/console/api/apps/{app}/site", json={"show_workflow_steps":False})
        evidence.update(app_id=app, chat_url=addresses["console_url"]+"/chat/"+site["code"],
                        console_url=addresses["console_url"]+"/app/"+app+"/workflow")
        api = httpx.Client(base_url=addresses["console_url"], timeout=180, trust_env=False,
                           headers={"Authorization":"Bearer "+local["app_key"]})
        player, conversation = "story-real-"+uuid4().hex, ""

        def chat(query, *, new=False, other=False, stream=False):
            nonlocal conversation
            user = "story-other-"+uuid4().hex if other else player
            payload = {"inputs":{},"query":query,"conversation_id":"" if new or other else conversation,
                       "user":user,"response_mode":"streaming" if stream else "blocking"}
            start = time.monotonic()
            if stream:
                chunks, events, result = [], [], {}
                with api.stream("POST", "/v1/chat-messages", json=payload) as response:
                    response.raise_for_status()
                    for line in response.iter_lines():
                        if not line.startswith("data:"):
                            continue
                        event = json.loads(line[5:].strip())
                        events.append(event.get("event"))
                        if event.get("event") == "error":
                            raise RuntimeError("story SSE error: "+str(event.get("message")))
                        if event.get("event") in {"message","agent_message"}:
                            chunks.append(event.get("answer", ""))
                        if event.get("event") == "message_end":
                            result = event
                            break
                if not result or not chunks:
                    raise RuntimeError("story stream did not finish with an answer")
                result["answer"] = "".join(chunks)
                result["stream_events"] = events
            else:
                response = api.post("/v1/chat-messages", json=payload)
                response.raise_for_status()
                result = response.json()
            if not result.get("answer") or "已保存到长期档案" not in result["answer"]:
                raise RuntimeError("story returned no saved-answer confirmation: "+str(result)[:1200])
            if not other:
                conversation = result["conversation_id"]
            evidence["transcript"].append({"query":query,"user":user,"conversation_id":result["conversation_id"],
                "answer":result["answer"],"metadata":result.get("metadata"),"stream_events":result.get("stream_events"),
                "elapsed_seconds":round(time.monotonic()-start,3)})
            print(json.dumps({"query":query,"answer":result["answer"]},ensure_ascii=False),flush=True)
            return result

        chat('我随身带着一枚刻着“北斗”的木质船票，我要去雾海灯塔。')
        old_conversation = conversation
        recalled = chat("你还记得我随身带着什么吗？", new=True)
        assert conversation != old_conversation and "船票" in recalled["answer"]
        isolated = chat("你还记得我随身带着什么吗？", other=True)
        assert "船票" not in isolated["answer"] and "还没有" in isolated["answer"]
        chat("现在我把旧船票放进抽屉，随身改带一只红色纸鹤。")
        updated = chat("我现在随身带的是什么？", new=True)
        assert "纸鹤" in updated["answer"]
        streamed = chat("请让档案馆出现一扇通往云端车站的门。", stream=True)
        assert "message_end" in streamed["stream_events"]
        assert "门" in streamed["answer"] or "车站" in streamed["answer"], "new story action was ignored"
        assert streamed["answer"].count("已保存到长期档案")==1, "transport footer echoed into model output"
        token_counts = [x.get("metadata",{}).get("usage",{}).get("total_tokens",0) for x in evidence["transcript"]]
        if not any(isinstance(x,(int,float)) and x>0 for x in token_counts):
            raise RuntimeError("Dify responses have no model token usage")
        exported = console.call("GET", f"/console/api/apps/{app}/export?format=yaml&include_secret=false")
        clean = yaml.safe_load(exported["data"])
        for item in clean["workflow"]["environment_variables"]:
            if item.get("value_type") == "secret":
                item["value"] = ""
        text = yaml.safe_dump(clean, allow_unicode=True, sort_keys=False)
        if any(isinstance(x,str) and len(x)>16 and x in text for x in credentials.values()):
            raise RuntimeError("export contains a local secret")
        export_path.parent.mkdir(parents=True,exist_ok=True)
        atomic_write_text(export_path,text,overwrite=False)
        evidence.update(status="passed", checks=["signed provider plugin","native LLM node and nonzero usage",
            "actual PowerContext new-conversation recall","different-player isolation","updated player statement",
            "SSE message_end","secret-free export"])
    except BaseException as error:
        message = str(error)
        for value in credentials.values():
            if isinstance(value,str) and value:
                message=message.replace(value,"[redacted]")
        evidence.update(status="failed",error_type=type(error).__name__,error=message)
        raise RuntimeError(message) from None
    finally:
        evidence["console_calls"] = console.calls
        args.output.parent.mkdir(parents=True,exist_ok=True)
        atomic_write_text(args.output,json.dumps(evidence,ensure_ascii=False,indent=2)+"\n",overwrite=False)
        console.client.close()
    print(json.dumps({k:evidence[k] for k in ("status","app_id","chat_url","checks")},ensure_ascii=False))


if __name__ == "__main__":
    main()
