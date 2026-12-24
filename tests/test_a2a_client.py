"""a2a: targets: the config, the Agent Card, the requests and the answers."""

import contextlib
import getpass
import io
import json
import os
import shutil
import socket
import ssl
import subprocess
import tempfile
import time
import unittest
from unittest import mock

from tests.harness import http_json
from tests.stub_a2a import CARD_PATH, OLD_CARD_PATH, Fault, Raw, RemoteCase
from tests.stub_a2a import a_message, a_task

UUID = r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}"
TOKEN = "tok-3f9a51c07be2"


class ConfigTest(RemoteCase):
    def names(self, *entries):
        self.targets(*entries)
        return [item["name"] for item in self.mod.load_a2a_targets()]

    def test_the_target_is_listed_and_counted(self):
        self.targets({"name": "far", "url": "http://127.0.0.1:9/"})
        rows = [r for r in self.rows("/targets")[1]["targets"] if r["agent"] == "a2a"]
        row = {"id": "a2a:far", "label": "far", "agent": "a2a", "agentKey": "a2a"}
        self.assertEqual(rows, [dict(row, folder=None, tier="standard")])
        health = http_json(self.port, "GET", "/health")[1]
        self.assertEqual(health["targets"]["a2a"], 1)

    def test_health_creates_no_file(self):
        path = os.path.join(self.dir, "a2a-targets.json")
        self.assertEqual(http_json(self.port, "GET", "/health")[1]["targets"]["a2a"], 0)
        self.assertFalse(os.path.exists(path))
        self.assertEqual(self.mod.load_a2a_targets(), [])
        self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)

    def test_a_broken_file_has_no_targets(self):
        path = os.path.join(self.dir, "a2a-targets.json")
        for text in ("{", '{"name": "x"}', "[" * 100000):
            with open(path, "w") as fh:
                fh.write(text)
            self.assertEqual(self.mod.load_a2a_targets(), [], text[:20])

    def test_an_entry_with_a_bad_value_is_skipped(self):
        good = {"name": "good", "url": "http://127.0.0.1:9900/"}
        bad = [
            "text",
            {"url": good["url"]},
            {"name": " ", "url": good["url"]},
            {"name": "no-url"},
        ]
        for url in (
            7,
            "",
            "127.0.0.1:9900",
            "ftp://host/",
            "http:///path",
            "http://user:pw@host/",
            "http://host/#part",
            "http://host/a b",
            "http://host\n/",
            "http://h\u00f6st/",
            "http://host:port/",
            "http://host:99999/",
            "http://[::1/",
        ):
            bad.append({"name": "bad", "url": url})
        for fields in (
            {"timeout": 0},
            {"timeout": "5"},
            {"token_env": ""},
            {"token_env": 5},
            {"token_file": ["x"]},
            {"token_env": "A", "token_file": "b"},
            {"allow_http": "yes"},
        ):
            bad.append(dict(good, name="bad", **fields))
        self.assertEqual(self.names(*(bad + [good])), ["good"])

    def test_usable_addresses(self):
        for url in (
            "https://box.example.ts.net",
            "http://[::1]:99/a?b=c",
            "HTTP://X/a.json",
        ):
            self.assertEqual(self.names({"name": " x ", "url": url}), ["x"], url)

    def test_a_token_in_the_config_is_refused_without_showing_it(self):
        self.targets({"name": "far", "url": "http://127.0.0.1:9/", "token": TOKEN})
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertEqual(self.mod.load_a2a_targets(), [])
            self.mod.load_a2a_targets()
        self.assertEqual(err.getvalue().count("token_file"), 1)
        self.assertIn("'far'", err.getvalue())
        self.assertNotIn(TOKEN, err.getvalue())

    def test_an_unknown_target(self):
        status, payload = self.call("POST", "/start", {"target": "a2a:x", "text": "x"})
        self.assertEqual((status, payload), (400, {"error": "unknown a2a target"}))

    def test_paihuo_does_not_offer_its_a2a_targets_to_others(self):
        self.agent()
        for path in ("/a2a/a2a:far/", "/a2a/a2a:far" + CARD_PATH):
            self.assertEqual(http_json(self.port, "GET", path)[0], 404, path)

    def test_which_hosts_are_this_machine(self):
        for host in ("localhost", "127.0.0.1", "127.8.9.1", "::1"):
            self.assertTrue(self.mod.is_loopback(host), host)
        for host in (
            "127.0.0.1.example.com",
            "100.64.0.1",
            "10.0.0.1",
            "0.0.0.0",
            "box",
        ):
            self.assertFalse(self.mod.is_loopback(host), host)


class RequestTest(RemoteCase):
    def test_the_first_message_in_1_0(self):
        stub = self.agent()
        sid = self.start("a2a:far", text='Summarize \U0001f600 "it".')
        self.assertRegex(sid, "^a2a-" + UUID + "$")
        self.assertEqual(self.ends(sid), ("waiting_for_input", "done", "RESULT: done"))
        [card, send] = stub.requests
        self.assertEqual(card[:2], ("GET", CARD_PATH))
        self.assertEqual(send[:2], ("POST", "/rpc"))
        for _method, _path, headers, _body in stub.requests:
            self.assertEqual(headers["A2A-Version"], "1.0")
            self.assertEqual(headers["User-Agent"], "paihuo/" + self.mod.VERSION)
            self.assertNotIn("Authorization", headers)
        self.assertEqual(send[2]["Content-Type"], "application/json")
        call = json.loads(send[3].decode("utf-8"))
        message = call["params"]["message"]
        self.assertRegex(message.pop("messageId"), "^" + UUID + "$")
        self.assertRegex(message.pop("contextId"), "^" + UUID + "$")
        self.assertTrue(call.pop("id"))
        parts = [{"text": 'Summarize \U0001f600 "it".'}]
        self.assertEqual(
            call,
            {
                "jsonrpc": "2.0",
                "method": "SendMessage",
                "params": {
                    "message": {"role": "ROLE_USER", "parts": parts},
                    "configuration": {"returnImmediately": True, "historyLength": 10},
                },
            },
        )

    def test_the_first_message_in_0_3(self):
        stub = self.agent("0.3")
        stub.script("tasks/get", a_task("completed", "RESULT: old", old=True))
        sid = self.dispatch(stub, a_task("working", old=True))
        self.assertEqual(self.ends(sid), ("waiting_for_input", "old", "RESULT: old"))
        versions = [headers["A2A-Version"] for _m, _p, headers, _b in stub.requests]
        self.assertEqual(versions, ["1.0", "0.3", "0.3"])
        [params] = stub.calls("message/send")
        message = params["message"]
        self.assertTrue(message.pop("messageId") and message.pop("contextId"))
        parts = [{"kind": "text", "text": "hello"}]
        self.assertEqual(message, {"kind": "message", "role": "user", "parts": parts})
        config = {"blocking": False, "historyLength": 10}
        self.assertEqual(params["configuration"], config)
        self.assertEqual(
            stub.calls("tasks/get"), [{"id": "task-1", "historyLength": 10}]
        )

    def test_the_tenant_goes_into_every_request(self):
        stub = self.agent()
        stub.cards[CARD_PATH]["supportedInterfaces"][0]["tenant"] = "team-7"
        stub.script("GetTask", a_task("completed", "x"))
        self.wait(self.dispatch(stub, a_task("working")))
        for method in ("SendMessage", "GetTask"):
            self.assertEqual([p["tenant"] for p in stub.calls(method)], ["team-7"])

    def test_the_report_suffix(self):
        stub = self.agent()
        self.wait(self.start("a2a:far", text="do it", report=True))
        [part] = stub.calls("SendMessage")[0]["message"]["parts"]
        self.assertEqual(part["text"], "do it\n\n" + self.mod.REPORT_SUFFIX)

    def test_nothing_about_this_machine_goes_out(self):
        stub = self.agent()
        stub.script("GetTask", a_task("working"), a_task("completed", "x"))
        stub.script("CancelTask", a_task("canceled"))
        folder = os.path.join(self.dir, "secret-folder")
        body = {"target": "a2a:far", "text": "hello", "run": "secret-run"}
        body.update(folder=folder, model="secret-model", effort="secret-effort")
        payload = self.call("POST", "/start", body)[1]
        self.assertEqual(payload["ignored"], ["folder", "model", "effort"])
        sid = payload["sid"]
        self.wait(sid)
        stub.script("GetTask", a_task("working"))
        stub.script("SendMessage", a_task("working"))
        self.call("POST", "/send", {"sid": sid, "text": "more"})
        self.until(lambda: len(stub.calls("GetTask")) > 2)
        self.call("POST", "/stop", {"sid": sid})
        self.assertEqual(len(stub.calls("CancelTask")), 1)
        sent = "\n".join(
            "%s %s\n%s\n%s" % (method, path, headers, body.decode("utf-8"))
            for method, path, headers, body in stub.requests
        )
        self.assertIn("hello", sent)
        for private in (sid, sid[4:], self.mod.API_KEY, "Bearer", "secret-", self.dir):
            self.assertNotIn(private, sent)
        for private in (socket.gethostname(), getpass.getuser()):
            self.assertNotIn(private, sent)

    def test_a_context_that_the_agent_refuses(self):
        stub = self.agent()
        sid = self.dispatch(
            stub, Fault(-32602, "unknown context"), a_task("completed", "x")
        )
        self.assertEqual(self.ends(sid), ("waiting_for_input", None, "x"))
        first, second = [params["message"] for params in stub.calls("SendMessage")]
        self.assertIn("contextId", first)
        self.assertNotIn("contextId", second)
        self.assertNotEqual(first["messageId"], second["messageId"])
        self.call("POST", "/send", {"sid": sid, "text": "more"})
        self.wait(sid)
        message = stub.calls("SendMessage")[2]["message"]
        self.assertEqual(message["contextId"], "ctx-of-agent")

    def test_a_message_that_the_agent_refuses(self):
        stub = self.agent()
        sid = self.dispatch(stub, Fault(-32602, "too\nlong"))
        self.assertEqual(self.ends(sid)[:2], ("failed", "FAIL too long (-32602)"))
        self.assertEqual(len(stub.calls("SendMessage")), 2)
        self.call("POST", "/send", {"sid": sid, "text": "more"})
        self.wait(sid)
        self.assertEqual(len(stub.calls("SendMessage")), 3)


class CardTest(RemoteCase):
    def test_the_old_address_of_the_card(self):
        stub = self.agent("0.3")
        stub.cards = {OLD_CARD_PATH: stub.cards[CARD_PATH]}
        self.assertEqual(self.wait(self.start("a2a:far")), "waiting_for_input")
        paths = [path for method, path, _h, _b in stub.requests if method == "GET"]
        self.assertEqual(paths, [CARD_PATH, OLD_CARD_PATH])

    def test_an_address_with_a_path_or_of_the_card_itself(self):
        stub = self.agent()
        card = stub.cards[CARD_PATH]
        for url, path in (
            ("/agents/x/", "/agents/x" + CARD_PATH),
            ("/agents/x", "/agents/x" + CARD_PATH),
            ("/agents/x?v=1", "/agents/x" + CARD_PATH + "?v=1"),
            ("/cards/x.json", "/cards/x.json"),
        ):
            stub.cards = {path: card}
            self.targets({"name": "far", "url": stub.origin + url})
            self.assertEqual(self.wait(self.start("a2a:far")), "waiting_for_input", url)

    def interface(self, stub, card):
        """(path, A2A-Version) of the message, if the agent has this card."""
        stub.cards[CARD_PATH] = card
        del stub.requests[:]
        self.wait(self.start("a2a:far"))
        _method, path, headers, _body = stub.requests[1]
        return path, headers["A2A-Version"]

    def test_the_best_interface_is_used(self):
        stub = self.agent()
        done = a_task("completed", "x", old=True)
        stub.script("message/send", done)

        def offer(path, version, binding="JSONRPC"):
            return {"url": path, "protocolBinding": binding, "protocolVersion": version}

        grpc, rest = offer("/g", "1.0", "GRPC"), offer("/h", "1.0", "HTTP+JSON")
        for offers, expected in (
            ([grpc, offer("/a", "0.3"), offer("/b", "1.0")], ("/b", "1.0")),
            ([offer("/a", "1.1"), offer("/b", "1.0")], ("/b", "1.0")),
            ([offer("/a", "0.3"), offer("/b", "1.2.5"), rest], ("/b", "1.2")),
            ([offer("/a", "2.0"), offer("/b", "0.3.0"), "junk", {}], ("/b", "0.3")),
            ([offer("/a", "1.0"), offer("/b", "1.0")], ("/a", "1.0")),
            ([offer("/a", None)], ("/a", "1.0")),
        ):
            stub.old = expected[1] == "0.3"
            card = {"supportedInterfaces": offers}
            self.assertEqual(self.interface(stub, card), expected, offers)

    def test_a_card_of_0_3_can_name_other_transports(self):
        stub = self.agent("0.3")
        card = {"url": "/a", "preferredTransport": "JSONRPC"}
        self.assertEqual(self.interface(stub, card), ("/a", "0.3"))
        more = [
            {"url": "/r", "transport": "HTTP+JSON"},
            {"url": "/b", "transport": "JSONRPC"},
        ]
        card = {"url": "/a", "preferredTransport": "GRPC", "additionalInterfaces": more}
        self.assertEqual(self.interface(stub, card), ("/b", "0.3"))

    def test_requests_stay_at_the_configured_address(self):
        stub = self.agent(token_env="PAIHUO_TEST_TOKEN")
        os.environ["PAIHUO_TEST_TOKEN"] = TOKEN
        self.addCleanup(os.environ.pop, "PAIHUO_TEST_TOKEN")
        for url in (
            "https://evil.example/rpc/a?x=1",
            "http://localhost:1/rpc/a?x=1",
            "//10.1.2.3/rpc/a?x=1",
            "rpc/a?x=1",
        ):
            offer = {"url": url, "protocolBinding": "JSONRPC", "protocolVersion": "1.0"}
            path = "/rpc/a?x=1" if "//" in url else "/.well-known/rpc/a?x=1"
            card = {"supportedInterfaces": [offer]}
            self.assertEqual(self.interface(stub, card), (path, "1.0"), url)

    def test_a_card_that_cannot_be_used(self):
        stub = self.agent()
        offers = [{"url": "/", "protocolBinding": "GRPC", "protocolVersion": "1.0"}]
        offers.append(dict(offers[0], protocolBinding="HTTP+JSON"))
        none = "no JSON-RPC interface of version 1 or 0.3 (offered: %s)"
        too_long = "invalid Agent Card: the %s is too long"
        endless = dict(offers[0], protocolBinding="JSONRPC")
        endless["protocolVersion"] = "1." + "0" * 4000
        for card, reason in (
            (["x"], "invalid Agent Card: not a JSON object"),
            (Raw(200, b"<html>"), "invalid Agent Card: not a JSON object"),
            (Raw(200, b"[" * 100000), "invalid Agent Card: not a JSON object"),
            ({"supportedInterfaces": offers}, none % "GRPC 1.0, HTTP+JSON 1.0"),
            ({"supportedInterfaces": []}, none % "none"),
            ({"supportedInterfaces": "x"}, none % "none"),
            ({"detail": "x"}, none % "none"),
            ({"url": "http://[x/"}, "invalid Agent Card: bad url"),
            ({"url": "/a b"}, "invalid Agent Card: bad url"),
            # What the registry keeps of a card has to be short.
            ({"url": "/" + "a" * 4000}, too_long % "path"),
            ({"url": "/", "tenant": "a" * 4001}, too_long % "tenant"),
            ({"supportedInterfaces": [endless]}, too_long % "version"),
            (Raw(200, b" " * 1000001), "the answer is larger than 1000000 bytes"),
            (Raw(500, b"{}"), "HTTP 500"),
            (Raw(401, b"{}"), "auth rejected (HTTP 401)"),
            (Raw(404, b"{}"), "no Agent Card under %s (HTTP 404)" % stub.url),
        ):
            stub.cards[CARD_PATH] = card
            self.assertEqual(self.refused(), reason)
        self.assertEqual(self.rows()[1]["sessions"], [])
        self.assertEqual(self.mod.REMOTE_LIVE, {})
        self.assertEqual(stub.calls(), [])

    def test_a_redirect_is_not_followed(self):
        other = self.agent()
        stub = self.agent()
        away = Raw(302, b"", Location=other.url)
        reason = "redirect to another address is not followed (HTTP 302)"
        card = stub.cards[CARD_PATH]
        stub.cards[CARD_PATH] = away
        self.assertEqual(self.refused(), reason)
        stub.cards[CARD_PATH] = card
        self.assertEqual(self.ends(self.dispatch(stub, away))[1], "FAIL " + reason)
        stub.script("GetTask", away)
        sid = self.dispatch(stub, a_task("working"))
        self.assertEqual(self.ends(sid)[1], "FAIL " + reason)
        self.assertEqual(other.requests, [])

    def test_nobody_answers(self):
        stub = self.agent()
        self.mod.REMOTE_DISCOVER_SEC = 0.3
        stub.cards[CARD_PATH] = Raw()
        self.assertRegex(self.refused(), "^no answer: ")
        with socket.socket() as silent:
            silent.bind(("127.0.0.1", 0))
            silent.listen(5)
            url = "http://127.0.0.1:%d/" % silent.getsockname()[1]
            self.targets({"name": "far", "url": url})
            self.assertEqual(self.refused(), "no answer: timed out")
        self.assertEqual(self.refused(), "cannot connect: Connection refused")
        self.targets({"name": "far", "url": stub.url.replace("http:", "https:")})
        self.mod.REMOTE_DISCOVER_SEC = 5
        self.assertRegex(self.refused(), r"^cannot connect: .*SSL")


class TokenTest(RemoteCase):
    def token(self, value, name="PAIHUO_TEST_TOKEN"):
        os.environ[name] = value
        self.addCleanup(os.environ.pop, name, None)

    def file(self, text, name="far.token"):
        with open(os.path.join(self.dir, name), "w") as fh:
            fh.write(text)

    def seen(self, stub):
        return {headers["Authorization"] for _m, _p, headers, _b in stub.requests}

    def test_the_token_comes_from_the_environment_or_a_file(self):
        self.token(" %s\n" % TOKEN)
        self.file(TOKEN + "\nsecond line\n")
        absolute = os.path.join(self.dir, "far.token")
        for config in (
            {"token_env": "PAIHUO_TEST_TOKEN"},
            {"token_file": "far.token"},
            {"token_file": absolute},
        ):
            stub = self.agent(**config)
            self.assertEqual(self.wait(self.start("a2a:far")), "waiting_for_input")
            self.assertEqual(self.seen(stub), {"Bearer " + TOKEN}, config)

    def test_the_token_file_can_be_in_the_home_folder(self):
        stub = self.agent(token_file="~/far.token")
        self.file(TOKEN)
        self.addCleanup(os.environ.__setitem__, "HOME", os.environ["HOME"])
        os.environ["HOME"] = self.dir
        self.wait(self.start("a2a:far"))
        self.assertEqual(self.seen(stub), {"Bearer " + TOKEN})

    def test_without_the_token_nothing_is_sent(self):
        self.token("")
        self.token("two words", "PAIHUO_TEST_BAD_TOKEN")
        self.token("pr\u00fcfe", "PAIHUO_TEST_ODD_TOKEN")
        self.file("\nsecond line", "empty.token")
        unset = "the environment variable named in token_env is not set"
        bad = "the token has characters that cannot be sent"
        for config, reason in (
            ({"token_env": "PAIHUO_TEST_TOKEN"}, unset),
            ({"token_env": "PAIHUO_TEST_NO_TOKEN"}, unset),
            ({"token_env": "PAIHUO_TEST_BAD_TOKEN"}, bad),
            ({"token_env": "PAIHUO_TEST_ODD_TOKEN"}, bad),
            ({"token_file": "empty.token"}, "token_file is empty"),
            (
                {"token_file": "x"},
                "token_file cannot be read: No such file or directory",
            ),
            ({"token_file": "a\0b"}, "token_file cannot be read: embedded null byte"),
        ):
            stub = self.agent(**config)
            self.assertEqual(self.refused(), reason)
            self.assertEqual(stub.requests, [])

    def test_a_token_needs_https_unless_the_host_is_this_machine(self):
        self.token(TOKEN)
        self.mod.is_loopback = lambda _host: False
        stub = self.agent(token_env="PAIHUO_TEST_TOKEN")
        self.assertIn("plain http", self.refused())
        self.assertEqual(stub.requests, [])
        stub = self.agent(token_env="PAIHUO_TEST_TOKEN", allow_http=True)
        self.wait(self.start("a2a:far"))
        self.assertEqual(self.seen(stub), {"Bearer " + TOKEN})
        self.agent()  # Without a token there is nothing to protect.
        self.assertEqual(self.wait(self.start("a2a:far")), "waiting_for_input")

    def test_paihuos_own_key_goes_to_no_other_machine(self):
        self.token(self.mod.API_KEY)
        sources = ({"token_env": "PAIHUO_TEST_TOKEN"}, {"token_file": "api-key.txt"})
        for config in sources:
            stub = self.agent(**config)
            self.wait(self.start("a2a:far"))
            self.assertEqual(self.seen(stub), {"Bearer " + self.mod.API_KEY})
        self.mod.is_loopback = lambda _host: False
        os.link(os.path.join(self.dir, "api-key.txt"), os.path.join(self.dir, "copy"))
        for config in sources + ({"token_file": "copy"},):
            stub = self.agent(allow_http=True, **config)
            self.assertIn("key of this paihuo", self.refused())
            self.assertEqual(stub.requests, [])
        # The file counts even if paihuo runs with the key it had before.
        self.file("new-key", "api-key.txt")
        self.agent(allow_http=True, token_file="api-key.txt")
        self.assertIn("key of this paihuo", self.refused())

    def test_the_token_appears_nowhere(self):
        self.token(TOKEN)
        stub = self.agent(token_env="PAIHUO_TEST_TOKEN")
        echo = "your header was Bearer %s" % TOKEN
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            for answer in (
                Fault(-32603, echo),
                a_task("failed", note=echo),
                a_task("completed", "%s\nRESULT: %s" % (echo, echo)),
                a_message([{"data": {"seen": echo}}]),
                a_message([{"text": "it is "}, {"text": TOKEN[:4]}, {"text": TOKEN[4:]}]),
                Raw(500, echo.encode("utf-8")),
            ):
                self.ends(self.dispatch(stub, answer))
            stub.cards[CARD_PATH] = {
                "supportedInterfaces": [{"url": "/", "protocolBinding": echo}]
            }
            self.assertNotIn(TOKEN, self.refused())
        self.assertNotIn(TOKEN, err.getvalue())
        self.assertNotIn(TOKEN, json.dumps(self.rows()))
        for folder, _dirs, names in os.walk(self.dir):
            for name in names:
                with open(os.path.join(folder, name), "rb") as fh:
                    self.assertNotIn(TOKEN.encode("utf-8"), fh.read(), name)


    def test_what_paihuo_starts_does_not_get_the_tokens(self):
        """A local agent may print its environment, and that ends up in the log."""
        self.token(TOKEN)
        self.token(TOKEN + "-too", "PAIHUO_TEST_OTHER")
        self.token("plain", "PAIHUO_TEST_PLAIN")
        self.agent(token_env="PAIHUO_TEST_TOKEN")
        with open(self.mod.A2A_TARGETS_PATH) as fh:
            good = json.load(fh)
        self.targets("junk", {"token_env": "PAIHUO_TEST_OTHER"}, *good)
        printed = os.path.join(self.dir, "island-env")
        # Only what is ours: a failing test must not show the whole environment.
        mine = "env | grep ^PAIHUO_TEST_"
        self.fake_island(
            "import os\nos.system(%r)\n" % ("%s > '%s'" % (mine, printed))
            + "print(json.dumps({'sessions': []}))\n"
        )
        shell = {"name": "env", "cmd": "/bin/sh", "permission": "work"}
        for path, args in (
            ("acp-targets.json", ["-c", mine + " >&2; exit 3"]),
            ("cli-targets.json", ["-c", mine, "{prompt}"]),
        ):
            with open(os.path.join(self.dir, path), "w") as fh:
                json.dump([dict(shell, args=args, extract="last-line")], fh)
        body = {"target": "acp:env", "text": "x"}
        self.assertEqual(self.call("POST", "/start", body)[0], 502)
        self.wait(self.start("cli:env"))
        self.rows()
        seen = []
        for path in [printed] + sorted(os.listdir(self.mod.LOGS_DIR)):
            with open(os.path.join(self.mod.LOGS_DIR, path)) as fh:
                seen += fh.read().split()
        self.assertEqual(seen, ["PAIHUO_TEST_PLAIN=plain"] * 3)
        # The target itself still has it.
        self.assertEqual(self.wait(self.start("a2a:far")), "waiting_for_input")

    def test_grok_bot_does_not_get_the_tokens(self):
        self.token(TOKEN)
        self.token("plain", "PAIHUO_TEST_PLAIN")
        self.agent(token_env="PAIHUO_TEST_TOKEN")
        bridge = self.mod.grokbot_desktop
        with mock.patch.object(bridge.subprocess, "Popen") as started:
            bridge._start_app()
        given = started.call_args[1]["env"]
        mine = [name for name in given if name.startswith("PAIHUO_TEST_")]
        self.assertEqual(mine, ["PAIHUO_TEST_PLAIN"])

    def test_doubao_does_not_get_the_tokens(self):
        self.token(TOKEN)
        self.token("plain", "PAIHUO_TEST_PLAIN")
        self.agent(token_env="PAIHUO_TEST_TOKEN")
        bridge = self.mod.doubao_desktop
        with mock.patch.object(bridge.subprocess, "Popen") as started:
            bridge._start_app(profile_dir=os.path.join(self.dir, "doubao-profile"))
        given = started.call_args[1]["env"]
        mine = [name for name in given if name.startswith("PAIHUO_TEST_")]
        self.assertEqual(mine, ["PAIHUO_TEST_PLAIN"])

    def test_a_broken_config_does_not_give_the_tokens_away(self):
        self.token(TOKEN)
        self.agent(token_env="PAIHUO_TEST_TOKEN")
        self.assertNotIn("PAIHUO_TEST_TOKEN", list(self.mod.child_env()))
        for broken in ("[{,]", "[]"):
            with open(self.mod.A2A_TARGETS_PATH, "w") as fh:
                fh.write(broken)
            self.assertNotIn("PAIHUO_TEST_TOKEN", list(self.mod.child_env()), broken)

    def test_a_token_that_json_writes_in_another_way(self):
        self.token('a"b\\c-0123')
        stub = self.agent(token_env="PAIHUO_TEST_TOKEN")
        answer = a_message([{"data": os.environ["PAIHUO_TEST_TOKEN"]}])
        self.assertEqual(self.ends(self.dispatch(stub, answer))[2], '"[token]"')

    def test_a_short_token_does_no_harm_to_the_protocol(self):
        """Every request id has a 4 in it, and so may the ids of the agent."""
        self.token("4")
        stub = self.agent(token_env="PAIHUO_TEST_TOKEN")
        ids = {"id": "task-4", "contextId": "context-4"}
        done = a_task("completed", "RESULT: ok 4", **ids)
        stub.script("GetTask", a_task("working", **ids), done)
        sid = self.dispatch(stub, a_task("working", **ids))
        for _ in range(2):
            found = ("waiting_for_input", "ok [token]", "RESULT: ok [token]")
            self.assertEqual(self.ends(sid), found)
            self.call("POST", "/send", {"sid": sid, "text": "more"})
        self.wait(sid)
        self.assertEqual({p["id"] for p in stub.calls("GetTask")}, {"task-4"})
        contexts = [p["message"]["contextId"] for p in stub.calls("SendMessage")]
        self.assertEqual(contexts[1:], ["context-4"] * 2)


OPENSSL_CONFIG = """
[req]
distinguished_name = name
x509_extensions = extensions
prompt = no
[name]
CN = localhost
[extensions]
subjectAltName = DNS:localhost
basicConstraints = critical, CA:TRUE
"""


@unittest.skipUnless(shutil.which("openssl"), "needs openssl to make a certificate")
class TlsTest(RemoteCase):
    """The certificate is for localhost, new in each run, and nobody trusts it."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        folder = tempfile.mkdtemp(prefix="paihuo-tls-")
        cls.addClassCleanup(shutil.rmtree, folder)
        config, key, cert = (os.path.join(folder, n) for n in ("config", "key", "cert"))
        with open(config, "w", encoding="utf-8") as fh:
            fh.write(OPENSSL_CONFIG)
        command = ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes"]
        command += ["-days", "2", "-config", config, "-keyout", key, "-out", cert]
        subprocess.run(command, check=True, capture_output=True, timeout=60)
        cls.KEY, cls.CERT = key, cert

    def https_agent(self, host):
        os.environ["PAIHUO_TEST_TOKEN"] = TOKEN
        self.addCleanup(os.environ.pop, "PAIHUO_TEST_TOKEN")
        stub = self.agent()
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls.load_cert_chain(self.CERT, self.KEY)
        stub.httpd.socket = tls.wrap_socket(stub.httpd.socket, server_side=True)
        url = stub.url.replace("http://127.0.0.1", "https://" + host)
        self.targets({"name": "far", "url": url, "token_env": "PAIHUO_TEST_TOKEN"})
        return stub

    def trusted(self):
        """As if a known authority had signed the certificate."""
        real = ssl.create_default_context
        return mock.patch.object(
            ssl, "create_default_context", lambda: real(cafile=self.CERT)
        )

    def test_a_certificate_that_nobody_knows(self):
        stub = self.https_agent("localhost")
        reason = r"^cannot connect: .*CERTIFICATE_VERIFY_FAILED"
        self.assertRegex(self.refused(), reason)
        self.assertEqual(stub.requests, [])

    def test_a_certificate_for_another_name(self):
        stub = self.https_agent("127.0.0.1")
        reason = r"^cannot connect: .*CERTIFICATE_VERIFY_FAILED.*not valid for"
        with self.trusted():
            self.assertRegex(self.refused(), reason)
        self.assertEqual(stub.requests, [])

    def test_a_valid_certificate(self):
        stub = self.https_agent("localhost")
        with self.trusted():
            self.assertEqual(self.wait(self.start("a2a:far")), "waiting_for_input")
        sent = [headers["Authorization"] for _m, _p, headers, _b in stub.requests]
        self.assertEqual(sent, ["Bearer " + TOKEN] * 2)


class AnswerTest(RemoteCase):
    def answers(self, *replies, version="1.0"):
        """What becomes of a turn that gets these replies."""
        stub = self.agent(version)
        stub.script("CancelTask", Fault(-32002, "no"))
        return self.ends(self.dispatch(stub, *replies))

    def test_a_message_instead_of_a_task(self):
        for version, old in (("1.0", False), ("0.3", True)):
            answer = a_message("Hi.\nRESULT: greeted", old)
            found = self.answers(answer, version=version)
            self.assertEqual(
                found, ("waiting_for_input", "greeted", "Hi.\nRESULT: greeted")
            )
        found = self.answers(a_message("Hi."))
        self.assertEqual(found, ("waiting_for_input", None, "Hi."))

    def test_the_states_that_end_a_turn(self):
        gone = "canceled by the remote agent"
        for state, note, result in (
            ("completed", "RESULT: ok", "ok"),
            ("completed", "RESULT: FAIL no", "FAIL no"),
            ("completed", "fine", None),
            ("failed", "disk\n full", "FAIL disk full"),
            ("failed", "FAIL disk full", "FAIL disk full"),
            ("failed", "so\nRESULT: FAIL disk full", "FAIL disk full"),
            ("failed", None, "FAIL the remote agent gave no reason"),
            ("rejected", "not my job", "FAIL rejected: not my job"),
            ("rejected", None, "FAIL rejected"),
            ("auth-required", "log in at x", "FAIL auth required: log in at x"),
            ("canceled", None, "FAIL " + gone),
            ("canceled", "bye", "FAIL %s: bye" % gone),
        ):
            activity = "waiting_for_input" if state == "completed" else "failed"
            for version, old in (("1.0", False), ("0.3", True)):
                answer = a_task(state, note=note, old=old)
                found = self.answers(answer, version=version)
                self.assertEqual(found[:2], (activity, result), (state, note, version))
                if note:
                    self.assertTrue(found[2].startswith(note), found)

    def test_a_long_reason_is_cut(self):
        activity, result, text = self.answers(a_task("failed", note="x" * 1000))
        self.assertEqual((activity, result), ("failed", "FAIL " + "x" * 295))
        self.assertEqual(text, "x" * 1000)

    def test_the_last_line_is_the_reason_if_there_is_no_other(self):
        output = "line 1\nout of memory\n\n"
        found = self.answers(a_task("failed", output))
        self.assertEqual(found[:2], ("failed", "FAIL out of memory"))
        found = self.answers(a_task("rejected", output))
        self.assertEqual(found[:2], ("failed", "FAIL rejected"))

    def test_what_the_agent_said_before_it_failed_is_not_the_reason(self):
        said = "Everything looks good so far"
        found = self.answers(a_task("failed", history=[a_message(said)]))
        no_reason = "FAIL the remote agent gave no reason"
        self.assertEqual(found, ("failed", no_reason, said))

    def test_the_reason_is_the_first_paragraph(self):
        found = self.answers(a_task("failed", note="FAIL: no\nspace\n\nLog:\n..."))
        self.assertEqual(found[:2], ("failed", "FAIL no space"))

    def test_the_format_of_the_answer_may_be_the_other_one(self):
        found = self.answers(a_task("completed", "RESULT: x", old=True))
        self.assertEqual(found[:2], ("waiting_for_input", "x"))
        found = self.answers(a_task("completed", "RESULT: x"), version="0.3")
        self.assertEqual(found[:2], ("waiting_for_input", "x"))

    def test_an_agent_that_asks_for_a_login_is_told_to_give_up(self):
        stub = self.agent()
        self.wait(self.dispatch(stub, a_task("auth-required", note="log in")))
        self.assertEqual(stub.calls("CancelTask"), [{"id": "task-1"}])

    def text(self, answer):
        return self.answers(answer)[2]

    def test_where_the_text_comes_from(self):
        user = {"role": "ROLE_USER", "parts": [{"text": "hello"}]}
        history = [a_message("old"), user, a_message("one"), a_message("two")]
        done = "completed"
        for answer, text in (
            (a_task(done, "a", [{"text": "b"}, {"text": "c"}]), "a\n\nb\nc"),
            (a_task(done, "a", "b", note="n", history=history), "a\n\nb\n\nn"),
            (a_task(done, note="n", history=history), "n"),
            (a_task(done, history=history), "two"),
            (a_task(done, history=history[:2]), ""),
            (a_task("failed", "half", note="why"), "why\n\nhalf"),
            (a_task("input-required", "draft", note="Which?"), "Which?\n\ndraft"),
            (
                a_task(done, history="x", artifacts=[5, {"parts": 5}, {"parts": [5]}]),
                "",
            ),
        ):
            self.assertEqual(self.text(answer), text)

    def test_the_closing_message_counts_too(self):
        """Its RESULT: line is the last word, next to a file for example."""
        pdf = [{"raw": "eA==", "filename": "a.pdf"}]
        shown = "[file a.pdf, not downloaded]"
        for output, note, result, text in (
            (pdf, "Done.\nRESULT: 3 fail", "3 fail", shown + "\n\nDone.\nRESULT: 3 fail"),
            ("|a|", "RESULT: FAIL no", "FAIL no", "|a|\n\nRESULT: FAIL no"),
            ("RESULT: a", "RESULT: b", "b", "RESULT: a\n\nRESULT: b"),
            ("RESULT: ok, all of it", "RESULT: ok", "ok", None),
            # What the output holds already is not shown twice.
            ("Hi.\nRESULT: x\n", "RESULT: x", "x", "Hi.\nRESULT: x\n"),
            ("Hi.\nBye.", " Hi.\nBye.\n", None, "Hi.\nBye."),
        ):
            for version, old in (("1.0", False), ("0.3", True)):
                answer = a_task("completed", output, note=note, old=old)
                found = self.answers(answer, version=version)
                self.assertEqual(found[:2], ("waiting_for_input", result), note)
                if text:
                    self.assertEqual(found[2], text)

    def test_a_text_that_was_streamed_in_pieces(self):
        def pieces(*texts):
            return [{"text": text} for text in texts]

        streamed = pieces(
            "I ran", " the", "", " tests", ".\n", "RESULT", ":", " 3 of", " 40", " fail"
        )
        for version, old in (("1.0", False), ("0.3", True)):
            for answer in (a_task("completed", streamed, old=old), a_message(streamed, old)):
                found = self.answers(answer, version=version)
                text = "I ran the tests.\nRESULT: 3 of 40 fail"
                self.assertEqual(found, ("waiting_for_input", "3 of 40 fail", text))
        data = [{"data": 5}]
        for parts, text in (
            # Texts that do not look like pieces get lines of their own.
            (pieces("one", "two", "RESULT: x"), "one\ntwo\nRESULT: x"),
            # So does a conclusion, always.
            (pieces("One. ", "Two.", "RESULT: x"), "One. Two.\nRESULT: x"),
            (pieces("One.\n", "RESULT: x"), "One.\nRESULT: x"),
            # And what is not text.
            (pieces("a ", "b\n", "RESULT: x") + data, "a b\nRESULT: x\n5"),
            (data + pieces(" a", "b") + data, "5\n a\nb\n5"),
        ):
            self.assertEqual(self.text(a_task("completed", parts)), text)

    def test_parts_that_are_not_text(self):
        stub = self.agent()
        url = stub.origin + "/a.png"
        inline = {"raw": "eA==", "filename": "a.png", "mediaType": "image/png"}
        linked = {"url": url, "filename": "b\nRESULT: x"}
        old = {
            "kind": "file",
            "file": {"uri": url, "name": "c.txt", "mimeType": "text/plain"},
        }
        parts = [inline, linked, old, {"raw": "eA=="}, {"data": {"n": [1]}}, {"new": 1}]
        text = self.ends(self.dispatch(stub, a_task("completed", parts)))[2]
        self.assertEqual(
            text.split("\n"),
            [
                "[file a.png, image/png, not downloaded]",
                "[file b RESULT: x, not downloaded]",
                "[file c.txt, text/plain, not downloaded]",
                "[file, not downloaded]",
                "{",
                '  "n": [',
                "    1",
                "  ]",
                "}",
            ],
        )
        self.assertNotIn("/a.png", [path for _m, path, _h, _b in stub.requests])

    def test_a_very_long_text(self):
        self.mod.ACP_TURN_MAX = 1000
        activity, result, text = self.answers(
            a_task("completed", "\u00e9" * 900 + "\nRESULT: x")
        )
        self.assertEqual((activity, result), ("waiting_for_input", "x"))
        self.assertEqual(text, "\u00e9" * 500 + "\n[truncated at 2MB]\n")

    def test_a_very_long_conclusion(self):
        """/sessions returns it every time, and the registry is read all the time."""
        text = "RESULT: " + "x" * 50000
        sid = self.dispatch(self.agent(), a_task("completed", text))
        self.assertEqual(self.ends(sid)[:2], ("waiting_for_input", "x" * 4000))
        self.assertEqual(self.mod.read_acp_log(sid), text)

    def test_half_characters_do_no_harm(self):
        self.assertEqual(self.text(a_task("completed", "a\ud83d b")), "a\ufffd b")


class FailureTest(RemoteCase):
    def result_of(self, *replies):
        stub = self.agent()
        activity, result, _text = self.ends(self.dispatch(stub, *replies))
        self.assertEqual(activity, "failed", result)
        self.assertEqual(len(stub.calls("SendMessage")), 1)
        return result

    def test_errors_of_the_agent(self):
        self.assertEqual(self.result_of(Fault(-32603, "boom")), "FAIL boom (-32603)")
        fault = Fault(-32004, "not now", status=400)
        self.assertEqual(self.result_of(fault), "FAIL not now (-32004)")
        for status, reason in (
            (401, "auth rejected (HTTP 401)"),
            (403, "auth rejected (HTTP 403)"),
            (404, "HTTP 404"),
            (503, "HTTP 503"),
        ):
            self.assertEqual(self.result_of(Raw(status, b"{}")), "FAIL " + reason)

    def test_answers_that_make_no_sense(self):
        self.mod.REMOTE_ANSWER_MAX = 1000
        envelope = b'{"jsonrpc": "2.0", "id": "other", "result": {}}'
        for body, reason in (
            (b"<html>", "not JSON"),
            (b"", "not JSON"),
            (b"\xff", "not JSON"),
            (b"[" * 900, "not JSON"),
            (b"[]", "not a reply to this request"),
            (envelope, "not a reply to this request"),
        ):
            result = self.result_of(Raw(200, body))
            self.assertEqual(result, "FAIL invalid answer: " + reason, body)
        for reply in (
            {},
            {"id": 5, "status": {}},
            {"id": "", "status": {}},
            {"id": "x", "status": "completed"},
            {"messageId": "x"},
        ):
            result = self.result_of(lambda _params, reply=reply: dict(reply))
            self.assertEqual(
                result, "FAIL invalid answer: neither a task nor a message"
            )
        result = self.result_of(Raw(200, b" " * 1001))
        self.assertEqual(result, "FAIL the answer is larger than 1000 bytes")

    def test_a_very_long_number(self):
        """Python 3.9 can take minutes for one, and nothing else runs meanwhile."""
        long = b'{"jsonrpc": "2.0", "new": ' + b"1" * 5000 + b"}"
        self.assertEqual(self.result_of(Raw(200, long)), "FAIL invalid answer: not JSON")
        stub = self.agent()
        stub.cards[CARD_PATH] = Raw(200, long)
        self.assertEqual(self.refused(), "invalid Agent Card: not a JSON object")
        found = self.ends(self.dispatch(self.agent(), a_message([{"data": 10**999}])))
        self.assertEqual(found[2], "1" + "0" * 999)

    def test_a_lost_answer_is_not_asked_for_again(self):
        result = self.result_of(Raw())
        self.assertRegex(
            result, "^FAIL no answer: .*; the remote agent may still be working$"
        )
        cut = Raw(200, b'{"jsonrpc"', Content_Length="500")
        self.assertRegex(self.result_of(cut), "^FAIL no answer: .*still be working$")

    def test_an_agent_that_is_gone_after_the_card(self):
        stub = self.agent()
        real = self.mod.record_dispatch

        def and_close(*args, **options):
            stub.close()
            return real(*args, **options)

        self.mod.record_dispatch = and_close
        found = self.ends(self.start("a2a:far"))
        self.assertEqual(
            found, ("failed", "FAIL cannot connect: Connection refused", "")
        )


class PollTest(RemoteCase):
    def polled(self, *replies):
        self.stub = self.agent()
        self.stub.script("GetTask", *replies)
        return self.ends(self.dispatch(self.stub, a_task("submitted")))

    def test_asking_goes_on_until_the_task_is_over(self):
        states = ("submitted", "working", "unspecified", "new-in-2.0")
        found = self.polled(
            *[a_task(s) for s in states] + [a_task("completed", "RESULT: x")]
        )
        self.assertEqual(found, ("waiting_for_input", "x", "RESULT: x"))
        self.assertEqual(
            self.stub.calls("GetTask"), [{"id": "task-1", "historyLength": 10}] * 5
        )

    def test_a_state_that_is_missing_means_running(self):
        nameless = a_task("working")
        del nameless["status"]["state"]
        self.assertEqual(self.polled(nameless, a_task("completed", "x"))[2], "x")

    def test_a_task_without_a_status_is_running(self):
        """Not allowed, but some servers answer so before the agent has begun."""
        for version, get in (("1.0", "GetTask"), ("0.3", "tasks/get")):
            stub = self.agent(version)
            bare = {"id": "task-1"}
            if stub.old:
                bare["kind"] = "task"
            done = a_task("completed", "RESULT: x", old=stub.old)
            stub.script(get, bare, dict(bare, status=None), done)
            found = self.ends(self.dispatch(stub, bare))
            self.assertEqual(found, ("waiting_for_input", "x", "RESULT: x"))
            self.assertEqual(len(stub.calls(get)), 3)

    def test_a_poll_may_fail_now_and_then(self):
        done = a_task("completed", "x")
        bad = [Raw(503), Raw(429), Raw(), Fault(-32603, "busy", status=500), Raw(502)]
        self.assertEqual(self.polled(*bad + [a_task("working")] + bad + [done])[2], "x")
        found = self.polled(*[Raw(503)] * 6 + [done])
        self.assertEqual(found[:2], ("failed", "FAIL HTTP 503"))
        self.assertEqual(len(self.stub.calls("GetTask")), 6)

    def test_some_failures_are_final(self):
        for reply, reason in (
            (
                Fault(-32001, "Task not found"),
                "the remote agent no longer knows the task",
            ),
            (Fault(-32603, "boom"), "boom (-32603)"),
            (Raw(401), "auth rejected (HTTP 401)"),
            (Raw(200, b"x"), "invalid answer: not JSON"),
        ):
            found = self.polled(reply, a_task("completed", "x"))
            self.assertEqual(found[:2], ("failed", "FAIL " + reason))

    def test_the_pause_grows_up_to_a_limit(self):
        self.mod.REMOTE_POLL_SEC, self.mod.REMOTE_POLL_MAX_SEC = 0.1, 0.2
        times = []

        def working(_params):
            times.append(time.monotonic())
            return a_task("working")

        self.polled(*[working] * 7 + [a_task("completed", "x")])
        pauses = [after - before for before, after in zip(times, times[1:])]
        for pause, least in zip(pauses, (0.15, 0.2, 0.2, 0.2, 0.2, 0.2)):
            self.assertGreaterEqual(pause, least - 0.01, pauses)
        self.assertLess(pauses[-1], 0.7)  # Without the limit it would be 1.1.


if __name__ == "__main__":
    unittest.main()
