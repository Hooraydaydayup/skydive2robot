"""Archive one finished RoboDojo episode without rewriting simulator scores."""
import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile


ROOT = Path(__file__).resolve().parents[1]
OFFICIAL = Path("runtime/RoboDojo/eval_result/RoboDojo/general_pickup/skydive_bridge/"
                "arx_x5/0_ckpt_name=web,action_type=joint")
CAMERAS = ("cam_head", "cam_left_wrist", "cam_right_wrist")


def commits():
    source = Path(os.environ.get("ROBODOJO_SOURCE") or Path.home() / "benchmark/RoboDojo").resolve()
    paths = {"RoboDojo": source, "XPolicyLab": source / "XPolicyLab",
             "IsaacLab": source / "third_party/IsaacLab", "cuRobo": source / "third_party/curobo",
             "Assets": (source / "Assets").resolve().parent}
    result = {}
    for name, path in paths.items():
        result[name] = None
        if not (path / ".git").exists():
            continue
        try:
            result[name] = subprocess.check_output(
                ["git", "-C", path, "rev-parse", "HEAD"], text=True,
                stderr=subprocess.DEVNULL, timeout=5).strip()
        except (OSError, subprocess.SubprocessError):
            pass
    return result


def probe(path):
    try:
        raw = subprocess.check_output([
            "ffprobe", "-v", "error", "-select_streams", "v:0", "-count_frames",
            "-show_entries", "stream=nb_read_frames,avg_frame_rate,width,height",
            "-of", "json", path], stderr=subprocess.DEVNULL, timeout=45)
        track = json.loads(raw)["streams"][0]
        return {"frames": int(track["nb_read_frames"]), "encoded_fps_ratio": track["avg_frame_rate"],
                "width": track["width"], "height": track["height"]}
    except (OSError, subprocess.SubprocessError, KeyError, IndexError, ValueError, TypeError):
        return {"frames": None}


def archive_videos(root, source, target):
    videos = []
    for camera in CAMERAS:
        for tag in ("success", "fail"):
            name = f"episode_0000000_{camera}_{tag}.mp4"
            src, dst = source / name, target / name
            if src.is_symlink() or dst.is_symlink():
                raise ValueError(f"Unexpected video link: {name}")
            if src.is_file():
                target.mkdir(parents=True, exist_ok=True)
                if dst.exists():
                    raise ValueError(f"Video already exists: {dst}")
                shutil.move(src, dst)
            if dst.is_file():
                videos.append(dict(camera=camera, path=str(dst.relative_to(root)), **probe(dst)))
    return videos


def read(path):
    return json.loads(path.read_bytes()) if path.is_file() else {}


def read_official(src, dst, data):
    if not src.is_file():
        raise ValueError("Official _result.json missing; no score available")
    if src.is_symlink() or dst.is_symlink():
        raise ValueError("Unexpected score file link")
    raw = src.read_bytes()
    if dst.exists():
        if dst.read_bytes() != raw:
            raise ValueError("Existing raw score differs; preserved original")
    else:
        with dst.open("xb") as file:
            file.write(raw)
    data.update(official_result=dst.name, official_sha256=hashlib.sha256(raw).hexdigest())
    record = json.loads(raw)
    if record.get("eval_time") != 1 or set(record["details"]) != {"0"}:
        raise ValueError("Expected exactly one simulator result")
    detail = record["details"]["0"]
    if detail["layout_id"] != data.get("layout_id"):
        raise ValueError("Official layout differs from captured layout")
    if detail.get("error"):
        raise ValueError("Simulator recorded an execution error; inspect raw result")
    score = record["score"]
    if type(detail["success"]) is not bool or type(score) not in (int, float) or not 0 <= score <= 100:
        raise ValueError("Malformed simulator outcome")
    data.update(official_success=detail["success"], official_score=score, raw_detail=detail)


def collect(run_id, root=ROOT):
    if not re.fullmatch(r"real_[a-zA-Z0-9_]+", run_id):
        raise ValueError("Expected a real_ run ID")
    folder = root / "results" / run_id
    source = root / OFFICIAL / run_id
    target = root / "test/general_pickup" / run_id
    if not folder.is_dir() or any(path.resolve() != path for path in (folder, source, target)):
        raise ValueError("Unknown or linked episode directory")
    data = dict(episode_id=run_id, backend="robodojo", task="general_pickup",
                source_commits=commits(), official_result=None, official_success=None,
                official_score=None, videos=[])
    errors = []
    try:
        manifest = read(folder / "manifest.json")
        summary = read(folder / "summary.json")
        cfg = read(folder / "sim_config.json")
        commands = folder / "commands.jsonl"
        rows = [json.loads(line) for line in commands.read_text().splitlines()] if commands.is_file() else []
        steps = 0
        contiguous = True
        for row in rows:
            contiguous &= row["step_begin"] == steps
            steps += row["native_steps"]
            contiguous &= row["step_end"] == steps
        execution_ms = sum(row["execution_ms"] for row in rows)
        hz = cfg.get("control_hz")
        sim_seconds = steps / hz if hz and hz > 0 else None
        rtf = sim_seconds * 1000 / execution_ms if sim_seconds and execution_ms > 0 else None
        data.update({key: cfg.get(key) for key in ("layout_id", "layout", "layout_sha256",
                                                  "step_limit", "dt", "control_hz")})
        data.update(operator=manifest.get("operator", summary.get("operator")),
                    control_mode=manifest.get("control_mode", summary.get("control_mode", "step")),
                    seed=manifest.get("seed"), instruction=manifest.get("instruction"),
                    extra_proprioception=manifest.get("extra_proprioception", []),
                    gripper_source=manifest.get("gripper_source"), reason=summary.get("reason"),
                    display_fps_target=manifest.get("display_fps"), command_count=len(rows),
                    command_step_sum=steps, native_steps=summary.get("native_steps"),
                    steps_match=contiguous and steps == summary.get("native_steps"),
                    observed_duration_s=summary.get("observed_duration_s"),
                    execution_ms=round(execution_ms, 3), simulation_seconds=sim_seconds,
                    execution_rtf=round(rtf, 6) if rtf is not None and math.isfinite(rtf) else None)
        if manifest.get("stream") == "native_step_rgb":
            # Includes hold segment boundaries. Browser paints are measured separately.
            data.update(stream=manifest["stream"],
                        preview_offered=summary.get("preview_offered"),
                        preview_replaced=summary.get("preview_replaced"),
                        intermediate_encode_send_ms=round(sum(row.get("preview_ms", 0) for row in rows), 1))
        if not data["steps_match"]:
            errors.append("Native step log missing or inconsistent")
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        errors.append(f"Run logs: {exc}")
    try:
        read_official(source / "_result.json", folder / "_result.json", data)
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        errors.append(str(exc))
    try:
        data["videos"] = archive_videos(root, source, target)
    except (OSError, ValueError) as exc:
        errors.append(str(exc))
    data.update(status="infrastructure_error" if errors else "completed", errors=errors)
    path = folder / "evaluation.json"
    with tempfile.NamedTemporaryFile(mode="w", dir=folder, delete=False) as tmp:
        json.dump(data, tmp, indent=2, allow_nan=False)
        tmp.write("\n")
    os.replace(tmp.name, path)
    print(f"{data['status']}  {path}")
    for error in errors:
        print(error, file=sys.stderr)
    return int(bool(errors))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_id")
    try:
        sys.exit(collect(parser.parse_args().run_id))
    except (OSError, ValueError) as exc:
        sys.exit(str(exc))
