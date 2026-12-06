import glob
import json
import os
import re
import shutil
import subprocess
import sys
import urllib.request


def update_toml_key(content: str, key: str, value_literal: str) -> str:
    pattern = rf"(?m)^(#\s*)?{re.escape(key)}\s*=.*$"
    replacement = f"{key} = {value_literal}"
    if re.search(pattern, content):
        return re.sub(pattern, lambda _: replacement, content, count=1)
    return content + f"\n{replacement}\n"


def resolve_gemini_model(api_key: str) -> str:
    preferred = [
        "gemini-3.5-flash-lite",
        "gemini-3.6-flash",
        "gemini-3.5-flash",
        "gemini-3-flash-preview",
    ]
    try:
        url = f"https://generativelanguage.googleapis.com/v1beta/models?key={api_key}"
        with urllib.request.urlopen(url, timeout=15) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        available = [
            m["name"].replace("models/", "")
            for m in data.get("models", [])
            if "generateContent" in m.get("supportedGenerationMethods", [])
        ]
        for candidate in preferred:
            if candidate in available:
                return candidate
        flash_models = [m for m in available if "flash" in m and "gemini" in m]
        if flash_models:
            return sorted(flash_models)[-1]
    except Exception as exc:
        print(f"[WARN] Could not query live Gemini models ({exc}); using fallback.")
    return "gemini-3.5-flash-lite"


def build_config() -> str:
    src = "config.example.toml" if os.path.exists("config.example.toml") else "config.toml"
    with open(src, "r", encoding="utf-8") as f:
        cfg = f.read()

    gemini_key = os.environ.get("GEMINI_API_KEY", "").strip()
    pexels_key = os.environ.get("PEXELS_API_KEY", "").strip()
    pixabay_key = os.environ.get("PIXABAY_API_KEY", "").strip()

    if not gemini_key:
        raise RuntimeError("Missing GEMINI_API_KEY secret.")
    if not pexels_key and not pixabay_key:
        raise RuntimeError("Missing PEXELS_API_KEY or PIXABAY_API_KEY secret.")

    model_name = resolve_gemini_model(gemini_key)
    print(f"Using Gemini model: {model_name}")

    cfg = update_toml_key(cfg, "llm_provider", json.dumps("gemini"))
    cfg = update_toml_key(cfg, "gemini_api_key", json.dumps(gemini_key))
    cfg = update_toml_key(cfg, "gemini_model_name", json.dumps(model_name))
    cfg = update_toml_key(cfg, "subtitle_provider", json.dumps("edge"))

    if pexels_key:
        video_source = "pexels"
        cfg = update_toml_key(cfg, "video_source", json.dumps("pexels"))
        cfg = update_toml_key(cfg, "pexels_api_keys", json.dumps([pexels_key]))
    else:
        video_source = "pixabay"
        cfg = update_toml_key(cfg, "video_source", json.dumps("pixabay"))
        cfg = update_toml_key(cfg, "pixabay_api_keys", json.dumps([pixabay_key]))

    print(f"Using video source: {video_source}")

    with open("config.toml", "w", encoding="utf-8") as f:
        f.write(cfg)

    return video_source


def parse_topic_file(path: str) -> tuple[str, str]:
    with open(path, "r", encoding="utf-8") as f:
        raw = f.read().strip()
    aspect = "16:9"
    lines = []
    for line in raw.splitlines():
        if line.upper().startswith("ASPECT:"):
            val = line.split(":", 1)[1].strip()
            if val in {"16:9", "9:16", "1:1"}:
                aspect = val
        else:
            lines.append(line)
    subject = "\n".join(lines).strip()
    return subject, aspect


def main():
    os.makedirs("rendered_videos", exist_ok=True)
    os.makedirs("release_videos", exist_ok=True)
    topic_files = sorted(glob.glob("topics/*.txt"))
    if not topic_files:
        print("No .txt files found in topics/.")
        return

    video_source = build_config()
    failed = []

    for topic_path in topic_files:
        slug = re.sub(
            r"[^a-zA-Z0-9_-]", "_", os.path.splitext(os.path.basename(topic_path))[0]
        ).lower()
        out_mp4 = os.path.join("rendered_videos", f"{slug}.mp4")
        if os.path.exists(out_mp4):
            print(f"Skipping {slug} (already in rendered_videos/).")
            continue

        subject, aspect = parse_topic_file(topic_path)
        if not subject:
            print(f"Skipping empty topic file: {topic_path}")
            continue

        print(f"=== Rendering {slug} (aspect={aspect}, source={video_source}) ===")
        tasks_dir = os.path.join("storage", "tasks")
        before = set(os.listdir(tasks_dir)) if os.path.exists(tasks_dir) else set()

        cmd = [
            "uv",
            "run",
            "python",
            "cli.py",
            "--video-subject",
            subject,
            "--video-aspect",
            aspect,
            "--video-source",
            video_source,
            "--stop-at",
            "video",
        ]
        res = subprocess.run(cmd, text=True, timeout=1500)
        if res.returncode != 0:
            print(f"[ERROR] CLI failed for {slug}")
            failed.append(slug)
            continue

        after = set(os.listdir(tasks_dir)) if os.path.exists(tasks_dir) else set()
        new_dirs = list(after - before)
        candidates = []
        for d in new_dirs or list(after):
            candidates.extend(glob.glob(os.path.join(tasks_dir, d, "final-*.mp4")))
        if not candidates:
            print(f"[ERROR] No final MP4 produced for {slug}")
            failed.append(slug)
            continue

        newest = max(candidates, key=os.path.getmtime)
        shutil.copy2(newest, out_mp4)
        shutil.copy2(newest, os.path.join("release_videos", f"{slug}.mp4"))
        print(f"[DONE] Saved {out_mp4}")

        for d in new_dirs:
            shutil.rmtree(os.path.join(tasks_dir, d), ignore_errors=True)

    if failed:
        print(f"Failed topics: {', '.join(failed)}")
        sys.exit(1)


if __name__ == "__main__":
    main()
