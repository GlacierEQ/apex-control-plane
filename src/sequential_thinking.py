"""Invoke the pinned Sequential Thinking MCP over stdio for an admitted turn.

The receipt establishes an actual tool invocation bound to the recovered input.
It is not evidence that the later action succeeded or that reasoning is correct.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
from queue import Empty, Full, Queue
import shutil
import subprocess
from threading import Thread
from time import monotonic
from typing import Any
from uuid import uuid4

SERVER_VERSION = "2.2.0"
SERVER_NAME = "sequential-thinking-server"


class SequentialThinkingError(RuntimeError):
    """A concrete invocation failure; no dependent action has been started."""


@dataclass(frozen=True)
class ThinkingRequest:
    operation_key: str
    mission_id: str
    chat_session_id: str
    invocation_id: str
    current_request: str
    source_ref: str
    cursor: str
    corrections: tuple[str, ...]
    facts: tuple[str, ...]
    decision_summaries: tuple[str, ...] = ()
    attempt_id: str = field(default_factory=lambda: uuid4().hex)


@dataclass(frozen=True)
class ThinkingReceipt:
    tool: str
    server_name: str
    server_version: str
    invocation_ref: str
    completed_at: str
    request_sha256: str
    input_sha256: str
    accepted_steps: tuple[int, ...]
    results_json: str


def _digest(value: Any) -> str:
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return "sha256:" + sha256(encoded.encode()).hexdigest()


def _command() -> list[str]:
    root = Path(__file__).resolve().parents[1]
    package = root / "node_modules/@modelcontextprotocol/server-sequential-thinking"
    try:
        metadata = json.loads((package / "package.json").read_text())
    except (OSError, ValueError) as exc:
        raise SequentialThinkingError("server-not-installed: run npm ci --ignore-scripts in the APEX source") from exc
    if metadata.get("version") != SERVER_VERSION:
        raise SequentialThinkingError("server-version-mismatch: restore the pinned npm dependency")
    node = shutil.which("node")
    if not node or not (package / "dist/index.js").is_file():
        raise SequentialThinkingError("server-unavailable: Node.js 24 or newer and the installed MCP entry point are required")
    try:
        version = subprocess.run([node, "--version"], capture_output=True, text=True,
                                 check=True, timeout=5).stdout.strip()
        major = int(version.removeprefix("v").split(".")[0])
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        raise SequentialThinkingError("node-runtime-unavailable: install Node.js 24 or newer") from exc
    if major < 24:
        raise SequentialThinkingError("node-runtime-incompatible: install Node.js 24 or newer")
    return [node, str(package / "dist/index.js")]


def _arguments(request: ThinkingRequest) -> list[dict]:
    summaries = request.decision_summaries
    if (not isinstance(summaries, tuple)
            or any(not isinstance(summary, str) or not summary.strip() for summary in summaries)):
        raise SequentialThinkingError("decision-summaries-must-be-nonempty-text")
    if not summaries:
        summaries = (
            "Apply the freshly recovered mission context and current request.",
            "Advance the authorized current task; verify the actual result, repair relevant failures, and write meaningful continuity with readback. Reconcile uncertain effects before replay.",
        )
    arguments = []
    for index, summary in enumerate(summaries, 1):
        step = {"stage": "context" if index == 1 else "decision",
                "operation": request.operation_key, "attempt": request.attempt_id,
                "decision_summary": summary}
        if index == 1:
            step.update(current_request=request.current_request or None,
                        source=request.source_ref, cursor=request.cursor,
                        corrections=request.corrections, facts=request.facts)
        arguments.append({"thought": json.dumps(step, ensure_ascii=False),
                          "thoughtNumber": index, "totalThoughts": len(summaries),
                          "nextThoughtNeeded": index < len(summaries)})
    return arguments


def verify_receipt(request: ThinkingRequest, receipt: ThinkingReceipt) -> None:
    if not isinstance(receipt, ThinkingReceipt):
        raise SequentialThinkingError("typed-invocation-receipt-required")
    arguments = _arguments(request)
    expected_steps = tuple(range(1, len(arguments) + 1))
    if (receipt.tool != "sequentialthinking" or receipt.server_name != SERVER_NAME
            or receipt.server_version != SERVER_VERSION
            or receipt.request_sha256 != _digest(asdict(request))
            or not receipt.invocation_ref or not receipt.completed_at
            or receipt.accepted_steps != expected_steps
            or receipt.input_sha256 != _digest(arguments)):
        raise SequentialThinkingError("invocation-receipt-binding-mismatch")
    try:
        results = json.loads(receipt.results_json)
        if len(results) != len(arguments):
            raise ValueError("incomplete sequence")
        for index, result in enumerate(results, 1):
            if (
                type(result) is not dict
                or type(result.get("thoughtHistoryLength")) is not int
                or type(result.get("thoughtNumber")) is not int
                or type(result.get("totalThoughts")) is not int
                or type(result.get("nextThoughtNeeded")) is not bool
                or result["thoughtHistoryLength"] != index
                or result["thoughtNumber"] != index
                or result["totalThoughts"] != len(arguments)
                or result["nextThoughtNeeded"] is not (index < len(arguments))
            ):
                raise ValueError("incomplete sequence")
    except (TypeError, ValueError, KeyError, IndexError) as exc:
        raise SequentialThinkingError("incomplete-tool-sequence") from exc


def invoke_sequential_thinking(request: ThinkingRequest, *, timeout: float = 30.0) -> ThinkingReceipt:
    """Run the actual package; accept no caller-supplied receipt or skip flag.

    Send concise operational summaries, not private reasoning transcripts. The
    action/model still performs its own task reasoning using the fresh context.
    No network install occurs in the turn path; npm ci provisions the pinned tool.
    """
    if not isinstance(request, ThinkingRequest):
        raise SequentialThinkingError("typed-current-turn-request-required")
    if not 0 < timeout <= 60:
        raise SequentialThinkingError("invalid-tool-timeout")
    command = _command()
    args = _arguments(request)
    try:
        process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                   stderr=subprocess.DEVNULL, text=False,
                                   env={**os.environ, "DISABLE_THOUGHT_LOGGING": "true"})
    except OSError as exc:
        raise SequentialThinkingError("server-start-failed") from exc
    # Bound both a single frame and the aggregate stdout stream. A noisy or
    # compromised MCP child must not turn the reader/consumer queue into an
    # unbounded memory sink while rpc() ignores unrelated notifications.
    max_total_protocol_bytes = 4 * 1024 * 1024
    incoming: Queue = Queue(maxsize=8)
    deadline = monotonic() + timeout

    def publish_reader_error(reason: str) -> None:
        error = SequentialThinkingError(reason)
        try:
            incoming.put_nowait(error)
        except Full:
            try:
                incoming.get_nowait()
            except Empty:
                pass
            incoming.put_nowait(error)

    def consume() -> None:
        total_protocol_bytes = 0
        try:
            while True:
                line = process.stdout.readline(1024 * 1024 + 2)
                if not line:
                    break
                if len(line) > 1024 * 1024 + 1:
                    publish_reader_error("protocol-response-too-large")
                    return
                total_protocol_bytes += len(line)
                if total_protocol_bytes > max_total_protocol_bytes:
                    publish_reader_error("protocol-stream-too-large")
                    return
                try:
                    incoming.put(line, timeout=max(0, deadline - monotonic()))
                except Full:
                    publish_reader_error("protocol-response-queue-overflow")
                    return
        finally:
            try:
                incoming.put(None, timeout=max(0, deadline - monotonic()))
            except Full:
                pass

    reader = Thread(target=consume, daemon=True)
    reader.start()
    call_id = 0

    writers: list[Thread] = []

    def send(value: dict) -> None:
        # A stopped reader can fill its stdin pipe. Bound writes by the same
        # deadline as reads, then terminate the process before closing pipes.
        completed: Queue = Queue()
        def write() -> None:
            try:
                process.stdin.write((json.dumps(value) + "\n").encode("utf-8"))
                process.stdin.flush()
            except (OSError, ValueError) as exc:
                completed.put(exc)
            else:
                completed.put(None)
        writer = Thread(target=write, daemon=True)
        writers.append(writer)
        writer.start()
        try:
            error = completed.get(timeout=max(0, deadline - monotonic()))
        except Empty as exc:
            raise SequentialThinkingError("server-timeout") from exc
        if error is not None:
            raise SequentialThinkingError("server-write-failed") from error
        writer.join()

    def rpc(method: str, params: dict) -> Any:
        nonlocal call_id
        call_id += 1
        send({"jsonrpc": "2.0", "id": call_id, "method": method, "params": params})
        while True:
            remaining = deadline - monotonic()
            if remaining <= 0:
                raise SequentialThinkingError("server-timeout")
            try:
                line = incoming.get(timeout=remaining)
            except Empty as exc:
                raise SequentialThinkingError("server-timeout") from exc
            if line is None:
                raise SequentialThinkingError("server-closed-before-response")
            if isinstance(line, Exception):
                raise line
            try:
                response = json.loads(line)
            except ValueError:
                continue
            if not isinstance(response, dict) or response.get("id") != call_id:
                continue
            if "error" in response:
                raise SequentialThinkingError("server-rpc-error")
            return response.get("result")

    try:
        initialized = rpc("initialize", {"protocolVersion": "2024-11-05", "capabilities": {},
                           "clientInfo": {"name": "apex-session-gateway", "version": "1.0.0"}})
        if not isinstance(initialized, dict):
            raise SequentialThinkingError("invalid-initialize-response")
        server = initialized.get("serverInfo")
        if not isinstance(server, dict):
            raise SequentialThinkingError("invalid-initialize-server-info")
        if server.get("name") != SERVER_NAME or server.get("version") != SERVER_VERSION:
            raise SequentialThinkingError("unexpected-mcp-server")
        send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        available = rpc("tools/list", {})
        if not isinstance(available, dict):
            raise SequentialThinkingError("invalid-tools-list-response")
        tools = available.get("tools")
        if (not isinstance(tools, list)
                or any(not isinstance(tool, dict) for tool in tools)):
            raise SequentialThinkingError("invalid-tools-list-response")
        if not any(tool.get("name") == "sequentialthinking" for tool in tools):
            raise SequentialThinkingError("sequentialthinking-tool-missing")
        results = []
        for index, step in enumerate(args, 1):
            result = rpc("tools/call", {"name": "sequentialthinking", "arguments": step})
            if not isinstance(result, dict) or result.get("isError"):
                raise SequentialThinkingError("sequentialthinking-call-failed")
            try:
                content = result.get("content")
                if (not isinstance(content, list)
                        or any(not isinstance(item, dict) for item in content)):
                    raise ValueError("invalid content array")
                text_parts = []
                for item in content:
                    if item.get("type") == "text":
                        if not isinstance(item.get("text"), str):
                            raise ValueError("invalid text content")
                        text_parts.append(item["text"])
                accepted = json.loads("\n".join(text_parts))
                if (
                    type(accepted) is not dict
                    or type(accepted.get("thoughtNumber")) is not int
                    or type(accepted.get("thoughtHistoryLength")) is not int
                    or type(accepted.get("totalThoughts")) is not int
                    or type(accepted.get("nextThoughtNeeded")) is not bool
                    or accepted["thoughtNumber"] != index
                    or accepted["thoughtHistoryLength"] != index
                    or accepted["totalThoughts"] != len(args)
                    or accepted["nextThoughtNeeded"] is not step["nextThoughtNeeded"]
                ):
                    raise ValueError("unexpected sequence")
            except (TypeError, ValueError, KeyError, IndexError, AttributeError) as exc:
                raise SequentialThinkingError("invalid-tool-bookkeeping") from exc
            results.append(accepted)
        receipt = ThinkingReceipt(
            "sequentialthinking", server["name"], server["version"],
            "mcp-invocation:" + uuid4().hex, datetime.now(timezone.utc).isoformat(),
            _digest(asdict(request)), _digest(args), tuple(range(1, len(args) + 1)),
            json.dumps(results, sort_keys=True, separators=(",", ":")),
        )
        verify_receipt(request, receipt)
        return receipt
    finally:
        if process.poll() is None:
            process.terminate()
        try:
            process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=2)
        for writer in writers:
            writer.join(timeout=1)
        reader.join(timeout=1)
        try:
            process.stdin.close()
        except OSError:
            pass
        process.stdout.close()
