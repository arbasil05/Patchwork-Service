from fastapi import APIRouter, HTTPException, Depends
from schema.ticketSchema import ExecuteRequest, ExecuteResponse, JobStatusResponse
from dependencies.deps import verify_client
from redis import Redis as SyncRedis
from redis.exceptions import RedisError
from rq import Queue
from rq.job import Job
from config.settings import settings
from services.submission_policy import authorize_submission
from services.submission_queue import enqueue_submission, SubmissionConflict

sync_redis_conn = SyncRedis(host=settings.REDIS_HOST, port=6379)
task_queue = Queue("submission_queue", connection=sync_redis_conn)

router = APIRouter(prefix="/v1", tags=["execute"])

@router.get("/health")
def health_check():
    return {"status": "ok"}

@router.post("/execute", response_model=ExecuteResponse, status_code=202)
def submit_ticket(req: ExecuteRequest, client: dict = Depends(verify_client)):
    try:
        authorize_submission(req)
        job_id = enqueue_submission(sync_redis_conn, task_queue, req, client["client_id"])
    except SubmissionConflict as error:
        raise HTTPException(409, str(error)) from error
    except ValueError as error:
        raise HTTPException(403, str(error)) from error
    except RedisError as error:
        raise HTTPException(503, "Submission service unavailable") from error
    return ExecuteResponse(
        job_id=job_id,
        status="queued",
        poll_url=f"/v1/status/{job_id}"
    )

@router.get("/status/{job_id}", response_model=JobStatusResponse)
def get_status(job_id: str, client: dict = Depends(verify_client)):
    client_id = client.get("client_id", "anonymous")
    
    try:
        owner = sync_redis_conn.get(f"job_owner:{job_id}")
    except RedisError as error:
        raise HTTPException(503, "Submission service unavailable") from error
    if not owner or owner.decode('utf-8') != client_id:
        raise HTTPException(
            status_code=404,
            detail="job not found"
        )
        
    try:
        job = Job.fetch(job_id, connection=sync_redis_conn)
    except Exception:
        raise HTTPException(
            status_code=404,
            detail="job not found"
        )
        
    status_map = {
        "queued": "queued",
        "started": "running",
        "deferred": "queued",
        "finished": "completed",
        "stopped": "failed",
        "scheduled": "queued",
        "canceled": "failed",
        "failed": "failed"
    }
    mapped_status = status_map.get(job.get_status(), "failed")
    
    resp = JobStatusResponse(job_id=job_id, status=mapped_status)
    
    if mapped_status == "completed" and job.result:
        result = job.result
        resp.artifacts = result.get("artifacts", {})
        resp.artifact_error = result.get("artifact_error")
        resp.cleanup_verified = result.get("cleanup_verified")
        resp.exit_code = result.get("exit_code")
        resp.stdout = result.get("stdout")
        metrics = result.get("metrics", {})
        resp.metadata = metrics
        if "total_worker_time" in metrics:
            resp.execution_time_ms = int(metrics["total_worker_time"] * 1000)
        if "error" in result:
            resp.status = "timeout" if result.get("timed_out") else "failed"
            resp.stderr = result["error"]
        else:
            resp.exit_code = result.get("exit_code")
            resp.stdout = result.get("stdout")
            resp.stderr = result.get("stderr")
            metrics = result.get("metrics", {})
            if "total_worker_time" in metrics:
                resp.execution_time_ms = int(metrics["total_worker_time"] * 1000)
            resp.metadata = metrics
            
    elif mapped_status == "failed" and job.exc_info:
        resp.stderr = "Execution worker failed; contact the administrator with the job ID"
        
    return resp
