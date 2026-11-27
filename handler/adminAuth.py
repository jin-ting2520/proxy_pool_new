# -*- coding: utf-8 -*-
"""
-------------------------------------------------
   File Name：     adminAuth
   Author :        jingting
   date：          2026/11/27
   Description :   管理后台鉴权（登录会话 / CSRF / IP 白名单 / 登录限流）

   安全设计：
     - Flask 签名 Cookie 会话，密钥优先持久化在 Redis（多 gunicorn worker 一致），
       Redis 不可用时退化为基于 DB_CONN + 管理密码的确定性密钥
     - 登录成功后生成随机 CSRF token，写操作（POST/PUT/DELETE）必须携带请求头
       X-CSRF-Token
     - 登录失败按 IP 计数限流，达到阈值后短时锁定
     - 支持 ADMIN_ALLOW_IPS 白名单（IP / CIDR）
-------------------------------------------------
   Change Activity:
                   2026/11/27: 新增
-------------------------------------------------
"""

import hashlib
import hmac
import ipaddress
import logging
import os
import secrets
import time

from flask import session

from db.kvStore import get_store
from handler.configHandler import CONFIG_HASH_KEY, ConfigHandler

logger = logging.getLogger(__name__)

SECRET_KEY = "proxy_pool:admin:secret"
INIT_PASSWORD_LOCK = "proxy_pool:admin:init_password"
INIT_PASSWORD_FILE_ENV = "ADMIN_INITIAL_PASSWORD_FILE"
LOGIN_FAIL_KEY = "proxy_pool:admin:login_fail"
LAST_LOGIN_HASH = "proxy_pool:admin:last_login"

# 进程内兜底（Redis 不可用时）
_local_secret = secrets.token_hex(32)
_local_fail = {}


class AdminError(Exception):
    def __init__(self, message, code="error", status=400):
        super(AdminError, self).__init__(message)
        self.message = message
        self.code = code
        self.status = status


class AdminAuth(object):
    """管理后台鉴权辅助类（无状态，每次请求新建即可）"""

    def __init__(self):
        self.conf = ConfigHandler()
        self.store = get_store()

    # ------------------------------------------------------------------ #
    # 密钥
    # ------------------------------------------------------------------ #
    @property
    def secret_key(self):
        env_key = os.environ.get("SECRET_KEY") or os.environ.get("ADMIN_SECRET_KEY")
        if env_key:
            return env_key
        try:
            if self.store.available:
                cached = self.store.get(SECRET_KEY)
                if cached:
                    return cached
                generated = secrets.token_hex(32)
                # NX 保证多进程首次生成时只有一个生效
                if self.store.client.set(SECRET_KEY, generated, nx=True):
                    return generated
                cached = self.store.get(SECRET_KEY)
                if cached:
                    return cached
        except Exception as exc:
            logger.debug("读取管理后台密钥失败，使用本地兜底: %s", exc)
        # Redis 不可用：用进程内随机值（单 worker 场景可用）；生产建议配置 SECRET_KEY 环境变量
        seed = "%s|%s" % (self.conf.dbConn, self.conf.adminPassword)
        return hashlib.sha256((_local_secret + seed).encode("utf-8")).hexdigest()

    # ------------------------------------------------------------------ #
    # 首次启动：自动生成随机管理密码，避免默认弱口令
    # ------------------------------------------------------------------ #
    @staticmethod
    def _initial_password_file():
        path = os.environ.get(INIT_PASSWORD_FILE_ENV)
        if path:
            return path
        project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        return os.path.join(project_root, "data", "initial_admin_password.txt")

    @staticmethod
    def _generate_password():
        """生成 16 位随机密码（含大小写字母与数字，避免 URL 特殊字符）。"""
        alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz23456789"
        return "".join(secrets.choice(alphabet) for _ in range(16))

    def _write_initial_password_file(self, password, username="admin"):
        path = self._initial_password_file()
        try:
            directory = os.path.dirname(os.path.abspath(path))
            if directory and not os.path.isdir(directory):
                os.makedirs(directory, exist_ok=True)
            content = (
                "# ProxyPool 管理后台初始账号（首次启动自动生成）\n"
                "# 安全提示：登录后请尽快在「实时配置」中修改密码，并删除本文件。\n"
                "username=%s\npassword=%s\ngenerated_at=%s\nadmin_url=/admin\n"
                % (username, password, time.strftime("%Y-%m-%d %H:%M:%S"))
            )
            with open(path, "w", encoding="utf-8") as file_obj:
                file_obj.write(content)
            try:
                os.chmod(path, 0o600)
            except OSError:
                pass
            return path
        except Exception as exc:  # noqa: BLE001 - 写文件失败不影响服务启动
            logger.warning("写入初始管理密码文件失败: %s", exc)
            return ""

    def ensure_initial_password(self):
        """
        首次启动（未配置任何密码或仍为历史默认 admin123）自动生成随机密码并持久化：
          - 写入运行期配置（Redis，重启后保持，多 worker 共享）
          - 写入 data/initial_admin_password.txt（600 权限，便于运维查看）
          - 打印到启动日志
        返回：generated / existing / configured / error
        """
        try:
            env_password = str(os.environ.get("ADMIN_PASSWORD") or "").strip()
            runtime = self.conf._load_runtime() or {}
            runtime_password = str(runtime.get("ADMIN_PASSWORD") or "").strip()
            setting_password = ""
            try:
                from setting import ADMIN_PASSWORD as DEFAULT_PASSWORD
                setting_password = str(DEFAULT_PASSWORD or "").strip()
            except Exception:
                setting_password = ""
            effective = runtime_password or env_password or setting_password
            if effective and effective != "admin123":
                return "configured"
            password = self._generate_password()
            store = self.store
            if store.available:
                try:
                    acquired = store.client.set(INIT_PASSWORD_LOCK, secrets.token_hex(4),
                                                nx=True, ex=15)
                except Exception:
                    acquired = True
                if not acquired:
                    # 其它 worker 正在初始化：短暂等待后读取它生成的密码
                    time.sleep(0.6)
                    raw = None
                    try:
                        raw = store.hget(CONFIG_HASH_KEY, "ADMIN_PASSWORD")
                    except Exception:
                        raw = None
                    if raw:
                        self.conf._invalidate_cache()
                        return "existing"
                self.conf.set_many({"ADMIN_PASSWORD": password},
                                   updated_by="system:auto-init")
                self.conf._invalidate_cache()
            path = self._write_initial_password_file(password)
            logger.warning("=" * 76)
            logger.warning("首次启动：已自动生成管理后台随机密码（用于替代默认弱口令）")
            logger.warning("  账号: %s", self.conf.adminUsername or "admin")
            logger.warning("  密码: %s", password)
            if path:
                logger.warning("  已保存到: %s（登录后请尽快修改密码并删除该文件）", path)
            logger.warning("=" * 76)
            return "generated"
        except Exception as exc:  # noqa: BLE001 - 初始化失败不应阻塞服务
            logger.error("自动生成管理密码失败: %s", exc)
            return "error"

    def warn_default_password(self):
        if str(self.conf.adminPassword) == "admin123":
            logger.warning("=" * 72)
            logger.warning("管理后台正在使用默认密码 admin123，公网部署存在安全风险！")
            logger.warning("请通过环境变量 ADMIN_PASSWORD 或管理后台「实时配置」修改密码。")
            logger.warning("=" * 72)

    # ------------------------------------------------------------------ #
    # IP 白名单
    # ------------------------------------------------------------------ #
    def client_ip(self, request):
        """获取客户端 IP。

        默认只信任 TCP 连接的真实地址；只有显式开启 ADMIN_TRUST_PROXY_HEADERS
        （部署在可信反向代理之后）时才读取 X-Forwarded-For，避免伪造请求头
        绕过登录限流与 IP 白名单。
        """
        try:
            if not bool(self.conf.adminTrustProxyHeaders):
                return request.remote_addr or ""
        except Exception:
            return request.remote_addr or ""
        forwarded = request.headers.get("X-Forwarded-For", "")
        if forwarded:
            return forwarded.split(",")[0].strip()
        return request.remote_addr or ""

    def allowed_ip(self, ip):
        raw = str(self.conf.adminAllowIps or "").strip()
        if not raw:
            return True
        try:
            address = ipaddress.ip_address(ip)
        except ValueError:
            return False
        for token in raw.split(","):
            token = token.strip()
            if not token:
                continue
            try:
                if address in ipaddress.ip_network(token, strict=False):
                    return True
            except ValueError:
                continue
        return False

    # ------------------------------------------------------------------ #
    # 登录限流
    # ------------------------------------------------------------------ #
    def lock_remaining(self, ip):
        """返回剩余锁定秒数，0 表示未锁定。"""
        max_attempts = int(self.conf.adminLoginMaxAttempts or 5)
        lock_seconds = int(self.conf.adminLoginLockSeconds or 60)
        try:
            if self.store.available:
                fails = int(self.store.get(self._fail_key(ip)) or 0)
            else:
                fails = _local_fail.get(ip, 0)
        except Exception:
            fails = 0
        if fails >= max_attempts:
            return lock_seconds
        return 0

    def _fail_key(self, ip):
        return "%s:%s" % (LOGIN_FAIL_KEY, ip)

    def record_login_failure(self, ip):
        lock_seconds = int(self.conf.adminLoginLockSeconds or 60)
        try:
            if self.store.available:
                key = self._fail_key(ip)
                count = self.store.client.incr(key)
                self.store.expire(key, lock_seconds)
                return int(count)
        except Exception as exc:
            logger.debug("记录登录失败次数失败: %s", exc)
        _local_fail[ip] = _local_fail.get(ip, 0) + 1
        return _local_fail[ip]

    def clear_login_failure(self, ip):
        try:
            if self.store.available:
                self.store.delete(self._fail_key(ip))
            _local_fail.pop(ip, None)
        except Exception:
            pass

    # ------------------------------------------------------------------ #
    # 登录 / 登出
    # ------------------------------------------------------------------ #
    def _password_version(self):
        """当前管理密码的指纹，用于「修改密码后旧会话立即失效」。"""
        return hashlib.sha256(str(self.conf.adminPassword or "").encode("utf-8")).hexdigest()[:16]

    def login(self, request, username, password):
        """校验账号密码并写入会话，返回 csrf token。"""
        ip = self.client_ip(request)
        if not self.allowed_ip(ip):
            raise AdminError("当前 IP 不在管理后台白名单内", code="ip_forbidden", status=403)
        if self.lock_remaining(ip) > 0:
            raise AdminError("尝试过于频繁，请稍后再试", code="rate_limited", status=429)
        expected_user = str(self.conf.adminUsername or "")
        expected_password = str(self.conf.adminPassword or "")
        if not expected_user or not expected_password:
            raise AdminError("管理后台未配置账号密码", code="not_configured", status=500)
        user_ok = hmac.compare_digest(str(username or ""), expected_user)
        password_ok = hmac.compare_digest(str(password or ""), expected_password)
        if not (user_ok and password_ok):
            fails = self.record_login_failure(ip)
            logger.warning("管理后台登录失败 ip=%s 次数=%s", ip, fails)
            if fails >= int(self.conf.adminLoginMaxAttempts or 5):
                raise AdminError("尝试过于频繁，请稍后再试", code="rate_limited", status=429)
            raise AdminError("用户名或密码错误", code="bad_credentials", status=401)
        self.clear_login_failure(ip)
        csrf = secrets.token_hex(24)
        session.clear()
        session["user"] = expected_user
        session["csrf"] = csrf
        session["login_at"] = int(time.time())
        session["ip"] = ip
        session["pwv"] = self._password_version()
        session.permanent = True
        try:
            if self.store.available:
                self.store.hset_json(LAST_LOGIN_HASH, expected_user, {
                    "username": expected_user,
                    "ip": ip,
                    "time": time.strftime("%Y-%m-%d %H:%M:%S"),
                })
        except Exception:
            pass
        logger.info("管理后台登录成功 user=%s ip=%s", expected_user, ip)
        return csrf

    def logout(self):
        session.clear()

    # ------------------------------------------------------------------ #
    # 会话校验
    # ------------------------------------------------------------------ #
    def session_valid(self, request):
        try:
            user = session.get("user")
            if not user:
                return False
            login_at = int(session.get("login_at") or 0)
            max_age = int(self.conf.adminSessionHours or 12) * 3600
            if login_at and time.time() - login_at > max_age:
                session.clear()
                return False
            if not self.allowed_ip(self.client_ip(request)):
                return False
            if str(user) != str(self.conf.adminUsername or ""):
                session.clear()
                return False
            # 管理密码被修改后，旧会话立即失效
            if session.get("pwv") and session.get("pwv") != self._password_version():
                session.clear()
                return False
            if self.lock_remaining(self.client_ip(request)) > 0:
                return False
            return True
        except Exception:
            return False

    @staticmethod
    def current_user():
        return session.get("user")

    @staticmethod
    def csrf_token():
        return session.get("csrf")

    def check_csrf(self, request):
        expected = session.get("csrf")
        provided = request.headers.get("X-CSRF-Token") or ""
        if not expected or not provided:
            return False
        return hmac.compare_digest(str(expected), str(provided))
