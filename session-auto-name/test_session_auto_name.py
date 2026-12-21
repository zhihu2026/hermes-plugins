"""Unit and integration tests for session-auto-name plugin."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

MODULE_PATH = Path(__file__).resolve().parent / "__init__.py"
SPEC = importlib.util.spec_from_file_location("session_auto_name", MODULE_PATH)
assert SPEC and SPEC.loader
MOD = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MOD)


def _create_state_db(root: Path) -> Path:
    db_path = root / "state.db"
    conn = sqlite3.connect(db_path)
    conn.executescript(
        """
        CREATE TABLE sessions (
            id TEXT PRIMARY KEY,
            profile_name TEXT,
            source TEXT,
            chat_type TEXT,
            title TEXT,
            title_source TEXT,
            hidden INTEGER DEFAULT 0,
            pinned INTEGER DEFAULT 0,
            archived INTEGER DEFAULT 0,
            started_at REAL,
            parent_session_id TEXT,
            end_reason TEXT,
            runtime_revision INTEGER DEFAULT 1,
            runtime_generation INTEGER DEFAULT 1
        );
        CREATE TABLE messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id TEXT NOT NULL,
            role TEXT NOT NULL,
            content TEXT NOT NULL
        );
        """
    )
    conn.commit()
    conn.close()
    return db_path


class TestSanitizationAndRedaction(unittest.TestCase):
    def test_redact_preserves_paths_ports_and_identifiers(self) -> None:
        text = "帮我排查 /Users/dev/app/service_worker_manager.py 在 18642 端口启动报错"
        redacted = MOD.redact_for_llm(text)
        self.assertEqual(redacted, text)

    def test_redact_masks_secrets_and_pii(self) -> None:
        text = (
            "api_key=sk-proj1234567890abcdef token: abcdef123456 "
            "邮箱 test.user@example.com 手机 13812345678 "
            "链接 https://admin:s3cr3t@example.com/hook"
        )
        redacted = MOD.redact_for_llm(text)
        self.assertNotIn("sk-proj1234567890abcdef", redacted)
        self.assertNotIn("abcdef123456", redacted)
        self.assertNotIn("test.user@example.com", redacted)
        self.assertNotIn("13812345678", redacted)
        self.assertNotIn("s3cr3t", redacted)
        self.assertIn("[REDACTED]", redacted)

    def test_extract_title_from_json_fenced_and_plain(self) -> None:
        self.assertEqual(
            MOD.extract_title_from_response('{"title": "开发｜优化插件命名逻辑"}'),
            "开发｜优化插件命名逻辑",
        )
        self.assertEqual(
            MOD.extract_title_from_response('```json\n{"title": "运维｜检查磁盘告警"}\n```'),
            "运维｜检查磁盘告警",
        )
        self.assertEqual(
            MOD.extract_title_from_response("标题：调研｜对比多模型路由"),
            "调研｜对比多模型路由",
        )

    def test_sanitize_title_normalizes_and_rejects_bad_outputs(self) -> None:
        cfg = dict(MOD.DEFAULT_CONFIG)
        self.assertEqual(MOD.sanitize_title("开发 | 修复连接池泄漏。", cfg), "开发｜修复连接池泄漏")
        self.assertIsNone(MOD.sanitize_title("好的，我来帮你整理标题", cfg))
        self.assertIsNone(MOD.sanitize_title("开发｜修复登录态刷新异常", cfg))  # prompt example echo
        self.assertIsNone(MOD.sanitize_title("新会话", cfg))
        self.assertIsNone(MOD.sanitize_title("开发｜检查 /Users/alice/secret.env", cfg))
        self.assertIsNone(MOD.sanitize_title("开发｜联系 13812345678", cfg))

        plain_cfg = dict(MOD.DEFAULT_CONFIG, format="plain")
        self.assertEqual(MOD.sanitize_title("修复连接池泄漏", plain_cfg), "修复连接池泄漏")


class TestProcessIntegration(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.db_path = _create_state_db(self.root)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _insert_session(
        self,
        sid: str,
        *,
        profile_name: str = "ops-agent",
        source: str = "desktop",
        title: str | None = None,
        title_source: str | None = None,
        started_at: float = 1797241080.0,
    ) -> None:
        conn = sqlite3.connect(self.db_path)
        conn.execute(
            """
            INSERT INTO sessions (id, profile_name, source, chat_type, title, title_source, started_at)
            VALUES (?, ?, ?, 'dm', ?, ?, ?)
            """,
            (sid, profile_name, source, title, title_source, started_at),
        )
        conn.commit()
        conn.close()

    def _add_turn(self, sid: str, user_text: str, assistant_text: str = "已处理") -> None:
        conn = sqlite3.connect(self.db_path)
        conn.execute("INSERT INTO messages (session_id, role, content) VALUES (?, 'user', ?)", (sid, user_text))
        conn.execute("INSERT INTO messages (session_id, role, content) VALUES (?, 'assistant', ?)", (sid, assistant_text))
        conn.commit()
        conn.close()

    def _fake_rename(self, root: Path, **params) -> dict:
        sid = params["session_id"]
        title = params["payload"]["title"]
        conn = sqlite3.connect(root / "state.db")
        conn.execute(
            "UPDATE sessions SET title=?, title_source='user', runtime_revision=runtime_revision+1 WHERE id=?",
            (title, sid),
        )
        rev = conn.execute("SELECT runtime_revision FROM sessions WHERE id=?", (sid,)).fetchone()[0]
        conn.commit()
        conn.close()
        return {"session_id": sid, "title": title, "revision": rev}

    def test_multi_profile_and_path_message_renamed(self) -> None:
        sid = "sess-ops-1"
        self._insert_session(sid, profile_name="ops-agent", source="feishu")
        msg = "请检查 /etc/nginx/conf.d/app.conf 的 8080 端口反代配置"
        self._add_turn(sid, msg)

        outcome = MOD.process(
            sid,
            msg,
            root=self.root,
            llm_fn=lambda turns, cfg, cur: "运维｜检查 Nginx 反代配置",
            rename_fn=self._fake_rename,
        )
        self.assertEqual(outcome, "renamed")

        conn = sqlite3.connect(self.db_path)
        title, src = conn.execute("SELECT title, title_source FROM sessions WHERE id=?", (sid,)).fetchone()
        conn.close()
        self.assertEqual(title, "运维｜检查 Nginx 反代配置")
        self.assertEqual(src, "user")

    def test_manual_title_is_protected(self) -> None:
        sid = "sess-manual"
        self._insert_session(sid, title="我手动起的名字", title_source="user")
        msg = "帮我梳理一下季度 OKR 进度"
        self._add_turn(sid, msg)

        called = False

        def fail_if_called(*_args, **_kwargs):
            nonlocal called
            called = True
            return "办公｜梳理季度 OKR"

        outcome = MOD.process(sid, msg, root=self.root, llm_fn=fail_if_called, rename_fn=self._fake_rename)
        self.assertEqual(outcome, "protected")
        self.assertFalse(called)

    def test_duplicate_title_gets_date_suffix(self) -> None:
        self._insert_session("sess-existing", title="开发｜优化缓存策略", title_source="user")
        sid = "sess-new"
        self._insert_session(sid, started_at=1797241080.0)
        msg = "优化 Redis 缓存淘汰策略"
        self._add_turn(sid, msg)

        outcome = MOD.process(
            sid,
            msg,
            root=self.root,
            llm_fn=lambda turns, cfg, cur: "开发｜优化缓存策略",
            rename_fn=self._fake_rename,
        )
        self.assertEqual(outcome, "renamed")

        conn = sqlite3.connect(self.db_path)
        title = conn.execute("SELECT title FROM sessions WHERE id=?", (sid,)).fetchone()[0]
        conn.close()
        self.assertTrue(title.startswith("开发｜优化缓存策略 · "))

    def test_long_session_becomes_stable_after_turn_limit(self) -> None:
        sid = "sess-long"
        self._insert_session(sid)
        self._add_turn(sid, "帮我重构权限中间件")
        self.assertEqual(
            MOD.process(
                sid,
                "帮我重构权限中间件",
                root=self.root,
                llm_fn=lambda turns, cfg, cur: "开发｜重构权限中间件",
                rename_fn=self._fake_rename,
            ),
            "renamed",
        )

        # Add more turns exceeding default max_retitle_user_turns (3)
        self._add_turn(sid, "再补充单元测试覆盖边界")
        self._add_turn(sid, "顺便检查下性能压测数据")
        last_msg = "现在顺便帮我查下部署脚本参数"
        self._add_turn(sid, last_msg)

        outcome = MOD.process(
            sid,
            last_msg,
            root=self.root,
            llm_fn=lambda turns, cfg, cur: "运维｜检查部署脚本参数",
            rename_fn=self._fake_rename,
        )
        self.assertEqual(outcome, "stable")

    def test_trivial_message_skipped(self) -> None:
        sid = "sess-trivial"
        self._insert_session(sid)
        self._add_turn(sid, "继续")
        self.assertEqual(
            MOD.process(sid, "继续", root=self.root, llm_fn=lambda *_: "开发｜不应触发", rename_fn=self._fake_rename),
            "trivial",
        )

    def test_config_can_disable_plugin(self) -> None:
        (self.root / "session-auto-name.json").write_text(json.dumps({"enabled": False}), encoding="utf8")
        sid = "sess-disabled"
        self._insert_session(sid)
        self._add_turn(sid, "帮我写个自动发布脚本")
        self.assertEqual(
            MOD.process(
                sid,
                "帮我写个自动发布脚本",
                root=self.root,
                llm_fn=lambda *_: "开发｜编写自动发布脚本",
                rename_fn=self._fake_rename,
            ),
            "disabled",
        )


if __name__ == "__main__":
    unittest.main()
