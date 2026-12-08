"""Publish out/dist/TelefonDetektoru.exe as the silent update.
Usage (from repo root, after building):  python cloudflare/publish_update.py
Default: upload the EXE + update-meta.json to the GitHub Release "app-update"; the Cloudflare
Worker (GH_TOKEN secret set) serves it to every PC, nothing is uploaded to Cloudflare.
Old way (Cloudflare KV, no GH_TOKEN needed):  python cloudflare/publish_update.py --kv
EXE goes first, meta last, so apps never see a half-published update."""
import hashlib, json, os, subprocess, sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EXE = os.path.join(ROOT, "out", "dist", "TelefonDetektoru.exe")
STAMP = open(os.path.join(ROOT, "build_stamp.txt"), encoding="utf-8").read().strip()
CHUNK = 20 * 1024 * 1024
data = open(EXE, "rb").read()
if "--kv" not in sys.argv:
    meta = {"stamp": STAMP, "sha256": hashlib.sha256(data).hexdigest(), "size": len(data)}
    meta_path = os.path.join(ROOT, "out", "update-meta.json")
    open(meta_path, "w", encoding="utf-8").write(json.dumps(meta))
    gh = ["gh", "release"]
    if subprocess.run(gh + ["view", "app-update"], capture_output=True).returncode:
        subprocess.run(gh + ["create", "app-update", "--title", "App update (auto)", "--notes",
                             "Silent self-update files. Do not delete."], check=True)
    for path in (EXE, meta_path):          # EXE first, meta last
        subprocess.run(gh + ["upload", "app-update", path, "--clobber"], check=True)
    print("published", meta)
    sys.exit(0)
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
