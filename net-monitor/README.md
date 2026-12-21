# Net & Resource Monitor (`net-monitor`)

Hermes Agent (macOS) 插件：在 **Hermes Desktop 底部状态栏** 实时监控本机 SSH 隧道/会话与 CPU、真实内存压力，支持安全停止进程、暂停/恢复 `launchd` 守护隧道，并为 Hermes Agent 注册只读诊断工具 `net_monitor_inspect`。

## 核心能力

- **底部状态栏紧凑展示**（零占侧边栏空间）：`● ↓1 ↑1 · CPU 19% · 内存 绿`，悬停查看入站/出站远控数量、远控软件数、空闲内存%与实时吞吐；内存压力变黄/红、新设备远程接入或 `launchd` SSH 隧道意外断开时弹出轻量提醒（5 分钟冷却防刷屏）。
- **Tab 1 — 远程控制（双向视角）**：
  - **谁在远程控制我（入站）**：精确解析 SSH 入站来源设备（自动结合 `~/.hermes/net-monitor-hosts.json`、`~/.ssh/config` 与 ARP 反查设备名）、macOS 屏幕共享 / VNC（`:5900`）入站、以及 **Hermes Webapp / API 远程入站（`:9119`/`:9120`/`:8642`）**；
  - **我在远程控制谁（出站）**：解析 SSH 出站隧道/会话、VNC 出站及 `-L`/`-R`/`-D` 端口映射；支持手动停止普通 SSH 与暂停/一键恢复 `launchd` 守护隧道；
  - **远控软件与通道**：自动识别运行中的 **UU远程、ToDesk、向日葵、RustDesk、AnyDesk、TeamViewer、Sunshine/Moonlight、WireGuard VPN、Cloudflare Tunnel**（区分在线信令与后台待命）。
- **自定义设备友好名（可选）**：可在本地创建 `~/.hermes/net-monitor-hosts.json` 映射局域网 IP 到设备代号（如 `{"192.168.1.10": "macbook"}`），入站/出站连接将直接显示友好设备名。
- **Tab 2 — CPU / 内存占用与“哪些可以关闭”**：
  - 采用 macOS 原生 `memory_pressure` 真实压力指标（绿/黄/红），避免被文件缓存误导；
  - 按主应用自动归并 Helper 子进程（如 Chrome、WeChat、Lark 等），同时单独识别 `PPID=1` 孤儿后台进程；
  - 三档分级建议与安全拦截：
    - **可安全关闭**：孤儿开发/脚本进程、闲置本地推理/容器；
    - **按需关闭**：高占用桌面应用（优先 `osascript quit` 原生优雅退出，3s 未退出提供 `SIGKILL` 二次选项）；
    - **系统/核心保护**：macOS 系统核心、Hermes Agent、Gateway、`magpie`、`cloudflared`、`cua-driver` 等前端隐藏按钮且后端 403 硬拦截。
- **Hermes Agent 只读工具 `net_monitor_inspect`**：在对话中直接问 Hermes「看看我电脑现在什么占 CPU/内存，哪些可以关闭」，Agent 可直接调用同一套实时数据进行分析。

## 目录结构

```text
.
├── plugin.yaml                 # Hermes 插件元数据
├── __init__.py                 # 注册 net_monitor_inspect 只读 Agent 工具
├── collector.py                # macOS 采集引擎、用途翻译与安全控制逻辑
├── dashboard/
│   ├── manifest.json           # Gateway 后端挂载清单
│   └── plugin_api.py           # FastAPI 路由 (/api/plugins/net-monitor/*)
├── desktop/
│   └── plugin.js               # Hermes Desktop 底部状态栏与双 Tab 弹窗 UI
└── install.sh                  # 一键安装脚本
```

## 安装与使用（macOS）

```bash
git clone https://github.com/zhihu2026/hermes-plugins.git
cd hermes-plugins/net-monitor
chmod +x install.sh && ./install.sh
```

安装完成后：
1. 如本机 Gateway 正在运行，执行 `hermes gateway restart` 挂载后端接口与 `net_monitor_inspect` 工具；若 `hermes dashboard` 作为独立服务运行，也需重启对应 dashboard 服务；
2. 若本机启用了多 profile 托管（`~/.hermes/profiles/*`），`install.sh` 会自动为所有子 profile 同步安装并启用后端，避免切到子 profile 时报 `404: Plugin not found`；
3. 在 Hermes Desktop 中按 `⌘K` → 运行 **`Reload desktop plugins`**，底部状态栏右侧即出现实时监控芯片，点击即可展开管理弹窗。

## 卸载

```bash
hermes plugins disable net-monitor
rm -rf ~/.hermes/plugins/net-monitor ~/.hermes/desktop-plugins/net-monitor
```

## License

[MIT + NO CLAUDE License (MITNC-1.0)](../LICENSE) (`LicenseRef-MITNC-1.0`)
