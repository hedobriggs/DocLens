"""Answer generation: provider switch, timeouts, retries and reply parsing.

No real provider is called: each test swaps in a fake provider function or a
fake HTTP/SDK client. Waits between retries are patched to zero.
"""
import importlib.util
import json
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'backend'))


def load(provider='gemini', **env):
    # Each load re-defines the module's metrics; forget the previous copies first.
    from prometheus_client import REGISTRY
    for collector in list(REGISTRY._collector_to_names):
        if any(name.startswith('doclens_llm_') for name in REGISTRY._collector_to_names[collector]):
            REGISTRY.unregister(collector)
    values = {'LLM_PROVIDER': provider, 'GEMINI_API_KEY': 'synthetic-not-a-real-key', **env}
    with patch.dict('os.environ', values):
        spec = importlib.util.spec_from_file_location('generation_under_test_' + provider, ROOT / 'backend/generation.py')
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    return module


def chunk(text='Synthetic clause: notice must be written.'):
    return SimpleNamespace(payload={'document_name': 'contract.pdf', 'page_number': 2, 'text': text})


GOOD = json.dumps({'answer': 'Written notice.', 'source_ids': [1]})


class HttpError(Exception):
    def __init__(self, status):
        super().__init__(f'HTTP {status}')
        self.status_code = status


class Generation(unittest.TestCase):
    def setUp(self):
        self.gen = load()
        # No real sleeping between retries.
        patcher = patch('tenacity.nap.time.sleep', lambda seconds: None)
        patcher.start(); self.addCleanup(patcher.stop)

    def run_with(self, *outcomes, module=None):
        module = module or self.gen
        calls = []
        def provider(prompt):
            calls.append(prompt)
            outcome = outcomes[min(len(calls), len(outcomes)) - 1]
            if isinstance(outcome, Exception):
                raise outcome
            return outcome, 10, 5
        with patch.dict(module.PROVIDERS, {module.PROVIDER: provider}):
            try:
                return module.generate_answer('What notice?', [chunk()]), calls
            except module.AnswerUnavailable as error:
                return error, calls

    def test_success_first_time(self):
        result, calls = self.run_with(GOOD)
        self.assertEqual(result, {'answer': 'Written notice.', 'source_ids': [1]})
        self.assertEqual(len(calls), 1)
        self.assertIn('Synthetic clause', calls[0])

    def test_temporary_failures_are_retried(self):
        for error in (TimeoutError(), ConnectionError(), HttpError(429), HttpError(503)):
            with self.subTest(error=type(error).__name__):
                result, calls = self.run_with(error, GOOD)
                self.assertEqual(result['answer'], 'Written notice.')
                self.assertEqual(len(calls), 2)

    def test_permanent_failure_is_not_retried(self):
        for status in (400, 401, 403, 404):
            with self.subTest(status=status):
                result, calls = self.run_with(HttpError(status), GOOD)
                self.assertIsInstance(result, self.gen.AnswerUnavailable)
                self.assertEqual(len(calls), 1)

    def test_gives_up_after_max_attempts_with_safe_message(self):
        with self.assertLogs('doclens', level='WARNING') as logs:
            result, calls = self.run_with(TimeoutError('secret document text'))
        self.assertIsInstance(result, self.gen.AnswerUnavailable)
        self.assertEqual(len(calls), 3)
        self.assertIn('temporarily unavailable', str(result))
        self.assertNotIn('secret document text', ' '.join(logs.output) + str(result))

    def test_unreadable_reply_is_retried_then_reported(self):
        result, calls = self.run_with('not json at all', GOOD)
        self.assertEqual(result['answer'], 'Written notice.')
        result, calls = self.run_with('still not json')
        self.assertIn('unreadable', str(result))

    def test_reply_parsing_tolerates_fences_and_extra_text(self):
        parse = self.gen.parse_reply
        self.assertEqual(parse('```json\n' + GOOD + '\n```')['answer'], 'Written notice.')
        self.assertEqual(parse('Here you go: ' + GOOD)['source_ids'], [1])
        self.assertEqual(parse(json.dumps({'answer': 'x', 'source_ids': [1, 'two', True, 3]}))['source_ids'], [1, 3])
        with self.assertRaises(self.gen.BadReply):
            parse(json.dumps({'source_ids': [1]}))

    def test_total_time_limit_stops_retries(self):
        gen = load(LLM_TOTAL_SECONDS='0', LLM_MAX_ATTEMPTS='5')
        result, calls = self.run_with(TimeoutError(), GOOD, module=gen)
        self.assertIsInstance(result, gen.AnswerUnavailable)
        self.assertEqual(len(calls), 1)

    def test_no_chunks_means_no_provider_call(self):
        with patch.dict(self.gen.PROVIDERS, {'gemini': lambda prompt: self.fail('provider called')}):
            result = self.gen.generate_answer('Q?', [])
        self.assertIn('could not find', result['answer'])

    def test_unknown_provider_is_rejected(self):
        with self.assertRaises(ValueError):
            load('somewhere-else')

    def test_gemini_key_only_required_for_gemini(self):
        with patch.dict('os.environ', {'GEMINI_API_KEY': ''}):
            load('ollama', GEMINI_API_KEY='')
            with self.assertRaises(ValueError):
                load('gemini', GEMINI_API_KEY='')

    def test_ollama_request_shape_and_timeout(self):
        gen = load('ollama', OLLAMA_URL='http://ollama:11434/', OLLAMA_MODEL='tiny', LLM_TIMEOUT_SECONDS='12')
        seen = {}
        class Response:
            def raise_for_status(self): pass
            def json(self): return {'response': GOOD, 'prompt_eval_count': 7, 'eval_count': 3}
        def post(url, json, timeout):
            seen.update(url=url, body=json, timeout=timeout)
            return Response()
        with patch('httpx.post', post):
            result = gen.generate_answer('What notice?', [chunk()])
        self.assertEqual(result['answer'], 'Written notice.')
        self.assertEqual(seen['url'], 'http://ollama:11434/api/generate')
        self.assertEqual((seen['body']['model'], seen['body']['stream'], seen['body']['format']), ('tiny', False, 'json'))
        self.assertEqual(seen['timeout'], 12.0)

    def test_bedrock_request_shape_and_refusal(self):
        gen = load('bedrock', BEDROCK_MODEL_ID='anthropic.claude-opus-5-5', AWS_REGION='eu-west-2')
        seen = {}
        def reply(stop_reason='end_turn'):
            return SimpleNamespace(stop_reason=stop_reason,
                                   content=[SimpleNamespace(type='text', text=GOOD)],
                                   usage=SimpleNamespace(input_tokens=11, output_tokens=4))
        class FakeClient:
            def __init__(self, **kwargs):
                seen['client'] = kwargs
                self.messages = SimpleNamespace(create=self.create)
            def create(self, **kwargs):
                seen['request'] = kwargs
                return reply(seen.get('stop', 'end_turn'))
        with patch('anthropic.AnthropicBedrockMantle', FakeClient):
            result = gen.generate_answer('What notice?', [chunk()])
            self.assertEqual(result['answer'], 'Written notice.')
            self.assertEqual(seen['client']['aws_region'], 'eu-west-2')
            self.assertEqual(seen['client']['max_retries'], 0)  # our retry loop is the only one
            self.assertEqual(seen['request']['model'], 'anthropic.claude-opus-5-5')
            self.assertEqual(seen['request']['messages'][0]['role'], 'user')
            seen['stop'] = 'refusal'
            with self.assertRaises(gen.AnswerUnavailable) as caught:
                gen.generate_answer('What notice?', [chunk()])
            self.assertIn('declined', str(caught.exception))


if __name__ == '__main__':
    unittest.main(verbosity=2)
