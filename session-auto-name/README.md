# Session Auto Name (`session-auto-name`)

Hermes Agent 后端钩子插件：在有效对话完成后，调用 Hermes 已配置的**辅助小模型（`auxiliary.title_generation`）**自动为会话生成结构化标题（默认 `领域｜具体任务`），适配单 Bot 多 Session 的 SuperAgent 长期工作流。

## 核心能力

- **辅助小模型驱动**：直接复用 Hermes `config.yaml` 中的 `auxiliary.title_generation` 配置，结合会话开场与最新对话上下文生成简洁、准确的标题（如 `开发｜修复登录态刷新异常`、`运维｜排查容器启动失败`），摆脱硬编码关键词规则。
- **全 Profile / 多入口支持**：支持 `default` 及任意自定义 Profile（如 `ops-agent`），覆盖 Desktop、CLI、TUI、飞书、微信、移动端等人工会话入口。
- **长期会话稳定防抖**：面向 SuperAgent 长期 Session，首次有意义对话命名后，仅在前几轮话题尚未定型时允许微调，超过阈值（默认 3 轮用户消息）自动锁定稳定，避免长会话标题反复跳变。
- **隐私脱敏与安全校验**：
  - 送往辅助小模型前自动将 API Key、Bearer Token、密码字段、手机号、身份证号、邮箱、含凭据 URL 等替换为 `[REDACTED]`，同时**不再误杀**普通文件路径、端口号或长英文标识符；
  - 写入前二次校验，拒绝包含敏感信息、URL/IP、绝对路径、占位词或回答式废话的标题。
- **严格保护手动命名与并发一致性**：
  - 绝不覆盖用户手动修改过的标题（含压缩链上游手动标题）；
  - 自动跳过 cron、子 Agent、置顶/隐藏/归档、压缩中间段及寒暄消息；
  - 重名时自动按会话创建时间追加日期/时间后缀去重；
  - 通过 Gateway RPC `session.mutate` 携带 `expected_revision` / `expected_generation` 乐观锁写入，并回读 `state.db` 校验，历史记录落盘至 `<HERMES_HOME>/session-title-history/auto/`。

## 可选配置

无需配置即可开箱使用。如需自定义，可在对应 Profile 目录下创建 `<HERMES_HOME>/session-auto-name.json`：

```json
{
  "enabled": true,
  "format": "domain_task",
  "separator": "｜",
  "domains": ["开发", "运维", "架构", "产品", "设计", "文档", "写作", "调研", "数据", "飞书", "办公", "日程", "财务", "生活", "其他"],
  "max_length": 32,
  "min_user_chars": 4,
  "max_retitle_user_turns": 3,
  "timeout": 20.0
}
```

- `format`：`"domain_task"`（默认 `领域｜具体任务`）或 `"plain"`（无前缀简洁短语）。
- `max_retitle_user_turns`：会话达到多少轮用户消息后不再自动改名，默认 `3`。

## 目录结构

```text
.
├── plugin.yaml                 # Hermes 插件元数据 (post_llm_call)
├── __init__.py                 # 自动命名核心逻辑与钩子注册
├── install.sh                  # 一键安装脚本
├── test_session_auto_name.py   # 单元测试
└── README.md                   # 说明文档
```

## 安装与使用

```bash
git clone https://github.com/zhihu2026/hermes-plugins.git
cd hermes-plugins/session-auto-name
chmod +x install.sh && ./install.sh
```

如需安装到指定 Profile（例如 `ops-agent`）：

```bash
HERMES_HOME="$HOME/.hermes/profiles/ops-agent" ./install.sh
```

安装完成后，如 Gateway 正在运行，执行 `hermes gateway restart` 使其生效。

## 卸载

```bash
hermes plugins disable session-auto-name
rm -rf ~/.hermes/plugins/session-auto-name
```

## License

[MIT + NO CLAUDE License (MITNC-1.0)](../LICENSE) (`LicenseRef-MITNC-1.0`)
