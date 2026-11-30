"""Linux peer-credential RPC. No generic Docker methods or caller-selected roles."""
import json
import os
import re
import socket
import socketserver
import struct
import threading

MAX_FRAME = 8 * 1024 * 1024
OPERATIONS = {"submission": frozenset({"execute"}), "build": frozenset({"build", "cancel_build"}),
              "admin": frozenset({"pool"})}


class ProtocolError(RuntimeError):
    pass


def validate_worker_uids(submission_uid, build_uid, controller_uid):
    if min(submission_uid, build_uid) <= 0 or len({submission_uid, build_uid, controller_uid}) != 3:
        raise ProtocolError("Controller, build and submission identities must be distinct; workers must be non-root")


def validate_request(role, request):
    if not isinstance(request, dict) or set(request) != {"operation", "payload"}:
        raise ProtocolError("Invalid request envelope")
    operation, payload = request["operation"], request["payload"]
    if not isinstance(operation, str) or operation not in OPERATIONS.get(role, ()):
        raise ProtocolError("Operation not authorized for socket role")
    if not isinstance(payload, dict):
        raise ProtocolError("Invalid operation payload")
    if operation == "execute":
        from schema.ticketSchema import ExecuteRequest
        if set(payload) - ExecuteRequest.model_fields.keys():
            raise ProtocolError("Unknown submission fields")
        payload = ExecuteRequest.model_validate(payload).model_dump(mode="json")
    elif operation == "build":
        if set(payload) != {"name"} or not isinstance(payload["name"], str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", payload["name"]):
            raise ProtocolError("Build accepts only a saved image-definition name")
    elif operation == "cancel_build":
        if set(payload) != {"build_id"} or not isinstance(payload["build_id"], str) or not re.fullmatch(r"[a-f0-9]{32}", payload["build_id"]):
            raise ProtocolError("Invalid build identifier")
    elif operation == "pool":
        from lifecycle.pool_admin import PoolOperation
        payload = PoolOperation.model_validate(payload).model_dump()
    return operation, payload


def dispatch(role, allowed_uid, peer_uid, request, handlers):
    if peer_uid != allowed_uid:
        raise ProtocolError("Peer identity not authorized")
    operation, payload = validate_request(role, request)
    if operation not in handlers:
        raise ProtocolError("Controller operation unavailable")
    return handlers[operation](payload)


def read_frame(stream):
    data = stream.readline(MAX_FRAME + 1)
    if len(data) > MAX_FRAME or not data.endswith(b"\n"):
        raise ProtocolError("Missing or oversized frame")
    return json.loads(data)


def encode_frame(value):
    data = json.dumps(value, allow_nan=False).encode("utf-8") + b"\n"
    if len(data) > MAX_FRAME:
        raise ProtocolError("Response exceeds protocol limit")
    return data


class Handler(socketserver.StreamRequestHandler):
    def handle(self):
        self.request.settimeout(15)
        peer = self.request.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
        _, uid, _ = struct.unpack("3i", peer)
        try:
            result = dispatch(self.server.role, self.server.allowed_uid, uid,
                              read_frame(self.rfile), self.server.handlers)
            response = {"ok": True, "result": result}
        except Exception:
            # Do not expose controller paths, credentials, or internal tracebacks.
            response = {"ok": False, "error": "Controller rejected or failed operation"}
        try:
            self.wfile.write(encode_frame(response))
        except (BrokenPipeError, ConnectionResetError):
            # Worker death/disconnection does not undo the completed lifecycle.
            pass


class RoleServer(getattr(socketserver, "ThreadingUnixStreamServer", object)):
    daemon_threads = True
    block_on_close = False

    def __init__(self, path, role, allowed_uid, handlers):
        if not hasattr(socket, "SO_PEERCRED") or role not in OPERATIONS or allowed_uid <= 0:
            raise ProtocolError("Linux peer credentials and explicit non-root worker UID required")
        if set(handlers) - OPERATIONS[role]:
            raise ProtocolError("Handler exceeds socket capability")
        # Refuse stale sockets rather than unlinking a possibly live controller.
        if os.path.lexists(path):
            raise ProtocolError("Socket already exists; controller recovery required")
        self.role, self.allowed_uid, self.handlers = role, allowed_uid, handlers
        self.slots = threading.BoundedSemaphore(8)
        super().__init__(path, Handler)
        os.chmod(path, 0o600)
        os.chown(path, allowed_uid, -1)

    def process_request(self, request, address):
        if not self.slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, address)
        except BaseException:
            self.slots.release()
            raise

    def process_request_thread(self, request, address):
        try:
            super().process_request_thread(request, address)
        finally:
            self.slots.release()
