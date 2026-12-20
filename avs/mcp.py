"""Newline-delimited MCP bridge to an already running local Studio."""

import json
import re
import sys

from .client import StudioClient
from .project import _object

_MODERN = "2026-07-28"
_LEGACY = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
_VERSIONS = [_MODERN, *_LEGACY]
_PREFIX = "io.modelcontextprotocol/"
_INFO = {"name": "agent-video-studio", "version": "1"}
_CAPABILITIES = {"tools": {}}

_TOKEN = {"type": "string", "pattern": "^[A-Za-z0-9_-]{1,64}$"}
_JOB = {"type": "string", "pattern": "^[0-9a-f]{32}$"}
_ACTION = {"type": "string", "enum": ["build", "review", "produce"]}
_TOOLS = {
    "avs_projects": ("List registered projects and actions.", {}),
    "avs_jobs": ("List recent local jobs.", {}),
    "avs_job": ("Inspect one job and its result.", {"job_id": _JOB}),
    "avs_submit": (
        "Queue a registered action. Choose a unique request_id and reuse it for retries.",
        {"project": _TOKEN, "action": _ACTION, "request_id": _TOKEN},
    ),
    "avs_cancel": ("Request cancellation of a queued job.", {"job_id": _JOB}),
}


def _definitions():
    return [
        {"name": name, "description": description, "inputSchema": {
            "type": "object", "properties": fields, "required": list(fields),
            "additionalProperties": False,
        }}
        for name, (description, fields) in _TOOLS.items()
    ]


def _tool_error(message):
    return {"isError": True, "content": [{"type": "text", "text": message}]}


def _call(client, name, args):
    fields = _TOOLS[name][1]
    if args.keys() != fields.keys():
        return _tool_error("Supply exactly the fields in the tool's input schema.")
    for key, schema in fields.items():
        value = args[key]
        if (not isinstance(value, str)
                or ("pattern" in schema and not re.fullmatch(schema["pattern"], value))
                or ("enum" in schema and value not in schema["enum"])):
            return _tool_error(f"Invalid {key}. Check the tool's input schema.")
    try:
        if name == "avs_projects":
            data = client.projects()
        elif name == "avs_jobs":
            data = client.jobs()
        elif name == "avs_job":
            data = client.job(args["job_id"])
        elif name == "avs_submit":
            data = client.submit(args["project"], args["action"], args["request_id"])
        elif name == "avs_cancel":
            data = client.cancel(args["job_id"])
    except ValueError:
        return _tool_error("Studio rejected the request. Check IDs, action and job state.")
    except OSError:
        return _tool_error("Studio unavailable. Check jobs before retrying with the same request_id.")
    return {"content": [{"type": "text", "text": json.dumps(data, allow_nan=False)}]}


def _error(rpc_id, code, message, **data):
    error = {"code": code, "message": message}
    if data:
        error["data"] = data
    return {"jsonrpc": "2.0", "id": rpc_id, "error": error}


def _dispatch(client, request, legacy):
    if (not isinstance(request, dict) or request.get("jsonrpc") != "2.0"
            or not isinstance(request.get("method"), str)
            or ("id" in request and type(request["id"]) not in (str, int))):
        return _error(None, -32600, "Invalid request")
    if "id" not in request:
        return None  # Notifications cannot perform tool calls.
    rpc_id = request["id"]
    if request.keys() - {"jsonrpc", "method", "id", "params"}:
        return _error(rpc_id, -32600, "Invalid request")
    method = request["method"]
    params = request.get("params", {})
    invalid = _error(rpc_id, -32602, "Invalid params")
    if not isinstance(params, dict) or not isinstance(params.get("_meta", {}), dict):
        return invalid
    meta = params.get("_meta", {})
    modern = _PREFIX + "protocolVersion" in meta or not legacy
    if method == "initialize":
        version = params.get("protocolVersion")
        if not isinstance(version, str):
            return invalid
        result = {"protocolVersion": version if version in _LEGACY else _LEGACY[0],
                  "serverInfo": _INFO, "capabilities": _CAPABILITIES}
        return {"jsonrpc": "2.0", "id": rpc_id, "result": result}
    if modern:
        version = meta.get(_PREFIX + "protocolVersion")
        if (not isinstance(version, str)
                or not isinstance(meta.get(_PREFIX + "clientCapabilities"), dict)):
            return invalid
        if version != _MODERN:
            return _error(rpc_id, -32022, "Unsupported protocol version",
                          supported=_VERSIONS, requested=version)
    if method in ("server/discover", "ping", "tools/list") and params.keys() - {"_meta"}:
        return invalid
    if method == "server/discover" and modern:
        result = {"supportedVersions": _VERSIONS, "capabilities": _CAPABILITIES}
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        result = {"tools": _definitions()}
    elif method == "tools/call":
        name = params.get("name")
        args = params.get("arguments", {})
        if (params.keys() - {"name", "arguments", "_meta"}
                or not isinstance(name, str) or not isinstance(args, dict)):
            return invalid
        if name not in _TOOLS:
            return _error(rpc_id, -32602, "Unknown tool")
        result = _call(client, name, args)
    else:
        return _error(rpc_id, -32601, "Method not found")
    if modern:
        result.update(resultType="complete", _meta={_PREFIX + "serverInfo": _INFO})
    return {"jsonrpc": "2.0", "id": rpc_id, "result": result}


def _invalid_constant(value):
    raise ValueError("Non-finite number")


def serve(client: StudioClient) -> None:
    """Use UTF-8 on real pipes regardless of the Windows console code page."""
    legacy = False
    for line in getattr(sys.stdin, "buffer", sys.stdin):
        try:
            if isinstance(line, bytes):
                line = line.decode("utf-8")
            request = json.loads(line, parse_constant=_invalid_constant, object_pairs_hook=_object)
        except (ValueError, RecursionError):
            reply = _error(None, -32700, "Parse error")
        else:
            try:
                reply = _dispatch(client, request, legacy)
            except Exception:  # noqa: BLE001 - isolate requests on a shared stream
                # Do not leak transport details or exception strings over stdio.
                reply = _error(request.get("id"), -32603, "Internal error")
            if reply is None:
                continue
            if "result" in reply and request["method"] == "initialize":
                legacy = True
        print(json.dumps(reply), flush=True)
