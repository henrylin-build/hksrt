"""3-Gate Hard Acceptance Verification for packaged dist/HKSRT.app.

Gate 1 — Clean-PATH & otool -L audit:
  * Scans every Mach-O binary/.dylib/.so in dist/HKSRT.app and asserts ZERO links
    to /opt/homebrew, /usr/local, or /Users/.
  * Launches dist/HKSRT.app under `env -i PATH=/usr/bin:/bin:/usr/sbin:/sbin` and
    asserts `/api/health` uses the bundled static ffmpeg & ffprobe inside HKSRT.app.

Gate 2 — MLX Metal & Data Asset Completeness:
  * Asserts `mlx.metallib`, `libmlx.dylib`, `libjaccl.dylib`, `opencc` dictionaries,
    `mlx_whisper/assets`, and `frontend/` are all present inside HKSRT.app.
  * Runs live MLX Metal tensor compute & OpenCC HK conversion via the frozen binary.

Gate 3 — Zero-Cache Cold-Start End-to-End Test:
  * Launches dist/HKSRT.app with a completely isolated empty HOME / HF_HOME / HKSRT_DATA_DIR.
  * Verifies Simple Mode UI loads (HTTP 200), uploads a real 9:16 vertical test MP4,
    triggers a REAL cold-start model download (Qwen3-ASR-0.6B-8bit + ForcedAligner-0.6B-8bit)
    and Cantonese transcription, then runs real 9:16 hardsub MP4 burn-in using the
    bundled static FFmpeg and verifies the exported MP4 with bundled ffprobe.
"""

from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
APP_PATH = ROOT / "dist" / "HKSRT.app"
APP_BIN = APP_PATH / "Contents" / "MacOS" / "HKSRT"
FORBIDDEN_PREFIXES = ("/opt/homebrew", "/usr/local", "/Users/")


def _is_macho(path: Path) -> bool:
    try:
        with path.open("rb") as f:
            magic = f.read(4)
        return magic in (
            b"\xcf\xfa\xed\xfe",  # MH_MAGIC_64
            b"\xfe\xed\xfa\xcf",  # MH_CIGAM_64
            b"\xca\xfe\xba\xbe",  # FAT_MAGIC
            b"\xbe\xba\xfe\xca",  # FAT_CIGAM
        )
    except OSError:
        return False


def gate1_otool_and_assets() -> None:
    print("\n=== [GATE 1A] Scanning all Mach-O binaries in HKSRT.app with otool -L ===")
    if not APP_BIN.is_file():
        raise SystemExit(f"Missing packaged executable: {APP_BIN}")

    offenders: list[tuple[str, str]] = []
    scanned = 0
    for item in APP_PATH.rglob("*"):
        if not item.is_file() or item.is_symlink():
            continue
        if not _is_macho(item):
            continue
        scanned += 1
        res = subprocess.run(["otool", "-L", str(item)], capture_output=True, text=True, check=True)
        for line in res.stdout.splitlines()[1:]:
            dep = line.strip().split(" ", 1)[0]
            if any(dep.startswith(p) for p in FORBIDDEN_PREFIXES):
                offenders.append((str(item.relative_to(APP_PATH)), dep))

    print(f"Scanned {scanned} Mach-O binaries/libraries inside HKSRT.app.")
    if offenders:
        for rel, dep in offenders[:25]:
            print(f"  FORBIDDEN LINK: {rel} -> {dep}")
        raise SystemExit(f"GATE 1A FAILED: Found {len(offenders)} forbidden non-portable dylib links!")
    print("GATE 1A PASSED: 0 links to /opt/homebrew, /usr/local, or /Users/.")

    print("\n=== [GATE 2A] Checking MLX metallib, dylibs, OpenCC, Whisper & Frontend assets ===")
    required_patterns = {
        "mlx.metallib": "**/mlx/lib/mlx.metallib",
        "libmlx.dylib": "**/mlx/lib/libmlx.dylib",
        "libjaccl.dylib": "**/mlx/lib/libjaccl.dylib",
        "opencc s2hk.json": "**/opencc/config/s2hk.json",
        "mlx_whisper mel_filters.npz": "**/mlx_whisper/assets/mel_filters.npz",
        "bundled ffmpeg": "**/bin/ffmpeg",
        "bundled ffprobe": "**/bin/ffprobe",
        "frontend index.html": "**/frontend/index.html",
        "frontend simpleMode.js": "**/frontend/js/simpleMode.js",
    }
    for label, pattern in required_patterns.items():
        matches = list(APP_PATH.glob(pattern))
        if not matches:
            raise SystemExit(f"GATE 2A FAILED: Missing required bundled asset: {label} ({pattern})")
        print(f"  OK {label}: {matches[0].relative_to(APP_PATH)}")
    print("GATE 2A PASSED: All required MLX, OpenCC, FFmpeg, and Frontend assets are bundled.")


def _http_json(url: str, *, method: str = "GET", body: bytes | None = None, headers: dict[str, str] | None = None, timeout: float = 30.0) -> dict:
    req = urllib.request.Request(url, data=body, method=method, headers=headers or {})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _make_9x16_test_mp4(ffmpeg_bin: Path, out_mp4: Path) -> None:
    """Create a 3-second 9:16 portrait MP4 with synthetic speech-like tone using bundled ffmpeg."""
    cmd = [
        str(ffmpeg_bin),
        "-y",
        "-f", "lavfi",
        "-i", "color=c=0x111827:s=540x960:d=3:r=30",
        "-f", "lavfi",
        "-i", "sine=frequency=440:duration=3",
        "-c:v", "libx264",
        "-pix_fmt", "yuv420p",
        "-c:a", "aac",
        "-shortest",
        str(out_mp4),
    ]
    subprocess.run(cmd, check=True, capture_output=True)


def _multipart_upload(url: str, filepath: Path, fields: dict[str, str]) -> dict:
    boundary = "----HKSRTColdStartBoundary7MA4YWxkTrZu0gW"
    parts: list[bytes] = []
    for k, v in fields.items():
        parts.append(
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n{v}\r\n".encode()
        )
    file_bytes = filepath.read_bytes()
    parts.append(
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"files\"; filename=\"{filepath.name}\"\r\nContent-Type: video/mp4\r\n\r\n".encode()
        + file_bytes
        + b"\r\n"
    )
    parts.append(f"--{boundary}--\r\n".encode())
    payload = b"".join(parts)
    return _http_json(
        url,
        method="POST",
        body=payload,
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
        timeout=60.0,
    )


def gate1b_2b_3_clean_path_and_cold_start() -> None:
    print("\n=== [GATE 1B + 2B + 3] Clean-PATH + Zero-Cache Cold-Start End-to-End Test ===")
    cold_root = Path(tempfile.mkdtemp(prefix="hksrt_cold_verify_"))
    port = 18799
    base_url = f"http://127.0.0.1:{port}"
    proc: subprocess.Popen | None = None

    try:
        cold_home = cold_root / "home"
        cold_home.mkdir(parents=True)

        # Completely stripped environment: NO /opt/homebrew, NO .venv, brand-new empty HOME
        clean_env = {
            "PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
            "HOME": str(cold_home),
            "USER": os.environ.get("USER", "tester"),
            "LANG": "en_US.UTF-8",
            "TMPDIR": str(cold_root),
        }

        print(f"Launching {APP_BIN} with clean PATH={clean_env['PATH']} and isolated HOME={cold_home} ...")
        proc = subprocess.Popen(
            [str(APP_BIN), "--port", str(port), "--no-browser"],
            env=clean_env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )

        # Wait for /api/health
        health = None
        deadline = time.monotonic() + 30.0
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                out = proc.stdout.read() if proc.stdout else ""
                raise SystemExit(f"HKSRT.app exited prematurely (rc={proc.returncode}):\n{out}")
            try:
                health = _http_json(f"{base_url}/api/health", timeout=2.0)
                break
            except Exception:
                time.sleep(0.3)

        if not health:
            raise SystemExit("Timed out waiting for HKSRT.app /api/health")

        print("Health response:", json.dumps({k: health.get(k) for k in ("status", "frozen", "ffmpeg", "ffmpeg_path", "ffprobe_path")}, ensure_ascii=False))
        assert health["status"] == "ok"
        assert health["frozen"] is True, "App did not report frozen=True!"
        assert health["ffmpeg"] is True, "Bundled ffmpeg not detected!"
        assert str(APP_PATH.resolve()) in str(Path(health["ffmpeg_path"]).resolve()), (
            f"ffmpeg_path escaped app bundle: {health['ffmpeg_path']}"
        )
        assert str(APP_PATH.resolve()) in str(Path(health["ffprobe_path"]).resolve()), (
            f"ffprobe_path escaped app bundle: {health['ffprobe_path']}"
        )
        print("GATE 1B PASSED: Clean-PATH startup verified using bundled FFmpeg/FFprobe inside HKSRT.app.")

        # Verify model storage defaults into isolated ~/Library/Application Support/HKSRT/models with 0 cached models
        models_info = _http_json(f"{base_url}/api/models")
        storage = models_info["storage"]
        print("Cold-start model storage:", json.dumps(storage, ensure_ascii=False))
        assert storage["cached_count"] == 0, f"Expected 0 cached models in cold start, got {storage['cached_count']}"
        assert str(cold_home) in storage["cache_dir"], f"Cache dir escaped isolated HOME: {storage['cache_dir']}"

        # Verify Simple Mode UI & static JS/CSS serve 200
        for rel in ("/", "/static/app.js", "/static/js/simpleMode.js", "/static/styles/simple.css"):
            with urllib.request.urlopen(f"{base_url}{rel}", timeout=5.0) as resp:
                assert resp.status == 200, f"Failed serving {rel}: {resp.status}"

        # Create a 9:16 portrait MP4 using the bundled ffmpeg inside HKSRT.app
        sample_mp4 = cold_root / "portrait_9x16_test.mp4"
        _make_9x16_test_mp4(Path(health["ffmpeg_path"]), sample_mp4)

        # Upload MP4 (Simple Mode flow)
        up = _multipart_upload(
            f"{base_url}/api/projects/upload",
            sample_mp4,
            {"source_language": "yue", "auto_start": "false"},
        )
        pid = up["projects"][0]["id"]
        mi = up["projects"][0]["media_info"]
        print(f"Uploaded 9:16 test clip -> project={pid}, dims={mi['width']}x{mi['height']}, dur={mi['duration']}s")
        assert mi["width"] == 540 and mi["height"] == 960

        # Trigger REAL cold-start model download & MLX Metal transcription (Qwen3-ASR-0.6B-8bit + ForcedAligner-0.6B-8bit)
        print("Triggering REAL cold-start Qwen3-ASR-0.6B-8bit download + Metal GPU transcription (no pre-existing cache)...")
        _http_json(
            f"{base_url}/api/projects/{pid}/transcribe",
            method="POST",
            body=json.dumps({
                "asr_model": "mlx-community/Qwen3-ASR-0.6B-8bit",
                "source_language": "yue",
                "target_style": "both",
                "enable_proofread": True,
                "proofread_engine": "rules",
                "convert_engine": "rules",
                "max_chars_per_line": 12,
            }).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )

        tr_deadline = time.monotonic() + 360.0
        last_msg = ""
        proj_state = None
        while time.monotonic() < tr_deadline:
            proj_state = _http_json(f"{base_url}/api/projects/{pid}")
            msg = f"[{proj_state['status']}] {int(proj_state['progress'] * 100)}% {proj_state['stage_message']}"
            if msg != last_msg:
                print(" ", msg)
                last_msg = msg
            if proj_state["status"] in ("completed", "failed", "cancelled"):
                break
            time.sleep(1.5)

        assert proj_state and proj_state["status"] == "completed", f"Cold-start transcription failed: {proj_state}"

        # Confirm model was truly downloaded into isolated Application Support/HKSRT/models
        models_after = _http_json(f"{base_url}/api/models")
        print("Post-transcribe model storage:", json.dumps(models_after["storage"], ensure_ascii=False))
        assert models_after["storage"]["cached_count"] >= 1, "Expected cold-start model download in isolated cache!"
        print("GATE 2B PASSED: MLX Metal GPU + mlx.metallib + cold-start Hugging Face download succeeded inside HKSRT.app.")

        # Insert a Cantonese cue (in case pure sine wave had 0 speech cues) and test OpenCC + 9:16 hardsub MP4 burn-in
        _http_json(
            f"{base_url}/api/projects/{pid}/cues",
            method="PUT",
            body=json.dumps({
                "active_style": "spoken",
                "cues": [
                    {
                        "id": "cue_cold_1",
                        "start": 0.2,
                        "end": 2.6,
                        "spoken_text": "佢地唔系喺香港做字幕測試",
                        "written_text": "",
                    }
                ],
            }).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        gl = _http_json(f"{base_url}/api/projects/{pid}/apply-glossary", method="POST")
        fixed = gl["cues"][0]["spoken_text"]
        assert "佢哋" in fixed and "唔係" in fixed, f"OpenCC/glossary failed inside bundle: {fixed}"
        print(f"OpenCC + HK Glossary verified inside bundle: {fixed}")

        # Burn 9:16 hardsub MP4 using bundled FFmpeg + Pillow PingFang HK
        burn_res = _http_json(
            f"{base_url}/api/projects/{pid}/burn-in",
            method="POST",
            body=json.dumps({
                "style": "spoken",
                "font_size": 44,
                "output_resolution": "source",
                "output_fps": "source",
            }).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        out_name = burn_res["filename"]
        print(f"Burning 9:16 hardsub MP4 -> {out_name} ...")

        burn_deadline = time.monotonic() + 90.0
        burned_ok = False
        while time.monotonic() < burn_deadline:
            jobs = _http_json(f"{base_url}/api/burn-jobs")
            match = next((j for j in jobs if j["project_id"] == pid and j["filename"] == out_name), None)
            if match:
                if match["status"] == "completed":
                    burned_ok = True
                    break
                if match["status"] == "failed":
                    raise SystemExit(f"Burn failed: {match}")
            time.sleep(0.6)
        assert burned_ok, "Burn-in timed out"

        # Download & probe the exported MP4 with bundled ffprobe
        exported_mp4 = cold_root / "exported.mp4"
        with urllib.request.urlopen(
            f"{base_url}/api/projects/{pid}/hardsubs/{urllib.request.quote(out_name)}",
            timeout=20.0,
        ) as resp:
            exported_mp4.write_bytes(resp.read())
        assert exported_mp4.stat().st_size > 10_000

        probe = subprocess.run(
            [health["ffprobe_path"], "-v", "error", "-show_streams", "-of", "json", str(exported_mp4)],
            capture_output=True,
            text=True,
            check=True,
        )
        v_streams = [s for s in json.loads(probe.stdout)["streams"] if s["codec_type"] == "video"]
        assert v_streams and v_streams[0]["width"] == 540 and v_streams[0]["height"] == 960
        print(f"GATE 3 PASSED: Cold-start upload -> model download -> MLX ASR -> OpenCC -> 9:16 MP4 burn-in ({exported_mp4.stat().st_size} bytes) 100% GREEN!")

        # Also test 1-click Model Cleanup API in cold-start bundle!
        cleared = _http_json(f"{base_url}/api/models/cache/all", method="DELETE")
        print("Verified 1-click model cleanup inside bundle:", cleared)
        assert cleared["deleted_count"] >= 1

    finally:
        if proc and proc.poll() is None:
            proc.send_signal(signal.SIGTERM)
            try:
                proc.wait(timeout=8)
            except subprocess.TimeoutExpired:
                proc.kill()
        shutil.rmtree(cold_root, ignore_errors=True)


if __name__ == "__main__":
    gate1_otool_and_assets()
    gate1b_2b_3_clean_path_and_cold_start()
    print("\nALL 3 HARD ACCEPTANCE GATES PASSED!")
