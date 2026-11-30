import sys
import os

# Ensure the backend root is on the Python path so RQ can import tasks.tasks
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from redis import Redis as SyncRedis
from rq import SimpleWorker
import argparse
from config.settings import settings

redis_con = SyncRedis(host=settings.REDIS_HOST, port=6379)

def queue_for_role(role):
    return {"submission": "submission_queue", "build": "image_builds"}[role]


def check_worker_identity():
    if not hasattr(os, "geteuid") or os.geteuid() == 0:
        raise RuntimeError("Production workers require separate non-root Linux identities")
    paths = {"/var/run/docker.sock", "/run/docker.sock", f"/run/user/{os.geteuid()}/docker.sock"}
    if os.environ.get("DOCKER_HOST") or os.environ.get("DOCKER_CERT_PATH") or any(os.access(path, os.R_OK | os.W_OK) for path in paths):
        raise RuntimeError("Worker must not have Docker credentials or socket access")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--role", choices=["submission", "build"], required=True)
    args = parser.parse_args()
    check_worker_identity()
    worker = SimpleWorker(queues=[queue_for_role(args.role)], connection=redis_con)
    worker.work()
