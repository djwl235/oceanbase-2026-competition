"""Fetch the public CPU model, accepting only the fixed publisher SHA256."""
import hashlib
import json
from pathlib import Path
import urllib.request
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]


def digest(path):
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def main():
    spec = json.loads((ROOT / "runtime/model.lock.json").read_text(encoding="utf-8"))
    folder = ROOT / ".runtime/models"
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / spec["file"]
    if not target.exists():
        partial = folder / (spec["file"] + "." + uuid4().hex + ".partial")
        try:
            with urllib.request.urlopen(spec["url"], timeout=60) as response, partial.open("xb") as out:
                for block in iter(lambda: response.read(1024 * 1024), b""):
                    out.write(block)
        except Exception as exc:
            raise RuntimeError("public model download failed; partial retained; check network and retry ("
                               + type(exc).__name__ + ")") from None
        if partial.stat().st_size != spec["bytes"] or digest(partial) != spec["sha256"]:
            raise RuntimeError("model length/hash mismatch; partial retained and not activated")
        partial.rename(target)
    if target.stat().st_size != spec["bytes"] or digest(target) != spec["sha256"]:
        raise RuntimeError("existing model differs from the fixed publisher hash; preserve and inspect it")
    print(json.dumps({"model": spec["model"], "sha256": spec["sha256"], "verified": True}))


if __name__ == "__main__":
    main()
