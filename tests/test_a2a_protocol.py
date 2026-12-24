"""A2A: the Agent Card, the JSON-RPC envelope and the checks of a message."""

import contextlib
import io
import json
import os
import socket
import unittest

from tests.harness import A2aCase

CARD = "/a2a/%s/.well-known/agent-card.json"
JSON = {"Content-Type": "application/json"}


class CardTest(A2aCase):
    def card(self, target="acp:mock", headers=None):
        status, _headers, body = self.http("GET", CARD % target, headers=headers)
        self.assertEqual(status, 200, body)
        return json.loads(body.decode("utf-8"))

    def test_the_card_needs_no_key_and_has_four_addresses(self):
        card = self.card()
        for end in ("", "/", "/.well-known/agent.json"):
            status, _headers, body = self.http("GET", "/a2a/acp:mock" + end)
            self.assertEqual((status, json.loads(body.decode())), (200, card), end)

    def test_it_has_the_required_fields_of_both_versions(self):
        card = self.card("cli:echo")
        url = "http://127.0.0.1:%d/a2a/cli:echo/" % self.port
        self.assertIn("cli:echo", card["name"])
        for key in ("description", "version"):
            self.assertTrue(card[key], key)
        for key in ("defaultInputModes", "defaultOutputModes"):
            self.assertEqual(card[key], ["text/plain"])
        self.assertEqual(
            card["capabilities"],
            {"streaming": False, "pushNotifications": False, "extendedAgentCard": False},
        )
        [skill] = card["skills"]
        for key in ("id", "name", "description", "tags"):
            self.assertTrue(skill[key], key)
        self.assertEqual(
            card["supportedInterfaces"],
            [
                {"url": url, "protocolBinding": "JSONRPC", "protocolVersion": version}
                for version in ("1.0", "0.3")
            ],
        )
        scheme = card["securitySchemes"]["bearer"]
        self.assertEqual(scheme["httpAuthSecurityScheme"]["scheme"], "Bearer")
        self.assertEqual((scheme["type"], scheme["scheme"]), ("http", "bearer"))
        self.assertEqual(
            card["securityRequirements"], [{"schemes": {"bearer": {"list": []}}}]
        )
        self.assertEqual(card["security"], [{"bearer": []}])
        self.assertEqual(card["url"], url)
        self.assertEqual(card["preferredTransport"], "JSONRPC")
        self.assertEqual(card["protocolVersion"], "0.3.0")

    def test_it_says_whether_the_agent_remembers(self):
        skills = [self.card(t)["skills"][0]["description"] for t in ("acp:ok", "cli:echo")]
        self.assertIn("contextId", skills[0])
        self.assertIn("without memory", skills[1])

    def test_it_can_be_cached(self):
        headers = self.http("GET", CARD % "acp:mock")[1]
        self.assertEqual(headers["Content-Type"], "application/json; charset=utf-8")
        self.assertEqual(headers["Cache-Control"], "private, max-age=60")
        self.assertRegex(headers["ETag"], r'^"[0-9a-f]{16,}"$')
        other = self.http("GET", CARD % "acp:ok")[1]
        self.assertNotEqual(headers["ETag"], other["ETag"])

    def test_the_url_is_the_one_the_client_used(self):
        for host in ("localhost:80", "box.example.ts.net", "[::1]:8977"):
            card = self.card(headers={"Host": host})
            url = "http://%s/a2a/acp:mock/" % host
            urls = [i["url"] for i in card["supportedInterfaces"]] + [card["url"]]
            self.assertEqual(urls, [url] * 3)
        for proto, scheme in (("https", "https"), ("http", "http"), ("ftp", "http")):
            headers = {"Host": "box.example.ts.net", "X-Forwarded-Proto": proto}
            url = self.card(headers=headers)["url"]
            self.assertEqual(url, scheme + "://box.example.ts.net/a2a/acp:mock/")

    def test_a_bad_host_is_not_repeated(self):
        for host in ("evil/x", "a b", "", "x@y", "h:123456", 'h"', "h:80:80"):
            url = self.card(headers={"Host": host})["url"]
            self.assertEqual(url, "http://127.0.0.1:%d/a2a/acp:mock/" % self.port, host)

    def test_unknown_addresses_are_404_with_and_without_a_key(self):
        for path in (
            "/a2a/acp:nope/",
            "/a2a/cli:nope",
            "/a2a/a2a:mock/",
            "/a2a/mock/",
            "/a2a/claude/",
            "/a2a/grokbot:desktop/",
            "/a2a/gemini:web/",
            "/a2a/doubao:desktop/",
            "/a2a/",
            "/a2a/acp:mock/x",
            "/a2a/acp:mock//",
            "/a2a/x/y",
            "/a2a/acp:/",
            "/.well-known/agent-card.json",
            "/.well-known/agent.json",
        ):
            for key in (None, self.mod.API_KEY):
                self.assertEqual(self.http("GET", path, key=key)[0], 404, path)

    def test_names_are_percent_encoded(self):
        path = os.path.join(self.dir, "acp-targets.json")
        with open(path) as fh:
            targets = json.load(fh)
        for name in ("my agent", "a/b", "模型"):
            targets.append(dict(targets[0], name=name))
        with open(path, "w") as fh:
            json.dump(targets, fh)
        for name, part in (
            ("mock", "acp%3Amock"),
            ("my agent", "acp:my%20agent"),
            ("a/b", "acp:a%2Fb"),
            ("模型", "acp:%E6%A8%A1%E5%9E%8B"),
        ):
            card = self.card(part)
            self.assertEqual(card["name"], "paihuo acp:" + name)
            self.assertTrue(card["url"].endswith("/%s/" % part.replace("%3A", ":")))
            self.assertEqual(self.fails(-32001, part, "GetTask", {"id": "x"}), "Task not found")

    def test_it_reveals_nothing_about_the_command(self):
        text = json.dumps([self.card(t) for t in ("acp:mock", "cli:json")])
        for secret in ("python", "mock_acp.py", "stub_cli", "json-field", "work", self.dir):
            self.assertNotIn(secret, text)

    def test_asking_for_it_writes_nothing(self):
        for name in ("acp-targets.json", "cli-targets.json"):
            os.unlink(os.path.join(self.dir, name))
        before = sorted(os.listdir(self.dir))
        for target in ("acp:mock", "cli:echo"):
            self.assertEqual(self.http("GET", CARD % target)[0], 404)
        self.assertEqual(sorted(os.listdir(self.dir)), before)


class EnvelopeTest(A2aCase):
    def code(self, raw, **options):
        """(error code, id) of the reply to a body."""
        reply = self.post("acp:ok", raw, **options)
        return reply["error"]["code"], reply["id"]

    def test_a_call_needs_the_key(self):
        call = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "ListTasks"})
        for path in ("/a2a/acp:ok/", "/a2a/acp:ok", "/a2a/acp:nope/"):
            for key in (None, "nope"):
                status, headers, _body = self.http("POST", path, call, key, JSON)
                self.assertEqual(status, 401, path)
                self.assertEqual(headers["WWW-Authenticate"], "Bearer")
        for path, status in (("/a2a/acp:ok", 200), ("/a2a/acp:nope/", 404)):
            found = self.http("POST", path, call, self.mod.API_KEY, JSON)[0]
            self.assertEqual(found, status, path)

    @staticmethod
    def in_chunks(body, size=65536):
        """http.client sends an iterator with Transfer-Encoding: chunked."""
        return (body[at : at + size] for at in range(0, len(body), size))

    def test_a_refusal_reaches_a_client_that_is_still_sending(self):
        body = b" " * 900000
        for _ in range(10):
            for path, key, status in (
                ("/a2a/acp:ok/", "nope", 401),
                ("/a2a/acp:nope/", self.mod.API_KEY, 404),
            ):
                for raw in (body, self.in_chunks(body)):
                    self.assertEqual(self.http("POST", path, raw, key, JSON)[0], status)

    def test_a_large_body_is_413(self):
        for size, status in ((1000000, 200), (1000001, 413), (3000000, 413)):
            for body in (b" " * size, self.in_chunks(b" " * size)):
                path, key = "/a2a/acp:ok/", self.mod.API_KEY
                found, _headers, reply = self.http("POST", path, body, key, JSON)
                self.assertEqual(found, status, size)
                code = -32700 if status == 200 else -32600
                self.assertEqual(json.loads(reply.decode())["error"]["code"], code)

    def test_a_body_may_come_in_chunks(self):
        text = "\u6d3e\u6d3b " * 1000
        params = {"message": self.message(text)}
        call = {"jsonrpc": "2.0", "id": 1, "method": "SendMessage", "params": params}
        body = json.dumps(call, ensure_ascii=False).encode("utf-8")
        for size in (len(body), 1000, 7):
            reply = self.post("acp:echo", self.in_chunks(body, size))
            self.assertEqual(self.text(reply["result"]["task"]), text.strip())

    def socket_reply(self, header, body, more=False):
        """What comes back for a body sent as it is; `more`: it seems to go on.

        An answer may come, and the connection end, before all of it is sent.
        """
        head = "POST /a2a/acp:ok/ HTTP/1.1\r\nAuthorization: Bearer %s\r\n%s\r\n"
        got = []
        with socket.create_connection(("127.0.0.1", self.port), timeout=10) as sock:
            with contextlib.suppress(OSError):
                sock.sendall((head % (self.mod.API_KEY, header)).encode() + body)
                if not more:
                    sock.shutdown(socket.SHUT_WR)
            with contextlib.suppress(ConnectionResetError):
                for piece in iter(lambda: sock.recv(65536), b""):
                    got.append(piece)
        return b"".join(got)

    def test_the_chunks_are_read_as_the_standard_says(self):
        call = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "ListTasks"}).encode()
        size = b"%X" % len(call)
        whole = size + b"\r\n" + call + b"\r\n"
        for header in ("chunked", " Chunked ", "gzip, chunked"):
            for body in (
                whole + b"0\r\n\r\n",
                b"000" + size.lower() + b' ;a="1"\r\n' + call + b"\r\n0;b\r\n\r\n",
                whole + b"0\r\nTrailer: x\r\nOther: y\r\n\r\n",
            ):
                # The end of the body has to be found without the end of the connection.
                raw = self.socket_reply("Transfer-Encoding:%s\r\n" % header, body, more=True)
                self.assertIn(b'"result"', raw, body)
        for body in (
            b"",
            whole,
            size + b"\r\n" + call,
            size + b"\r\n" + call[:9],
            whole[:-2] + b"0\r\n\r\n",
            whole[:-2] + b"xx0\r\n\r\n",
            b"-1\r\n" + whole + b"0\r\n\r\n",
            b"\r\n" + whole + b"0\r\n\r\n",
            b"0x" + whole + b"0\r\n\r\n",
            size + b"\n" + call + b"\n0\n\n",
            size + b";" + b"x" * 100000 + b"\r\n" + call + b"\r\n0\r\n\r\n",
        ):
            raw = self.socket_reply("Transfer-Encoding: chunked\r\n", body)
            self.assertIn(b"-32700", raw, body[:60])

    def test_trailer_fields_are_read_too(self):
        # What is left unread breaks the connection, and the answer may be lost.
        stream = io.BytesIO(b"2\r\n{}\r\n0\r\nTrailer: x\r\nOther: y\r\n\r\nrest")
        self.assertEqual(self.mod.read_chunks(stream), b"{}")
        self.assertEqual(stream.read(), b"rest")

    def test_not_all_of_a_huge_body_is_read(self):
        self.mod.A2A_DROP_MAX = 2000000
        chunk = b"7a120\r\n" + b" " * 500000 + b"\r\n"
        for header, body in (
            ("Content-Length: 5000000\r\n", b" " * 2000000),
            ("Transfer-Encoding: chunked\r\n", chunk * 3 + chunk[:7]),
            ("Transfer-Encoding: chunked\r\n", b"ffffffffffff\r\n"),
        ):
            raw = self.socket_reply(header, body, more=True)
            self.assertIn(b" 413 ", raw.partition(b"\r\n")[0])
        # Nor do endless trailer fields keep it busy.
        body = b"0\r\n" + (b"X: " + b"y" * 995 + b"\r\n") * 2000
        raw = self.socket_reply("Transfer-Encoding: chunked\r\n", body, more=True)
        self.assertIn(b"-32700", raw)

    def test_what_is_not_json_is_a_parse_error(self):
        for raw in (
            b"",
            b"{",
            b'{"jsonrpc": "2.0"} x',
            b'"\xff"',
            b'{"id": NaN}',
            b'{"id": -Infinity}',
            b"[" * 100000,
            b'{"a":' * 100000,
        ):
            self.assertEqual(self.code(raw), (-32700, None), raw[:30])
        self.assertEqual(self.ok("acp:ok", "ListTasks")["tasks"], [])

    def test_a_bad_length_is_a_parse_error(self):
        for length in ("", "Content-Length: x\r\n", "Content-Length: -5\r\n"):
            self.assertIn(b"-32700", self.socket_reply(length, b"", more=True), length)

    def test_what_is_not_a_call_is_an_invalid_request(self):
        good = {"jsonrpc": "2.0", "id": 7, "method": "ListTasks"}
        for call in ([], [good], "x", 5, None):
            self.assertEqual(self.code(json.dumps(call)), (-32600, None), call)
        for change in (
            {"jsonrpc": None},
            {"jsonrpc": "1.0"},
            {"jsonrpc": 2.0},
            {"method": None},
            {"method": 5},
        ):
            call = json.dumps(dict(good, **change))
            self.assertEqual(self.code(call), (-32600, 7), change)

    def test_a_good_id_comes_back_unchanged(self):
        for value in ("a", "", "\u6d3e\U0001f600", 0, -3, 1.5, None, 2 ** 60):
            call = {"jsonrpc": "2.0", "id": value, "method": "ListTasks"}
            found = self.post("acp:ok", json.dumps(call))["id"]
            self.assertEqual((found, type(found)), (value, type(value)))
        call = {"jsonrpc": "2.0", "method": "ListTasks"}
        self.assertIsNone(self.post("acp:ok", json.dumps(call))["id"])

    def test_a_bad_id_is_refused(self):
        for value in ("true", "[1]", '{"a": 1}', "1e999"):
            raw = '{"jsonrpc": "2.0", "id": %s, "method": "ListTasks"}' % value
            self.assertEqual(self.code(raw), (-32600, None), value)

    def test_a_split_character_does_not_stop_the_answer(self):
        raw = '{"jsonrpc": "2.0", "id": "a\\ud83d", "method": "no\\ud83d"}'
        reply = self.post("acp:ok", raw)
        self.assertEqual(reply["id"], "a\ufffd")
        self.assertEqual(reply["error"]["code"], -32601)

    def test_the_content_type_must_be_json(self):
        call = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "ListTasks"})
        for kind in (
            "application/json; charset=utf-8",
            "Application/JSON",
            "application/a2a+json",
        ):
            self.assertIn("result", self.post("acp:ok", call, {"Content-Type": kind}))
        self.assertIn("result", self.post("acp:ok", call.encode(), {}))
        for kind in ("text/plain", "application/x-www-form-urlencoded", "json"):
            found = self.code(call, headers={"Content-Type": kind})
            self.assertEqual(found, (-32005, None), kind)

    def test_versions(self):
        for version in ("", "0.3", "0.3.0", "1.0", "1.0.1", "1.1"):
            headers = dict(JSON, **{"A2A-Version": version})
            self.ok("acp:ok", "ListTasks", headers=headers)
        for version in ("99.0", "abc", "0.2", "0.30", "10.0", "2", "1.0, 0.3"):
            headers = dict(JSON, **{"A2A-Version": version})
            found = self.fails(-32009, "acp:ok", "ListTasks", headers=headers)
            self.assertIn("1.0", found)
        call = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "ListTasks"})
        for version, key in (("1.0", "result"), ("7.0", "error")):
            path = "/a2a/acp:ok/?A2A-Version=" + version
            body = self.http("POST", path, call, self.mod.API_KEY, JSON)[2]
            self.assertIn(key, json.loads(body.decode()))

    def test_what_paihuo_does_not_offer_has_its_own_errors(self):
        for code, names in (
            (-32004, ("SendStreamingMessage", "message/stream")),
            (-32004, ("SubscribeToTask", "tasks/resubscribe", "GetExtendedAgentCard")),
            (-32007, ("agent/getAuthenticatedExtendedCard",)),
            (-32003, ("CreateTaskPushNotificationConfig",)),
            (-32003, ("GetTaskPushNotificationConfig",)),
            (-32003, ("ListTaskPushNotificationConfigs",)),
            (-32003, ("DeleteTaskPushNotificationConfig",)),
            (-32003, ("tasks/pushNotificationConfig/set",)),
            (-32003, ("tasks/pushNotificationConfig/get",)),
            (-32003, ("tasks/pushNotificationConfig/list",)),
            (-32003, ("tasks/pushNotificationConfig/delete",)),
            (-32601, ("tasks/list", "sendMessage", "", "GetTask ")),
        ):
            for name in names:
                self.fails(code, "acp:ok", name)

    def test_errors_carry_details_a_program_can_read(self):
        [detail] = self.rpc("acp:ok", "GetTask", {"id": "x"})["error"]["data"]
        self.assertEqual(
            detail,
            {
                "@type": "type.googleapis.com/google.rpc.ErrorInfo",
                "reason": "TASK_NOT_FOUND",
                "domain": "a2a-protocol.org",
            },
        )
        [detail] = self.rpc("acp:ok", "GetTask")["error"]["data"]
        self.assertEqual(detail["@type"], "type.googleapis.com/google.rpc.BadRequest")
        self.assertEqual(
            detail["fieldViolations"],
            [{"field": "id", "description": "must be a non-empty JSON string"}],
        )

    def test_an_unexpected_error_is_an_answer_too(self):
        def boom():
            raise RuntimeError("private detail")

        self.mod.load_registry = boom
        found = self.fails(-32603, "acp:ok", "ListTasks")
        self.assertEqual(found, "Internal error")


class ParamsTest(A2aCase):
    def setUp(self):
        super().setUp()
        self.addCleanup(self.nothing_started)

    def nothing_started(self):
        self.assertEqual(self.mod.load_registry()["sessions"], {})

    def refused(self, code, params, method="SendMessage"):
        return self.fails(code, "acp:ok", method, params)

    def test_a_message_is_checked(self):
        for field, values in (
            ("messageId", (None, "", 5)),
            ("role", (None, "", "ROLE_AGENT", "agent", "ROLE_UNSPECIFIED", 1)),
            ("parts", (None, [], {}, "x", ["x"], [{}], [{"text": 5}], [{"text": " \n"}])),
            ("contextId", ("a b", "x" * 257, "\u6d3e", 5, "a\n")),
            ("taskId", (5, {})),
        ):
            for value in values:
                found = self.refused(-32602, {"message": self.message(**{field: value})})
                self.assertIn("message." + field, found, value)
        for params in ([], "x", {}, {"message": None}, {"message": []}):
            self.refused(-32602, params)

    def test_only_text_is_accepted(self):
        good = {"text": "x"}
        for part in (
            {"raw": "aGk=", "filename": "a.txt"},
            {"url": "https://example.com/a.png"},
            {"data": {"a": 1}},
            {"kind": "file", "file": {"uri": "https://example.com/a.png"}},
            {"kind": "data", "data": {}},
        ):
            for parts in ([part], [good, part], [part, good]):
                self.refused(-32005, {"message": self.message(parts=parts)})
        for part in ({"text": "x", "url": "https://example.com"}, {"kind": "text"}):
            self.refused(-32602, {"message": self.message(parts=[part])})

    def test_the_configuration_is_checked(self):
        for method, config in (
            ("SendMessage", {"returnImmediately": "yes"}),
            ("SendMessage", {"returnImmediately": 1}),
            ("SendMessage", {"historyLength": -1}),
            ("SendMessage", {"historyLength": "1"}),
            ("SendMessage", {"historyLength": True}),
            ("SendMessage", []),
            ("message/send", {"blocking": "no"}),
        ):
            params = {"message": self.message(), "configuration": config}
            self.refused(-32602, params, method)
        for method, key in (
            ("SendMessage", "taskPushNotificationConfig"),
            ("message/send", "pushNotificationConfig"),
        ):
            config = {key: {"url": "https://example.com"}}
            params = {"message": self.message(), "configuration": config}
            self.refused(-32003, params, method)

    def test_the_options_of_start_are_checked_the_same_way(self):
        for extra in (
            {"folder": "/nonexistent/folder"},
            {"folder": "relative"},
            {"folder": 5},
            {"run": " "},
            {"run": 5},
            {"report": []},
            [],
            "x",
        ):
            params = {"message": self.message(), "metadata": {"paihuo": extra}}
            found = self.refused(-32602, params)
            self.assertIn("metadata.paihuo", found, extra)
        self.refused(-32602, {"message": self.message(), "metadata": 5})

    def test_other_methods_check_their_parameters(self):
        for method in ("GetTask", "CancelTask", "tasks/get", "tasks/cancel"):
            for value in (None, "", 5):
                self.refused(-32602, {"id": value}, method)
        self.refused(-32602, {"id": "x", "historyLength": -1}, "GetTask")
        for params in (
            {"pageSize": 0},
            {"pageSize": 101},
            {"pageSize": "5"},
            {"pageToken": "nope"},
            {"pageToken": "2026-12-23T00:00:00.000Z/"},
            {"pageToken": "yesterday/acp-1"},
            {"status": "completed"},
            {"status": 5},
            {"contextId": 5},
            {"historyLength": -1},
            {"statusTimestampAfter": "yesterday"},
            {"statusTimestampAfter": 5},
            {"includeArtifacts": "yes"},
        ):
            self.refused(-32602, params, "ListTasks")


if __name__ == "__main__":
    unittest.main()
