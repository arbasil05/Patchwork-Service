"""Unprivileged worker client; deliberately has no Docker import or fallback."""
import os
import socket
import struct
from lifecycle.rpc import ProtocolError, encode_frame, read_frame, validate_request


def request(role, operation, payload):
    envelope = {"operation": operation, "payload": payload}
    validate_request(role, envelope)
    if not hasattr(socket, "SO_PEERCRED"):
        raise ProtocolError("Controller transport requires Linux peer credentials")
    controller_uid = os.environ.get("PATCHWORK_CONTROLLER_UID", "")
    if not controller_uid.isdecimal():
        raise ProtocolError("Explicit trusted controller UID required")
    path = os.environ.get(f"PATCHWORK_{role.upper()}_SOCKET", f"/run/patchwork-lifecycle/{role}.sock")
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
        connection.settimeout(1300 if role == "build" else 3700)
        connection.connect(path)
        peer = connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
        if struct.unpack("3i", peer)[1] != int(controller_uid):
            raise ProtocolError("Unexpected controller identity")
        connection.sendall(encode_frame(envelope))
        with connection.makefile("rb") as stream:
            response = read_frame(stream)
    if not isinstance(response, dict) or response.get("ok") is not True or "result" not in response:
        raise ProtocolError("Controller operation failed; no direct-Docker fallback permitted")
    return response["result"]


def build_image(image_def):
    # Controller must reload and validate the stored definition. Never accept a
    # caller-supplied Dockerfile, build context, daemon URL, tag or Docker options.
    return request("build", "build", {"name": image_def["name"]})
