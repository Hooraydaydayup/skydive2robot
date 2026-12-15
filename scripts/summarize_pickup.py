"""Summarize single-arm control effort using only the logged web actions and counters."""
from collections import Counter
from datetime import datetime
import json
from pathlib import Path
import sys

def summarize(folder):
    evaluation = json.loads((folder / "evaluation.json").read_bytes())
    events = [json.loads(line) for line in (folder / "events.jsonl").read_text().splitlines()]
    rows = [json.loads(line) for line in (folder / "commands.jsonl").read_text().splitlines()]
    sides = {row["command"].get("arm") for row in rows}
    if not rows or len(sides) != 1 or None in sides or not evaluation["steps_match"]:
        raise ValueError("Expected a single-arm run with reconciled counters")
    side = sides.pop()
    phases = Counter()
    closing = False
    openings = []
    for row in rows:
        cmd = row["command"]
        if cmd["action"] == "gripper":
            if cmd["value"] == "close":
                closing = True
                openings.append(row["after"][side]["opening"])
            else:
                closing = False
            phase = cmd["value"]
        elif closing:
            phase = "lift" if cmd.get("axis") == "z" and cmd["delta_mm"] > 0 else "transport"
        elif cmd.get("axis") == "z" and cmd["delta_mm"] < 0:
            phase = "descend"
        else:
            phase = "align"
        phases[phase] += row["native_steps"]
    started = [e for e in events if e["event"]=="hold_start"]
    releases = {e["hold_id"]: e for e in events if e["event"]=="hold_release"}
    latencies = [(datetime.fromisoformat(e["utc"])-datetime.fromisoformat(releases[e["hold_id"]]["utc"])).total_seconds()*1000
                 for e in events if e["event"]=="hold_end" and e["hold_id"] in releases]
    gestures = len(started) + sum(not r.get("hold_id") for r in rows)
    summary = dict(operator=evaluation["operator"],control_mode=evaluation["control_mode"],arm=side,
                   official_success=evaluation["official_success"],official_score=evaluation["official_score"],
                   native_steps=evaluation["native_steps"],steps_by_action=phases,
                   submitted_motions=gestures,hold_starts=len(started),measured_openings_after_close=openings,
                   release_to_final_observation_ms_max=round(max(latencies),2) if latencies else None,
                   release_count=len(latencies),extra_proprioception=evaluation["extra_proprioception"],
                   episode_id=evaluation["episode_id"])
    attestation = folder / "attestation.json"
    if attestation.exists():
        declaration = json.loads(attestation.read_bytes())
        if declaration["episode_id"] != evaluation["episode_id"]:
            raise ValueError("Operator attestation mismatch")
        summary.update(launch_operator=evaluation["operator"], operator=declaration["operator"],
                       human_intervention=declaration["human_intervention"], attestation=attestation.name)
    if sum(phases.values()) != summary["native_steps"]:
        raise ValueError("Phase counts did not reconcile")
    (folder/"pickup.json").write_text(json.dumps(summary,indent=2)+"\n")
    return summary

if __name__ == "__main__":
    for run_id in sys.argv[1:]:
        if not run_id.startswith("real_") or not run_id.replace("_","").isalnum():
            raise ValueError("Invalid run ID")
        print(summarize(Path(__file__).resolve().parents[1]/"results"/run_id))
