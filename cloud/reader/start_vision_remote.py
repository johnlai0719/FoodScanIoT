"""Windows launcher. Load Cloud's existing secret without logging it."""
import json
import os
from pathlib import Path
import subprocess
import sys
import urllib.request


def main():
    root = Path(__file__).resolve().parents[2]
    output = Path(os.getenv("FOODSCAN_RUNTIME_DIR", "D:/FoodScanIot/output/vision-remote"))
    output.mkdir(parents=True, exist_ok=True)
    inspected = json.loads(subprocess.check_output(
        ["docker", "inspect", "FoodScan-mainline-cloud"], text=True, encoding="utf-8"))[0]
    cloud = dict(item.split("=", 1) for item in inspected["Config"]["Env"] if "=" in item)
    secret = cloud.get("API_SHARED_SECRET", "")
    if not secret:
        raise RuntimeError("Cloud API_SHARED_SECRET is missing")
    configured = os.getenv("GOOGLE_APPLICATION_CREDENTIALS")
    if configured:
        key = Path(configured)
    else:
        keys = []
        for candidate in Path("D:/FoodScanIot/GoogleCloudVision").glob("*.json"):
            if json.loads(candidate.read_text(encoding="utf-8")).get("type") == "service_account":
                keys.append(candidate)
        if len(keys) != 1:
            raise RuntimeError("Set GOOGLE_APPLICATION_CREDENTIALS to the intended service account")
        key = keys[0]
    flags = subprocess.CREATE_NO_WINDOW
    # An existing ready tunnel is reused. ExitOnForwardFailure prevents duplicate binds.
    try:
        urllib.request.urlopen("http://127.0.0.1:18180/health", timeout=4).close()
    except Exception:
        with (output / "tunnel.log").open("ab") as log:
            process = subprocess.Popen(["ssh", "-N", "-L", "127.0.0.1:18180:127.0.0.1:18580",
                "-o", "ExitOnForwardFailure=yes", "-o", "ServerAliveInterval=30",
                "-o", "ServerAliveCountMax=3", "aistack"], stdin=subprocess.DEVNULL,
                stdout=log, stderr=log, creationflags=flags)
            (output / "tunnel.pid").write_text(str(process.pid))
    # Check the socket as well as health so an unhealthy existing service isn't duplicated.
    import socket
    with socket.socket() as sock:
        occupied = sock.connect_ex(("127.0.0.1", 8180)) == 0
    if occupied:
        print("Port 8180 is already occupied. Existing service left running.")
        return
    env = os.environ.copy()
    env.update(API_SHARED_SECRET=secret, GOOGLE_APPLICATION_CREDENTIALS=str(key),
               VISION_OCR_CACHE=str(output / "ocr-cache"), PYTHONIOENCODING="utf-8")
    with (output / "bridge.log").open("ab") as log:
        process = subprocess.Popen([sys.executable, "-u", str(root / "cloud/reader/vision_cloud_remote.py")],
            cwd=root, env=env, stdin=subprocess.DEVNULL, stdout=log, stderr=log, creationflags=flags)
    (output / "bridge.pid").write_text(str(process.pid))
    print(f"Started Vision bridge PID {process.pid}. Logs: {output / 'bridge.log'}")


if __name__ == "__main__":
    main()
