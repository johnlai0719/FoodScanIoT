from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sys
import threading
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from fastapi import FastAPI, HTTPException, Request
from fastapi.testclient import TestClient
import requests
from assistant_api import create_router


class AssistantTransportTests(unittest.TestCase):
    def setUp(self):
        app = FastAPI()
        def auth(request: Request):
            if request.headers.get('X-API-Key') != 'fixture-key':
                raise HTTPException(401)
        app.include_router(create_router(auth, 'http://host.docker.internal:8092'))
        self.client = TestClient(app)
        self.headers = {'X-API-Key': 'fixture-key'}
        self.answer = {'answer': '測試回覆', 'sources': [{'title': '測試來源', 'url': 'https://example.org/evidence'}],
                       'evidence': [{'text': '來源原文', 'publisher': 'fixture'}]}

    def response(self, payload=None, status=200):
        result = Mock(status_code=status)
        result.json.return_value = self.answer if payload is None else payload
        return result

    def ask(self, question='果膠是什麼用途？', headers=None):
        return self.client.post('/api/assistant/ask', headers=self.headers if headers is None else headers,
                                json={'question': question})

    def test_unauthorized_does_not_invoke_agent(self):
        with patch('assistant_api.requests.post') as post:
            self.assertEqual(self.ask(headers={}).status_code, 401)
            post.assert_not_called()

    def test_bad_or_empty_question_does_not_invoke_agent(self):
        with patch('assistant_api.requests.post') as post:
            for question in ('   ', '字'*121, {'url': 'untrusted'}):
                self.assertEqual(self.ask(question).status_code, 422)
            post.assert_not_called()

    def test_preserves_answer_and_citations_without_caching(self):
        with patch('assistant_api.requests.post', return_value=self.response()) as post:
            reply = self.ask('  果膠是什麼用途？  ')
            self.assertEqual(reply.status_code, 200)
            self.assertEqual(reply.json(), self.answer)
            self.assertEqual(reply.headers['Cache-Control'], 'no-store')
            self.assertEqual(post.call_args.args[0], 'http://host.docker.internal:8092/ask')
            self.assertEqual(post.call_args.kwargs['json'], {'question': '果膠是什麼用途？'})

    def test_timeout_and_slot_recovery(self):
        with patch('assistant_api.requests.post', side_effect=[requests.Timeout, self.response()]):
            self.assertEqual(self.ask().status_code, 504)
            self.assertEqual(self.ask().status_code, 200)

    def test_forwards_labeled_product_data_and_rejects_health_settings(self):
        product = {'name': '示範商品', 'ingredients': [{'name': '小蘇打', 'is_additive': True, 'categories': ['膨脹劑']}],
                   'nutrition': {'sugar': 0}}
        with patch('assistant_api.requests.post', return_value=self.response()) as post:
            payload = {'question': '這項商品有什麼添加物？', 'product': product}
            self.assertEqual(self.client.post('/api/assistant/ask', headers=self.headers, json=payload).status_code, 200)
            forwarded = post.call_args.kwargs['json']['product']
            self.assertEqual(forwarded['ingredients'], product['ingredients'])
            self.assertEqual(forwarded['nutrition'], {'sugar': 0})
            payload['product']['health_settings'] = {'allergens': ['牛奶']}
            self.assertEqual(self.client.post('/api/assistant/ask', headers=self.headers, json=payload).status_code, 422)
            post.assert_called_once()

    def test_unavailable_agent_is_not_a_fake_success(self):
        with patch('assistant_api.requests.post', side_effect=requests.ConnectionError):
            self.assertEqual(self.ask().status_code, 503)

    def test_malformed_answer_is_rejected(self):
        for value in ({}, {'answer': ''}, {'answer': 12}):
            with patch('assistant_api.requests.post', return_value=self.response(value)):
                self.assertEqual(self.ask().status_code, 502)

    def test_upstream_error_is_not_a_fake_answer(self):
        with patch('assistant_api.requests.post', return_value=self.response(status=503)):
            self.assertEqual(self.ask().status_code, 503)

    def test_busy_requests_are_rejected_without_hidden_queue(self):
        started, release = threading.Event(), threading.Event()
        def delayed(*args, **kwargs):
            started.set()
            release.wait(3)
            return self.response()
        with patch('assistant_api.requests.post', side_effect=delayed), ThreadPoolExecutor(max_workers=1) as pool:
            pending = pool.submit(self.ask)
            try:
                self.assertTrue(started.wait(2))
                busy = self.ask()
                self.assertEqual(busy.status_code, 503)
                self.assertEqual(busy.headers['Retry-After'], '2')
            finally:
                release.set()
            self.assertEqual(pending.result(timeout=3).status_code, 200)


if __name__ == '__main__':
    unittest.main()
