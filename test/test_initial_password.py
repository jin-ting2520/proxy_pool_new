# -*- coding: utf-8 -*-
"""首次启动随机管理密码测试（v3.2，handler/adminAuth.py ensure_initial_password）

覆盖：
  - 未配置密码时自动生成 16 位随机密码，写入运行期配置与初始密码文件
  - 已配置环境变量密码时不生成/不写文件
  - 运行期已存在密码时重复调用返回 configured
"""

import os
import shutil
import tempfile
import unittest
from unittest import mock

import pp_test_support as support

support.configure_env()

from db.kvStore import get_store  # noqa: E402
from handler.configHandler import CONFIG_HASH_KEY, ConfigHandler  # noqa: E402


class InitialPasswordTest(unittest.TestCase):
    def setUp(self):
        self.redis = support.flush_redis()
        self.store = get_store()
        self.tmpdir = tempfile.mkdtemp(prefix="pp-init-pwd-")
        self.file_path = os.path.join(self.tmpdir, "initial_admin_password.txt")
        ConfigHandler()._invalidate_cache()
        self.conf = ConfigHandler()
        self.conf._invalidate_cache()
        self.conf.reset(["ADMIN_PASSWORD"], updated_by="test-initial-password")

    def tearDown(self):
        try:
            self.conf.reset(None, updated_by="test-initial-password")
            self.conf._invalidate_cache()
        finally:
            support.flush_redis()
            shutil.rmtree(self.tmpdir, ignore_errors=True)

    def _env(self):
        environ = dict(os.environ)
        environ.pop("ADMIN_PASSWORD", None)
        environ["ADMIN_INITIAL_PASSWORD_FILE"] = self.file_path
        return environ

    def test_generate_when_unset(self):
        from handler.adminAuth import AdminAuth
        with mock.patch.dict(os.environ, self._env(), clear=True):
            ConfigHandler()._invalidate_cache()
            result = AdminAuth().ensure_initial_password()
            self.assertEqual(result, "generated")
            password = ConfigHandler().adminPassword
            self.assertEqual(len(password), 16)
            self.assertNotEqual(password, "admin123")
            self.assertTrue(os.path.exists(self.file_path))
            with open(self.file_path, encoding="utf-8") as file_obj:
                content = file_obj.read()
            self.assertIn("password=" + password, content)
            self.assertIn("username=admin", content)
            # 运行期已持久化，重复调用不再生成
            self.assertEqual(AdminAuth().ensure_initial_password(), "configured")
            self.assertEqual(ConfigHandler().adminPassword, password)

    def test_env_password_respected(self):
        from handler.adminAuth import AdminAuth
        environ = dict(os.environ)
        environ["ADMIN_PASSWORD"] = "my-secret-123456"
        environ["ADMIN_INITIAL_PASSWORD_FILE"] = self.file_path
        with mock.patch.dict(os.environ, environ, clear=True):
            ConfigHandler()._invalidate_cache()
            result = AdminAuth().ensure_initial_password()
            self.assertEqual(result, "configured")
            self.assertFalse(os.path.exists(self.file_path))
            self.assertEqual(ConfigHandler().adminPassword, "my-secret-123456")

    def test_runtime_password_respected(self):
        from handler.adminAuth import AdminAuth
        self.conf.set_many({"ADMIN_PASSWORD": "runtime-secret-1"}, updated_by="test")
        ConfigHandler()._invalidate_cache()
        with mock.patch.dict(os.environ, self._env(), clear=True):
            ConfigHandler()._invalidate_cache()
            self.assertEqual(AdminAuth().ensure_initial_password(), "configured")
            self.assertFalse(os.path.exists(self.file_path))


if __name__ == "__main__":
    unittest.main(verbosity=2)
