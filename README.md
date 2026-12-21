# Hermes Plugins

个人维护的 [Hermes Agent](https://hermes-agent.nousresearch.com/) 插件集合。每个插件独立存放在根目录下的同名子目录中，可按需单独安装与更新。

## 插件列表

| 插件目录 | 版本 | 平台 | 说明 |
|---|---|---|---|
| [`net-monitor`](./net-monitor/) | `0.4.0` | macOS | Hermes Desktop 底部状态栏双向远程控制监控（SSH / VNC / Hermes 远程接入 / 常见远控软件）、真实 CPU/内存压力分析、安全关闭建议与只读工具 `net_monitor_inspect` |
| [`session-auto-name`](./session-auto-name/) | `2.0.0` | 跨平台 | 基于 Hermes 辅助小模型（`auxiliary.title_generation`）的会话自动结构化命名插件，支持多 Profile、隐私脱敏、手动命名保护与长期会话防抖 |

## 目录规范

```text
hermes-plugins/
├── README.md
├── LICENSE
└── <plugin-id>/
    ├── README.md               # 插件说明、安装与卸载文档
    ├── plugin.yaml             # Hermes 插件元数据
    ├── __init__.py             # Agent 工具/钩子注册（可选）
    ├── dashboard/              # Gateway / Dashboard 后端路由（可选）
    ├── desktop/                # Hermes Desktop UI 插件（可选）
    └── install.sh              # 单插件一键安装脚本
```

## 快速安装

```bash
git clone https://github.com/zhihu2026/hermes-plugins.git
cd hermes-plugins/<plugin-id>
chmod +x install.sh && ./install.sh
```

以 `net-monitor` 为例：

```bash
cd hermes-plugins/net-monitor
chmod +x install.sh && ./install.sh
```

详细用法与配置见各插件目录下的 `README.md`。

## License

[MIT + NO CLAUDE License (MITNC-1.0)](./LICENSE) (`LicenseRef-MITNC-1.0`)
