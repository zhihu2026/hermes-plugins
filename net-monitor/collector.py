"""Shared macOS remote-control (inbound/outbound), CPU, memory pressure, and safe-to-close engine (v0.4.0)."""

from __future__ import annotations

import json
import os
import plistlib
import re
import signal
import socket
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

_CACHE_TTL_SECONDS = 2.5
_lock = threading.Lock()
_cached_at: float = 0.0
_cached_snapshot: dict[str, Any] | None = None
_prev_iface_counters: dict[str, tuple[int, int]] = {}
_prev_iface_ts: float = 0.0

_TCP_NAME_RE = re.compile(r"^(?P<addr>.+?)(?:\s+\((?P<state>[A-Z_]+)\))?$")
_APP_BUNDLE_RE = re.compile(r"/([^/\n]+?)\.app(?:/|$)")
_CPU_LINE_RE = re.compile(
    r"CPU usage:\s*(?P<user>[\d.]+)%\s*user,\s*(?P<sys>[\d.]+)%\s*sys,\s*(?P<idle>[\d.]+)%\s*idle"
)
_MEM_FREE_RE = re.compile(r"System-wide memory free percentage:\s*(\d+)%")
_ARP_LINE_RE = re.compile(r"^(?P<host>\S+)\s+\((?P<ip>\d+\.\d+\.\d+\.\d+)\)")

_PROTECTED_NAMES = frozenset({
    "kernel_task", "launchd", "windowserver", "loginwindow", "finder", "dock",
    "controlcenter", "systemuiserver", "cfprefsd", "mds", "mds_stores",
    "coreaudiod", "bluetoothd", "airportd", "usereventagent", "distnoted",
    "trustd", "securityd", "opendirectoryd", "notifyd", "powerd", "logd",
    "hermes agent", "hermes", "magpie", "cloudflared", "cuadriver", "cua-driver",
    "ssh", "sshd", "sshd-sess",
})

_ORPHAN_DEV_CMDS = frozenset({
    "node", "python", "python3", "python3.11", "python3.12", "python3.13", "python3.14",
    "uvicorn", "gunicorn", "vite", "next-server", "tsx", "ts-node", "ruby", "bun", "deno",
})

_IDLE_AI_OR_CONTAINER_NAMES = frozenset({
    "ollama", "llama-server", "llama-cli", "docker", "com.docker.backend", "orbstack",
})

_KNOWN_PORT_LABELS = {
    "8642": "Hermes API",
    "18642": "Hermes 反向 API",
    "28642": "Hermes Peer API",
    "9119": "Hermes Webapp",
    "9120": "Hermes Webapp",
    "19120": "Hermes 反向 Webapp",
    "1933": "OpenViking",
    "3425": "Magpie",
    "5900": "屏幕共享/VNC",
    "22": "SSH",
}

_HERMES_REMOTE_PORTS = frozenset({"9119", "9120", "8642"})

# Remote-control apps signature table: (id, display_name, match_tokens, role_hint)
_REMOTE_APPS: list[tuple[str, str, tuple[str, ...], str]] = [
    ("uuremote", "UU远程", ("uuremote.app", "uuremotedaemon", "uuremoteserver", "uuremoteservice"), "both"),
    ("todesk", "ToDesk", ("todesk.app", "todesk_service"), "both"),
    ("sunlogin", "向日葵", ("sunlogin", "oray"), "both"),
    ("rustdesk", "RustDesk", ("rustdesk",), "both"),
    ("anydesk", "AnyDesk", ("anydesk",), "both"),
    ("teamviewer", "TeamViewer", ("teamviewer",), "both"),
    ("sunshine", "Sunshine 串流", ("sunshine",), "inbound"),
    ("moonlight", "Moonlight 串流", ("moonlight",), "outbound"),
    ("wireguard", "WireGuard VPN", ("wireguard.app",), "tunnel"),
    ("cloudflared", "Cloudflare Tunnel", ("cloudflared",), "inbound"),
]


def _run_cmd(args: list[str], timeout: float = 3.0) -> str:
    try:
        proc = subprocess.run(
            args, capture_output=True, text=True, timeout=timeout, check=False
        )
        return proc.stdout or ""
    except (OSError, subprocess.SubprocessError):
        return ""


def _load_device_name_map() -> dict[str, str]:
    """Build IP/alias -> friendly device name from optional local hosts JSON, ~/.ssh/config, and ARP."""
    mapping: dict[str, str] = {}

    arp_out = _run_cmd(["arp", "-a"], timeout=2.0)
    for line in arp_out.splitlines():
        m = _ARP_LINE_RE.match(line.strip())
        if m:
            host, ip = m.group("host"), m.group("ip")
            if host and host != "?":
                mapping[ip] = host

    ssh_cfg = Path.home() / ".ssh" / "config"
    if ssh_cfg.is_file():
        try:
            cur_host: str | None = None
            for raw in ssh_cfg.read_text(encoding="utf-8", errors="ignore").splitlines():
                line = raw.strip()
                if not line or line.startswith("#"):
                    continue
                parts = line.split(None, 1)
                if len(parts) != 2:
                    continue
                k, v = parts[0].lower(), parts[1].strip()
                if k == "host" and "*" not in v:
                    cur_host = v.split()[0]
                elif k == "hostname" and cur_host:
                    mapping[v] = cur_host
                    mapping[cur_host] = cur_host
        except OSError:
            pass

    hermes_home = Path(os.getenv("HERMES_HOME") or (Path.home() / ".hermes"))
    hosts_file = hermes_home / "net-monitor-hosts.json"
    if hosts_file.is_file():
        try:
            data = json.loads(hosts_file.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                for k, v in data.items():
                    if isinstance(k, str) and isinstance(v, str) and k.strip() and v.strip():
                        mapping[k.strip()] = v.strip()
        except Exception:
            pass

    return mapping


def _resolve_device(ip_or_host: str, device_map: dict[str, str]) -> tuple[str, str]:
    """Return (friendly_name, raw_host) cleanly without nested parentheses."""
    raw = (ip_or_host or "").strip()
    if not raw:
        return "未知设备", ""
    host = raw.rsplit("@", 1)[-1]
    if host.startswith("[") and "]" in host:
        host = host[1:host.index("]")]
    elif ":" in host and host.count(":") == 1:
        host = host.split(":", 1)[0]

    friendly = device_map.get(host) or device_map.get(raw)
    if friendly:
        # Clean redundant "(host)" if already inside friendly
        clean_name = friendly.replace(f"({host})", "").strip()
        return clean_name or friendly, host
    return host, host


def _format_device_display(name: str, host: str) -> str:
    if not host or name == host or host in name:
        return name
    return f"{name} · {host}"


def _parse_ssh_cmdline(args: str) -> tuple[str, list[str], str]:
    tokens = args.split()
    forwards: list[str] = []
    i = 1
    target = ""
    while i < len(tokens):
        tok = tokens[i]
        if tok in ("-L", "-R", "-D") and i + 1 < len(tokens):
            forwards.append(f"{tok} {tokens[i + 1]}")
            i += 2
            continue
        if tok in ("-o", "-i", "-p", "-F", "-J", "-W", "-b", "-c", "-l") and i + 1 < len(tokens):
            i += 2
            continue
        if not tok.startswith("-") and not target:
            target = tok
        i += 1
    mode = "tunnel" if forwards else "session"
    return mode, forwards, target


def _describe_forward(fw: str) -> str:
    parts = fw.split(None, 1)
    if len(parts) != 2:
        return fw
    flag, spec = parts
    segs = spec.split(":")
    if flag == "-R" and len(segs) >= 3:
        remote_port = segs[-3] if len(segs) == 4 else segs[0]
        local_port = segs[-1]
        label = _KNOWN_PORT_LABELS.get(remote_port) or _KNOWN_PORT_LABELS.get(local_port)
        base = f"反向 :{local_port} → 远端 :{remote_port}"
        return f"{base}（{label}）" if label else base
    if flag == "-L" and len(segs) >= 3:
        local_port = segs[-3] if len(segs) == 4 else segs[0]
        remote_port = segs[-1]
        label = _KNOWN_PORT_LABELS.get(local_port) or _KNOWN_PORT_LABELS.get(remote_port)
        base = f"本地 :{local_port} → 远端 :{remote_port}"
        return f"{base}（{label}）" if label else base
    if flag == "-D":
        return f"SOCKS5 动态代理：{spec}"
    return fw


def _discover_launchd_ssh_agents() -> list[dict[str, Any]]:
    agents_dir = Path.home() / "Library" / "LaunchAgents"
    found: list[dict[str, Any]] = []
    if not agents_dir.is_dir():
        return found
    for plist_path in sorted(agents_dir.glob("*.plist")):
        try:
            with plist_path.open("rb") as f:
                data = plistlib.load(f)
        except Exception:
            continue
        prog_args = data.get("ProgramArguments")
        if not isinstance(prog_args, list) or not prog_args:
            continue
        exe = str(prog_args[0]).rsplit("/", 1)[-1]
        if exe != "ssh":
            continue
        label = str(data.get("Label") or plist_path.stem)
        cmdline = " ".join(str(x) for x in prog_args)
        mode, forwards, target = _parse_ssh_cmdline(cmdline)
        found.append({
            "label": label,
            "plist_path": str(plist_path),
            "mode": mode,
            "forwards": forwards,
            "target": target,
            "keep_alive": bool(data.get("KeepAlive")),
        })
    return found


def _collect_ps_rows() -> list[dict[str, Any]]:
    """Collect process rows with BOTH exact executable path (`comm`) and full `args`."""
    comm_out = _run_cmd(["ps", "-axo", "pid=,comm="])
    comm_by_pid: dict[int, str] = {}
    for line in comm_out.splitlines():
        line = line.strip()
        if not line:
            continue
        parts = line.split(None, 1)
        if len(parts) == 2 and parts[0].isdigit():
            comm_by_pid[int(parts[0])] = parts[1].strip()

    out = _run_cmd(["ps", "-axo", "pid=,ppid=,uid=,%cpu=,%mem=,rss=,etime=,args="])
    rows: list[dict[str, Any]] = []
    for line in out.splitlines():
        line = line.strip()
        if not line:
            continue
        parts = line.split(None, 7)
        if len(parts) < 8:
            continue
        try:
            pid = int(parts[0])
            ppid = int(parts[1])
            uid = int(parts[2])
            cpu = float(parts[3])
            mem = float(parts[4])
            rss_kb = int(parts[5])
        except ValueError:
            continue
        etime = parts[6]
        args = parts[7]
        exe_path = comm_by_pid.get(pid) or args.split()[0]
        comm = exe_path.rsplit("/", 1)[-1]
        rows.append({
            "pid": pid,
            "ppid": ppid,
            "uid": uid,
            "cpu": cpu,
            "mem": mem,
            "rss_mb": round(rss_kb / 1024.0, 1),
            "etime": etime,
            "exe_path": exe_path,
            "comm": comm,
            "args": args,
        })
    return rows


def _hermes_protected_pids(ps_rows: list[dict[str, Any]]) -> set[int]:
    my_pid = os.getpid()
    ppid_map = {r["pid"]: r["ppid"] for r in ps_rows}
    children_map: dict[int, list[int]] = {}
    for r in ps_rows:
        children_map.setdefault(r["ppid"], []).append(r["pid"])

    protected = {my_pid}
    cur = my_pid
    for _ in range(12):
        parent = ppid_map.get(cur)
        if not parent or parent <= 1 or parent in protected:
            break
        protected.add(parent)
        cur = parent
    stack = [my_pid]
    while stack:
        node = stack.pop()
        for ch in children_map.get(node, []):
            if ch not in protected:
                protected.add(ch)
                stack.append(ch)
    return protected


def _is_protected_row(row: dict[str, Any], my_uid: int, hermes_pids: set[int]) -> tuple[bool, str]:
    if row["pid"] in hermes_pids:
        return True, "Hermes 本地网关核心进程"
    if row["uid"] != my_uid:
        return True, "系统或其他用户进程"
    exe = row["exe_path"]
    if exe.startswith(("/System/", "/usr/libexec/", "/sbin/", "/usr/sbin/")):
        return True, "macOS 系统核心组件"
    comm_low = row["comm"].lower()
    args_low = row["args"].lower()
    if comm_low in _PROTECTED_NAMES:
        return True, "系统或核心基础设施"
    if "hermes agent.app" in exe.lower() or "hermes.app" in exe.lower() or "/.hermes/" in args_low or "magpie.app" in exe.lower():
        return True, "Hermes / Magpie 核心基础设施"
    if "cloudflared" in exe.lower() or "cua-driver" in exe.lower():
        return True, "本地远程通道 / CUA 驱动"
    return False, ""


def _sample_system_resources() -> dict[str, Any]:
    top_out = _run_cmd(["top", "-l", "1", "-n", "0", "-s", "0"], timeout=4.0)
    cpu_user, cpu_sys, cpu_idle = 0.0, 0.0, 100.0
    for line in top_out.splitlines():
        m = _CPU_LINE_RE.search(line)
        if m:
            cpu_user = float(m.group("user"))
            cpu_sys = float(m.group("sys"))
            cpu_idle = float(m.group("idle"))
            break
    cpu_total = round(max(0.0, min(100.0, cpu_user + cpu_sys)), 1)

    cores_raw = _run_cmd(["sysctl", "-n", "hw.ncpu"]).strip()
    cpu_cores = int(cores_raw) if cores_raw.isdigit() else (os.cpu_count() or 1)

    mp_out = _run_cmd(["memory_pressure"], timeout=3.0)
    free_pct = 50
    m_free = _MEM_FREE_RE.search(mp_out)
    if m_free:
        free_pct = int(m_free.group(1))
    if free_pct >= 30:
        level, level_zh = "green", "绿"
    elif free_pct >= 15:
        level, level_zh = "yellow", "黄"
    else:
        level, level_zh = "red", "红"

    memsize_raw = _run_cmd(["sysctl", "-n", "hw.memsize"]).strip()
    total_gb = round(int(memsize_raw) / (1024 ** 3), 1) if memsize_raw.isdigit() else 0.0

    return {
        "cpu_total_pct": cpu_total,
        "cpu_user_pct": round(cpu_user, 1),
        "cpu_sys_pct": round(cpu_sys, 1),
        "cpu_idle_pct": round(cpu_idle, 1),
        "cpu_cores": cpu_cores,
        "memory_free_pct": free_pct,
        "memory_used_pct": max(0, 100 - free_pct),
        "memory_pressure": level,
        "memory_pressure_zh": level_zh,
        "memory_total_gb": total_gb,
    }


def _collect_processes_and_recommendations(ps_rows: list[dict[str, Any]], total_mem_gb: float) -> list[dict[str, Any]]:
    my_uid = os.getuid()
    hermes_pids = _hermes_protected_pids(ps_rows)
    total_mem_mb = max(1024.0, total_mem_gb * 1024.0)

    groups: dict[str, dict[str, Any]] = {}
    for row in ps_rows:
        # Use exact executable path (`exe_path`) to avoid false matches on .app in script args
        m_app = _APP_BUNDLE_RE.search(row["exe_path"])
        protected, prot_reason = _is_protected_row(row, my_uid, hermes_pids)

        if m_app:
            app_name = m_app.group(1)
            base_app = re.sub(r"\s*Helper(\s*\([^)]+\))?$", "", app_name).strip()
            key = f"app:{base_app}"
            g = groups.get(key)
            if g is None:
                g = {
                    "key": key,
                    "kind": "app",
                    "name": base_app,
                    "app_name": base_app,
                    "main_pid": row["pid"],
                    "pids": [],
                    "cpu_pct": 0.0,
                    "rss_mb": 0.0,
                    "etime": row["etime"],
                    "protected": False,
                    "prot_reason": "",
                    "is_orphan": False,
                    "comm": row["comm"],
                }
                groups[key] = g
            g["pids"].append(row["pid"])
            g["cpu_pct"] += row["cpu"]
            g["rss_mb"] += row["rss_mb"]
            if row["pid"] < g["main_pid"]:
                g["main_pid"] = row["pid"]
                g["etime"] = row["etime"]
            if protected:
                g["protected"] = True
                g["prot_reason"] = prot_reason
        else:
            comm_low = row["comm"].lower()
            is_orphan_dev = (row["ppid"] == 1 and not protected and comm_low in _ORPHAN_DEV_CMDS)
            is_idle_ai = (not protected and any(tok in comm_low for tok in _IDLE_AI_OR_CONTAINER_NAMES))
            if not is_orphan_dev and not is_idle_ai and row["rss_mb"] < 30.0 and row["cpu"] < 2.0:
                continue
            key = f"pid:{row['pid']}"
            groups[key] = {
                "key": key,
                "kind": "process",
                "name": row["comm"],
                "app_name": None,
                "main_pid": row["pid"],
                "pids": [row["pid"]],
                "cpu_pct": row["cpu"],
                "rss_mb": row["rss_mb"],
                "etime": row["etime"],
                "protected": protected,
                "prot_reason": prot_reason,
                "is_orphan": is_orphan_dev,
                "is_idle_ai": is_idle_ai,
                "comm": row["comm"],
                "args_preview": row["args"][:120],
            }

    items: list[dict[str, Any]] = []
    for g in groups.values():
        rss_mb = round(g["rss_mb"], 1)
        cpu_pct = round(g["cpu_pct"], 1)
        mem_pct = round(min(100.0, (rss_mb / total_mem_mb) * 100.0), 1)
        if rss_mb < 25.0 and cpu_pct < 2.0 and not g.get("is_orphan"):
            continue

        if g["protected"]:
            tier = "protected"
            reason = g["prot_reason"] or "系统或核心服务，禁止关闭"
            can_stop = False
        elif g.get("is_orphan"):
            tier = "safe"
            reason = f"疑似孤儿后台进程 (PPID=1，运行 {g['etime']})，可安全关闭释放 {rss_mb} MB"
            can_stop = True
        elif g.get("is_idle_ai"):
            tier = "safe"
            reason = f"本地模型/容器后台常驻，暂不用时可关闭释放 {rss_mb} MB"
            can_stop = True
        elif g["kind"] == "app":
            tier = "caution"
            if rss_mb >= 800 or cpu_pct >= 25:
                reason = f"资源占用偏高（{rss_mb} MB / CPU {cpu_pct}%），可关闭多余标签页或暂不用时退出"
            else:
                reason = f"桌面应用（{len(g['pids'])} 进程，{rss_mb} MB），暂不用时可优雅退出"
            can_stop = True
        else:
            tier = "caution"
            reason = f"用户后台进程（PID {g['main_pid']}，{rss_mb} MB），确认无任务后可停止"
            can_stop = True

        items.append({
            "key": g["key"],
            "kind": g["kind"],
            "name": g["name"],
            "app_name": g["app_name"],
            "pid": g["main_pid"],
            "pids": g["pids"][:20],
            "process_count": len(g["pids"]),
            "cpu_pct": cpu_pct,
            "rss_mb": rss_mb,
            "mem_pct": mem_pct,
            "etime": g["etime"],
            "tier": tier,
            "reason": reason,
            "can_stop": can_stop,
            "args_preview": g.get("args_preview", ""),
        })

    items.sort(key=lambda x: (x["rss_mb"], x["cpu_pct"]), reverse=True)
    return items[:25]


def _collect_remote_controls(ps_rows: list[dict[str, Any]], device_map: dict[str, str]) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]], dict[str, int]]:
    """Collect unified remote-control view: inbound (who controls me) + outbound (who I control) + channels."""
    out = _run_cmd(["lsof", "-nP", "-iTCP"])
    ps_by_pid = {r["pid"]: r for r in ps_rows}
    launchd_agents = _discover_launchd_ssh_agents()
    my_uid = os.getuid()

    ssh_by_pid: dict[int, dict[str, Any]] = {}
    extra_inbound: list[dict[str, Any]] = []
    extra_outbound: list[dict[str, Any]] = []
    seen_sockets: set[tuple[int, str, str]] = set()
    seen_extra: set[tuple[str, str, str]] = set()
    pid_ext_conns: dict[int, int] = {}
    total_established = 0
    total_listening = 0
    total_ssh_conn = 0

    for line in out.splitlines()[1:]:
        parts = line.split()
        if len(parts) < 9:
            continue
        command = parts[0]
        try:
            pid = int(parts[1])
        except ValueError:
            continue
        name_part = " ".join(parts[8:])
        m = _TCP_NAME_RE.match(name_part)
        if not m:
            continue
        addr = m.group("addr")
        state = (m.group("state") or "").upper()

        # Deduplicate duplicated file descriptors pointing to the same TCP socket
        sock_key = (pid, addr, state)
        if sock_key in seen_sockets:
            continue
        seen_sockets.add(sock_key)

        if state == "ESTABLISHED":
            total_established += 1
            if "->" in addr:
                local_ep, remote_ep = addr.split("->", 1)
                local_port = local_ep.rsplit(":", 1)[-1]
                remote_ip = remote_ep.rsplit(":", 1)[0]
                is_loopback_remote = remote_ip in ("127.0.0.1", "::1", "[::1]")
                if not is_loopback_remote:
                    pid_ext_conns[pid] = pid_ext_conns.get(pid, 0) + 1

                # 1) macOS Screen Sharing / VNC (:5900)
                if local_port == "5900" and not is_loopback_remote:
                    vk = ("vnc-in", remote_ip, command)
                    if vk not in seen_extra:
                        seen_extra.add(vk)
                        dname, dhost = _resolve_device(remote_ip, device_map)
                        extra_inbound.append({
                            "id": f"vnc:in:{pid}:{remote_ip}",
                            "direction": "inbound",
                            "protocol": "屏幕共享",
                            "device_name": dname,
                            "device_host": dhost,
                            "title": f"{_format_device_display(dname, dhost)} · 屏幕共享接入",
                            "purpose": "通过 macOS 屏幕共享 / VNC (:5900) 实时查看或操控本机桌面",
                            "pid": pid,
                            "status": "running",
                            "established": 1,
                            "can_stop": False,
                            "stop_kind": None,
                        })
                elif remote_ep.endswith(":5900"):
                    vk = ("vnc-out", remote_ip, command)
                    if vk not in seen_extra:
                        seen_extra.add(vk)
                        dname, dhost = _resolve_device(remote_ip, device_map)
                        extra_outbound.append({
                            "id": f"vnc:out:{pid}:{remote_ip}",
                            "direction": "outbound",
                            "protocol": "屏幕共享",
                            "device_name": dname,
                            "device_host": dhost,
                            "title": f"屏幕共享控制 → {_format_device_display(dname, dhost)}",
                            "purpose": f"通过 VNC (:5900) 远程操控 {_format_device_display(dname, dhost)}",
                            "pid": pid,
                            "status": "running",
                            "established": 1,
                            "can_stop": ps_by_pid.get(pid, {}).get("uid") == my_uid,
                            "stop_kind": "process",
                        })

                # 2) Hermes Remote Desktop / Webapp / API inbound from another device
                elif local_port in _HERMES_REMOTE_PORTS and not is_loopback_remote:
                    hk = ("hermes-in", remote_ip, local_port)
                    if hk not in seen_extra:
                        seen_extra.add(hk)
                        dname, dhost = _resolve_device(remote_ip, device_map)
                        port_label = _KNOWN_PORT_LABELS.get(local_port, f":{local_port}")
                        extra_inbound.append({
                            "id": f"hermes:in:{remote_ip}:{local_port}",
                            "direction": "inbound",
                            "protocol": "Hermes",
                            "device_name": dname,
                            "device_host": dhost,
                            "title": f"{_format_device_display(dname, dhost)} · Hermes 远程接入",
                            "purpose": f"远程设备正连接本机 {port_label} (:{local_port}) 查看或调度本机 Agent",
                            "pid": pid,
                            "status": "running",
                            "established": 1,
                            "can_stop": False,
                            "stop_kind": None,
                        })
        elif state == "LISTEN":
            total_listening += 1

        cmd_low = command.lower()
        if cmd_low in ("ssh", "sshd", "sshd-sess") or cmd_low.startswith("ssh"):
            entry = ssh_by_pid.get(pid)
            if entry is None:
                ps_row = ps_by_pid.get(pid, {})
                full_args = ps_row.get("args", command)
                etime = ps_row.get("etime", "")
                is_inbound = cmd_low.startswith("sshd")
                if is_inbound:
                    mode, forwards, target = "inbound", [], ""
                else:
                    mode, forwards, target = _parse_ssh_cmdline(full_args)
                entry = {
                    "pid": pid,
                    "command": command,
                    "direction": "inbound" if is_inbound else "outbound",
                    "protocol": "SSH",
                    "mode": mode,
                    "target": target,
                    "source_ip": "",
                    "forwards": forwards,
                    "forward_descriptions": [_describe_forward(f) for f in forwards],
                    "established": 0,
                    "listen_ports": [],
                    "peers": [],
                    "etime": etime,
                    "status": "running",
                    "managed_by": None,
                    "launchd_label": None,
                    "plist_path": None,
                    "can_stop": ps_row.get("uid") == my_uid,
                    "stop_kind": "ssh",
                }
                ssh_by_pid[pid] = entry
            if state == "ESTABLISHED":
                entry["established"] += 1
                total_ssh_conn += 1
                if "->" in addr:
                    local_ep, remote_ep = addr.split("->", 1)
                    if remote_ep not in entry["peers"] and len(entry["peers"]) < 6:
                        entry["peers"].append(remote_ep)
                    if entry["direction"] == "inbound" and local_ep.endswith(":22") and not remote_ep.startswith("127.0.0.1:"):
                        entry["source_ip"] = remote_ep.rsplit(":", 1)[0]
                    elif entry["direction"] == "outbound" and not entry["target"] and remote_ep.endswith(":22"):
                        entry["target"] = remote_ep.rsplit(":", 1)[0]
            elif state == "LISTEN":
                if addr not in entry["listen_ports"] and len(entry["listen_ports"]) < 6:
                    entry["listen_ports"].append(addr)

    # Match outbound SSH to LaunchAgents and keep paused ones visible
    matched_labels: set[str] = set()
    for agent in launchd_agents:
        for entry in ssh_by_pid.values():
            if entry["direction"] == "outbound" and entry["target"] == agent["target"] and set(agent["forwards"]).issubset(set(entry["forwards"])):
                entry["managed_by"] = "launchd"
                entry["launchd_label"] = agent["label"]
                entry["plist_path"] = agent["plist_path"]
                matched_labels.add(agent["label"])
                break

    ssh_items = list(ssh_by_pid.values())
    for agent in launchd_agents:
        if agent["label"] not in matched_labels:
            ssh_items.append({
                "pid": None,
                "command": "ssh",
                "direction": "outbound",
                "protocol": "SSH",
                "mode": agent["mode"],
                "target": agent["target"],
                "source_ip": "",
                "forwards": agent["forwards"],
                "forward_descriptions": [_describe_forward(f) for f in agent["forwards"]],
                "established": 0,
                "listen_ports": [],
                "peers": [],
                "etime": "",
                "status": "paused",
                "managed_by": "launchd",
                "launchd_label": agent["label"],
                "plist_path": agent["plist_path"],
                "can_stop": True,
                "stop_kind": "ssh",
            })

    for item in ssh_items:
        if item["direction"] == "inbound":
            src = item["source_ip"] or (item["peers"][0] if item["peers"] else "")
            dname, dhost = _resolve_device(src, device_map)
            display = _format_device_display(dname, dhost)
            item["device_name"] = dname
            item["device_host"] = dhost
            if item["listen_ports"]:
                ports_txt = "、".join(
                    f":{p.rsplit(':', 1)[-1]}" + (f" ({_KNOWN_PORT_LABELS[p.rsplit(':', 1)[-1]]})" if p.rsplit(":", 1)[-1] in _KNOWN_PORT_LABELS else "")
                    for p in item["listen_ports"][:4]
                )
                item["title"] = f"{display} · SSH 反向隧道"
                item["purpose"] = f"向本机映射端口：{ports_txt}"
                item["mode"] = "tunnel"
            else:
                item["title"] = f"{display} · SSH 远程登录"
                item["purpose"] = f"正在通过 SSH 远程执行命令或保持会话"
                item["mode"] = "session"
        else:
            dname, dhost = _resolve_device(item["target"], device_map)
            display = _format_device_display(dname, dhost)
            item["device_name"] = dname
            item["device_host"] = dhost
            if item["launchd_label"]:
                item["title"] = f"常驻隧道 → {display}"
                if item["status"] == "paused":
                    item["purpose"] = f"受 launchd 守护（{item['launchd_label']}），当前已暂停，可一键恢复"
                else:
                    item["purpose"] = f"受 launchd 守护（{item['launchd_label']}），共 {len(item['forwards'])} 条端口映射"
            elif item["mode"] == "tunnel":
                item["title"] = f"端口隧道 → {display}"
                item["purpose"] = f"手动 SSH 隧道，共 {len(item['forwards'])} 条端口映射"
            else:
                item["title"] = f"SSH 会话 → {display}"
                item["purpose"] = f"本机主动 SSH 远程控制 {display}"
        item["id"] = item["launchd_label"] or f"ssh:{item['pid']}"

    # Non-SSH remote desktop apps & VPN/tunnel channels
    remote_apps: list[dict[str, Any]] = []
    for app_id, display_name, tokens, role_hint in _REMOTE_APPS:
        matched_rows = []
        for r in ps_rows:
            exe_low = r["exe_path"].lower()
            if "coreparsec" in exe_low or "parsecd" in exe_low:
                continue
            if any(tok in exe_low for tok in tokens):
                matched_rows.append(r)
        if not matched_rows:
            continue
        pids = [r["pid"] for r in matched_rows]
        ext_conns = sum(pid_ext_conns.get(p, 0) for p in pids)
        main_pid = min(pids)
        etime = min((r["etime"] for r in matched_rows), default="")
        m_bundle = next((_APP_BUNDLE_RE.search(r["exe_path"]) for r in matched_rows if _APP_BUNDLE_RE.search(r["exe_path"])), None)
        bundle_name = re.sub(r"\s*Helper(\s*\([^)]+\))?$", "", m_bundle.group(1)).strip() if m_bundle else None
        is_user_owned = any(r["uid"] == my_uid for r in matched_rows) and app_id not in ("cloudflared",)

        if app_id == "cloudflared":
            purpose = "公网加密反向隧道常驻，允许经域名访问本机服务"
            status = "running"
            direction = "inbound"
        elif app_id == "wireguard":
            purpose = "VPN 客户端已启动，外出时用于接入局域网远控"
            status = "standby"
            direction = "outbound"
        else:
            # Distinguish normal signaling/heartbeat vs high-connection session
            status = "online" if ext_conns > 0 else "standby"
            direction = "inbound" if role_hint == "inbound" else ("outbound" if role_hint == "outbound" else "both")
            if ext_conns > 0:
                purpose = f"后台在线（{ext_conns} 条外网信令/远控连接，随时可被远控或发起远控）"
            else:
                purpose = f"后台待命（{len(pids)} 个进程）"

        remote_apps.append({
            "id": f"app:{app_id}",
            "direction": direction,
            "protocol": display_name,
            "device_name": display_name,
            "device_host": "",
            "title": display_name,
            "purpose": purpose,
            "pid": main_pid,
            "app_name": bundle_name,
            "process_count": len(pids),
            "established": ext_conns,
            "etime": etime,
            "status": status,
            "can_stop": bool(bundle_name and is_user_owned),
            "stop_kind": "process" if (bundle_name and is_user_owned) else None,
        })

    inbound = [s for s in ssh_items if s["direction"] == "inbound"] + extra_inbound
    outbound = [s for s in ssh_items if s["direction"] == "outbound"] + extra_outbound
    outbound.sort(key=lambda x: (0 if x.get("managed_by") == "launchd" else 1, 0 if x["status"] == "running" else 1, x.get("pid") or 0))
    inbound.sort(key=lambda x: (0 if x.get("protocol") == "屏幕共享" else 1, 0 if x.get("mode") == "tunnel" else 2, x.get("pid") or 0))

    running_in = [x for x in inbound if x["status"] == "running"]
    running_out = [x for x in outbound if x["status"] == "running"]
    running_ssh = [s for s in ssh_items if s["status"] == "running"]

    totals = {
        "inbound_active": len(running_in),
        "outbound_active": len(running_out),
        "remote_apps_count": len(remote_apps),
        "ssh_processes": len(running_ssh),
        "ssh_tunnels": sum(1 for s in running_ssh if s.get("mode") == "tunnel"),
        "ssh_paused": sum(1 for s in ssh_items if s["status"] == "paused"),
        "ssh_connections": total_ssh_conn,
        "established": total_established,
        "listening": total_listening,
    }
    return inbound, outbound, remote_apps, totals


def _sample_throughput() -> tuple[list[dict[str, Any]], float, float]:
    global _prev_iface_counters, _prev_iface_ts

    out = _run_cmd(["netstat", "-ibn"])
    now = time.monotonic()
    current: dict[str, tuple[int, int]] = {}
    for line in out.splitlines()[1:]:
        parts = line.split()
        if len(parts) < 10 or not parts[2].startswith("<Link#"):
            continue
        name = parts[0]
        if name.startswith(("lo", "gif", "stf", "anpi")):
            continue
        try:
            ibytes = int(parts[6]) if len(parts) >= 11 else int(parts[5])
            obytes = int(parts[9]) if len(parts) >= 11 else int(parts[8])
        except ValueError:
            continue
        if ibytes == 0 and obytes == 0:
            continue
        prx, ptx = current.get(name, (0, 0))
        current[name] = (max(prx, ibytes), max(ptx, obytes))

    dt = now - _prev_iface_ts if _prev_iface_ts > 0 else 0.0
    interfaces: list[dict[str, Any]] = []
    total_rx_bps = 0.0
    total_tx_bps = 0.0
    for name, (rx, tx) in current.items():
        rx_bps = max(0.0, (rx - _prev_iface_counters[name][0]) / dt) if dt > 0.2 and name in _prev_iface_counters else 0.0
        tx_bps = max(0.0, (tx - _prev_iface_counters[name][1]) / dt) if dt > 0.2 and name in _prev_iface_counters else 0.0
        total_rx_bps += rx_bps
        total_tx_bps += tx_bps
        interfaces.append({"name": name, "rx_bps": round(rx_bps, 1), "tx_bps": round(tx_bps, 1)})

    _prev_iface_counters = current
    _prev_iface_ts = now
    interfaces.sort(key=lambda x: x["rx_bps"] + x["tx_bps"], reverse=True)
    return interfaces[:6], round(total_rx_bps, 1), round(total_tx_bps, 1)


def collect_snapshot(force: bool = False) -> dict[str, Any]:
    global _cached_at, _cached_snapshot

    with _lock:
        now = time.monotonic()
        if not force and _cached_snapshot is not None and (now - _cached_at) < _CACHE_TTL_SECONDS:
            return _cached_snapshot

        ps_rows = _collect_ps_rows()
        device_map = _load_device_name_map()
        inbound, outbound, remote_apps, totals = _collect_remote_controls(ps_rows, device_map)
        interfaces, rx_bps, tx_bps = _sample_throughput()
        system = _sample_system_resources()
        processes = _collect_processes_and_recommendations(ps_rows, system["memory_total_gb"])
        totals["rx_bps"] = rx_bps
        totals["tx_bps"] = tx_bps

        snap = {
            "ok": True,
            "host": {"hostname": socket.gethostname(), "updated_at": int(time.time())},
            "system": system,
            "totals": totals,
            "remote": {
                "inbound": inbound,
                "outbound": outbound,
                "apps": remote_apps,
            },
            "ssh": [x for x in (*inbound, *outbound) if x.get("protocol") == "SSH"],
            "processes": processes,
            "interfaces": interfaces,
        }
        _cached_snapshot = snap
        _cached_at = now
        return snap


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def _wait_pids_exit(pids: list[int], timeout: float = 3.0) -> list[int]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        alive = [p for p in pids if _pid_alive(p)]
        if not alive:
            return []
        time.sleep(0.25)
    return [p for p in pids if _pid_alive(p)]


def stop_ssh(pid: int | None = None, launchd_label: str | None = None, force: bool = False) -> dict[str, Any]:
    global _cached_at
    uid = os.getuid()

    if launchd_label:
        agents = {a["label"]: a for a in _discover_launchd_ssh_agents()}
        if launchd_label not in agents:
            return {"ok": False, "error": f"未找到受管的 SSH LaunchAgent: {launchd_label}"}
        proc = subprocess.run(
            ["launchctl", "bootout", f"gui/{uid}/{launchd_label}"],
            capture_output=True, text=True, timeout=5, check=False,
        )
        time.sleep(0.6)
        _cached_at = 0.0
        return {
            "ok": True,
            "stopped": True,
            "still_running": False,
            "message": f"已暂停守护隧道 {launchd_label}（可随时一键恢复）",
            "stderr": (proc.stderr or "").strip(),
        }

    if pid is None:
        return {"ok": False, "error": "缺少 pid 或 launchd_label"}

    ps_rows = _collect_ps_rows()
    hermes_pids = _hermes_protected_pids(ps_rows)
    if pid in hermes_pids:
        return {"ok": False, "error": f"安全拦截：PID {pid} 属于当前 Hermes 进程树"}

    row = next((r for r in ps_rows if r["pid"] == pid), None)
    if row is None:
        _cached_at = 0.0
        return {"ok": True, "stopped": True, "still_running": False, "message": f"进程 PID {pid} 已不在运行"}
    if row["uid"] != uid or not row["comm"].lower().startswith("ssh"):
        return {"ok": False, "error": f"安全拦截：PID {pid} 不是当前用户的 SSH 进程"}

    sig = signal.SIGKILL if force else signal.SIGTERM
    try:
        os.kill(pid, sig)
    except OSError as exc:
        return {"ok": False, "error": f"发送信号失败: {exc}"}

    alive = _wait_pids_exit([pid], timeout=2.5)
    _cached_at = 0.0
    if alive:
        return {
            "ok": True,
            "stopped": False,
            "still_running": True,
            "message": f"已发送 SIGTERM 给 SSH PID {pid}，但 2.5 秒后仍在运行，可选择强制终止",
        }
    return {
        "ok": True,
        "stopped": True,
        "still_running": False,
        "message": f"已停止 SSH 进程 PID {pid}",
    }


def resume_ssh_tunnel(launchd_label: str) -> dict[str, Any]:
    global _cached_at
    uid = os.getuid()
    agents = {a["label"]: a for a in _discover_launchd_ssh_agents()}
    agent = agents.get(launchd_label)
    if not agent:
        return {"ok": False, "error": f"未找到 LaunchAgent plist: {launchd_label}"}
    subprocess.run(
        ["launchctl", "bootout", f"gui/{uid}/{launchd_label}"],
        capture_output=True, text=True, timeout=5, check=False,
    )
    proc = subprocess.run(
        ["launchctl", "bootstrap", f"gui/{uid}", agent["plist_path"]],
        capture_output=True, text=True, timeout=5, check=False,
    )
    time.sleep(1.5)
    _cached_at = 0.0
    if proc.returncode != 0:
        return {"ok": False, "error": (proc.stderr or proc.stdout or f"bootstrap exit {proc.returncode}").strip()}
    return {"ok": True, "resumed": True, "message": f"已恢复守护隧道 {launchd_label}"}


def stop_process(pid: int | None = None, app_name: str | None = None, force: bool = False) -> dict[str, Any]:
    global _cached_at
    my_uid = os.getuid()
    ps_rows = _collect_ps_rows()
    hermes_pids = _hermes_protected_pids(ps_rows)

    target_rows: list[dict[str, Any]] = []
    if app_name:
        for r in ps_rows:
            m = _APP_BUNDLE_RE.search(r["exe_path"])
            if m:
                base = re.sub(r"\s*Helper(\s*\([^)]+\))?$", "", m.group(1)).strip()
                if base == app_name:
                    target_rows.append(r)
    elif pid is not None:
        row = next((r for r in ps_rows if r["pid"] == pid), None)
        if row:
            target_rows.append(row)
    else:
        return {"ok": False, "error": "缺少 pid 或 app_name"}

    if not target_rows:
        _cached_at = 0.0
        return {"ok": True, "stopped": True, "still_running": False, "message": "目标进程已退出"}

    for r in target_rows:
        protected, reason = _is_protected_row(r, my_uid, hermes_pids)
        if protected:
            return {"ok": False, "error": f"安全拦截（禁止关闭）：{r['comm']} ({reason})"}

    target_pids = [r["pid"] for r in target_rows]

    if app_name and not force:
        safe_app = re.sub(r'["\\\r\n]', "", app_name).strip()
        if not safe_app:
            return {"ok": False, "error": "无效的应用名称"}
        subprocess.run(
            ["osascript", "-e", f'tell application "{safe_app}" to quit'],
            capture_output=True, text=True, timeout=5, check=False,
        )
        alive = _wait_pids_exit(target_pids, timeout=3.0)
        _cached_at = 0.0
        if alive:
            return {
                "ok": True,
                "stopped": False,
                "still_running": True,
                "message": f"已向 {app_name} 发送优雅退出，但 3 秒后仍有 {len(alive)} 个进程未退出，可选择强制终止",
            }
        return {"ok": True, "stopped": True, "still_running": False, "message": f"已优雅退出 {app_name}"}

    sig = signal.SIGKILL if force else signal.SIGTERM
    for p in target_pids:
        try:
            os.kill(p, sig)
        except OSError:
            pass

    alive = _wait_pids_exit(target_pids, timeout=3.0 if not force else 1.5)
    _cached_at = 0.0
    label = app_name or f"PID {pid}"
    if alive:
        return {
            "ok": True,
            "stopped": False,
            "still_running": True,
            "message": f"已向 {label} 发送 {'SIGKILL' if force else 'SIGTERM'}，但仍有 {len(alive)} 个进程在运行",
        }
    return {
        "ok": True,
        "stopped": True,
        "still_running": False,
        "message": f"已{'强制' if force else ''}停止 {label}",
    }
