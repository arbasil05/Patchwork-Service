# Submission admission security

This phase validates and authorizes requests. It does not complete the lifecycle
controller or make this intermediate checkout deployable. No deployment settings
have been changed automatically.

## Credentials

Execution clients use `X-API-Key`. Set `AUTH_MODE=api_key` and configure
`EXECUTION_API_KEY_HASHES` as a JSON object mapping stable institution/client IDs
to SHA-256 hex digests. Generate high-entropy keys using `secrets.token_urlsafe(32)`
in a private administrator session; hash the complete UTF-8 key using SHA-256.
Give the plaintext key only to the authorized client and store only its digest in
the backend configuration. Do not put keys or digests in source control or logs.
Rotate a key by replacing its digest while retaining its client ID. Configuration
is loaded at process startup. Use HTTPS to protect the key in transit.

Client IDs represent execution API consumers, not necessarily individual students.
An institutional application using one shared key must enforce student-level
authorization itself; never publish that key in browser JavaScript. Separate keys
provide separate job ownership. This is not a new learner-account system.

Missing configuration fails closed (503); invalid keys receive 401. The old
`ptch_` prefix stub is removed. `AUTH_MODE=none` works only with
`ENVIRONMENT=development` AND `ALLOW_INSECURE_ANONYMOUS=true`. Anonymous requests
share one identity and are only suitable for isolated development.

Admin cookie authentication is unchanged. Its existing in-memory sessions require
a single API process or sticky routing; production cookies require HTTPS and
`ENVIRONMENT=production`. Multi-process session storage remains separate work.

## Admission and compatibility

Submissions require exactly one active admin-configured pool for the requested
image, with positive capacity. Redis/configuration failure denies admission; it
does not fall back to arbitrary images. The controller must recheck policy before
claiming because an admin can suspend a queued environment.

Defaults remain 10 seconds, 256 MiB and 256 processes. Accepted ranges are 1–120
seconds, 32–512 MiB and 1–256 processes. These are validation bounds; actual Docker
enforcement is part of the next lifecycle phase. Unknown fields are rejected.

Only full workspaces are accepted: `base_ref` must be null and `dependencies` must
be empty. These previously accepted fields did not provide a supported secure
workspace-reuse/dependency-install contract. Dependencies belong in admin images.
Commands still execute inside the sandbox; they are not run on the worker host.

Paths must be relative POSIX paths with no traversal, backslashes, control
characters, duplicate filenames or file/directory conflicts. Limits: 128 files,
1 MiB UTF-8 per file, 2 MiB aggregate content, 16 KiB metadata, 4 MiB encoded
request. The HTTP middleware also bounds chunked bodies before parsing. Reverse
proxy connection/rate/time limits remain deployment requirements.

Callbacks are optional. `EXECUTION_CALLBACK_URLS` is a JSON list of exact trusted
endpoints. Empty means callbacks are disabled. API admission and worker delivery
both check this list. No credentials/fragments or redirects are accepted; callback
responses are streamed and closed rather than buffered. Administrators must own
and trust the configured endpoints and their DNS; internal institutional callback
services may be deliberately configured. This is not an arbitrary-URL fetch API.

## Ownership and enqueue

The Redis transaction writes job ownership, a canonical request fingerprint and
RQ enqueue data together using WATCH/MULTI. Same owner + same request retries
return the existing job ID. Changed requests, another owner, partial ownership
state and orphan RQ records return 409. Connection failure returns 503; callers
can retry the same idempotency key after an ambiguous connection failure.

Ownership/idempotency retention is 48 hours; queue TTL is one hour and result and
failure retention are one hour. Worker timeout is five minutes. Expired results
are not recreated merely because the same request is retried. Historical records
created by the previous fingerprint-less implementation may return 409; submit a
new UUID. Redis is still not evidence that an execution container is fresh.

Status lookup checks client ownership before fetching RQ data. Internal worker
tracebacks are not returned to clients. Controller result timeout/artifact mapping
and end-to-end failure handling remain part of the lifecycle implementation.

## Tests

`test_submission_security.py` uses mocks and an in-process ASGI middleware test:
credential validation/rotation, anonymous-mode denial, request/path bounds,
pool policy, callback restrictions, ownership conflicts, transaction composition,
WATCH retries and HTTP body limits. It does not prove real Redis/RQ transaction
behavior under process crashes; add that to disposable integration verification.

Run from backend:

```text
python -B -m unittest discover -s test -p test_submission_security.py -v
```
