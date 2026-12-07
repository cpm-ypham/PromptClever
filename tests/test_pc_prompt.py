"""pc_prompt suggest_server.py: who may read / change the translation endpoint and get prompts (Host, Origin, token,
Content-Type), endpoint validation, /ping proof. Run: python -m unittest discover -s tests -p "test_*.py"."""
import importlib.util
import json
import tempfile
import threading
import unittest
from http.client import HTTPConnection
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / 'tools' / 'pc_prompt' / 'suggest_server.py'
spec = importlib.util.spec_from_file_location('pc_suggest_server', SRC)
ss = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ss)

TOKEN = 'a' * 32
WEBVIEW = 'vscode-webview://0abc'


class StubIndex:
    root, ready, files, defs, pinfo = '/ws', True, [], {}, []

    def suggest(self, text, en=''):
        return {'text': 'ctx:' + text}


class ServerTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.cfg_orig = ss.TRANSLATE_CONFIG
        ss.TRANSLATE_CONFIG = Path(cls.tmp.name) / 'pc_prompt-translate.json'
        cls.srv = ss.Server(('127.0.0.1', 0), None)
        cls.port = cls.srv.server_address[1]
        cls.srv.RequestHandlerClass = ss.make_handler(StubIndex(), cls.port, TOKEN)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()
        ss.TRANSLATE_CONFIG = cls.cfg_orig
        cls.tmp.cleanup()

    def req(self, method, path, body=None, token=TOKEN, origin=WEBVIEW, ctype='application/json', host=None):
        c = HTTPConnection('127.0.0.1', self.port, timeout=5)
        h = {'Host': host or f'127.0.0.1:{self.port}'}
        if token:
            h['X-PT-Token'] = token
        if origin:
            h['Origin'] = origin
        if body is not None:
            h['Content-Type'] = ctype
        c.request(method, path, body=None if body is None else json.dumps(body), headers=h)
        r = c.getresponse()
        d = json.loads(r.read() or b'{}')
        c.close()
        return r.status, d

    CFG = {'endpoint': 'https://example.com/t?client=x', 'timeout': 3}

    def test_config_write_needs_token(self):
        self.assertEqual(self.req('POST', '/translate-config', self.CFG, token='')[0], 403)
        self.assertEqual(self.req('POST', '/translate-config', self.CFG, token='b' * 32)[0], 403)
        self.assertFalse(ss.TRANSLATE_CONFIG.exists())

    def test_config_write_needs_origin(self):
        self.assertEqual(self.req('POST', '/translate-config', self.CFG, origin=None)[0], 403)

    def test_config_write_web_origin_refused(self):
        self.assertEqual(self.req('POST', '/translate-config', self.CFG, origin='https://evil.com')[0], 403)

    def test_simple_request_refused(self):
        self.assertEqual(self.req('POST', '/translate-config', self.CFG, ctype='text/plain')[0], 415)

    def test_dns_rebinding_refused(self):
        self.assertEqual(self.req('GET', '/ping', host='evil.com:80')[0], 403)

    def test_config_write_ok_then_read(self):
        code, d = self.req('POST', '/translate-config', self.CFG)
        self.assertEqual((code, d['endpoint']), (200, self.CFG['endpoint']))
        self.assertEqual(self.req('GET', '/translate-config')[1]['endpoint'], self.CFG['endpoint'])
        self.assertEqual(self.req('GET', '/translate-config', token='')[0], 403)

    def test_plain_http_endpoint_refused(self):
        self.assertEqual(self.req('POST', '/translate-config', dict(self.CFG, endpoint='http://example.com/t'))[0], 400)
        for ep in ('http://127.0.0.1.evil.com/t', 'http://localhost@evil.com/t'):
            self.assertEqual(ss.norm_translate_config({'endpoint': ep})['endpoint'], '', ep)
        for ep in ('http://127.0.0.1:8080/t?a=1', 'http://localhost', 'HTTPS://x.y/z'):
            self.assertEqual(ss.norm_translate_config({'endpoint': ep})['endpoint'], ep)

    def test_suggest_needs_token(self):
        self.assertEqual(self.req('POST', '/suggest', {'text': 'x'}, token='')[0], 403)
        code, d = self.req('POST', '/suggest', {'text': 'x'})
        self.assertEqual((code, d['text']), (200, 'ctx:x'))

    def test_ping_proof(self):
        code, d = self.req('GET', '/ping?n=0123456789abcdef', token='', origin=None)
        self.assertEqual(code, 200)
        self.assertEqual(d['proof'], ss.ping_proof(TOKEN, '0123456789abcdef'))
        self.assertNotIn('proof', self.req('GET', '/ping', token='')[1])


if __name__ == '__main__':
    unittest.main()
