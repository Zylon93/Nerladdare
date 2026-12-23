"""Fake yt-dlp CLI for tests. Behaviour controlled by env FAKE_MODE (ok|fail|slow)."""
import json
import os
import sys
import time

mode = os.environ.get("FAKE_MODE", "ok")
args = sys.argv[1:]

if "--version" in args:
    print("2099.01.01")
    sys.exit(0)

if mode == "fail" and "-J" in args or mode == "fail":
    sys.stderr.write("WARNING: something minor\n")
    sys.stderr.write("ERROR: [generic] Unsupported URL: x\n")
    sys.exit(1)

if "-J" in args:
    print(json.dumps({
        "title": "Testvideo",
        "thumbnail": "https://example.com/t.jpg",
        "duration": 125,
        "extractor_key": "Youtube",
    }))
    sys.exit(0)

outdir = os.environ.get("FAKE_OUTDIR", ".")
tmpdir = None
if "-P" in args:
    for i, a in enumerate(args):
        if a == "-P" and args[i + 1].startswith("temp:"):
            tmpdir = args[i + 1][5:]
if tmpdir:
    os.makedirs(tmpdir, exist_ok=True)
    open(os.path.join(tmpdir, "partial.part"), "w").close()
if mode == "failmid":
    sys.stderr.write("ERROR: network died\n")
    sys.exit(1)
for p in ("10.0%", " 55.5%", "100%"):
    print("[download] noise line")
    if "--progress" in args:  # real yt-dlp prints nothing in quiet mode without --progress
        print(f"PROG {p}", flush=True)
    if mode == "slow":
        time.sleep(0.2)
path = os.path.join(outdir, os.environ.get("FAKE_NAME", "Testvideo [abc].mp4"))
src = os.environ.get("FAKE_SRC")
if src:
    import shutil
    path = os.path.splitext(path)[0] + os.path.splitext(src)[1]
    shutil.copyfile(src, path)
else:
    with open(path, "wb") as f:
        f.write(b"x" * 10)
if "--download-sections" in args:
    with open(path + ".args", "w") as f:
        f.write(args[args.index("--download-sections") + 1])
print(path)
