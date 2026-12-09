#!/usr/bin/env python3
"""Bootstrap external large assets for FoodScanIoT.

Models are fetched from Hugging Face Hub; data/index archives are fetched from
GitHub Releases. Every asset is declared in assets_manifest.json at repo root.

Examples:
    python tools/bootstrap_assets.py --list
    python tools/bootstrap_assets.py --profile rag
    python tools/bootstrap_assets.py --profile aistack
    python tools/bootstrap_assets.py --profile all
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sys
import tarfile
import tempfile
import urllib.request
import zipfile


REPO_ROOT = Path(__file__).resolve().parents[1]
MANIFEST_PATH = REPO_ROOT / "assets_manifest.json"
ENV_PATTERN = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-([^}]*))?\}")


def expand_path(raw: str) -> Path:
    def repl(match: re.Match[str]) -> str:
        name, default = match.group(1), match.group(2) or ""
        return os.environ.get(name, default)

    expanded = ENV_PATTERN.sub(repl, raw)
    path = Path(expanded)
    if not path.is_absolute():
        path = REPO_ROOT / path
    return path


def is_placeholder(value: str | None) -> bool:
    if not value:
        return True
    return value.strip().upper().startswith("TBD")


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def safe_extract_tar(archive: Path, dest: Path) -> None:
    dest.mkdir(parents=True, exist_ok=True)
    dest_resolved = dest.resolve()
    with tarfile.open(archive, "r:*") as tf:
        for member in tf.getmembers():
            target = (dest / member.name).resolve()
            if not str(target).startswith(str(dest_resolved)):
                raise ValueError(f"Unsafe path in tar archive: {member.name}")
        tf.extractall(dest)


def safe_extract_zip(archive: Path, dest: Path) -> None:
    dest.mkdir(parents=True, exist_ok=True)
    dest_resolved = dest.resolve()
    with zipfile.ZipFile(archive, "r") as zf:
        for member in zf.namelist():
            target = (dest / member).resolve()
            if not str(target).startswith(str(dest_resolved)):
                raise ValueError(f"Unsafe path in zip archive: {member}")
        zf.extractall(dest)


def download_url(url: str, dest: Path) -> None:
    req = urllib.request.Request(url, headers={"User-Agent": "FoodScanIoT-Bootstrap/1.0"})
    with urllib.request.urlopen(req, timeout=120) as resp, dest.open("wb") as out:
        shutil.copyfileobj(resp, out, length=1024 * 1024)


def fetch_github_release(asset: dict, dry_run: bool) -> None:
    url = asset.get("url", "")
    if is_placeholder(url):
        raise RuntimeError(
            f"[{asset['id']}] Download URL is not configured yet ({url}). "
            "Upload the bundle to GitHub Releases and update assets_manifest.json."
        )
    target_dir = expand_path(asset["target_dir"])
    expected_sha = asset.get("sha256", "")
    extract = asset.get("extract", "")

    if dry_run:
        print(f"  [dry-run] Would download {url} -> {target_dir}")
        return

    with tempfile.TemporaryDirectory(prefix="foodscan_asset_") as tmp:
        tmp_file = Path(tmp) / "download.bin"
        print(f"  Downloading {url} ...")
        download_url(url, tmp_file)
        if not is_placeholder(expected_sha):
            actual = sha256_file(tmp_file)
            if actual.lower() != expected_sha.lower():
                raise RuntimeError(
                    f"[{asset['id']}] SHA-256 mismatch: expected {expected_sha}, got {actual}"
                )
            print(f"  SHA-256 verified ({actual[:12]}...)")

        if extract.startswith("tar"):
            safe_extract_tar(tmp_file, target_dir)
        elif extract == "zip":
            safe_extract_zip(tmp_file, target_dir)
        else:
            target_dir.mkdir(parents=True, exist_ok=True)
            shutil.move(str(tmp_file), str(target_dir / Path(url).name))
        print(f"  Installed to {target_dir}")


def fetch_hf_snapshot(asset: dict, dry_run: bool) -> None:
    repo_id = asset.get("repo_id", "")
    if is_placeholder(repo_id):
        raise RuntimeError(
            f"[{asset['id']}] Hugging Face repo_id is not configured yet ({repo_id}). "
            "Upload the model to Hugging Face Hub and update assets_manifest.json."
        )
    target_dir = expand_path(asset["target_dir"])
    if dry_run:
        print(f"  [dry-run] Would snapshot_download {repo_id} -> {target_dir}")
        return

    try:
        from huggingface_hub import snapshot_download
    except ImportError as exc:
        raise RuntimeError(
            "huggingface_hub is required for Hugging Face assets. Install with: pip install huggingface_hub"
        ) from exc

    target_dir.mkdir(parents=True, exist_ok=True)
    kwargs = {
        "repo_id": repo_id,
        "repo_type": asset.get("repo_type", "model"),
        "local_dir": str(target_dir),
    }
    if asset.get("allow_patterns"):
        kwargs["allow_patterns"] = asset["allow_patterns"]
    if os.environ.get("HF_TOKEN"):
        kwargs["token"] = os.environ["HF_TOKEN"]
    print(f"  Downloading Hugging Face {kwargs['repo_type']} {repo_id} -> {target_dir} ...")
    snapshot_download(**kwargs)
    post_tar = asset.get("post_extract_tar")
    if post_tar:
        tar_file = target_dir / post_tar
        if tar_file.exists():
            print(f"  Extracting {tar_file} ...")
            safe_extract_tar(tar_file, tar_file.parent)
    print(f"  Installed to {target_dir}")


def fetch_hf_file(asset: dict, dry_run: bool) -> None:
    repo_id = asset.get("repo_id", "")
    filename = asset.get("filename", "")
    if is_placeholder(repo_id) or is_placeholder(filename):
        raise RuntimeError(
            f"[{asset['id']}] Hugging Face repo_id/filename is not configured yet ({repo_id}/{filename})."
        )
    target_file = expand_path(asset["target_file"])
    if dry_run:
        print(f"  [dry-run] Would hf_hub_download {repo_id}/{filename} -> {target_file}")
        return

    try:
        from huggingface_hub import hf_hub_download
    except ImportError as exc:
        raise RuntimeError(
            "huggingface_hub is required for Hugging Face assets. Install with: pip install huggingface_hub"
        ) from exc

    target_file.parent.mkdir(parents=True, exist_ok=True)
    kwargs = {
        "repo_id": repo_id,
        "repo_type": asset.get("repo_type", "model"),
        "filename": filename,
    }
    if os.environ.get("HF_TOKEN"):
        kwargs["token"] = os.environ["HF_TOKEN"]
    print(f"  Downloading Hugging Face file {repo_id}/{filename} ...")
    cached = Path(hf_hub_download(**kwargs))
    expected_sha = asset.get("sha256", "")
    if not is_placeholder(expected_sha):
        actual = sha256_file(cached)
        if actual.lower() != expected_sha.lower():
            raise RuntimeError(
                f"[{asset['id']}] SHA-256 mismatch: expected {expected_sha}, got {actual}"
            )
    shutil.copy2(cached, target_file)
    print(f"  Installed to {target_file}")


def load_manifest() -> list[dict]:
    data = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    return data["assets"]


def list_assets(assets: list[dict]) -> None:
    print(f"{'ID':<18} {'PROFILE':<9} {'SOURCE':<20} {'STATUS':<10} {'CONFIGURED'}")
    print("-" * 78)
    for asset in assets:
        ready = expand_path(asset["ready_check"]).exists()
        status = "READY" if ready else "MISSING"
        locator = asset.get("url") or asset.get("repo_id") or ""
        configured = "NO (TBD)" if is_placeholder(locator) else "YES"
        print(f"{asset['id']:<18} {asset['profile']:<9} {asset['source']:<20} {status:<10} {configured}")


def main() -> int:
    parser = argparse.ArgumentParser(description="Bootstrap external large assets for FoodScanIoT.")
    parser.add_argument("--list", action="store_true", help="List all declared external assets and status.")
    parser.add_argument(
        "--profile",
        choices=["rag", "aistack", "datasets", "all"],
        help="Install all assets belonging to the selected profile.",
    )
    parser.add_argument("--asset", help="Install a single asset by id.")
    parser.add_argument("--force", action="store_true", help="Re-download even if ready_check exists.")
    parser.add_argument("--dry-run", action="store_true", help="Show actions without downloading.")
    args = parser.parse_args()

    assets = load_manifest()
    if args.list or (not args.profile and not args.asset):
        list_assets(assets)
        return 0

    selected = [
        a for a in assets
        if (args.asset and a["id"] == args.asset)
        or (args.profile == "all")
        or (args.profile and a["profile"] == args.profile)
    ]
    if not selected:
        print("No matching assets found.", file=sys.stderr)
        return 1

    failures = 0
    for asset in selected:
        ready_path = expand_path(asset["ready_check"])
        if ready_path.exists() and not args.force:
            print(f"[SKIP] {asset['id']} already exists at {ready_path}")
            continue
        print(f"[GET]  {asset['id']} ({asset['source']})")
        try:
            if asset["source"] == "github_release":
                fetch_github_release(asset, args.dry_run)
            elif asset["source"] == "huggingface_snapshot":
                fetch_hf_snapshot(asset, args.dry_run)
            elif asset["source"] == "huggingface_file":
                fetch_hf_file(asset, args.dry_run)
            else:
                raise RuntimeError(f"Unsupported source: {asset['source']}")
        except Exception as exc:
            print(f"[FAIL] {asset['id']}: {exc}", file=sys.stderr)
            failures += 1

    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
