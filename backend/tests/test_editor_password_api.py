"""本人の設定API、直近のFirebase本人確認、エラー応答の非露出。"""
import os
import time
import unittest
from unittest.mock import patch

import test_projects as fixtures


class EditorPasswordApiTests(unittest.TestCase):
    setUpClass = classmethod(fixtures.ProjectAPITests.setUpClass.__func__)
    tearDownClass = classmethod(fixtures.ProjectAPITests.tearDownClass.__func__)
    setUp = fixtures.ProjectAPITests.setUp
    tearDown = fixtures.ProjectAPITests.tearDown
    decode_token = staticmethod(fixtures.ProjectAPITests.decode_token)
    headers = staticmethod(fixtures.ProjectAPITests.headers)
    request = fixtures.ProjectAPITests.request
    path = "/api/me/editor-password"

    def test_member_scope_and_recent_auth(self):
        when = {"auth_time": int(time.time()) - 310}
        with patch("app.editor_access.auth.verify_id_token",
                   side_effect=lambda uid, **kw: {"uid": uid, **when}) as verify, \
                patch("app.editor_password_api.store.load_key", return_value=os.urandom(32)):
            initial = {"operation": "initialize", "version": 0, "password": "fixture password one"}
            result = self.request("PUT", self.path, json=initial)
            self.assertEqual(result.status_code, 200, result.text)
            self.assertEqual(result.headers["cache-control"], "no-store")
            self.assertEqual(set(result.json()), {"configured", "available", "version"})
            self.assertFalse(self.request("GET", self.path, uid="outsider").json()["configured"])
            reset = dict(initial, operation="reset", version=1, password="fixture password two")
            self.assertEqual(self.request("PUT", self.path, json=reset).status_code, 403)
            when["auth_time"] = int(time.time())
            self.assertEqual(self.request("PUT", self.path, json=reset).json()["version"], 2)
            verify.assert_called_with("member", check_revoked=True)

    def test_rejected_requests_do_not_echo_inputs(self):
        with patch("app.editor_access.auth.verify_id_token", return_value={"uid": "member"}):
            for payload, expected in [({"password": "hidden-sentinel"}, 422),
                                      ({"password": "hidden-sentinel" * 400}, 413)]:
                response = self.request("PUT", self.path, json=payload)
                self.assertEqual(response.status_code, expected)
                self.assertNotIn("hidden-sentinel", response.text)
            self.assertIn(self.client.get(self.path).status_code, (401, 403))
