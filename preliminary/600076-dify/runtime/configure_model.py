"""Choose a deployment-owned API or the fixed self-hosted CPU model, without saving an API key."""
import argparse
import json
from pathlib import Path
from local_files import atomic_write_text
from model_settings import LOCAL_MODEL, validate

ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=["api", "local"], required=True)
    parser.add_argument("--base-url")
    parser.add_argument("--model")
    parser.add_argument("--api-key-env", default="OB_LLM_API_KEY")
    parser.add_argument("--context-size", type=int, default=8192)
    parser.add_argument("--max-tokens", type=int, default=384)
    args = parser.parse_args()
    if args.mode == "api" and (not args.base_url or not args.model):
        parser.error("API mode requires --base-url and --model from your own provider")
    value = {"mode": args.mode, "base_url": args.base_url or "http://detective_story_model:8080/v1",
             "model": args.model or LOCAL_MODEL,
             "api_key_env": args.api_key_env if args.mode == "api" else "",
             "context_size": args.context_size if args.mode == "api" else 2048,
             "max_tokens": args.max_tokens}
    selected = validate(value)
    atomic_write_text(ROOT / "runtime/model.local.json", json.dumps(selected.public(), indent=2) + "\n")
    print(json.dumps({**selected.public(), "api_key_saved": False}))


if __name__ == "__main__":
    main()
