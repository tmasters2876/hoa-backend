"""Training-video sync check — THE LAW's Training clause (owner, October 2026).

Every console change that reaches production must ship with its training video rebuilt,
so the Help panel, the console and the videos never disagree. This module is the gate:

    python training/sync.py          # exit 1 and name every stale video (Render build + git pre-push)
    pytest tests/test_training_videos.py::test_every_video_is_current_with_the_console

`videos.yaml` lists, per video, the files it shows (`covers`: templates, the Guide's markdown).
`build.py` fingerprints those files, the video's script and its capture plan when it captures,
voices and renders, and `build.py upload` records that fingerprint in `manifest.json` once the
video is in the bucket. A fingerprint that no longer matches the working tree means a page
changed after its video was made — rebuild it (`build.py all NN && build.py upload NN`).
Standard library only: this runs inside the Render build.
"""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
VIDEOS_FILE = HERE / "videos.yaml"
MANIFEST = HERE / "manifest.json"
CAPTURE = HERE / "capture.yaml"
SCRIPTS = HERE / "scripts"


def _yaml():
    import yaml  # pyyaml is a runtime requirement of the console
    return yaml


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def videos() -> list[dict]:
    raw = (_yaml().safe_load(VIDEOS_FILE.read_text()) or {}).get("videos") or []
    return [{**v, "number": str(v["number"])} for v in raw]


def script_path(number: str) -> Path:
    hits = sorted(SCRIPTS.glob(f"{number}-*.yaml"))
    assert len(hits) == 1, f"video {number}: expected one script in training/scripts, found {hits}"
    return hits[0]


def capture_key(number: str) -> str:
    return script_path(number).stem


def capture_entry_sha(number: str) -> str:
    plan = _yaml().safe_load(CAPTURE.read_text()) or {}
    entry = plan.get(capture_key(number))
    assert entry is not None, f"video {number}: no entry {capture_key(number)!r} in capture.yaml"
    return hashlib.sha256(json.dumps(entry, sort_keys=True).encode()).hexdigest()


def fingerprint(video: dict) -> dict[str, str]:
    """{source: sha256} for everything this video depends on, as of the working tree now."""
    num = video["number"]
    fp = {}
    for rel in video.get("covers") or []:
        p = REPO / rel
        assert p.exists(), f"video {num}: covers {rel!r} but it does not exist"
        fp[rel] = sha(p)
    sp = script_path(num)
    fp[str(sp.relative_to(REPO))] = sha(sp)
    fp[f"training/capture.yaml#{capture_key(num)}"] = capture_entry_sha(num)
    return fp


def manifest() -> dict:
    return json.loads(MANIFEST.read_text()) if MANIFEST.exists() else {}


def check() -> list[str]:
    """Every problem that makes the videos out of step with the console; empty = in sync."""
    problems = []
    man = manifest()
    for v in videos():
        num = v["number"]
        if not v.get("covers"):
            problems.append(f"{num}: videos.yaml has no `covers` list (name the templates the video shows)")
            continue
        rec = man.get(num)
        if not rec:
            problems.append(f"{num}: never uploaded — run: build.py all {num} && build.py upload {num}")
            continue
        try:
            now = fingerprint(v)
        except AssertionError as e:
            problems.append(str(e)); continue
        then = rec.get("sources") or {}
        changed = sorted(k for k in set(now) | set(then) if now.get(k) != then.get(k))
        if changed:
            problems.append(f"{num} ({v.get('title')}): changed since the video was made → " + ", ".join(changed)
                            + f"  — rebuild: build.py all {num} && build.py upload {num}")
    return problems


def main() -> int:
    problems = check()
    if problems:
        print("TRAINING VIDEOS OUT OF SYNC WITH THE CONSOLE (THE LAW: Training clause). Deploy blocked.")
        for p in problems:
            print(" -", p)
        return 1
    print(f"training videos in sync: {len(videos())} videos match the console")
    return 0


if __name__ == "__main__":
    sys.exit(main())
