"""Run on AIStack with /mnt/data/foodscaniot/runtime/venv-vllm/bin/python. Never installs packages."""
import json
import os
from pathlib import Path
import subprocess
import urllib.request

ROOT = Path("/mnt/data/foodscaniot")
RUNTIME = ROOT / "online_reader"


def launch(name, url, command, env):
    try:
        with urllib.request.urlopen(url, timeout=3) as response:
            print(name, "already ready")
            return
    except Exception:
        pass
    pidfile = RUNTIME / (name + ".pid")
    if pidfile.exists():
        try:
            pid = int(pidfile.read_text())
            os.kill(pid, 0)
        except (ValueError, ProcessLookupError):
            pass
        else:
            print(name, "process exists but is not ready. Inspect log before restarting.")
            return
    with (RUNTIME / (name + ".log")).open("ab") as log:
        process = subprocess.Popen(command, cwd=ROOT, env=env, stdin=subprocess.DEVNULL,
            stdout=log, stderr=log, start_new_session=True)
    pidfile.write_text(str(process.pid))
    print(name, "started", process.pid)


def main():
    RUNTIME.mkdir(parents=True, exist_ok=True)
    env = os.environ.copy()
    env.update(PATH="/mnt/data/foodscaniot/runtime/venv-vllm/bin:/usr/local/bin:/usr/bin:/bin", HF_HUB_OFFLINE="1",
               TRANSFORMERS_OFFLINE="1", PYTHONUNBUFFERED="1")
    execution = os.getenv("VLLM_EXECUTION", "graph")
    if execution not in {"eager", "graph"}:
        raise ValueError("VLLM_EXECUTION must be eager or graph")
    execution_args = ["--enforce-eager"] if execution == "eager" else [
        "--compilation-config", json.dumps({"mode": 0, "cudagraph_mode": "FULL",
                                            "cudagraph_capture_sizes": [1, 2, 4, 8, 16]})]
    launch("vllm", "http://127.0.0.1:8000/v1/models", [
        "/mnt/data/foodscaniot/runtime/venv-vllm/bin/python", "-m", "vllm.entrypoints.openai.api_server",
        "--model", str(ROOT / "models/gemma4-e4b-zhtw-ocr-ft-v2-bf16"),
        "--host", "127.0.0.1", "--port", "8000", "--dtype", "bfloat16",
        "--max-model-len", "8192", "--gpu-memory-utilization", "0.60",
        *execution_args, "--max-num-seqs", "16", "--limit-mm-per-prompt",
        json.dumps({"image": 2, "video": 0, "audio": 0}), "--hf-overrides",
        json.dumps({"text_config": {"allow_global_per_layer_attribute_access": True,
                                     "global_head_dim": 512}})], env)
    launch("gateway", "http://127.0.0.1:18580/health", [
        str(ROOT / "runtime/venv-vllm/bin/python"), "-u", str(RUNTIME / "remote_vision_gateway.py")], env)


if __name__ == "__main__":
    main()
