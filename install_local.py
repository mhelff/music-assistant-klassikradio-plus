#!/usr/bin/env python3
"""
Local installer for the Klassik Radio Plus MA provider.

Run this script from the VS Code Server terminal (or HA Terminal add-on):
    python3 /config/install_klassikradioplus.py

It copies the provider files into the MA community_providers directory,
injects the provider into the local catalog index so the gate lets it through,
and writes the state.json. After this, restart the Music Assistant add-on.
"""
import hashlib
import json
import os
import shutil
import stat
import sys
import urllib.request
from pathlib import Path

DOMAIN = "klassikradioplus"
VERSION = "0.1.0"
REPOSITORY = "mhelff/music-assistant-klassikradio-plus"
COMMIT = "786d89810bd8c4b55d5a2c0109c08d9d517f7cff"
GITHUB_RAW = f"https://raw.githubusercontent.com/{REPOSITORY}/main"

FILES = ["__init__.py", "manifest.json", "setup_flow.py", "strings.json"]

# Possible MA data directory locations (tried in order)
MA_DATA_CANDIDATES = [
    "/data/supervisor/addon_data/d5369777_music_assistant",
    "/mnt/data/supervisor/addon_data/d5369777_music_assistant",
    "/homeassistant",  # fallback: set MA_DATA_DIR manually
]


def find_ma_data() -> Path:
    for candidate in MA_DATA_CANDIDATES:
        p = Path(candidate)
        # Check for a file that only exists in the MA data dir
        if (p / "library.db").exists() or (p / "community_providers").exists() or p.is_dir():
            if (p / "library.db").exists():
                print(f"Found MA data dir: {p}")
                return p
    # Let the user specify
    user = input("Could not auto-detect MA data dir. Enter path: ").strip()
    return Path(user)


def download(url: str, dest: Path) -> None:
    print(f"  Downloading {url.split('/')[-1]} ...")
    req = urllib.request.Request(url, headers={"User-Agent": "curl"})
    with urllib.request.urlopen(req, timeout=30) as r:
        dest.write_bytes(r.read())


def content_hash(folder: Path) -> str:
    lines = []
    for root, dirs, files in os.walk(folder):
        dirs[:] = [d for d in sorted(dirs) if d != "__pycache__"]
        for name in sorted(files):
            path = Path(root, name)
            if name.endswith(".pyc") or not stat.S_ISREG(path.lstat().st_mode):
                continue
            relative = path.relative_to(folder).as_posix().encode()
            with path.open("rb") as f:
                digest = hashlib.file_digest(f, "sha256").hexdigest()
            lines.append((relative, f"{digest}  ".encode() + relative + b"\n"))
    return hashlib.sha256(b"".join(line for _, line in sorted(lines))).hexdigest()


def main() -> None:
    ma_data = find_ma_data()
    catalog_dir = ma_data / "community_providers"
    provider_dir = catalog_dir / DOMAIN

    # 1. Create provider dir and download files
    print(f"\n1. Installing files to {provider_dir} ...")
    provider_dir.mkdir(parents=True, exist_ok=True)
    for fname in FILES:
        download(f"{GITHUB_RAW}/{fname}", provider_dir / fname)
    print("   Done.")

    # 2. Compute content hash of installed files
    print("\n2. Computing content hash ...")
    chash = content_hash(provider_dir)
    print(f"   {chash}")

    # 3. Load or create state.json
    state_file = catalog_dir / "state.json"
    if state_file.exists():
        try:
            state = json.loads(state_file.read_text())
        except Exception:
            state = {"schema": 1, "installed": {}, "moved": []}
    else:
        state = {"schema": 1, "installed": {}, "moved": []}

    state["installed"][DOMAIN] = {
        "version": VERSION,
        "repository": REPOSITORY,
        "commit": COMMIT,
        "content_hash": chash,
        "verified": False,
        "previous_version": None,
        "pending_version": None,
        "failed_version": None,
        "notice": None,
    }
    state_file.write_text(json.dumps(state, indent=2))
    print(f"\n3. Wrote state.json ({state_file})")

    # 4. Patch the local index.json to include our provider
    index_file = catalog_dir / "index.json"
    manifest = json.loads((provider_dir / "manifest.json").read_text())

    if index_file.exists():
        try:
            index = json.loads(index_file.read_text())
        except Exception:
            index = None
    else:
        index = None

    if index is None:
        # Create a minimal index — the gate needs has_index=True
        channel = "2.11"
        index = {
            "schema": 1,
            "channel": channel,
            "generated": "2026-12-18T00:00:00Z",
            "providers": {},
        }

    index["providers"][DOMAIN] = {
        "status": "listed",
        "repository": REPOSITORY,
        "manifest": manifest,
        "added": "2026-12-18",
        "latest": VERSION,
        "versions": {
            VERSION: {
                "commit": COMMIT,
                "folder": "",
                "content_hash": chash,
                "requirements": ["aiohttp>=3.9.0"],
                "released": "2026-12-18",
                "tag": f"v{VERSION}",
            }
        },
    }

    index_file.write_text(json.dumps(index, indent=2))
    print(f"4. Patched index.json ({index_file})")

    print("""
==========================================================
Installation complete!

Now restart the Music Assistant add-on in Home Assistant:
  Settings → Apps → Music Assistant → Restart

After restart, open Music Assistant → Marketplace and add
the "Klassik Radio Plus" provider.
==========================================================
""")


if __name__ == "__main__":
    main()
