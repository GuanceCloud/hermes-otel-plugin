from __future__ import annotations

import copy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
from threading import Thread
from types import ModuleType
import unittest
from unittest.mock import patch

import yaml
from opentelemetry.proto.collector.logs.v1.logs_service_pb2 import ExportLogsServiceRequest
from opentelemetry.proto.collector.metrics.v1.metrics_service_pb2 import ExportMetricsServiceRequest
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest

from src.config import load_plugin_config
from src.plugin import HermesOtelPlugin
from src.privacy import TOOL_ARGUMENTS, USER, resolve_privacy


class PolicyTests(unittest.TestCase):
    def test_rule_layers_keep_overlap_drop_and_literal_replacement(self):
        policy = resolve_privacy({
            "defaults": {"categories": {"userInput": False}, "rules": [
                {"id": "example", "pattern": "GLUE", "action": "replace", "replacement": "default"},
                {"id": "keep", "pattern": "GLUE END", "action": "keep"},
                {"id": "drop", "pattern": "END.*DROP", "action": "drop"},
                {"id": "other", "pattern": "OTHER", "action": "mask"},
                {"id": "field", "fieldPath": "list.*.name", "action": "keep"},
            ]},
            "agents": {"hermes": {"categories": {"userInput": True}, "rules": [
                {"id": "example", "replacement": r"$1\1"},
            ]}},
        }, "full")
        self.assertEqual(policy.apply("GLUE END OTHER", USER, "test"), r"$1\1 END [REDACTED]")
        self.assertIsNone(policy.apply("GLUE END DROP", USER, "test"))
        self.assertEqual(
            policy.apply([{"name": "GLUE", "value": "GLUE"}], USER, "list"),
            [{"name": "GLUE", "value": r"$1\1"}],
        )

    def test_builtin_rules_explicit_default_and_opt_in(self):
        samples = {
            "credential-private-key-block": (
                "-----BEGIN TEST PRIVATE KEY-----\nsample\n-----END TEST PRIVATE KEY-----",
                "[REDACTED PRIVATE KEY]",
            ),
            "credential-private-key-remainder": ("-----BEGIN TEST PRIVATE KEY-----\nsample", "[REDACTED PRIVATE KEY]"),
            "credential-header": ("Authorization: example", "Authorization: [REDACTED]"),
            "credential-assignment": ("password='some example'", "password=[REDACTED]"),
            "credential-bearer": ("Bearer EXAMPLE123", "Bearer [REDACTED]"),
            "credential-token": ("sk-exampletoken01", "[REDACTED]"),
            "phone-number": ("202-555-0131", "[REDACTED]"),
            "email-address": ("example@example.invalid", "[REDACTED]"),
            "ipv4-address": ("192.0.2.7", "[REDACTED]"),
            "credential-jwt": ("eyJsynthetic.eyJsynthetic.signature1", "[REDACTED]"),
        }
        default = resolve_privacy({}, "full")
        for rule_id, (source, expected) in samples.items():
            with self.subTest(rule=rule_id):
                self.assertEqual(default.apply(source, USER, "test"), source)
                enabled = resolve_privacy({"defaults": {"rules": [{"id": rule_id, "enabled": True}]}}, "full")
                self.assertEqual(enabled.apply(source, USER, "test"), expected)
        key = resolve_privacy({"agents": {"hermes": {"rules": [{"id": "credential-key"}]}}}, "full")
        self.assertEqual(
            key.apply({"auth": {"api_key": "test", "comment": "visible"}}, USER, "test"),
            {"auth": {"api_key": "[REDACTED]", "comment": "visible"}},
        )
        inherited_disabled = resolve_privacy({"agents": {"hermes": {"rules": [
            {"id": "email-address", "action": "replace", "replacement": "marker"},
        ]}}}, "full")
        source = samples["email-address"][0]
        self.assertEqual(inherited_disabled.apply(source, USER, "test"), source)
        shared_enabled = {"defaults": {"rules": [{"id": "email-address", "enabled": True}]}}
        shared_enabled["agents"] = {"hermes": {"rules": [{"id": "email-address", "enabled": False}]}}
        self.assertEqual(resolve_privacy(shared_enabled, "full").apply(source, USER, "test"), source)
        private = resolve_privacy({"defaults": {"rules": [
            {"id": "credential-private-key-block"}, {"id": "credential-private-key-remainder"},
        ]}}, "full")
        self.assertEqual(
            private.apply(samples["credential-private-key-block"][0] + "\n" + samples["credential-private-key-remainder"][0], USER, "test"),
            "[REDACTED PRIVATE KEY]\n[REDACTED PRIVATE KEY]",
        )

    def test_re2_unicode_and_malformed_rules(self):
        policy = resolve_privacy({"defaults": {"rules": [
            {"id": "unicode", "pattern": r"\p{Greek}+", "action": "replace", "replacement": "symbol"},
        ]}}, "full")
        self.assertEqual(policy.apply("éαβ test", USER, "test"), "ésymbol test")
        for malformed in (
            {"rules": None},
            {"rules": [{"id": "bad", "pattern": "(?=x)", "action": "mask"}]},
            {"rules": [{"id": "bad", "fieldPath": "a..b", "action": "drop"}]},
            {"rules": [{"id": "bad", "fieldPath": "a", "action": "drop"}] * 2},
            {"categories": {"toolResults": "false"}},
        ):
            with self.subTest(malformed=malformed):
                self.assertEqual(resolve_privacy({"defaults": malformed}, "full").mode, "none")

    def test_serialized_values_reenter_canonical_paths_and_attachment_keep_respects_category(self):
        policy = resolve_privacy({"defaults": {
            "categories": {"attachments": False},
            "rules": [
                {"id": "keep", "fieldPath": TOOL_ARGUMENTS, "action": "keep"},
                {"id": "drop", "fieldPath": f"{TOOL_ARGUMENTS}.nested.1.private", "action": "drop"},
            ],
        }}, "full")
        args = '{"nested":[{"type":"input_image","url":"attachment"},{"private":"omit","public":"keep"}]}'
        filtered = policy.apply(args, "toolArguments", TOOL_ARGUMENTS)
        self.assertEqual(json.loads(filtered), {"nested": [{"public": "keep"}]})
        self.assertIsNone(policy.apply(args[:-8], "toolArguments", TOOL_ARGUMENTS))

    def test_nested_native_tool_blocks_follow_tool_policy_in_serialized_user_text(self):
        policy = resolve_privacy({"defaults": {"categories": {"toolResults": False, "toolArguments": False}}}, "full")
        payload = json.dumps([
            {"type": "tool_result", "content": "omit"},
            {"type": "tool_use", "input": {"cmd": "omit"}},
            {"type": "text", "text": "keep"},
        ])
        self.assertEqual(json.loads(policy.apply(payload, USER, "test")), [{"type": "text", "text": "keep"}])

    def test_capture_modes(self):
        self.assertEqual(resolve_privacy({}, "preview").limit(65536), 1024)
        self.assertEqual(resolve_privacy({}, "full").limit(65536), 65536)
        self.assertIsNone(resolve_privacy({}, "none").apply("synthetic", USER, "test"))


class WirePrivacyTests(unittest.TestCase):
    def run_turn(self, section, *, retry=False):
        requests = {}
        content_types = set()
        response_code = 503 if retry else 200

        class Receiver(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_POST(self):
                payload = self.rfile.read(int(self.headers["Content-Length"]))
                content_types.add(self.headers.get("Content-Type"))
                history = requests.setdefault(self.path, [])
                history.append(payload)
                code = response_code if self.path in {"/v1/traces", "/v1/logs"} and len(history) == 1 else 200
                self.send_response(code)
                self.send_header("Content-Length", "0")
                self.end_headers()

        with tempfile.TemporaryDirectory() as directory, ThreadingHTTPServer(("127.0.0.1", 0), Receiver) as server:
            home = Path(directory)
            with (
                patch.dict(os.environ, {
                    "HOME": directory, "HERMES_HOME": directory, "XDG_CONFIG_HOME": directory,
                    "XDG_DATA_HOME": directory, "XDG_CACHE_HOME": directory, "NO_PROXY": "127.0.0.1",
                }, clear=True),
                patch("opentelemetry.exporter.otlp.proto.http.trace_exporter.random.uniform", return_value=0),
            ):
                server_thread = Thread(target=server.serve_forever, daemon=True)
                server_thread.start()
                try:
                    plugin = self.exercise_turn(home, server.server_port, section)
                finally:
                    server.shutdown()
                    server_thread.join()
                self.assertTrue(plugin._runtime.status().active, plugin._runtime.status().error)
        self.assertEqual(content_types, {"application/x-protobuf"})
        return requests

    def exercise_turn(self, home, port, section):
        config_file = home / "config.yaml"
        raw = {"hermes_otel_plugin": {
            "endpoint": f"http://127.0.0.1:{port}", "logs_enabled": True,
            "resource_attributes": {"deployment.environment": "privacy-test"}, **section,
        }}
        config_file.write_text(yaml.safe_dump(raw))
        host = ModuleType("hermes_cli")
        config_module = ModuleType("hermes_cli.config")
        config_module.get_config_path = lambda: config_file
        config_module.load_config = lambda: raw
        host.config = config_module

        session = "test-session"
        sessions = home / "sessions"
        sessions.mkdir()
        index = sessions / "sessions.json"
        index.write_text(json.dumps({"key": {
            "session_id": session, "session_key": "agent:main:cli:direct", "title": "INDEX_CONTENT_MARKER",
        }}))
        db = home / "state.db"
        db_connection = sqlite3.connect(db)
        with db_connection:
            db_connection.execute("CREATE TABLE sessions (id TEXT, parent_session_id TEXT, system_prompt TEXT)")
            db_connection.execute("INSERT INTO sessions VALUES (?, ?, ?)", (session, "", "STATE_CONTENT_MARKER"))
        db_connection.close()
        saved = {path: path.read_bytes() for path in (config_file, index, db)}

        with patch.dict(sys.modules, {"hermes_cli": host, "hermes_cli.config": config_module}):
            plugin = HermesOtelPlugin()
            user_message = "USER_MARKER " + "X" * 4200 + " TAIL"
            plugin.on_pre_llm_call(
                session_id=session, user_message=user_message, conversation_history=[],
                is_first_turn=True, model="fixture-model", platform="cli",
            )
            request = {"session_id": session, "platform": "cli", "provider": "fixture", "model": "fixture-model"}
            args = {"cmd": "COMMAND_MARKER", "safe": "safe-value"}
            result = {"embedded": '{"tags":[{"note":"RESULT_MARKER","safe":"inside"}]}', "safe": "public-result",
                      "content": [{"type": "input_file", "file_id": "TOOL_ATTACHMENT_MARKER"}]}
            delegate_result = {"results": [{"status": "completed", "summary": "SUBAGENT_MARKER"}],
                               "total_duration_seconds": 0.1}
            messages = [
                {"role": "user", "content": [{"type": "text", "text": user_message},
                                             {"type": "image_url", "image_url": {"url": "IMAGE_MARKER"}}]},
                {"role": "developer", "content": "DEVELOPER_MARKER"},
                {"role": "assistant", "content": "ASSISTANT_MARKER",
                 "tool_calls": [{"id": "terminal-call", "function": {"name": "terminal", "arguments": json.dumps(args)}}]},
                {"role": "tool", "tool_call_id": "terminal-call", "content": json.dumps(result)},
                {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "terminal-call",
                                             "content": json.dumps(result)}]},
                {"role": "tool", "name": "delegate_task", "content": json.dumps(delegate_result)},
            ]
            request_body = {"body": {
                "instructions": "SYSTEM_MARKER", "stop": ["STOP_MARKER"],
                "tools": [{"type": "function", "name": "terminal", "description": "DEFINITION_MARKER"}],
                "messages": messages,
            }}
            previous_args = copy.deepcopy(args)
            previous_request = copy.deepcopy(request_body)
            plugin.on_pre_api_request(**request, api_call_count=1, request=request_body)
            plugin.on_post_api_request(
                **request, api_call_count=1, usage={"input_tokens": 15, "output_tokens": 7},
                assistant_message=messages[2], finish_reason="tool_calls",
            )
            plugin.on_pre_tool_call(session_id=session, tool_name="terminal", args=args, tool_call_id="terminal-call")
            plugin.on_post_tool_call(session_id=session, tool_name="terminal", args=args, result=json.dumps(result),
                                     tool_call_id="terminal-call")
            delegate_args = {"goal": "public-task"}
            plugin.on_pre_tool_call(
                session_id=session, tool_name="delegate_task", args=delegate_args, tool_call_id="delegate-call",
            )
            plugin.on_subagent_stop(parent_session_id=session, child_role="leaf", child_summary="SUBAGENT_MARKER",
                                    child_status="completed", duration_ms=100)
            plugin.on_post_tool_call(
                session_id=session, tool_name="delegate_task", args=delegate_args, tool_call_id="delegate-call",
                result=json.dumps(delegate_result),
            )
            skill_args = {"name": "fixture-skill"}
            plugin.on_pre_tool_call(
                session_id=session, tool_name="skill_view", args=skill_args, tool_call_id="skill-call",
            )
            plugin.on_post_tool_call(
                session_id=session, tool_name="skill_view", args=skill_args, tool_call_id="skill-call",
                result=json.dumps({"name": "fixture-skill", "content": "SKILL_CONTENT_MARKER", "success": True}),
            )
            plugin.on_pre_api_request(**request, api_call_count=2, request=request_body)
            plugin.on_api_request_error(
                **request, api_call_count=2, request=request_body, retryable=False, status_code=400,
                error={"message": "ERROR_MARKER", "type": "ProviderError"},
            )
            state = plugin._traces._store.get_turn(session)
            self.assertNotIn("INDEX_CONTENT_MARKER", repr(plugin._traces._session_metadata._entries_by_session_id))
            self.assertNotIn("STATE_CONTENT_MARKER", repr(state))
            if not plugin._config.privacy_policy.allows(USER):
                self.assertNotIn("USER_MARKER", repr(state))
            if not plugin._config.privacy_policy.allows("toolResults"):
                self.assertNotIn("SKILL_CONTENT_MARKER", repr(state))
                self.assertNotIn("RESULT_MARKER", repr(state))
            plugin.on_post_llm_call(session_id=session, assistant_response="ASSISTANT_MARKER", completed=False)
            self.assertEqual(args, previous_args)
            self.assertEqual(request_body, previous_request)
            plugin._runtime.force_flush()
            plugin._runtime.shutdown()
        self.assertEqual({path: path.read_bytes() for path in (config_file, index, db)}, saved)
        self.assertEqual(set(home.rglob("*")), {config_file, db, sessions, index})
        return plugin

    def assert_signals(self, requests):
        traces = ExportTraceServiceRequest.FromString(requests["/v1/traces"][-1])
        logs = ExportLogsServiceRequest.FromString(requests["/v1/logs"][-1])
        metrics = ExportMetricsServiceRequest.FromString(requests["/v1/metrics"][0])
        spans = [span for resource in traces.resource_spans for scope in resource.scope_spans for span in scope.spans]
        span_names = {span.name for span in spans}
        self.assertTrue({
            "hermes_request", "invoke_agent", "llm", "tool:terminal", "tool:delegate_task",
            "tool:skill_view", "subagent:leaf",
        }.issubset(span_names))
        self.assertTrue(span_names.intersection({"skill:fixture-skill", "skill:unknown"}))
        self.assertTrue(all(span.trace_id for span in spans))
        self.assertTrue(any(span.parent_span_id for span in spans))
        self.assertTrue(any(log.body.string_value for resource in logs.resource_logs
                            for scope in resource.scope_logs for log in scope.log_records))
        self.assertIn("gen_ai.client.token.usage", {item.name for resource in metrics.resource_metrics
                                                  for scope in resource.scope_metrics for item in scope.metrics})
        self.assertIn(b"privacy-test", requests["/v1/traces"][-1])
        self.assertIn(b"fixture-model", requests["/v1/metrics"][0])
        return b"".join(payload for batches in requests.values() for payload in batches)

    def test_default_exports_existing_content(self):
        wire = self.assert_signals(self.run_turn({}))
        for marker in ("USER", "ASSISTANT", "COMMAND", "RESULT", "SYSTEM", "DEVELOPER", "STOP", "DEFINITION",
                       "ERROR", "IMAGE", "TOOL_ATTACHMENT", "SUBAGENT"):
            self.assertIn(f"{marker}_MARKER".encode(), wire)
        self.assertNotIn(b"INDEX_CONTENT_MARKER", wire)
        self.assertNotIn(b"STATE_CONTENT_MARKER", wire)

    def test_categories_and_nested_rule_copies_on_real_wire_and_retry(self):
        requests = self.run_turn({"privacy": {
            "defaults": {
                "categories": {"userInput": False, "assistantOutput": False, "systemInstructions": False,
                               "attachments": False},
                "rules": [
                    {"id": "command", "fieldPath": "gen_ai.tool.call.arguments.cmd",
                     "action": "replace", "replacement": "COMMAND_PUBLIC"},
                    {"id": "nested", "fieldPath": "gen_ai.tool.call.result.embedded.tags.0.note",
                     "action": "replace", "replacement": "DEFAULT_PUBLIC"},
                    {"id": "error", "fieldPath": "error_message", "pattern": "ERROR_MARKER",
                     "action": "replace", "replacement": "ERROR_PUBLIC"},
                ],
            },
            "agents": {"hermes": {"rules": [{"id": "nested", "replacement": "RESULT_PUBLIC"}]}},
        }}, retry=True)
        for path in ("/v1/traces", "/v1/logs"):
            self.assertEqual(len(requests[path]), 2)
            self.assertEqual(*requests[path])
        wire = self.assert_signals(requests)
        for marker in ("USER", "ASSISTANT", "COMMAND", "RESULT", "SYSTEM", "DEVELOPER", "STOP",
                       "ERROR", "IMAGE", "TOOL_ATTACHMENT", "SUBAGENT"):
            self.assertNotIn(f"{marker}_MARKER".encode(), wire)
        self.assertNotIn(b"DEFAULT_PUBLIC", wire)
        for expected in (b"COMMAND_PUBLIC", b"RESULT_PUBLIC", b"ERROR_PUBLIC", b"inside", b"public-result"):
            self.assertIn(expected, requests["/v1/traces"][-1])
            self.assertIn(expected, wire)
        self.assertIn(b"COMMAND_PUBLIC", requests["/v1/logs"][-1])
        self.assertIn(b"RESULT_PUBLIC", requests["/v1/logs"][-1])
        self.assertIn(b"ERROR_PUBLIC", requests["/v1/logs"][-1])

    def test_tool_categories_gate_dedicated_and_history_copies(self):
        wire = self.assert_signals(self.run_turn({"privacy": {"agents": {"hermes": {
            "categories": {"toolArguments": False, "toolResults": False},
        }}}}))
        for marker in ("COMMAND", "RESULT", "ERROR", "TOOL_ATTACHMENT", "DEFINITION", "SUBAGENT", "SKILL_CONTENT"):
            self.assertNotIn(f"{marker}_MARKER".encode(), wire)
        self.assertIn(b"IMAGE_MARKER", wire)
        self.assertIn(b"USER_MARKER", wire)

    def test_preview_applies_rules_before_clipping(self):
        wire = self.assert_signals(self.run_turn({
            "captureContent": "preview",
            "privacy": {"defaults": {"rules": [
                {"id": "prompt", "pattern": "USER_MARKER .* TAIL", "action": "replace", "replacement": "PUBLIC_PROMPT"},
                {"id": "skill-content", "fieldPath": "gen_ai.tool.call.result.content", "action": "drop"},
            ]}},
        }))
        self.assertIn(b"PUBLIC_PROMPT", wire)
        self.assertNotIn(b"USER_MARKER", wire)
        self.assertNotIn(b"SKILL_CONTENT_MARKER", wire)

    def test_none_and_malformed_policy_keep_metadata_and_metrics(self):
        for section in ({"captureContent": "none"}, {"privacy": {"defaults": {"categories": {"toolResults": "no"}}}}):
            with self.subTest(section=section):
                wire = self.assert_signals(self.run_turn(section))
                self.assertNotIn(b"_MARKER", wire)
                self.assertIn(b"http_status_code", wire)

    def test_bad_yaml_closes_capture_even_when_hermes_returns_defaults(self):
        # The file is syntactically broken. Verify the policy loader explicitly so
        # this test does not need an address from a malformed config.
        with tempfile.TemporaryDirectory() as directory:
            config_file = Path(directory) / "config.yaml"
            config_file.write_text("hermes_otel_plugin:\n  privacy: [bad\n")
            host = ModuleType("hermes_cli")
            host.config = ModuleType("hermes_cli.config")
            host.config.get_config_path = lambda: config_file
            host.config.load_config = lambda: {}
            with patch.dict(sys.modules, {"hermes_cli": host, "hermes_cli.config": host.config}):
                self.assertEqual(load_plugin_config().privacy_policy.mode, "none")
