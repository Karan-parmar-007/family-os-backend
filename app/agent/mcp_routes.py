"""JSON-RPC endpoint an external agent connects to with a personal access token."""

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response

from app.agent.tools import TOOLS, ToolRunner, tool_text
from app.api.dependencies import CurrentUserDep, PGSessionDep

router = APIRouter(prefix="/mcp", tags=["mcp"])

PROTOCOL = "2024-11-05"


def _error(req_id, code: int, message: str) -> dict:
    return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}


@router.post("")
async def mcp(request: Request, current_user: CurrentUserDep, session: PGSessionDep):
    try:
        body = await request.json()
    except Exception:
        return JSONResponse(_error(None, -32700, "Request body is not JSON"), status_code=400)
    if not isinstance(body, dict):
        return JSONResponse(_error(None, -32600, "Expected a JSON-RPC object"))

    req_id = body.get("id")
    method = body.get("method")
    params = body.get("params") or {}
    if req_id is None and method:
        return Response(status_code=202)

    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": PROTOCOL,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "family-os", "version": "1"},
            },
        }
    if method == "ping":
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}
    if method == "tools/list":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "tools": [
                    {
                        "name": tool["name"],
                        "description": tool["description"],
                        "inputSchema": tool["parameters"],
                    }
                    for tool in TOOLS
                ]
            },
        }
    if method == "tools/call":
        name = params.get("name")
        arguments = params.get("arguments") or {}
        if not isinstance(arguments, dict):
            return _error(req_id, -32602, "arguments must be an object")
        runner = ToolRunner(
            session,
            current_user.id,
            read_only=bool(getattr(request.state, "pat_read_only", False)),
        )
        try:
            result = await runner.call(name, arguments)
            content = {"content": [{"type": "text", "text": tool_text(result)}], "isError": False}
        except Exception as exc:
            detail = getattr(exc, "detail", None) or str(exc)
            content = {"content": [{"type": "text", "text": str(detail)}], "isError": True}
        return {"jsonrpc": "2.0", "id": req_id, "result": content}
    return _error(req_id, -32601, f"Method not found: {method}")
