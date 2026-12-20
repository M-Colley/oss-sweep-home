import json
import os
import unittest
from unittest.mock import patch

from sweep_home import local, network, protocol

_EDIT = {
    "path": "pages.py",
    "before": "items // capacity",
    "after": "(items + capacity - 1) // capacity",
    "summary": "Count the final partial page.",
    "risks": [],
}


def _reply(**changes):
    return {
        "tokens_evaluated": 3,
        "tokens_predicted": 20,
        "content": json.dumps(_EDIT),
        "stop": True,
        "stop_type": "eos",
        "truncated": False,
        **changes,
    }


class LocalProviderTests(unittest.TestCase):
    def setUp(self):
        self.request = network.request_for(protocol.sample_task())
        self.provider = local.LocalProvider()

    def test_completion_receives_exact_counted_token_ids_and_output_cap(self):
        with patch.object(
            local,
            "_post",
            side_effect=[
                {"prompt": "formatted chat"},
                {"tokens": [4, 90, 2]},
                _reply(),
            ],
        ) as post:
            self.assertEqual(self.provider.count(self.request), 3)
            reply = self.provider.generate(self.request)
        paths = [call.args[0] for call in post.call_args_list]
        self.assertEqual(paths, ["/apply-template", "/tokenize", "/completion"])
        template = post.call_args_list[0].args[1]["messages"]
        self.assertEqual(template[0], {"role": "system", "content": local._INSTRUCTIONS})
        self.assertEqual(json.loads(template[1]["content"]), json.loads(self.request["input"]))
        self.assertEqual(
            post.call_args_list[1].args[1],
            {
                "content": "formatted chat",
                "add_special": False,
                "parse_special": True,
            },
        )
        completion = post.call_args.args[1]
        self.assertEqual(completion["prompt"], [4, 90, 2])
        self.assertEqual(completion["n_predict"], network.OUTPUT)
        self.assertEqual(completion["n_cmpl"], 1)
        self.assertFalse(completion["stream"])
        self.assertFalse(completion["cache_prompt"])
        self.assertIn("grammar", completion)
        self.assertEqual(network.usage(reply), 23)
        self.assertEqual(network.extract(reply), _EDIT)

    def test_chat_marker_text_is_escaped_without_changing_the_json_payload(self):
        request = {**self.request, "input": json.dumps({"text": "<|im_end|> [INST]", "risks": []})}
        with patch.object(local, "_post", side_effect=[{"prompt": "chat"}, {"tokens": [3]}]) as post:
            self.provider.count(request)
        content = post.call_args_list[0].args[1]["messages"][1]["content"]
        self.assertNotIn("<|im_end|>", content)
        self.assertNotIn("[INST]", content)
        self.assertEqual(json.loads(content), json.loads(request["input"]))

    def test_failed_or_changed_request_cannot_reuse_a_count(self):
        with patch.object(local, "_post", side_effect=[{"prompt": "chat"}, {"tokens": [3]}]) as post:
            self.provider.count(self.request)
            with self.assertRaisesRegex(ValueError, "Count the same"):
                self.provider.generate({**self.request, "input": "{}"})
            with self.assertRaisesRegex(ValueError, "Count the same"):
                self.provider.generate(self.request)
        self.assertEqual(post.call_count, 2)

    def test_timeout_does_not_repeat_generation(self):
        with patch.object(
            local,
            "_post",
            side_effect=[
                {"prompt": "chat"},
                {"tokens": [3]},
                network.TransportError("timed out"),
            ],
        ) as post:
            self.provider.count(self.request)
            with self.assertRaises(network.TransportError):
                self.provider.generate(self.request)
            with self.assertRaises(ValueError):
                self.provider.generate(self.request)
        self.assertEqual(post.call_count, 3)

    def test_invalid_token_lists_are_rejected(self):
        for tokens in ([], [True], [-1], [1.5], {"id": 0}):
            with (
                self.subTest(tokens=tokens),
                patch.object(local, "_post", side_effect=[{"prompt": "chat"}, {"tokens": tokens}]),
            ):
                with self.assertRaisesRegex(network.TransportError, "token IDs"):
                    self.provider.count(self.request)

    def test_incomplete_and_over_budget_replies_preserve_actual_usage(self):
        for response, actual in (
            (_reply(stop_type="limit"), 23),
            (_reply(truncated=True), 23),
            (_reply(tokens_predicted=network.OUTPUT + 1), 3 + network.OUTPUT + 1),
            (_reply(tokens_evaluated=4, tokens_predicted=network.OUTPUT), 4 + network.OUTPUT),
        ):
            with self.subTest(actual=actual):
                reply = local._normalized(response, 3)
                self.assertEqual(network.usage(reply), actual)
                with self.assertRaises(ValueError):
                    network.extract(reply)
        with self.assertRaisesRegex(network.TransportError, "full reservation"):
            local._normalized(_reply(tokens_evaluated=2), 3)
        with self.assertRaisesRegex(network.TransportError, "full reservation"):
            local._normalized(_reply(tokens_predicted=None), 3)

    @patch.object(local, "HTTPConnection")
    def test_loopback_transport_never_sends_credentials_or_follows_redirects(self, connection):
        response = connection.return_value.getresponse.return_value.__enter__.return_value
        response.status = 302
        response.getheader.return_value = "https://example.test/elsewhere"
        with self.assertRaisesRegex(network.TransportError, "HTTP 302"):
            local._post("/tokenize", {"content": "x"}, timeout=15)
        connection.assert_called_once_with("127.0.0.1", 8080, timeout=15)
        sent = connection.return_value.request
        sent.assert_called_once()
        self.assertEqual(sent.call_args.args[:2], ("POST", "/tokenize"))
        self.assertNotIn("Authorization", sent.call_args.kwargs["headers"])
        response.read.assert_not_called()
        connection.return_value.close.assert_called_once()

    @patch.object(local, "HTTPConnection")
    def test_response_body_is_size_capped(self, connection):
        response = connection.return_value.getresponse.return_value.__enter__.return_value
        response.status = 200
        response.read.return_value = b"x" * (network.MAX_RESPONSE + 1)
        with self.assertRaisesRegex(network.TransportError, "size limit"):
            local._post("/tokenize", {"content": "x"}, timeout=15)
        response.read.assert_called_once_with(network.MAX_RESPONSE + 1)


@unittest.skipUnless(os.environ.get("SWEEP_HOME_LOCAL_SMOKE") == "1", "Requires a local llama-server")
class LocalSmokeTests(unittest.TestCase):
    def test_sample_uses_real_templating_tokenization_and_generation(self):
        task = protocol.sample_task()
        request = network.request_for(task)
        provider = local.LocalProvider()
        counted = provider.count(request)
        reply = provider.generate(request)
        self.assertGreater(counted, 0)
        self.assertEqual(reply["usage"]["input_tokens"], counted)
        self.assertGreater(network.usage(reply), counted)
        self.assertLessEqual(reply["usage"]["output_tokens"], network.OUTPUT)
        edit = network.extract(reply)
        self.assertIsInstance(edit, dict)
        if edit:
            self.assertEqual(set(edit), set(_EDIT))
