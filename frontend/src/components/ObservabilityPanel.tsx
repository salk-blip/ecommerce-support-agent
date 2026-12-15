import { ReloadOutlined, SearchOutlined } from '@ant-design/icons'
import { Button, Card, Descriptions, Drawer, Empty, Input, Segmented, Select, Space, Table, Tag, Typography } from 'antd'
import { useCallback, useEffect, useMemo, useState } from 'react'
import { opsApi, stageNames, statusColors, statusNames } from '../api/commerce'
import type { ObservabilitySnapshot, QueueBucket, QueueMetrics, TraceSpan } from '../types/api'
import { BadcasePanel } from './BadcasePanel'

interface StageRow {
  stage: string
  count: number
  p95_ms: number
  cache_hits: number
  prompt_tokens: number
  completion_tokens: number
}

interface QueueRow extends QueueBucket {
  queue: string
  key: string
}

const queueLabels: Record<string, string> = {
  provider_jobs: '售后执行任务队列',
  order_cancellations: '订单取消退款队列',
}

export function ObservabilityPanel() {
  const [section, setSection] = useState<'telemetry' | 'badcases'>('telemetry')
  const [snapshot, setSnapshot] = useState<ObservabilitySnapshot>()
  const [queues, setQueues] = useState<QueueMetrics>()
  const [loading, setLoading] = useState(true)
  const [stageFilter, setStageFilter] = useState<string>('all')
  const [traceQuery, setTraceQuery] = useState('')
  const [traceDetail, setTraceDetail] = useState<{ id: string; spans: TraceSpan[] | null }>()

  const load = useCallback(async () => {
    const [obsRes, queueRes] = await Promise.allSettled([opsApi.observability(), opsApi.queueMetrics()])
    if (obsRes.status === 'fulfilled') setSnapshot(obsRes.value)
    if (queueRes.status === 'fulfilled') setQueues(queueRes.value)
    setLoading(false)
  }, [])

  const refresh = useCallback(async () => {
    setLoading(true)
    await load()
  }, [load])

  useEffect(() => {
    let active = true
    void Promise.allSettled([opsApi.observability(), opsApi.queueMetrics()]).then(([obsRes, queueRes]) => {
      if (!active) return
      if (obsRes.status === 'fulfilled') setSnapshot(obsRes.value)
      if (queueRes.status === 'fulfilled') setQueues(queueRes.value)
      setLoading(false)
    })
    return () => { active = false }
  }, [])

  async function inspectTrace(traceId: string) {
    setTraceDetail({ id: traceId, spans: null })
    try {
      const data = await opsApi.trace(traceId)
      setTraceDetail((current) => current?.id === traceId ? { id: traceId, spans: data.events } : current)
    } catch {
      setTraceDetail((current) => current?.id === traceId ? undefined : current)
    }
  }

  const stageRows = useMemo<StageRow[]>(() => {
    if (!snapshot) return []
    return Object.entries(snapshot.recent_stages)
      .map(([stage, stats]) => ({ stage, ...stats }))
      .sort((a, b) => b.count - a.count)
  }, [snapshot])

  const queueRows = useMemo<QueueRow[]>(() => {
    if (!queues) return []
    const rows: QueueRow[] = []
    for (const [queue, buckets] of Object.entries(queues)) {
      if (!Array.isArray(buckets)) continue
      for (const bucket of buckets) {
        rows.push({ ...bucket, queue, key: `${queue}-${bucket.status}` })
      }
    }
    return rows
  }, [queues])

  const summary = useMemo(() => {
    const totals = snapshot?.process_totals ?? {}
    let totalSpans = 0
    let errorSpans = 0
    for (const [key, val] of Object.entries(totals)) {
      if (key.endsWith('.errors')) errorSpans += val
      else totalSpans += val
    }
    const tokens = stageRows.reduce((sum, row) => sum + row.prompt_tokens + row.completion_tokens, 0)
    const cacheHits = stageRows.reduce((sum, row) => sum + row.cache_hits, 0)
    const pendingJobs = queueRows
      .filter((row) => row.status === 'queued' || row.status === 'processing')
      .reduce((sum, row) => sum + row.count, 0)
    const maxOverdue = queueRows.reduce((max, row) => Math.max(max, row.overdue_seconds), 0)
    return { totalSpans, errorSpans, tokens, cacheHits, pendingJobs, maxOverdue }
  }, [queueRows, snapshot, stageRows])

  const filteredEvents = useMemo(() => {
    const events = [...(snapshot?.events ?? [])].reverse()
    const q = traceQuery.trim().toLowerCase()
    return events.filter((event) => {
      if (stageFilter !== 'all' && event.stage !== stageFilter) return false
      if (!q) return true
      return event.trace_id.toLowerCase().includes(q)
        || event.stage.toLowerCase().includes(q)
        || (event.intent ?? '').toLowerCase().includes(q)
        || (event.model ?? '').toLowerCase().includes(q)
    })
  }, [snapshot, stageFilter, traceQuery])

  const stageOptions = useMemo(
    () => [
      { value: 'all', label: '全部阶段' },
      ...stageRows.map((row) => ({ value: row.stage, label: stageNames[row.stage] ?? row.stage })),
    ],
    [stageRows],
  )

  return (
    <div className="observability-grid">
      <div>
        <Segmented<'telemetry' | 'badcases'>
          value={section}
          onChange={setSection}
          options={[
            { label: '链路与队列监控', value: 'telemetry' },
            { label: '问答反馈与 Badcase', value: 'badcases' },
          ]}
        />
      </div>

      {section === 'badcases' ? (
        <BadcasePanel onInspectTrace={(id) => void inspectTrace(id)} />
      ) : (
        <>
          <div className="kpi-grid" style={{ marginBottom: 0 }}>
        <div className="kpi-card">
          <span className="kpi-label">进程累计 Span</span>
          <span className="kpi-value">{summary.totalSpans}</span>
          <span className="kpi-sub">异常 Span：{summary.errorSpans}</span>
        </div>
        <div className="kpi-card">
          <span className="kpi-label">近期模型 Token</span>
          <span className="kpi-value">{summary.tokens.toLocaleString('zh-CN')}</span>
          <span className="kpi-sub">最近 200 条记录汇总</span>
        </div>
        <div className="kpi-card">
          <span className="kpi-label">知识缓存命中</span>
          <span className="kpi-value">{summary.cacheHits}</span>
          <span className="kpi-sub">按 COMMERCE_CACHE_SIZE 启用</span>
        </div>
        <div className={`kpi-card ${summary.maxOverdue > 30 ? 'attention' : ''}`}>
          <span className="kpi-label">异步队列待处理</span>
          <span className="kpi-value">{summary.pendingJobs}</span>
          <span className="kpi-sub">
            {summary.maxOverdue > 0 ? `最大到期延误 ${summary.maxOverdue}s` : '当前无到期积压'}
          </span>
        </div>
      </div>

      <div className="record-grid">
        <Card
          title="各阶段耗时与 Token 统计"
          extra={<Button size="small" icon={<ReloadOutlined />} onClick={() => void refresh()} loading={loading}>刷新指标</Button>}
        >
          <Table
            rowKey="stage"
            size="small"
            loading={loading}
            dataSource={stageRows}
            pagination={false}
            scroll={{ x: 480 }}
            columns={[
              { title: '阶段', render: (_, row) => stageNames[row.stage] ?? row.stage },
              { title: '次数', dataIndex: 'count', width: 70 },
              {
                title: 'P95 耗时',
                width: 110,
                render: (_, row) => (
                  <Tag color={row.p95_ms >= 2000 ? 'error' : row.p95_ms >= 500 ? 'warning' : 'success'}>
                    {row.p95_ms.toFixed(1)} ms
                  </Tag>
                ),
              },
              { title: '缓存命中', dataIndex: 'cache_hits', width: 82 },
              {
                title: 'Tokens (入/出)',
                width: 120,
                render: (_, row) => (row.prompt_tokens || row.completion_tokens)
                  ? `${row.prompt_tokens} / ${row.completion_tokens}`
                  : '-',
              },
            ]}
          />
        </Card>

        <Card title="持久化异步任务队列（/ops/queue-metrics）">
          {queueRows.length === 0 && !loading ? (
            <Empty description="当前暂无异步队列任务记录" />
          ) : (
            <Table
              rowKey="key"
              size="small"
              loading={loading}
              dataSource={queueRows}
              pagination={false}
              scroll={{ x: 460 }}
              columns={[
                { title: '队列', render: (_, row) => queueLabels[row.queue] ?? row.queue },
                {
                  title: '状态',
                  render: (_, row) => (
                    <Tag color={statusColors[row.status] ?? 'default'}>
                      {statusNames[row.status] ?? row.status}
                    </Tag>
                  ),
                },
                { title: '数量', dataIndex: 'count', width: 70 },
                { title: '最大重试', dataIndex: 'max_attempts', width: 85 },
                {
                  title: '到期延误',
                  width: 100,
                  render: (_, row) => row.overdue_seconds > 0
                    ? <Tag color={row.overdue_seconds > 30 ? 'error' : 'warning'}>{row.overdue_seconds}s</Tag>
                    : <span className="muted">0s</span>,
                },
              ]}
            />
          )}
        </Card>
      </div>

      <Card title="近期追踪事件（点击 Trace ID 查看调用链）">
        <div className="table-toolbar">
          <Select value={stageFilter} onChange={setStageFilter} options={stageOptions} style={{ width: 170 }} />
          <Input
            allowClear
            prefix={<SearchOutlined />}
            placeholder="搜索 Trace ID、意图或模型名"
            style={{ width: 260 }}
            value={traceQuery}
            onChange={(event) => setTraceQuery(event.target.value)}
          />
        </div>
        <Table
          rowKey="span_id"
          size="small"
          loading={loading}
          dataSource={filteredEvents}
          pagination={{ pageSize: 10 }}
          scroll={{ x: 760 }}
          columns={[
            {
              title: 'Trace ID',
              width: 150,
              render: (_, row) => (
                <Button type="link" size="small" className="trace-pill" onClick={() => void inspectTrace(row.trace_id)}>
                  {row.trace_id.slice(0, 12)}…
                </Button>
              ),
            },
            { title: '阶段', width: 130, render: (_, row) => stageNames[row.stage] ?? row.stage },
            {
              title: '结果',
              width: 80,
              render: (_, row) => <Tag color={row.ok ? 'success' : 'error'}>{row.ok ? '成功' : (row.error_type ?? '异常')}</Tag>,
            },
            {
              title: '耗时',
              width: 100,
              render: (_, row) => `${row.duration_ms.toFixed(1)} ms`,
            },
            {
              title: '关键维度',
              render: (_, row) => (
                <Space wrap size={4}>
                  {row.intent && <Tag color="blue">意图: {row.intent}</Tag>}
                  {row.model && <Tag>{row.model}</Tag>}
                  {row.cache_hit && <Tag color="green">缓存命中</Tag>}
                  {row.rewritten && <Tag color="cyan">已改写</Tag>}
                  {row.article_id && <Tag>知识 #{row.article_id}</Tag>}
                  {typeof row.total_tokens === 'number' && row.total_tokens > 0 && <Tag>{row.total_tokens} tok</Tag>}
                </Space>
              ),
            },
          ]}
        />
      </Card>
        </>
      )}

      <Drawer
        title={traceDetail ? `Trace 调用链 · ${traceDetail.id}` : 'Trace 调用链'}
        open={Boolean(traceDetail)}
        onClose={() => setTraceDetail(undefined)}
        size={580}
      >
        {traceDetail?.spans === null ? (
          <Typography.Text type="secondary">正在加载 Trace 详情…</Typography.Text>
        ) : traceDetail?.spans?.length ? (
          <Space direction="vertical" style={{ width: '100%' }} size="middle">
            {traceDetail.spans.map((span) => (
              <Card key={span.span_id} size="small" title={
                <Space>
                  <strong>{stageNames[span.stage] ?? span.stage}</strong>
                  <Tag color={span.ok ? 'success' : 'error'}>{span.ok ? 'OK' : (span.error_type ?? 'ERR')}</Tag>
                  <span className="muted" style={{ fontSize: 12 }}>{span.duration_ms.toFixed(2)} ms</span>
                </Space>
              }>
                <Descriptions size="small" column={2}>
                  <Descriptions.Item label="Span ID"><span className="trace-pill">{span.span_id.slice(0, 12)}</span></Descriptions.Item>
                  {span.intent && <Descriptions.Item label="意图">{span.intent}</Descriptions.Item>}
                  {typeof span.confidence === 'number' && <Descriptions.Item label="置信度">{span.confidence}</Descriptions.Item>}
                  {span.model && <Descriptions.Item label="模型">{span.model}</Descriptions.Item>}
                  {span.article_id && <Descriptions.Item label="命中知识">{span.article_id}</Descriptions.Item>}
                  {typeof span.total_tokens === 'number' && <Descriptions.Item label="Token">{span.total_tokens}</Descriptions.Item>}
                  {typeof span.estimated_cost === 'number' && <Descriptions.Item label="估算成本">{span.estimated_cost}</Descriptions.Item>}
                  {span.cache_hit !== undefined && <Descriptions.Item label="缓存命中">{span.cache_hit ? '是' : '否'}</Descriptions.Item>}
                </Descriptions>
              </Card>
            ))}
          </Space>
        ) : (
          <Empty description="内存中未找到该 Trace 记录（仅保留最近 2000 个 Span）" />
        )}
      </Drawer>
    </div>
  )
}
