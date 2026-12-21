/**
 * Hermes Desktop Plugin v0.4.0: Remote-Control & Resource Monitor (`net-monitor`)
 *
 * Plain ESM (loaded uncompiled — jsx()/jsxs() calls only).
 * Styling uses Hermes theme CSS variables exclusively (no hardcoded colors).
 */

import {
  Badge,
  Button,
  cn,
  Codicon,
  CopyButton,
  haptic,
  host,
  PALETTE_AREA,
  Popover,
  PopoverContent,
  PopoverTrigger,
  ScrollArea,
  Separator,
  StatusDot,
  usePluginI18n,
  useQuery,
  useQueryClient,
  useValue
} from '@hermes/plugin-sdk'
import { useEffect, useRef, useState } from 'react'
import { jsx, jsxs } from 'react/jsx-runtime'

const ID = 'net-monitor'
const QUERY_KEY = [ID, 'summary']
const ALERT_COOLDOWN_MS = 5 * 60 * 1000

let _ctx = null
const _manuallyPausedLabels = new Set()

function formatRate(bps) {
  const n = Number(bps) || 0
  if (n < 1024) return `${Math.round(n)}B/s`
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(n < 10240 ? 1 : 0)}K/s`
  return `${(n / (1024 * 1024)).toFixed(1)}M/s`
}

function clampPct(v) {
  return Math.max(0, Math.min(100, Math.round(Number(v) || 0)))
}

function buildCopySummary(data) {
  if (!data) return 'net-monitor: no data'
  const t = data.totals || {}
  const sys = data.system || {}
  const remote = data.remote || {}
  const lines = [
    `[本机远控与资源快照] ${data.host?.hostname || 'local'}`,
    `远控: 入站 ${t.inbound_active ?? 0} / 出站 ${t.outbound_active ?? 0} / 远控软件 ${t.remote_apps_count ?? 0}`,
    `CPU: ${sys.cpu_total_pct ?? 0}% (${sys.cpu_cores ?? '?'} cores) | 内存压力: ${sys.memory_pressure_zh || '?'} (空闲 ${sys.memory_free_pct ?? '?'}%, 总 ${sys.memory_total_gb ?? '?'}GB)`
  ]
  if ((remote.inbound || []).length > 0) {
    lines.push('\n[谁在远程控制我（入站）]')
    for (const s of remote.inbound) {
      lines.push(`- [${s.protocol}] ${s.title} (PID ${s.pid}): ${s.purpose}`)
    }
  }
  if ((remote.outbound || []).length > 0) {
    lines.push('\n[我在远程控制谁（出站）]')
    for (const s of remote.outbound) {
      lines.push(`- [${s.protocol}] ${s.title} [${s.status}]: ${s.purpose}`)
    }
  }
  if ((remote.apps || []).length > 0) {
    lines.push('\n[远控软件与通道]')
    for (const a of remote.apps) {
      lines.push(`- ${a.title} [${a.status}]: ${a.purpose}`)
    }
  }
  const closable = (data.processes || []).filter(p => p.can_stop).slice(0, 8)
  if (closable.length > 0) {
    lines.push('\n[可关闭/高占用进程]')
    for (const p of closable) {
      lines.push(`- [${p.tier === 'safe' ? '可安全关闭' : '按需关闭'}] ${p.name}: ${p.rss_mb}MB / CPU ${p.cpu_pct}% (${p.reason})`)
    }
  }
  return lines.join('\n')
}

function useNetSummary() {
  const gateway = useValue(host.state.gateway)
  return useQuery({
    queryKey: QUERY_KEY,
    enabled: gateway === 'open' && Boolean(_ctx),
    queryFn: () => _ctx.rest('/summary'),
    refetchInterval: 5000,
    staleTime: 2500,
    retry: 1
  })
}

function MiniBar({ pct, tone = 'default' }) {
  const fillClass =
    tone === 'bad'
      ? 'bg-destructive'
      : tone === 'warn'
        ? 'bg-ds-warning'
        : 'bg-primary'
  return jsx('div', {
    className: 'h-1 w-full overflow-hidden rounded-full bg-(--ui-stroke-secondary)',
    children: jsx('div', {
      className: cn('h-full rounded-full transition-all duration-300', fillClass),
      style: { width: `${clampPct(pct)}%` }
    })
  })
}

function SectionHeader({ icon, title, count }) {
  return jsxs('div', {
    className: 'flex items-center justify-between gap-2',
    children: [
      jsxs('div', {
        className: 'flex items-center gap-1.5 text-[11px] font-medium text-(--ui-text-secondary)',
        children: [
          jsx(Codicon, { name: icon, className: 'text-[12px] text-(--ui-text-tertiary)' }),
          jsx('span', { children: title })
        ]
      }),
      jsx('span', {
        className: 'rounded-full border border-(--ui-stroke-secondary) px-1.5 py-0.5 text-[10px] font-mono text-(--ui-text-quaternary) leading-none',
        children: String(count)
      })
    ]
  })
}

function tierBadgeText(tier, t) {
  if (tier === 'safe') return t('tierSafe')
  if (tier === 'caution') return t('tierCaution')
  return t('tierProtected')
}

function RemoteItemCard({ item, t, compact = false, confirmKey, forceKey, busyKey, setConfirmKey, setForceKey, onStop, onResume }) {
  const itemKey = item.id || item.launchd_label || `pid:${item.pid}`
  const isPaused = item.status === 'paused'
  const isStandby = item.status === 'standby'
  const isBusy = busyKey === itemKey
  const isConfirming = confirmKey === itemKey
  const needsForce = forceKey === itemKey
  const dotTone = isPaused || isStandby ? 'muted' : 'good'

  return jsxs(
    'div',
    {
      className: cn(
        'rounded-md border border-(--ui-stroke-secondary) transition-colors',
        compact ? 'px-2.5 py-1.5' : 'p-2.5',
        isPaused ? 'opacity-75' : ''
      ),
      children: [
        jsxs('div', {
          className: 'flex items-start justify-between gap-2',
          children: [
            jsxs('div', {
              className: 'flex flex-col gap-1 min-w-0 flex-1',
              children: [
                jsxs('div', {
                  className: 'flex items-center gap-1.5 flex-wrap',
                  children: [
                    jsx(StatusDot, { tone: dotTone }),
                    jsx('span', { className: 'font-medium text-foreground text-[12px] leading-tight', children: item.title }),
                    !compact ? jsx(Badge, { variant: 'outline', children: item.protocol }) : null,
                    item.managed_by === 'launchd' ? jsx(Badge, { variant: 'secondary', children: t('launchdBadge') }) : null,
                    isPaused ? jsx(Badge, { variant: 'outline', children: t('pausedBadge') }) : null,
                    isStandby ? jsx(Badge, { variant: 'outline', children: t('standbyBadge') }) : null,
                    item.status === 'online' ? jsx(Badge, { variant: 'secondary', children: t('onlineBadge') }) : null
                  ]
                }),
                jsx('div', { className: 'text-[11px] text-(--ui-text-secondary) leading-snug', children: item.purpose })
              ]
            }),
            !item.can_stop && !isPaused
              ? null
              : jsxs('div', {
                  className: 'flex items-center gap-1 shrink-0 pt-0.5',
                  children: isPaused && item.launchd_label
                    ? [
                        jsx(Button, {
                          size: 'sm',
                          variant: 'outline',
                          disabled: isBusy,
                          onClick: () => onResume(item),
                          children: isBusy ? '…' : t('resumeTunnel')
                        })
                      ]
                    : needsForce
                      ? [
                          jsx(Button, {
                            size: 'sm',
                            variant: 'destructive',
                            disabled: isBusy,
                            onClick: () => onStop(item, true),
                            children: isBusy ? '…' : t('forceKill')
                          }),
                          jsx(Button, {
                            size: 'sm',
                            variant: 'ghost',
                            disabled: isBusy,
                            onClick: () => setForceKey(null),
                            children: t('cancel')
                          })
                        ]
                      : isConfirming
                        ? [
                            jsx(Button, {
                              size: 'sm',
                              variant: 'destructive',
                              disabled: isBusy,
                              onClick: () => onStop(item, false),
                              children: isBusy ? '…' : t('confirm')
                            }),
                            jsx(Button, {
                              size: 'sm',
                              variant: 'ghost',
                              disabled: isBusy,
                              onClick: () => setConfirmKey(null),
                              children: t('cancel')
                            })
                          ]
                        : [
                            jsx(Button, {
                              size: 'sm',
                              variant: 'outline',
                              disabled: isBusy,
                              onClick: () => {
                                haptic('tap')
                                setConfirmKey(itemKey)
                              },
                              children: item.managed_by === 'launchd' ? t('pauseTunnel') : t('stop')
                            })
                          ]
                })
          ]
        }),
        Array.isArray(item.forward_descriptions) && item.forward_descriptions.length > 0
          ? jsxs('div', {
              className: 'mt-1.5 flex flex-col gap-0.5 border-l-2 border-(--ui-stroke-secondary) pl-2 text-[10px] font-mono text-(--ui-text-tertiary)',
              children: item.forward_descriptions.map((desc, idx) => jsx('div', { children: desc }, idx))
            })
          : null,
        !compact
          ? jsxs('div', {
              className: 'mt-1.5 flex items-center justify-between text-[10px] text-(--ui-text-quaternary) font-mono',
              children: [
                jsx('span', {
                  children: isPaused
                    ? item.launchd_label
                    : `PID ${item.pid}${item.established ? ` · ${item.established} conn` : ''}`
                }),
                jsx('span', { children: item.etime ? `up ${item.etime}` : '' })
              ]
            })
          : null
      ]
    },
    itemKey
  )
}

function RemoteControlTab({ remote, onMutated }) {
  const t = usePluginI18n(ID)
  const [confirmKey, setConfirmKey] = useState(null)
  const [forceKey, setForceKey] = useState(null)
  const [busyKey, setBusyKey] = useState(null)

  const inbound = Array.isArray(remote?.inbound) ? remote.inbound : []
  const outbound = Array.isArray(remote?.outbound) ? remote.outbound : []
  const apps = Array.isArray(remote?.apps) ? remote.apps : []

  const handleStop = async (item, force = false) => {
    if (!_ctx) return
    const itemKey = item.id || item.launchd_label || `pid:${item.pid}`
    setBusyKey(itemKey)
    haptic('tap')
    try {
      let res
      if (item.stop_kind === 'ssh' || item.protocol === 'SSH') {
        if (item.launchd_label) _manuallyPausedLabels.add(item.launchd_label)
        res = await _ctx.rest('/ssh/stop', {
          method: 'POST',
          body: { pid: item.pid, launchd_label: item.launchd_label, force }
        })
      } else {
        res = await _ctx.rest('/process/stop', {
          method: 'POST',
          body: { pid: item.pid, app_name: item.app_name, force }
        })
      }
      if (res?.still_running) {
        setForceKey(itemKey)
        setConfirmKey(null)
        host.notify({ kind: 'warning', message: res.message || t('stillRunning') })
      } else {
        setConfirmKey(null)
        setForceKey(null)
        host.notify({ kind: 'info', message: res?.message || t('stoppedOk') })
      }
      await onMutated()
    } catch (e) {
      host.notify({ kind: 'error', message: String(e?.message || e) })
    } finally {
      setBusyKey(null)
    }
  }

  const handleResume = async item => {
    if (!_ctx || !item.launchd_label) return
    const itemKey = item.id || item.launchd_label
    setBusyKey(itemKey)
    haptic('tap')
    try {
      _manuallyPausedLabels.delete(item.launchd_label)
      const res = await _ctx.rest('/ssh/resume', {
        method: 'POST',
        body: { launchd_label: item.launchd_label }
      })
      host.notify({ kind: 'info', message: res?.message || t('resumedOk') })
      await onMutated()
    } catch (e) {
      host.notify({ kind: 'error', message: String(e?.message || e) })
    } finally {
      setBusyKey(null)
    }
  }

  const sharedProps = {
    t,
    confirmKey,
    forceKey,
    busyKey,
    setConfirmKey,
    setForceKey,
    onStop: handleStop,
    onResume: handleResume
  }

  return jsxs('div', {
    className: 'flex flex-col gap-3',
    children: [
      jsxs('div', {
        className: 'flex flex-col gap-1.5',
        children: [
          jsx(SectionHeader, { icon: 'arrow-down', title: t('secInbound'), count: inbound.length }),
          inbound.length === 0
            ? jsx('div', {
                className: 'rounded-md border border-dashed border-(--ui-stroke-secondary) px-2.5 py-2 text-[11px] text-(--ui-text-quaternary)',
                children: t('noneInbound')
              })
            : jsxs('div', {
                className: 'flex flex-col gap-1.5',
                children: inbound.map(item => jsx(RemoteItemCard, { item, ...sharedProps }, item.id))
              })
        ]
      }),
      jsxs('div', {
        className: 'flex flex-col gap-1.5',
        children: [
          jsx(SectionHeader, { icon: 'arrow-up', title: t('secOutbound'), count: outbound.length }),
          outbound.length === 0
            ? jsx('div', {
                className: 'rounded-md border border-dashed border-(--ui-stroke-secondary) px-2.5 py-2 text-[11px] text-(--ui-text-quaternary)',
                children: t('noneOutbound')
              })
            : jsxs('div', {
                className: 'flex flex-col gap-1.5',
                children: outbound.map(item => jsx(RemoteItemCard, { item, ...sharedProps }, item.id))
              })
        ]
      }),
      jsxs('div', {
        className: 'flex flex-col gap-1.5',
        children: [
          jsx(SectionHeader, { icon: 'radio-tower', title: t('secRemoteApps'), count: apps.length }),
          apps.length === 0
            ? jsx('div', {
                className: 'rounded-md border border-dashed border-(--ui-stroke-secondary) px-2.5 py-2 text-[11px] text-(--ui-text-quaternary)',
                children: t('noneRemoteApps')
              })
            : jsxs('div', {
                className: 'flex flex-col gap-1.5',
                children: apps.map(item => jsx(RemoteItemCard, { item, compact: true, ...sharedProps }, item.id))
              })
        ]
      })
    ]
  })
}

function ResourcesTab({ processes, onMutated }) {
  const t = usePluginI18n(ID)
  const [sortBy, setSortBy] = useState('mem')
  const [onlyClosable, setOnlyClosable] = useState(false)
  const [confirmKey, setConfirmKey] = useState(null)
  const [forceKey, setForceKey] = useState(null)
  const [busyKey, setBusyKey] = useState(null)

  const filtered = (processes || [])
    .filter(p => (!onlyClosable ? true : p.can_stop))
    .slice()
    .sort((a, b) => (sortBy === 'cpu' ? b.cpu_pct - a.cpu_pct : b.rss_mb - a.rss_mb))

  const doStop = async (item, force = false) => {
    if (!_ctx) return
    setBusyKey(item.key)
    haptic('tap')
    try {
      const res = await _ctx.rest('/process/stop', {
        method: 'POST',
        body: { pid: item.pid, app_name: item.app_name, force }
      })
      if (res?.still_running) {
        setForceKey(item.key)
        setConfirmKey(null)
        host.notify({ kind: 'warning', message: res.message || t('stillRunning') })
      } else {
        setConfirmKey(null)
        setForceKey(null)
        host.notify({ kind: 'info', message: res?.message || t('stoppedOk') })
      }
      await onMutated()
    } catch (e) {
      host.notify({ kind: 'error', message: String(e?.message || e) })
    } finally {
      setBusyKey(null)
    }
  }

  return jsxs('div', {
    className: 'flex flex-col gap-2',
    children: [
      jsxs('div', {
        className: 'flex items-center justify-between gap-2',
        children: [
          jsxs('div', {
            className: 'flex items-center gap-1',
            children: [
              jsx(Button, {
                size: 'sm',
                variant: sortBy === 'mem' ? 'secondary' : 'ghost',
                onClick: () => setSortBy('mem'),
                children: t('sortMem')
              }),
              jsx(Button, {
                size: 'sm',
                variant: sortBy === 'cpu' ? 'secondary' : 'ghost',
                onClick: () => setSortBy('cpu'),
                children: t('sortCpu')
              })
            ]
          }),
          jsx(Button, {
            size: 'sm',
            variant: onlyClosable ? 'secondary' : 'ghost',
            onClick: () => setOnlyClosable(v => !v),
            children: onlyClosable ? t('showingClosable') : t('filterClosable')
          })
        ]
      }),
      filtered.length === 0
        ? jsx('div', { className: 'py-4 text-center text-(--ui-text-quaternary)', children: t('noProcesses') })
        : jsxs('div', {
            className: 'flex flex-col gap-1.5',
            children: filtered.slice(0, 14).map(item => {
              const isBusy = busyKey === item.key
              const isConfirming = confirmKey === item.key
              const needsForce = forceKey === item.key
              const barPct = sortBy === 'cpu' ? Math.min(100, item.cpu_pct) : Math.min(100, (item.mem_pct ?? 0) * 3)
              const barTone = item.tier === 'safe' ? 'warn' : item.rss_mb >= 1000 || item.cpu_pct >= 50 ? 'warn' : 'default'

              return jsxs(
                'div',
                {
                  className: 'rounded-md border border-(--ui-stroke-secondary) px-2.5 py-2 flex flex-col gap-1.5',
                  children: [
                    jsxs('div', {
                      className: 'flex items-center justify-between gap-2',
                      children: [
                        jsxs('div', {
                          className: 'flex items-center gap-1.5 min-w-0',
                          children: [
                            jsx(StatusDot, {
                              tone: item.tier === 'safe' ? 'good' : item.tier === 'caution' ? 'warn' : 'muted'
                            }),
                            jsx('span', { className: 'font-medium text-foreground truncate', children: item.name }),
                            item.process_count > 1
                              ? jsx('span', { className: 'text-[10px] text-(--ui-text-quaternary) font-mono', children: `×${item.process_count}` })
                              : null,
                            jsx(Badge, {
                              variant: item.tier === 'safe' ? 'default' : item.tier === 'caution' ? 'secondary' : 'outline',
                              children: tierBadgeText(item.tier, t)
                            })
                          ]
                        }),
                        jsxs('div', {
                          className: 'flex items-center gap-1.5 shrink-0',
                          children: [
                            jsx('span', {
                              className: 'text-[10px] font-mono text-(--ui-text-tertiary)',
                              children: `${item.rss_mb}MB · ${item.cpu_pct}%`
                            }),
                            !item.can_stop
                              ? null
                              : needsForce
                                ? jsxs('div', {
                                    className: 'flex items-center gap-1',
                                    children: [
                                      jsx(Button, {
                                        size: 'sm',
                                        variant: 'destructive',
                                        disabled: isBusy,
                                        onClick: () => doStop(item, true),
                                        children: isBusy ? '…' : t('forceKill')
                                      }),
                                      jsx(Button, {
                                        size: 'sm',
                                        variant: 'ghost',
                                        disabled: isBusy,
                                        onClick: () => setForceKey(null),
                                        children: t('cancel')
                                      })
                                    ]
                                  })
                                : isConfirming
                                  ? jsxs('div', {
                                      className: 'flex items-center gap-1',
                                      children: [
                                        jsx(Button, {
                                          size: 'sm',
                                          variant: 'destructive',
                                          disabled: isBusy,
                                          onClick: () => doStop(item, false),
                                          children: isBusy ? '…' : t('confirm')
                                        }),
                                        jsx(Button, {
                                          size: 'sm',
                                          variant: 'ghost',
                                          disabled: isBusy,
                                          onClick: () => setConfirmKey(null),
                                          children: t('cancel')
                                        })
                                      ]
                                    })
                                  : jsx(Button, {
                                      size: 'sm',
                                      variant: 'outline',
                                      disabled: isBusy,
                                      onClick: () => {
                                        haptic('tap')
                                        setConfirmKey(item.key)
                                      },
                                      children: t('stop')
                                    })
                          ]
                        })
                      ]
                    }),
                    jsx(MiniBar, { pct: barPct, tone: barTone }),
                    jsx('div', { className: 'text-[10px] text-(--ui-text-tertiary) leading-snug', children: item.reason })
                  ]
                },
                item.key
              )
            })
          })
    ]
  })
}

function NetDetailsBody({ data, isLoading, error, onRefresh, refreshing }) {
  const t = usePluginI18n(ID)
  const [activeTab, setActiveTab] = useState('remote')

  if (error) {
    return jsxs('div', {
      className: 'flex flex-col gap-2 p-2 text-xs',
      children: [
        jsx('div', { className: 'font-medium text-foreground', children: t('errorTitle') }),
        jsx('div', { className: 'text-(--ui-text-tertiary) break-all', children: String(error.message || error) }),
        jsx(Button, { size: 'sm', variant: 'outline', onClick: onRefresh, children: t('refresh') })
      ]
    })
  }

  if (isLoading && !data) {
    return jsx('div', { className: 'p-3 text-xs text-(--ui-text-tertiary)', children: t('loading') })
  }

  const sys = data?.system || {}
  const totals = data?.totals || {}
  const remote = data?.remote || { inbound: [], outbound: [], apps: [] }
  const processes = Array.isArray(data?.processes) ? data.processes : []
  const memTone = sys.memory_pressure === 'red' ? 'bad' : sys.memory_pressure === 'yellow' ? 'warn' : 'good'
  const cpuTone = (sys.cpu_total_pct ?? 0) >= 80 ? 'bad' : (sys.cpu_total_pct ?? 0) >= 50 ? 'warn' : 'default'

  return jsxs('div', {
    className: 'flex flex-col gap-3 text-xs',
    children: [
      // Header
      jsxs('div', {
        className: 'flex items-center justify-between gap-2',
        children: [
          jsxs('div', {
            className: 'flex items-center gap-2 min-w-0',
            children: [
              jsx(StatusDot, { tone: memTone }),
              jsx('span', { className: 'font-semibold text-foreground text-[13px] truncate', children: t('title') }),
              data?.host?.hostname
                ? jsx('span', { className: 'text-[10px] font-mono text-(--ui-text-quaternary) truncate', children: data.host.hostname })
                : null
            ]
          }),
          jsxs('div', {
            className: 'flex items-center gap-1 shrink-0',
            children: [
              jsx(CopyButton, { text: buildCopySummary(data) }),
              jsx(Button, {
                size: 'sm',
                variant: 'ghost',
                disabled: refreshing,
                onClick: onRefresh,
                children: jsx(Codicon, { name: 'refresh', className: refreshing ? 'animate-spin' : '' })
              })
            ]
          })
        ]
      }),

      // 3 KPI summary cards with visual progress bars
      jsxs('div', {
        className: 'grid grid-cols-3 gap-2',
        children: [
          jsxs('div', {
            className: 'rounded-md border border-(--ui-stroke-secondary) px-2.5 py-2 flex flex-col gap-1',
            children: [
              jsx('div', { className: 'text-[10px] text-(--ui-text-quaternary)', children: t('remoteLabel') }),
              jsx('div', {
                className: 'font-semibold font-mono text-[13px] text-foreground leading-none',
                children: `↓${totals.inbound_active ?? 0}  ↑${totals.outbound_active ?? 0}`
              }),
              jsx('div', {
                className: 'text-[10px] text-(--ui-text-tertiary)',
                children: `${totals.remote_apps_count ?? 0} ${t('appsSuffix')}`
              })
            ]
          }),
          jsxs('div', {
            className: 'rounded-md border border-(--ui-stroke-secondary) px-2.5 py-2 flex flex-col gap-1.5',
            children: [
              jsx('div', { className: 'text-[10px] text-(--ui-text-quaternary)', children: t('cpuLabel') }),
              jsx('div', {
                className: 'font-semibold font-mono text-[13px] text-foreground leading-none',
                children: `${sys.cpu_total_pct ?? 0}%`
              }),
              jsx(MiniBar, { pct: sys.cpu_total_pct ?? 0, tone: cpuTone })
            ]
          }),
          jsxs('div', {
            className: 'rounded-md border border-(--ui-stroke-secondary) px-2.5 py-2 flex flex-col gap-1.5',
            children: [
              jsx('div', { className: 'text-[10px] text-(--ui-text-quaternary)', children: t('memLabel') }),
              jsxs('div', {
                className: 'flex items-center gap-1 font-semibold text-[12px] text-foreground leading-none',
                children: [
                  jsx(StatusDot, { tone: memTone }),
                  jsx('span', { children: `${sys.memory_pressure_zh || '绿'} · ${sys.memory_free_pct ?? '--'}%空` })
                ]
              }),
              jsx(MiniBar, { pct: sys.memory_used_pct ?? 0, tone: memTone === 'good' ? 'default' : memTone })
            ]
          })
        ]
      }),

      // Segmented tab switcher
      jsxs('div', {
        className: 'grid grid-cols-2 gap-1 rounded-md border border-(--ui-stroke-secondary) p-0.5',
        children: [
          jsx(Button, {
            size: 'sm',
            variant: activeTab === 'remote' ? 'secondary' : 'ghost',
            onClick: () => setActiveTab('remote'),
            children: `${t('tabRemote')} (${(totals.inbound_active ?? 0) + (totals.outbound_active ?? 0)})`
          }),
          jsx(Button, {
            size: 'sm',
            variant: activeTab === 'resources' ? 'secondary' : 'ghost',
            onClick: () => setActiveTab('resources'),
            children: `${t('tabResources')} (${processes.filter(p => p.can_stop).length})`
          })
        ]
      }),

      jsx(Separator, {}),

      activeTab === 'remote'
        ? jsx(RemoteControlTab, { remote, onMutated: onRefresh })
        : jsx(ResourcesTab, { processes, onMutated: onRefresh })
    ]
  })
}

function StatusBarChip() {
  const t = usePluginI18n(ID)
  const qc = useQueryClient()
  const { data, isLoading, error } = useNetSummary()
  const [open, setOpen] = useState(false)
  const [refreshing, setRefreshing] = useState(false)
  const lastAlertRef = useRef({ mem: 0, tunnel: 0, inbound: 0 })
  const sawRunningLabelsRef = useRef(new Set())
  const knownInboundRef = useRef(null)

  useEffect(() => {
    if (!data) return
    const now = Date.now()

    // 1. Memory pressure alert (5 min cooldown)
    const pressure = data.system?.memory_pressure
    if ((pressure === 'yellow' || pressure === 'red') && now - lastAlertRef.current.mem > ALERT_COOLDOWN_MS) {
      lastAlertRef.current.mem = now
      host.notify({
        kind: 'warning',
        message: `本机内存压力偏紧（${data.system?.memory_pressure_zh}，空闲 ${data.system?.memory_free_pct}%），点击状态栏查看可关闭进程`
      })
    }

    // 2. Unexpected launchd SSH tunnel disconnect alert
    for (const item of data.remote?.outbound || []) {
      if (!item.launchd_label) continue
      if (item.status === 'running') {
        sawRunningLabelsRef.current.add(item.launchd_label)
      } else if (
        sawRunningLabelsRef.current.has(item.launchd_label) &&
        item.status === 'paused' &&
        !_manuallyPausedLabels.has(item.launchd_label) &&
        now - lastAlertRef.current.tunnel > ALERT_COOLDOWN_MS
      ) {
        lastAlertRef.current.tunnel = now
        host.notify({
          kind: 'warning',
          message: `常驻 SSH 隧道 (${item.launchd_label}) 已断开，请检查网络或点击状态栏恢复`
        })
      }
    }

    // 3. New inbound remote-control device alert (after initial baseline)
    const curInboundIds = new Set((data.remote?.inbound || []).map(x => `${x.protocol}:${x.device_host || x.device_name}`))
    if (knownInboundRef.current === null) {
      knownInboundRef.current = curInboundIds
    } else {
      for (const item of data.remote?.inbound || []) {
        const sig = `${item.protocol}:${item.device_host || item.device_name}`
        if (!knownInboundRef.current.has(sig) && now - lastAlertRef.current.inbound > ALERT_COOLDOWN_MS) {
          lastAlertRef.current.inbound = now
          host.notify({
            kind: 'info',
            message: `检测到远程接入：${item.title}`
          })
          break
        }
      }
      knownInboundRef.current = curInboundIds
    }
  }, [data])

  const handleRefresh = async () => {
    if (!_ctx) return
    haptic('tap')
    setRefreshing(true)
    try {
      const fresh = await _ctx.rest('/refresh', { method: 'POST' })
      qc.setQueryData(QUERY_KEY, fresh)
    } catch (e) {
      host.notify({ kind: 'error', message: `${t('refreshFailed')}: ${e?.message || e}` })
    } finally {
      setRefreshing(false)
    }
  }

  const totals = data?.totals
  const sys = data?.system
  const inCnt = totals?.inbound_active ?? 0
  const outCnt = totals?.outbound_active ?? 0
  const cpuPct = Math.round(sys?.cpu_total_pct ?? 0)
  const memZh = sys?.memory_pressure_zh || '绿'
  const memPressure = sys?.memory_pressure || 'green'

  const label = error
    ? t('chipError')
    : !totals
      ? t('chipLoading')
      : `↓${inCnt} ↑${outCnt} · CPU ${cpuPct}% · 内存 ${memZh}`

  const tipText = totals
    ? `谁控我(入站) ${inCnt} · 我控谁(出站) ${outCnt} · 远控软件 ${totals.remote_apps_count ?? 0} · 内存空闲 ${sys?.memory_free_pct ?? '--'}% · ↓${formatRate(totals.rx_bps)} ↑${formatRate(totals.tx_bps)} — 点击管理`
    : t('chipTip')

  const dotTone = error ? 'bad' : !totals ? 'muted' : memPressure === 'red' ? 'bad' : memPressure === 'yellow' ? 'warn' : 'good'

  return jsxs(Popover, {
    open,
    onOpenChange: next => {
      haptic('tap')
      setOpen(next)
    },
    children: [
      jsx(PopoverTrigger, {
        asChild: true,
        children: jsxs('button', {
          type: 'button',
          title: tipText,
          className: cn(
            'inline-flex h-full items-center gap-1.5 px-2 text-[0.6875rem] font-mono transition-colors cursor-pointer',
            'text-(--ui-text-tertiary) hover:bg-(--chrome-action-hover) hover:text-foreground'
          ),
          children: [
            jsx(StatusDot, { tone: dotTone }),
            jsx('span', { children: label })
          ]
        })
      }),
      jsx(PopoverContent, {
        side: 'top',
        align: 'end',
        sideOffset: 8,
        className: 'w-[450px] p-3.5 z-50',
        children: jsx(ScrollArea, {
          className: 'max-h-[520px] pr-1',
          children: jsx(NetDetailsBody, {
            data,
            isLoading,
            error,
            onRefresh: handleRefresh,
            refreshing
          })
        })
      })
    ]
  })
}

export default {
  id: ID,
  name: 'Net & Resource Monitor',
  register(ctx) {
    _ctx = ctx

    ctx.i18n.register({
      en: {
        title: 'Remote Control & Resources',
        chipTip: 'Inbound/outbound remote control, CPU & memory pressure — click to inspect',
        chipLoading: 'SYS …',
        chipError: 'SYS offline',
        loading: 'Scanning remote connections, CPU & memory…',
        errorTitle: 'Backend unavailable',
        refresh: 'Refresh',
        refreshFailed: 'Refresh failed',
        remoteLabel: 'Remote In / Out',
        appsSuffix: 'apps/tunnels',
        cpuLabel: 'CPU Usage',
        memLabel: 'Memory Pressure',
        tabRemote: 'Remote Control',
        tabResources: 'CPU & Mem',
        secInbound: 'Who is controlling me (Inbound)',
        secOutbound: 'Who I am controlling (Outbound)',
        secRemoteApps: 'Remote Apps & Tunnel Channels',
        noneInbound: 'No external device currently connected via SSH / VNC / Hermes',
        noneOutbound: 'No active outbound SSH / VNC connections',
        noneRemoteApps: 'No remote desktop apps or VPN channels detected',
        noProcesses: 'No matching processes',
        launchdBadge: 'launchd',
        pausedBadge: 'Paused',
        standbyBadge: 'Standby',
        onlineBadge: 'Online',
        pauseTunnel: 'Pause',
        resumeTunnel: 'Resume',
        stop: 'Stop',
        confirm: 'Confirm',
        cancel: 'Cancel',
        forceKill: 'Force Kill',
        stillRunning: 'Still running after graceful stop — Force Kill is now available',
        stoppedOk: 'Stopped',
        resumedOk: 'Tunnel resumed',
        sortMem: 'By Mem',
        sortCpu: 'By CPU',
        filterClosable: 'Closable only',
        showingClosable: 'Closable ✓',
        tierSafe: 'Safe',
        tierCaution: 'On demand',
        tierProtected: 'Protected',
        cmdRefresh: 'Net & Resource Monitor: Refresh Now'
      },
      zh: {
        title: '远程控制与本机资源',
        chipTip: '查看谁在远程控制我、我在远程控制谁及本机 CPU/内存 — 点击管理',
        chipLoading: '监控加载中…',
        chipError: '监控后端未就绪',
        loading: '正在扫描入站/出站远控、CPU 与内存压力…',
        errorTitle: '后端接口不可用',
        refresh: '刷新',
        refreshFailed: '刷新失败',
        remoteLabel: '远控 入 / 出',
        appsSuffix: '个远控通道',
        cpuLabel: 'CPU 占用',
        memLabel: '内存压力',
        tabRemote: '远程控制',
        tabResources: 'CPU 与内存',
        secInbound: '谁在远程控制我（入站）',
        secOutbound: '我在远程控制谁（出站）',
        secRemoteApps: '远控软件与隧道通道',
        noneInbound: '当前无外部设备通过 SSH / 屏幕共享 / Hermes 连入本机',
        noneOutbound: '当前无本机主动发起的 SSH / 屏幕共享远控连接',
        noneRemoteApps: '未检测到运行中的远控桌面软件或隧道',
        noProcesses: '无匹配进程',
        launchdBadge: 'launchd 守护',
        pausedBadge: '已暂停',
        standbyBadge: '后台待命',
        onlineBadge: '在线',
        pauseTunnel: '暂停隧道',
        resumeTunnel: '恢复隧道',
        stop: '停止',
        confirm: '确认',
        cancel: '取消',
        forceKill: '强制终止',
        stillRunning: '优雅停止后仍在运行，可点击「强制终止」',
        stoppedOk: '已停止',
        resumedOk: '隧道已恢复',
        sortMem: '按内存',
        sortCpu: '按 CPU',
        filterClosable: '仅看可关闭',
        showingClosable: '仅可关闭 ✓',
        tierSafe: '可安全关闭',
        tierCaution: '按需关闭',
        tierProtected: '系统/核心',
        cmdRefresh: '远控与资源监控：立即刷新'
      }
    })

    ctx.register({
      id: 'status-chip',
      area: 'statusBar.right',
      order: 125,
      render: () => jsx(StatusBarChip, {})
    })

    ctx.register({
      id: 'refresh-cmd',
      area: PALETTE_AREA,
      data: {
        label: ctx.i18n.t('cmdRefresh'),
        run: async () => {
          await ctx.rest('/refresh', { method: 'POST' })
          host.notify({ kind: 'info', message: '已刷新远控与本机资源监控' })
        }
      }
    })
  }
}
