"""Atomically persist ownership, idempotency and the RQ enqueue operation."""
import hashlib
import json
from redis.exceptions import WatchError
from tasks.tasks import run_submission

RETENTION_SECONDS = 2 * 24 * 60 * 60


class SubmissionConflict(ValueError):
    pass


def enqueue_submission(connection, queue, req, client_id):
    job_id = str(req.idempotency_key)
    payload = req.model_dump(mode="json")
    fingerprint = hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":"),
                                           allow_nan=False).encode("utf-8")).hexdigest()
    owner_key, request_key = f"job_owner:{job_id}", f"idempotency:{job_id}"
    for _ in range(8):
        with connection.pipeline() as pipe:
            try:
                pipe.watch(owner_key, request_key, f"rq:job:{job_id}")
                owner, previous = pipe.get(owner_key), pipe.get(request_key)
                if owner is not None or previous is not None:
                    if owner != client_id.encode() or previous != fingerprint.encode():
                        raise SubmissionConflict("Idempotency key is already in use")
                    return job_id
                if pipe.exists(f"rq:job:{job_id}"):
                    raise SubmissionConflict("Job ownership is unavailable")
                pipe.multi()
                pipe.set(owner_key, client_id, ex=RETENTION_SECONDS)
                pipe.set(request_key, fingerprint, ex=RETENTION_SECONDS)
                queue.enqueue_call(run_submission, args=(payload,), job_id=job_id,
                                   timeout=300, ttl=3600, result_ttl=3600,
                                   failure_ttl=3600, description="Patchwork submission",
                                   pipeline=pipe)
                pipe.execute()
                return job_id
            except WatchError:
                continue
    raise SubmissionConflict("Submission changed concurrently; retry the request")
