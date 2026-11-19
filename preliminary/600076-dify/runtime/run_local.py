"""Start the local Dify stack on Linux, macOS, or Windows."""
from pathlib import Path
import subprocess
import sys

from instance_config import load
from model_settings import load as load_model

ROOT = Path(__file__).resolve().parents[1]


def main() -> None:
    model = load_model(ROOT)
    model.key()
    try:
        engine = subprocess.run(["docker", "info", "--format", "{{.ServerVersion}}"],
                                capture_output=True, text=True)
    except FileNotFoundError:
        raise RuntimeError("Docker CLI is unavailable; install and start Docker Engine or Docker Desktop") from None
    if engine.returncode:
        raise RuntimeError("Docker Engine is unavailable; restore Docker Engine/Desktop and check docker info before startup")
    subprocess.run([sys.executable, str(ROOT / "runtime/prepare_local.py"), *sys.argv[1:]], check=True)
    if model.mode == "local":
        subprocess.run([sys.executable, str(ROOT / "runtime/prepare_model.py")], check=True)
    settings = load(ROOT)
    docker = ROOT / ".runtime/dify-1.18.0/docker"
    subprocess.run([
        "docker", "compose", "--project-name", settings["project_name"],
        "--env-file", str(docker / ".env"), "-f", str(docker / "docker-compose.yaml"),
        "-f", str(ROOT / "runtime/local.override.yaml"), "up", "-d", "--build",
        "api", "worker", "api_websocket", "web", "nginx", "sandbox", "ssrf_proxy", "detective_memory",
        *(["detective_story_model"] if model.mode == "local" else []),
    ], check=True)
    print("Next: run the verification command in runtime/README.md with the same Python environment.")
    print("Open the chat_url printed by verification; each instance has its own application URL.")


if __name__ == "__main__":
    main()
