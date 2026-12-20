"""Fixed-endpoint QuickStart reads. All mutation tools are rejected locally."""

import json
import time
from contextlib import contextmanager
from threading import BoundedSemaphore

import httpx

ENDPOINT = "https://my.quickstartapi.netsuite.com/mcp"
PROTOCOL = "2025-06-18"
READ_TOOLS = frozenset({"get_record_model", "list_records"})
MAX_RESPONSE = 2_000_000
_slot = BoundedSemaphore(1)


class ConnectorError(Exception):
    def __init__(self, message, status=502):
        super().__init__(message)
        self.status = status


def redact(value, token):
    if isinstance(value, str):
        return value.replace(token, "[REDACTED]")
    if isinstance(value, list):
        return [redact(v, token) for v in value]
    if isinstance(value, dict):
        return {str(k).replace(token, "[REDACTED]"): redact(v, token) for k, v in value.items()}
    return value


class MCPClient:
    def __init__(self, token, transport=None):
        self.token = token
        self.session = None
        self.sequence = 0
        self.tools = {}
        self.initialized = False
        self.client = httpx.Client(
            timeout=httpx.Timeout(45, connect=10),
            trust_env=False,
            follow_redirects=False,
            transport=transport,
            headers={
                "Authorization": "Bearer " + token,
                "Accept": "application/json, text/event-stream",
                "Content-Type": "application/json",
            },
        )

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        try:
            if self.session:
                self.client.delete(ENDPOINT, timeout=5)
        except httpx.HTTPError:
            pass
        finally:
            self.client.close()

    def _check_http(self, response):
        code = response.status_code
        if code in (401, 403):
            raise ConnectorError(
                "QuickStart denied access. Check token expiry, permissions and that MCP Server Enabled is selected.",
                code,
            )
        if code == 429:
            raise ConnectorError("QuickStart is rate-limiting requests. Wait and retry.", 429)
        if code >= 300:
            raise ConnectorError(
                f"QuickStart returned HTTP {code}. The account may still be provisioning or the MCP session may have expired."
            )

    def rpc(self, method, params=None, notification=False):
        self.sequence += 1
        request_id = self.sequence
        payload = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            payload["params"] = params
        if not notification:
            payload["id"] = request_id
        started = time.monotonic()
        try:
            with self.client.stream("POST", ENDPOINT, json=payload) as response:
                self._check_http(response)
                if method == "initialize":
                    self.session = response.headers.get("mcp-session-id")
                    if self.session:
                        if len(self.session) > 2048 or any(
                            ord(ch) < 33 or ord(ch) > 126 for ch in self.session
                        ):
                            raise ConnectorError(
                                "QuickStart returned an invalid session identifier."
                            )
                        self.client.headers["Mcp-Session-Id"] = self.session
                if notification:
                    if response.status_code not in (200, 202, 204):
                        raise ConnectorError("QuickStart did not accept MCP initialization.")
                    return None
                if "text/event-stream" in response.headers.get("content-type", ""):
                    data = []
                    count = 0
                    for line in response.iter_lines():
                        count += len(line.encode()) + 1
                        if count > MAX_RESPONSE or time.monotonic() - started > 60:
                            raise ConnectorError(
                                "QuickStart response exceeded the bounded preview limit."
                            )
                        if line.startswith("data:"):
                            data.append(line[5:].lstrip())
                        elif not line and data:
                            result = self._unpack("\n".join(data), request_id)
                            data = []
                            if result is not None:
                                return result
                    if data:
                        result = self._unpack("\n".join(data), request_id)
                        if result is not None:
                            return result
                else:
                    content = bytearray()
                    for chunk in response.iter_bytes():
                        content.extend(chunk)
                        if len(content) > MAX_RESPONSE or time.monotonic() - started > 60:
                            raise ConnectorError(
                                "QuickStart response exceeded the bounded preview limit."
                            )
                    result = self._unpack(content, request_id)
                    if result is not None:
                        return result
        except httpx.TimeoutException:
            raise ConnectorError(
                "QuickStart timed out. Account setup may still be in progress; retry when the dashboard is ready.",
                504,
            ) from None
        except httpx.HTTPError:
            raise ConnectorError(
                "Could not reach the QuickStart MCP endpoint. Check connectivity and retry."
            ) from None
        raise ConnectorError("QuickStart returned no matching MCP response.")

    def _unpack(self, content, request_id):
        try:
            message = json.loads(content)
        except (ValueError, UnicodeError):
            raise ConnectorError("QuickStart returned an invalid MCP response.") from None
        if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
            raise ConnectorError("QuickStart returned an invalid MCP envelope.")
        if message.get("id") != request_id:
            return None
        if message.get("error"):
            # Do not reflect remote error text: it may contain sensitive input.
            raise ConnectorError(
                "QuickStart rejected the read request. Check account permissions, record type and connection settings."
            )
        if not isinstance(message.get("result"), dict):
            raise ConnectorError("QuickStart returned an invalid result.")
        return message["result"]

    def initialize(self):
        result = self.rpc(
            "initialize",
            {
                "protocolVersion": PROTOCOL,
                "capabilities": {},
                "clientInfo": {"name": "Cash Recovery Copilot", "version": "0.2.0"},
            },
        )
        protocol = result.get("protocolVersion")
        if protocol not in ("2025-03-26", "2025-06-18", "2025-11-25"):
            raise ConnectorError("QuickStart negotiated an unsupported MCP protocol version.")
        self.client.headers["MCP-Protocol-Version"] = protocol
        self.rpc("notifications/initialized", notification=True)
        self.initialized = True
        cursor = None
        seen = set()
        for _ in range(10):
            catalog = self.rpc("tools/list", {"cursor": cursor} if cursor else {})
            tools = catalog.get("tools")
            if not isinstance(tools, list):
                raise ConnectorError("QuickStart returned an invalid tool catalogue.")
            for tool in tools:
                if (
                    isinstance(tool, dict)
                    and isinstance(tool.get("name"), str)
                    and tool["name"] in READ_TOOLS
                ):
                    self.tools[tool["name"]] = tool
            cursor = catalog.get("nextCursor")
            if not cursor:
                break
            if not isinstance(cursor, str) or cursor in seen:
                raise ConnectorError("QuickStart returned an invalid catalogue cursor.")
            seen.add(cursor)
        else:
            raise ConnectorError("QuickStart tool catalogue exceeded the discovery limit.")
        if "get_record_model" not in self.tools:
            raise ConnectorError(
                "The required read-only get_record_model tool is not available to this account."
            )
        server = result.get("serverInfo", {})
        name = server.get("name") if isinstance(server, dict) else None
        return {
            "server_name": name[:120] if isinstance(name, str) else "QuickStart",
            "protocol": protocol,
            "read_tools": sorted(self.tools),
        }

    def call(self, name, arguments):
        if name not in READ_TOOLS:
            raise ConnectorError(
                "This connector permits record-model discovery and record-list reads only.", 403
            )
        if not self.initialized or name not in self.tools:
            raise ConnectorError(
                "The requested read tool is not available. Test the connection again."
            )
        result = self.rpc("tools/call", {"name": name, "arguments": arguments})
        if result.get("isError"):
            raise ConnectorError(
                "QuickStart could not complete the read. Inspect the discovered record schema and account permissions."
            )
        if "structuredContent" in result:
            return redact(result["structuredContent"], self.token)
        output = []
        content = result.get("content", [])
        if not isinstance(content, list):
            raise ConnectorError("QuickStart returned invalid record content.")
        for item in content:
            if isinstance(item, dict) and item.get("type") == "text":
                text = item.get("text", "")
                try:
                    output.append(json.loads(text))
                except (ValueError, TypeError):
                    output.append(text)
        return redact(output[0] if len(output) == 1 else output, self.token)


@contextmanager
def connection(token):
    if not token or not isinstance(token, str):
        raise ConnectorError("QuickStart token is not configured.", 400)
    if not _slot.acquire(timeout=10):
        raise ConnectorError("Another QuickStart read is in progress. Retry shortly.", 429)
    try:
        with MCPClient(token) as client:
            yield client
    finally:
        _slot.release()


def list_all(client, record_type, max_records=10000):
    offset = 0
    seen = set()
    records = []
    while True:
        page = client.call(
            "list_records", {"recordType": record_type, "limit": 50, "offset": offset}
        )
        if not isinstance(page, dict) or not isinstance(page.get("records"), list):
            raise ConnectorError("QuickStart returned an invalid record page.")
        records.extend(page["records"])
        if len(records) > max_records:
            raise ConnectorError(
                "QuickStart read exceeded 10,000 records. Narrow the account scope."
            )
        next_offset = page.get("nextOffset")
        if next_offset is None:
            if page.get("totalCount", len(records)) > len(records):
                raise ConnectorError(
                    "QuickStart returned an incomplete page without a continuation offset."
                )
            break
        if not isinstance(next_offset, int) or next_offset <= offset or next_offset in seen:
            raise ConnectorError("QuickStart returned an invalid pagination offset.")
        seen.add(next_offset)
        offset = next_offset
    return records
