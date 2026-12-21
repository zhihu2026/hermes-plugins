"""Automatic structured session naming powered by Hermes auxiliary LLM.

Hooks into ``post_llm_call`` to generate concise ``领域｜具体任务`` titles for
human sessions across any Hermes profile, while strictly preserving manually
renamed sessions and filtering sensitive data.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import datetime
import hashlib
import json
import logging
import os
from pathlib import Path
import re
import sqlite3
import tempfile
import threading
import time
import unicodedata
import uuid
from typing import Any

LOG = logging.getLogger("session-auto-name")

ALLOWED_SOURCES = {
    "desktop",
    "gui",
    "local",
    "cli",
    "tui",
    "mobile",
    "yoooclaw_app",
    "feishu",
    "weixin",
    "telegram",
    "discord",
    "slack",
    "web",
}

DEFAULT_CONFIG: dict[str, Any] = {
    "enabled": True,
    "format": "domain_task",  # "domain_task" | "plain"
    "separator": "｜",
    "domains": [
        "开发",
        "运维",
        "架构",
        "产品",
        "设计",
        "文档",
        "写作",
        "调研",
        "数据",
        "飞书",
        "办公",
        "日程",
        "财务",
        "生活",
        "其他",
    ],
    "max_length": 32,
    "min_user_chars": 4,
    "max_retitle_user_turns": 3,
    "timeout": 20.0,
    "max_tokens": 160,
}

# Patterns redacted before sending snippets to the auxiliary LLM.
# Intentionally avoids blocking ordinary file paths, ports, or identifiers.
_REDACT_PATTERNS = (
    re.compile(r"(?i)\b(?:sk-[a-z0-9_-]{16,}|ghp_[a-z0-9]{20,}|gho_[a-z0-9]{20,}|AIza[0-9A-Za-z_-]{20,}|xox[baprs]-[0-9A-Za-z-]{10,})\b"),
    re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]{12,}"),
    re.compile(r"(?i)\b(?:api[_-]?key|access[_-]?token|refresh[_-]?token|secret|password|passwd|token)\s*[:=：]\s*['\"]?[^\s'\",;]{4,}['\"]?"),
    re.compile(r"(?:密钥|密码|口令|凭据|验证码)\s*[:=：]\s*[^\s,，。;；]{4,}"),
    re.compile(r"(?i)https?://[^/\s:@]+:[^/\s@]+@[^\s]+"),
    re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"),
    re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)"),
    re.compile(r"(?<!\d)[1-9]\d{5}(?:19|20)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])\d{3}[\dXx](?!\d)"),
    re.compile(r"(?<!\d)\d{16,19}(?!\d)"),
)

# Strict check on generated titles so no sensitive or noisy content lands in DB.
_UNSAFE_TITLE_RE = re.compile(
    r"(?i)"
    r"https?://|www\.|"
    r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}|"
    r"(?:\d{1,3}\.){3}\d{1,3}|"
    r"(?:^|\s)(?:/Users/|/home/|/etc/|/var/|C:\\)|"
    r"\b(?:sk-[a-z0-9_-]{12,}|ghp_[a-z0-9]{16,}|AIza[0-9A-Za-z_-]{16,}|bearer\s+\S+)\b|"
    r"(?:password|passwd|secret|api[_-]?key|token|密码|密钥|口令|凭据|验证码)\s*[:=：]|"
    r"(?<!\d)1[3-9]\d{9}(?!\d)|"
    r"(?<!\d)\d{15,}(?!\d)|"
    r"<[^>]+>|[\x00-\x1f\x7f\u200b-\u200f\u202a-\u202e\ufeff]"
)

_TRIVIAL_USER_RE = re.compile(
    r"^(?:好的?|继续|谢谢|你好|您好|确认|执行|可以|没问题|再试一次|没错|请继续|收到|同意|嗯+|哦+|ok|yes|no|thanks|thx|hello|hi|hey|continue|go ahead|[,.!，。！？?\s])+$",
    re.I,
)

_PLACEHOLDER_TITLE_RE = re.compile(
    r"^(?:新会话|未命名|默认会话|临时会话|测试会话|new\s+chat|new\s+session|untitled|hello|hi|你好|您好|bot\s+chat)$",
    re.I,
)

_ANSWER_SHAPED_RE = re.compile(
    r"^(?:好的[，,。！!]?\s*我|我来帮你|我可以|当然可以|抱歉|对不起|无法|请提供|请问|sure[,.!]|i can|i'm sorry|sorry[,.!]|here is|here's)",
    re.I,
)

_CONTEXT_FOOTER_RE = re.compile(
    r"\n+--- (?:Context Warnings|Attached Context) ---\n.*",
    re.DOTALL,
)

_PROMPT_EXAMPLES = frozenset(
    {
        "开发｜修复登录态刷新异常",
        "运维｜排查容器启动失败",
        "调研｜对比向量数据库方案",
        "修复登录态刷新异常",
        "排查容器启动失败",
    }
)


def get_hermes_root() -> Path:
    from hermes_constants import get_hermes_home

    return Path(get_hermes_home()).resolve()


def load_config(root: Path | None = None) -> dict[str, Any]:
    cfg = dict(DEFAULT_CONFIG)
    if root is None:
        return cfg
    path = root / "session-auto-name.json"
    if not path.is_file() or path.is_symlink():
        return cfg
    try:
        raw = json.loads(path.read_text(encoding="utf8"))
    except Exception as exc:
        LOG.warning("Failed to load %s (%s); using defaults", path, type(exc).__name__)
        return cfg
    if not isinstance(raw, dict):
        return cfg
    for key in DEFAULT_CONFIG:
        if key in raw and raw[key] is not None:
            cfg[key] = raw[key]
    return cfg


def clean_text(text: Any, limit: int = 1200) -> str:
    if not isinstance(text, str):
        return ""
    s = text.split("<memory-context>", 1)[0]
    s = _CONTEXT_FOOTER_RE.sub("", s)
    return s.strip()[:limit]


def redact_for_llm(text: str) -> str:
    redacted = text
    for pat in _REDACT_PATTERNS:
        redacted = pat.sub("[REDACTED]", redacted)
    return redacted


def is_trivial_message(text: str, min_chars: int = 4) -> bool:
    s = text.strip()
    if len(s) < min_chars:
        return True
    if s.startswith(("/", "[", "<")):
        return True
    return bool(_TRIVIAL_USER_RE.fullmatch(s))


def norm_title(name: str) -> str:
    return unicodedata.normalize("NFKC", " ".join((name or "").split())).casefold()


def is_safe_title(title: str) -> bool:
    if not title or "\n" in title or "\r" in title:
        return False
    return not _UNSAFE_TITLE_RE.search(title)


def extract_title_from_response(raw_text: str) -> str:
    """Parse JSON ``{"title": "..."}`` (including fenced JSON) or plain fallback."""
    if not isinstance(raw_text, str):
        return ""
    s = raw_text.strip()
    if not s:
        return ""
    fence = re.search(r"```(?:json)?\s*([\s\S]*?)```", s, re.I)
    if fence:
        s = fence.group(1).strip()
    if s.startswith("{"):
        try:
            obj = json.loads(s)
            if isinstance(obj, dict) and isinstance(obj.get("title"), str):
                return obj["title"].strip()
        except json.JSONDecodeError:
            m = re.search(r'"title"\s*:\s*"([^"\\]*(?:\\.[^"\\]*)*)"', s)
            if m:
                try:
                    return json.loads(f'"{m.group(1)}"').strip()
                except json.JSONDecodeError:
                    return m.group(1).strip()
    # Single-line plain text fallback
    first_line = s.splitlines()[0].strip()
    if first_line.startswith(("title:", "标题:", "标题：")):
        first_line = first_line.split(":", 1)[-1].split("：", 1)[-1].strip()
    return first_line.strip("\"'`「」《》 ")


def sanitize_title(raw_title: str, cfg: dict[str, Any]) -> str | None:
    """Validate and normalize a candidate title; return None if unusable."""
    if not raw_title:
        return None
    title = " ".join(raw_title.split()).strip(" 。.!！?？:：;；\"'`「」《》")
    if not title:
        return None

    sep = str(cfg.get("separator") or "｜")
    fmt = cfg.get("format", "domain_task")
    max_len = int(cfg.get("max_length") or 32)

    if fmt == "domain_task":
        # Normalize ASCII pipe to configured separator when formatted as domain|task
        if sep not in title and "|" in title:
            parts = [p.strip() for p in title.split("|", 1)]
            if len(parts) == 2 and parts[0] and parts[1]:
                title = f"{parts[0]}{sep}{parts[1]}"
        if sep in title:
            left, right = [p.strip() for p in title.split(sep, 1)]
            if not left or not right or len(left) > 12 or len(right) < 2:
                return None
            title = f"{left}{sep}{right}"

    if len(title) < 3 or len(title) > max_len:
        return None
    if _PLACEHOLDER_TITLE_RE.fullmatch(title):
        return None
    if _ANSWER_SHAPED_RE.search(title):
        return None
    if title in _PROMPT_EXAMPLES:
        return None
    if not is_safe_title(title):
        return None
    return title


def build_prompt_messages(
    turns: list[tuple[str, str]],
    cfg: dict[str, Any],
    current_title: str | None = None,
) -> list[dict[str, str]]:
    fmt = cfg.get("format", "domain_task")
    sep = str(cfg.get("separator") or "｜")
    max_len = int(cfg.get("max_length") or 32)
    domains = cfg.get("domains") or DEFAULT_CONFIG["domains"]
    domain_hint = "、".join(str(d) for d in domains[:18])

    if fmt == "domain_task":
        format_rule = (
            f"格式必须为「领域{sep}具体任务」，例如：开发{sep}修复登录态刷新异常、运维{sep}排查容器启动失败。"
            f"领域优先参考（可按实际主题微调，不超过 6 字）：{domain_hint}。"
        )
    else:
        format_rule = "直接输出简洁的主题短语，例如：修复登录态刷新异常、排查容器启动失败。"

    system_prompt = (
        "你是会话标题生成器。根据对话内容生成一个简短、准确、便于在多会话列表中一眼识别的标题。\n"
        f"- {format_rule}\n"
        f"- 长度控制在 4~{max_len} 字以内，语言与用户主要语言一致，末尾不加句号或感叹号。\n"
        "- 严禁包含任何密码、Token、API Key、手机号、邮箱、IP、URL、完整本地路径或个人隐私。\n"
        "- 不要回答用户问题，不要复读示例，不要输出解释。\n"
        "- 如果对话仅是寒暄、确认或无实质主题（如“你好”“继续”“收到”），返回空字符串。\n"
        '- 只输出 JSON：{"title": "..."}'
    )

    lines: list[str] = []
    if current_title and is_safe_title(current_title):
        lines.append(f"当前临时标题：{current_title}")
    for role, content in turns:
        label = "用户" if role == "user" else "助手"
        snippet = redact_for_llm(clean_text(content, 420 if role == "user" else 220))
        if snippet:
            lines.append(f"{label}：{snippet}")
    user_payload = "\n".join(lines)[:1600]
    return [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_payload},
    ]


def generate_title_with_llm(
    turns: list[tuple[str, str]],
    cfg: dict[str, Any],
    current_title: str | None = None,
) -> str | None:
    from agent.auxiliary_client import call_llm

    messages = build_prompt_messages(turns, cfg, current_title=current_title)
    if not messages[1]["content"].strip():
        return None
    try:
        response = call_llm(
            task="title_generation",
            messages=messages,
            max_tokens=int(cfg.get("max_tokens") or 160),
            temperature=None,
            timeout=float(cfg.get("timeout") or 20.0),
            reasoning_config={"enabled": False},
        )
        choices = getattr(response, "choices", None)
        if not choices:
            return None
        msg = choices[0].message
        raw = getattr(msg, "content", None) or ""
        candidate = extract_title_from_response(raw)
        return sanitize_title(candidate, cfg)
    except Exception as exc:
        LOG.warning("Auxiliary LLM title generation failed (%s)", type(exc).__name__)
        return None


def read_db(root: Path):
    db_path = root / "state.db"
    if db_path.is_symlink():
        raise PermissionError("state.db is symlink")
    db = sqlite3.connect(db_path.as_uri() + "?mode=ro", uri=True, timeout=2)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA query_only=ON")
    db.execute("BEGIN")
    return contextlib.closing(db)


def snapshot(db: sqlite3.Connection, sid: str) -> dict[str, Any] | None:
    row = db.execute(
        """
        SELECT id, profile_name, source, chat_type, title, title_source,
               hidden, pinned, archived, started_at, parent_session_id,
               end_reason, runtime_revision, runtime_generation
        FROM sessions WHERE id=?
        """,
        (sid,),
    ).fetchone()
    if not row or row["end_reason"] == "compression":
        return None

    seen: set[str] = set()
    cur = row
    prior_manual: list[tuple[str, str | None]] = []
    while True:
        if (
            not cur
            or cur["id"] in seen
            or len(seen) >= 64
            or cur["source"] not in ALLOWED_SOURCES
            or cur["chat_type"] not in ("dm", None, "private")
            or cur["hidden"]
            or cur["pinned"]
            or cur["archived"]
            or cur["title"] == "Bot Chat"
        ):
            return None
        seen.add(cur["id"])
        if not cur["parent_session_id"]:
            break
        cur = db.execute(
            """
            SELECT id, source, profile_name, chat_type, title, title_source,
                   started_at, end_reason, parent_session_id, hidden, pinned, archived
            FROM sessions WHERE id=?
            """,
            (cur["parent_session_id"],),
        ).fetchone()
        if not cur or cur["end_reason"] != "compression":
            return None
        if cur["title_source"] == "user":
            prior_manual.append((cur["id"], cur["title"]))

    rows = db.execute(
        """
        SELECT id, role, substr(content, 1, 1400) AS body
        FROM messages
        WHERE session_id=? AND role IN ('user', 'assistant')
        ORDER BY id ASC
        """,
        (sid,),
    ).fetchall()
    user_rows = [r for r in rows if r["role"] == "user"]
    if not user_rows:
        return None

    # Keep opening context + latest exchange so multi-turn sessions stay accurate.
    selected = rows[:4]
    if len(rows) > 4:
        tail_ids = {r["id"] for r in selected}
        for r in rows[-2:]:
            if r["id"] not in tail_ids:
                selected.append(r)

    turns = [(r["role"], clean_text(r["body"], 600)) for r in selected if clean_text(r["body"], 600)]
    last_user = user_rows[-1]
    return dict(
        row,
        mid=last_user["id"],
        user_turns=len(user_rows),
        text=clean_text(last_user["body"], 1200),
        turns=turns,
        root=cur["id"],
        start=cur["started_at"],
        prior_manual=prior_manual,
    )


def state_file_path(root: Path, root_sid: str) -> Path:
    folder = root / "session-title-history" / "auto"
    if folder.parent.is_symlink() or folder.is_symlink():
        raise PermissionError("history directory is symlink")
    folder.parent.mkdir(exist_ok=True, mode=0o700)
    folder.mkdir(exist_ok=True, mode=0o700)
    return folder / (hashlib.sha256(root_sid.encode()).hexdigest() + ".json")


def save_json_atomic(path: Path, data: dict[str, Any]) -> None:
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False, encoding="utf8") as out:
        json.dump(data, out, ensure_ascii=False, indent=2)
        out.flush()
        os.fsync(out.fileno())
    os.replace(out.name, path)


def make_unique_title(db: sqlite3.Connection, sid: str, started_at: float | None, base: str) -> str | None:
    used = {
        norm_title(r[0])
        for r in db.execute("SELECT title FROM sessions WHERE title IS NOT NULL AND id!=?", (sid,))
    }
    ts = started_at if isinstance(started_at, (int, float)) and started_at > 0 else time.time()
    stamp = datetime.datetime.fromtimestamp(ts).astimezone()
    for suffix in ("", " · %Y-%m-%d", " · %Y-%m-%d %H%M", " · %Y-%m-%d %H%M%S"):
        candidate = base + stamp.strftime(suffix)
        if norm_title(candidate) not in used:
            return candidate
    return None


def send_rename(root: Path, **params: Any) -> dict[str, Any]:
    from hermes_cli.gateway_client import connect_gateway
    from hermes_cli.gateway_runtime import discover_gateway_endpoint

    endpoint = discover_gateway_endpoint(root, timeout=2).endpoint
    if endpoint is None or str(endpoint.profile_id) != str(root):
        raise RuntimeError("no gateway")

    async def commit() -> dict[str, Any]:
        async with connect_gateway(endpoint=endpoint) as client:
            return await client.rpc("session.mutate", _timeout=8, **params)

    return asyncio.run(asyncio.wait_for(commit(), timeout=12))


def process(
    sid: str,
    text: str,
    *,
    root: Path | None = None,
    preview: bool = False,
    stop: threading.Event | None = None,
    llm_fn=generate_title_with_llm,
    rename_fn=send_rename,
) -> str:
    hermes_root = root.resolve() if root is not None else get_hermes_root()
    cfg = load_config(hermes_root)
    if not cfg.get("enabled", True):
        return "disabled"

    cleaned_input = clean_text(text, 1200)
    if is_trivial_message(cleaned_input, int(cfg.get("min_user_chars") or 4)):
        return "trivial"

    with read_db(hermes_root) as db:
        snap = snapshot(db, sid)
        if not snap or snap["text"] != cleaned_input:
            return "protected"

        path = state_file_path(hermes_root, snap["root"])
        st = json.loads(path.read_text(encoding="utf8")) if path.exists() else {}

        verified = {(e["id"], e["after"]) for e in st.get("history", []) if e.get("verified")}
        if any(entry not in verified for entry in snap["prior_manual"]):
            return "protected"

        old = snap["title"]
        source = snap["title_source"]
        owned = bool(st.get("last")) and st["last"] == old and source == "user"

        # Never overwrite a user-chosen title or a session whose title was manually changed.
        if not owned and (source not in (None, "llm", "derived") or (old and not source) or st.get("last")):
            return "protected"

        if st.get("mid") == snap["mid"]:
            return "duplicate"

        # Keep long-running SuperAgent sessions stable once named.
        max_retitle = int(cfg.get("max_retitle_user_turns") or 3)
        if owned and snap["user_turns"] > max_retitle:
            return "stable"

        turns = snap["turns"]
        current_for_prompt = old if source in ("llm", "derived") else None

    if stop and stop.is_set():
        return "stopped"

    candidate = llm_fn(turns, cfg, current_for_prompt)
    if not candidate:
        return "unchanged"

    if candidate == st.get("base") or candidate == old:
        return "unchanged"

    with read_db(hermes_root) as db:
        fresh = snapshot(db, sid)
        if not fresh or fresh["runtime_revision"] != snap["runtime_revision"] or fresh["title"] != old:
            return "changed"
        target = make_unique_title(db, sid, fresh["start"], candidate)
        if not target:
            return "collision"
        if preview:
            return target

    request_id = uuid.uuid4().hex
    event = {
        "id": sid,
        "before": old,
        "source": source,
        "after": target,
        "at": time.time(),
        "request": request_id,
        "verified": False,
    }
    st["history"] = (st.get("history", []) + [event])[-40:]
    save_json_atomic(path, st)

    if stop and stop.is_set():
        return "stopped"

    result = rename_fn(
        hermes_root,
        session_id=sid,
        operation="rename",
        payload={"title": target},
        request_id=request_id,
        expected_revision=snap["runtime_revision"],
        expected_generation=snap["runtime_generation"],
    )

    with read_db(hermes_root) as db:
        after = snapshot(db, sid)

    if (
        not after
        or after["title"] != target
        or after["title_source"] != "user"
        or result.get("title") != target
        or result.get("session_id") != sid
        or result.get("revision") != after["runtime_revision"]
    ):
        raise RuntimeError("unverified rename")

    event["verified"] = True
    st["mid"] = snap["mid"]
    st["base"] = candidate
    st["last"] = target
    save_json_atomic(path, st)
    return "renamed"


def register(ctx: Any) -> None:
    stop = threading.Event()
    ctx.on_unload(stop.set)
    lock = threading.Lock()

    def worker(sid: str, text: str) -> None:
        try:
            if stop.is_set():
                return
            root = get_hermes_root()
            # Brief wait so SQLite persists the completed turn before we snapshot it.
            for _ in range(6):
                with read_db(root) as db:
                    snap = snapshot(db, sid)
                if snap and snap["text"] == text:
                    break
                if stop.wait(0.25):
                    return
            with lock:
                if not stop.is_set():
                    outcome = process(sid, text, root=root, stop=stop)
                    LOG.info("auto-name %s (%s)", sid, outcome)
        except Exception as exc:
            LOG.warning("auto-name skipped (%s)", type(exc).__name__)

    def after(session_id: str | None = None, user_message: str | None = None, assistant_response: str | None = None, **kw: Any) -> None:
        cleaned = clean_text(user_message, 1200)
        if (
            not session_id
            or not assistant_response
            or not cleaned
            or ctx.in_delegated_child()
            or ctx.current_cron_execution()
            or kw.get("failed")
            or kw.get("interrupted")
            or stop.is_set()
        ):
            return
        context = contextvars.copy_context()
        job = threading.Thread(
            target=context.run,
            args=(worker, session_id, cleaned),
            daemon=True,
            name="session-auto-name",
        )
        job.start()
        # The managed worker may retire immediately after this turn in non-async CLI runs.
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            job.join(timeout=2.5)

    ctx.register_hook("post_llm_call", after)
