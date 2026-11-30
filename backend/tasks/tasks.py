"""Unprivileged RQ submission adapter. Docker belongs exclusively to controller."""
import requests
from lifecycle.client import request
from services.submission_policy import validate_callback


def _dispatch_webhook(callback_url, job_id, status, result):
    if not callback_url:
        return
    payload = {
        "job_id": str(job_id), "status": status,
        "exit_code": result.get("exit_code"),
        "stdout": result.get("stdout"),
        "stderr": result.get("error", result.get("stderr")),
        "metadata": result.get("metrics", {}),
        "artifacts": result.get("artifacts", {}),
        "artifact_error": result.get("artifact_error"),
        "cleanup_verified": result.get("cleanup_verified"),
    }
    if "total_worker_time" in payload["metadata"]:
        payload["execution_time_ms"] = int(payload["metadata"]["total_worker_time"] * 1000)
    try:
        validate_callback(callback_url)
        # Do not follow redirects or buffer an unbounded response body.
        with requests.post(str(callback_url), json=payload, timeout=5,
                           allow_redirects=False, stream=True) as response:
            response.raise_for_status()
    except Exception as error:
        print(f"Callback delivery failed for job {job_id}: {type(error).__name__}")


def run_submission(req_dict):
    try:
        result = request("submission", "execute", req_dict)
        if not isinstance(result, dict):
            raise RuntimeError("Invalid controller result")
    except Exception as error:
        # Missing/unhealthy controller must never trigger local Docker execution.
        result = {"error": f"Execution controller unavailable or rejected request: {type(error).__name__}"}
    status = "completed" if "error" not in result and result.get("exit_code") == 0 else "failed"
    if result.get("timed_out"):
        status = "timeout"
    # Controller must finish lifecycle teardown before returning a result.
    _dispatch_webhook(req_dict.get("callback_url"), req_dict.get("idempotency_key"), status, result)
    return result
