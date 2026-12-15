"""Run the UI decision loop on the Isaac Sim thread, in one official episode."""
import os
from pathlib import Path
import socket


def eval_one_episode(TASK_ENV, model_client):
    run = os.environ["ROBODOJO_RUN_ID"]
    address = Path(os.environ["SKY_ROOT"]) / "runtime" / (run + ".sock")
    if TASK_ENV.num_envs != 1 or TASK_ENV.env_seeds[0] != 0 or TASK_ENV.task_name != "general_pickup":
        raise ConnectionError("Unexpected task or layout, will not accept a substitute episode")
    with socket.socket(socket.AF_UNIX) as listener:
        listener.bind(str(address))
        listener.listen(1)
        print(f"[Skydive] Waiting for local bridge {address}", flush=True)
        try:
            channel, _ = listener.accept()
            with channel:
                from .episode import interact
                interact(TASK_ENV, channel)
        finally:
            address.unlink(missing_ok=True)
