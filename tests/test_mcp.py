import io
import json
import unittest
from unittest.mock import Mock, call, patch

from avs.mcp import serve

META = {"io.modelcontextprotocol/protocolVersion": "2026-07-28",
        "io.modelcontextprotocol/clientCapabilities": {}}
SUBMIT = {"project": "demo", "action": "review", "request_id": "run_1"}
JOB = "a" * 32


def request(rpc_id, method, **params):
    return {"jsonrpc": "2.0", "id": rpc_id, "method": method, "params": params}


def tool(rpc_id, name, **args):
    return request(rpc_id, "tools/call", _meta=META, name=name, arguments=args)


class MCPTests(unittest.TestCase):
    def setUp(self):
        self.client = Mock()

    def exchange(self, *messages):
        lines = [msg if isinstance(msg, str) else json.dumps(msg) for msg in messages]
        output = io.StringIO()
        with patch("sys.stdin", io.StringIO("\n".join(lines))), patch("sys.stdout", output):
            serve(self.client)
        return [json.loads(line) for line in output.getvalue().splitlines()]

    def test_legacy_handshake_and_notifications(self):
        self.client.projects.return_value = ["demo"]
        init, listing, projects = self.exchange(
            request(1, "initialize", protocolVersion="2025-11-25", capabilities={},
                    clientInfo={"name": "test", "version": "1"}),
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            request(2, "tools/list"),
            request(3, "tools/call", name="avs_projects"),
        )
        self.assertEqual(init["result"]["protocolVersion"], "2025-11-25")
        tools = {t["name"]: t["inputSchema"] for t in listing["result"]["tools"]}
        self.assertEqual(set(tools), {"avs_projects", "avs_jobs", "avs_job", "avs_submit", "avs_cancel"})
        self.assertEqual(set(tools["avs_submit"]["required"]), set(SUBMIT))
        self.assertFalse(tools["avs_submit"]["additionalProperties"])
        self.assertEqual(json.loads(projects["result"]["content"][0]["text"]), ["demo"])

    def test_modern_discovery_and_per_request_version(self):
        discovery, missing, unknown, ok = self.exchange(
            request("d", "server/discover", _meta=META),
            request(1, "tools/list", _meta={"io.modelcontextprotocol/protocolVersion": "2026-07-28"}),
            request(2, "tools/list", _meta={**META, "io.modelcontextprotocol/protocolVersion": "future"}),
            request(3, "tools/list", _meta=META),
        )
        self.assertEqual(discovery["id"], "d")
        result = discovery["result"]
        self.assertIn("io.modelcontextprotocol/serverInfo", result["_meta"])
        self.assertIn("tools", result["capabilities"])
        self.assertIn("2026-07-28", result["supportedVersions"])
        self.assertEqual(missing["error"]["code"], -32602)
        self.assertEqual(unknown["error"]["code"], -32022)
        self.assertEqual(unknown["error"]["data"]["supported"], result["supportedVersions"])
        self.assertEqual(ok["result"]["resultType"], "complete")

    def test_modern_direct_calls_use_explicit_retry_id(self):
        self.client.submit.return_value = {"id": JOB}
        self.client.jobs.return_value = [{"id": JOB}]
        self.client.job.return_value = {"state": "queued"}
        self.client.cancel.return_value = {"state": "cancelled"}
        replies = self.exchange(
            tool(0, "avs_submit", **SUBMIT), tool(1, "avs_submit", **SUBMIT),
            tool(2, "avs_jobs"), tool(3, "avs_job", job_id=JOB), tool(4, "avs_cancel", job_id=JOB),
        )
        self.assertEqual([r["id"] for r in replies], list(range(5)))
        self.assertTrue(all("content" in r["result"] for r in replies))
        submit = call.submit("demo", "review", "run_1")
        self.assertEqual(self.client.mock_calls, [submit, submit, call.jobs(), call.job(JOB), call.cancel(JOB)])

    def test_invalid_calls_have_no_side_effects(self):
        notification = tool(0, "avs_submit", **SUBMIT)
        del notification["id"]
        bad = [dict(SUBMIT, project="../bad"), dict(SUBMIT, action="exec"),
               dict(SUBMIT, request_id=True), dict(SUBMIT, path="out.mp4"),
               dict(SUBMIT, request_id="x" * 65), {"project": "demo", "action": "build"}]
        replies = self.exchange(notification, tool(1, "avs_cancel", job_id="../bad"),
                                *(tool(i, "avs_submit", **args) for i, args in enumerate(bad, 2)))
        self.assertEqual(len(replies), len(bad) + 1)
        self.assertTrue(all(r["result"]["isError"] for r in replies))
        self.assertEqual(self.client.mock_calls, [])

    def test_duplicate_keys_cannot_submit_and_next_request_still_works(self):
        message = json.dumps(tool(1, "avs_submit", **SUBMIT))
        duplicate = message.replace('"project":', '"project":"other", "project":')
        self.client.jobs.return_value = []
        bad, ok = self.exchange(duplicate, tool(2, "avs_jobs"))
        self.assertEqual(bad["error"]["code"], -32700)
        self.assertEqual(ok["id"], 2)
        self.assertEqual(self.client.mock_calls, [call.jobs()])

    def test_bad_input_and_client_failures_do_not_break_stream(self):
        self.client.jobs.side_effect = [ValueError("private"), OSError("private"), []]
        replies = self.exchange("{", [], tool(True, "avs_jobs"), tool(1, "unknown"),
                                tool(2, "avs_jobs"), tool(3, "avs_jobs"), tool(4, "avs_jobs"))
        self.assertEqual([r["error"]["code"] for r in replies[:4]], [-32700, -32600, -32600, -32602])
        self.assertTrue(all(r["result"]["isError"] for r in replies[4:6]))
        self.assertNotIn("private", str(replies))
        self.assertEqual(replies[6]["result"]["content"][0]["text"], "[]")
