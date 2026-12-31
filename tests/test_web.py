import json
import re
import threading
import unittest
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from marketing_data_qa.web import make_server


class WebTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = make_server()
        cls.base = f"http://127.0.0.1:{cls.server.server_port}"
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        with urlopen(cls.base + "/", timeout=5) as response:
            cls.page = response.read().decode()
            cls.csp = response.headers["Content-Security-Policy"]
        cls.token = re.search(r'<script nonce="([^"]+)"', cls.page).group(1)
        with urlopen(cls.base + "/demo", timeout=5) as response:
            cls.files = json.load(response)

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(5)

    def post(self, payload, **headers):
        defaults = {"Content-Type":"application/json", "Origin":self.base, "X-Local-Token":self.token}
        defaults.update(headers)
        with urlopen(Request(self.base + "/audit", data=json.dumps(payload).encode(), headers=defaults), timeout=5) as response:
            return json.load(response)

    def payload(self):
        return dict(self.files, start="2026-11-01", end="2026-11-02", as_of="2026-12-31", window_days=30)

    def test_demo_audit(self):
        result = self.post(self.payload())
        self.assertEqual(len(result["report"]["groups"]), 2)
        self.assertEqual(result["report"]["groups"][1]["cohort_revenue"], "500")
        self.assertFalse(result["report"]["provisional"])
        self.assertIn("v0.2.0", result["html"])
        self.assertNotIn("C001", result["html"])
        self.assertNotIn("C001", json.dumps(result["report"]))
        self.assertIn("frame-ancestors 'none'", self.csp)

    def test_reject_foreign_origin(self):
        with self.assertRaises(HTTPError) as ctx:
            self.post(self.payload(), Origin="https://example.com")
        self.assertEqual(ctx.exception.code, 403)

    def test_reject_wrong_token(self):
        with self.assertRaises(HTTPError) as ctx:
            self.post(self.payload(), **{"X-Local-Token":"wrong"})
        self.assertEqual(ctx.exception.code, 403)

    def test_bad_header(self):
        with self.assertRaises(HTTPError) as ctx:
            self.post(dict(self.payload(), ads="bad,headers\n1,2"))
        self.assertEqual(ctx.exception.code, 400)

    def test_no_path_traversal(self):
        with self.assertRaises(HTTPError) as ctx:
            urlopen(self.base+"/../LICENSE", timeout=5)
        self.assertEqual(ctx.exception.code, 404)

    def test_html_escapes_exported_labels(self):
        payload = {k: v.replace("industrial", "<script>example</script>") for k,v in self.files.items()}
        result = self.post(dict(self.payload(), **payload))
        self.assertIn("&lt;script&gt;example&lt;/script&gt;", result["html"])
        self.assertNotIn("<script>example</script>", result["html"])


if __name__ == "__main__":
    unittest.main()
