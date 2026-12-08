"""Publish out/dist/TelefonDetektoru.exe as the silent update (Cloudflare KV, owner only).
Usage (from repo root, after building):  python cloudflare/publish_update.py
Chunks are written first, meta last, so apps never see a half-published update."""
import hashlib, json, os, subprocess, sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EXE = os.path.join(ROOT, "out", "dist", "TelefonDetektoru.exe")
STAMP = open(os.path.join(ROOT, "build_stamp.txt"), encoding="utf-8").read().strip()
CHUNK = 20 * 1024 * 1024
data = open(EXE, "rb").read()
parts = [data[i:i + CHUNK] for i in range(0, len(data), CHUNK)]
tmp = os.path.join(os.environ.get("TEMP", "."), "a_service_chunk.bin")


def put(key, path):
    r = subprocess.run(["wrangler", "kv", "key", "put", key, "--path", path, "--binding", "CSC_DB",
                        "--remote"], cwd=os.path.join(ROOT, "cloudflare"), shell=True,
                       capture_output=True, text=True)
    if r.returncode:
        sys.exit(f"put {key} failed: {r.stderr or r.stdout}")


for n, part in enumerate(parts):
    open(tmp, "wb").write(part)
    put(f"upd_chunk_{n}", tmp)
    print("chunk", n, len(part))
meta = {"stamp": STAMP, "sha256": hashlib.sha256(data).hexdigest(), "size": len(data), "chunks": len(parts)}
open(tmp, "w", encoding="utf-8").write(json.dumps(meta))
put("upd_meta", tmp)
print("published", meta)
