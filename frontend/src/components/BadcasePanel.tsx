import { DownloadOutlined, ReloadOutlined } from '@ant-design/icons'
import { App, Button, Card, Empty, Form, Input, Modal, Select, Space, Table, Tag, Typography } from 'antd'
import { useCallback, useEffect, useState } from 'react'
import {
  date, feedbackReasons, feedbackStatusColors, feedbackStatusNames, opsApi,
} from '../api/commerce'
import type { BadcaseItem, FeedbackRating, FeedbackReason, FeedbackStatus } from '../types/api'

interface BadcasePanelProps {
  onInspectTrace: (traceId: string) => void
}

export function BadcasePanel({ onInspectTrace }: BadcasePanelProps) {
  const [items, setItems] = useState<BadcaseItem[]>([])
  const [loading, setLoading] = useState(true)
  const [exporting, setExporting] = useState(false)
  const [saving, setSaving] = useState(false)
  const [rating, setRating] = useState<'all' | FeedbackRating>('down')
  const [reviewStatus, setReviewStatus] = useState<'all' | FeedbackStatus>('all')
  const [reasonTag, setReasonTag] = useState<FeedbackReason | 'all'>('all')
  const [editing, setEditing] = useState<BadcaseItem>()
  const [form] = Form.useForm<{ review_status: FeedbackStatus; reviewer_note?: string }>()
  const { message } = App.useApp()

  const fetchItems = useCallback(async (
    nextRating: 'all' | FeedbackRating,
    nextStatus: 'all' | FeedbackStatus,
    nextReason: FeedbackReason | 'all',
  ) => {
    try {
      const list = await opsApi.feedback({
        rating: nextRating,
        review_status: nextStatus,
        ...(nextReason !== 'all' ? { reason_tag: nextReason } : {}),
        limit: 50,
      })
      setItems(list)
    } catch {
      /* shared request notifier */
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => {
    let active = true
    void opsApi.feedback({
      rating,
      review_status: reviewStatus,
      ...(reasonTag !== 'all' ? { reason_tag: reasonTag } : {}),
      limit: 50,
    }).then((list) => {
      if (active) setItems(list)
    }).catch(() => {
      /* shared request notifier */
    }).finally(() => {
      if (active) setLoading(false)
    })
    return () => { active = false }
  }, [rating, reviewStatus, reasonTag])

  function reload() {
    setLoading(true)
    void fetchItems(rating, reviewStatus, reasonTag)
  }

  function openReview(item: BadcaseItem) {
    setEditing(item)
    form.setFieldsValue({
      review_status: item.review_status,
      reviewer_note: item.reviewer_note ?? '',
    })
  }

  async function submitReview(values: { review_status: FeedbackStatus; reviewer_note?: string }) {
    if (!editing || saving) return
    setSaving(true)
    try {
      const updated = await opsApi.reviewFeedback(editing.id, {
        review_status: values.review_status,
        reviewer_note: values.reviewer_note?.trim() ?? '',
      })
      setItems((prev) => prev.map((item) => item.id === updated.id ? updated : item))
      setEditing(undefined)
      void message.success('复盘状态已保存')
    } catch {
      /* shared request notifier */
    } finally {
      setSaving(false)
    }
  }

  async function handleExport() {
    if (exporting) return
    setExporting(true)
    try {
      const targetStatus = reviewStatus === 'all' ? 'open' : reviewStatus
      const candidates = await opsApi.exportFeedback(targetStatus)
      if (candidates.length === 0) {
        void message.info('当前筛选状态下暂无可导出的脱敏点踩候选')
        return
      }
      const blob = new Blob([JSON.stringify(candidates, null, 2)], { type: 'application/json;charset=utf-8' })
      const url = URL.createObjectURL(blob)
      const anchor = document.createElement('a')
      anchor.href = url
      anchor.download = `badcase-candidates-${targetStatus}.json`
      document.body.appendChild(anchor)
      anchor.click()
      anchor.remove()
      URL.revokeObjectURL(url)
      void message.success(`已导出 ${candidates.length} 条脱敏候选（纳入评测集前请人工标注预期意图）`)
    } catch {
      /* shared request notifier */
    } finally {
      setExporting(false)
    }
  }

  return (
    <Card
      title={`问答反馈与 Badcase 复盘（${items.length}）`}
      extra={
        <Space wrap>
          <Button
            size="small"
            icon={<DownloadOutlined />}
            loading={exporting}
            onClick={() => void handleExport()}
          >
            导出脱敏评测集
          </Button>
          <Button size="small" icon={<ReloadOutlined />} loading={loading} onClick={reload}>
            刷新
          </Button>
        </Space>
      }
    >
      <div className="table-toolbar">
        <Select
          aria-label="评分筛选"
          value={rating}
          onChange={(val) => { setLoading(true); setRating(val) }}
          style={{ width: 120 }}
          options={[
            { value: 'down', label: '仅看点踩' },
            { value: 'up', label: '仅看点赞' },
            { value: 'all', label: '全部评分' },
          ]}
        />
        <Select
          aria-label="复盘状态筛选"
          value={reviewStatus}
          onChange={(val) => { setLoading(true); setReviewStatus(val) }}
          style={{ width: 130 }}
          options={[
            { value: 'all', label: '全部状态' },
            { value: 'open', label: '待处理' },
            { value: 'resolved', label: '已处理' },
            { value: 'ignored', label: '已忽略' },
          ]}
        />
        <Select
          aria-label="原因标签筛选"
          value={reasonTag}
          onChange={(val) => { setLoading(true); setReasonTag(val) }}
          style={{ width: 140 }}
          options={[
            { value: 'all', label: '全部原因' },
            ...feedbackReasons.map((tag) => ({ value: tag, label: tag })),
          ]}
        />
      </div>

      {!loading && items.length === 0 ? (
        <Empty description="当前筛选条件下暂无用户反馈" />
      ) : (
        <Table
          rowKey="id"
          size="small"
          loading={loading}
          dataSource={items}
          pagination={{ pageSize: 10 }}
          scroll={{ x: 860 }}
          expandable={{
            expandedRowRender: (item) => (
              <div className="badcase-qa">
                <div className="badcase-box">
                  <strong>买家提问：</strong>{item.question ?? '（无关联用户提问）'}
                </div>
                <div className="badcase-box">
                  <strong>助手回答：</strong>{item.answer}
                </div>
                {item.comment && (
                  <div className="badcase-box">
                    <strong>买家补充：</strong>{item.comment}
                  </div>
                )}
                {item.reviewer_note && (
                  <div className="badcase-box">
                    <strong>运营复盘备注：</strong>{item.reviewer_note}
                  </div>
                )}
                {item.references.length > 0 && (
                  <div className="badcase-box">
                    <strong>命中知识引用：</strong>
                    {item.references.map((ref) => `${ref.title}（${ref.source_id}）`).join('；')}
                  </div>
                )}
              </div>
            ),
          }}
          columns={[
            {
              title: '评分 / 原因',
              width: 150,
              render: (_, item) => (
                <Space wrap size={4}>
                  <Tag color={item.rating === 'down' ? 'error' : 'success'}>
                    {item.rating === 'down' ? '点踩' : '点赞'}
                  </Tag>
                  {item.reason_tag && <Tag color="orange">{item.reason_tag}</Tag>}
                </Space>
              ),
            },
            {
              title: '买家与问题摘要',
              render: (_, item) => (
                <div>
                  <Typography.Text ellipsis={{ tooltip: item.question ?? undefined }} style={{ maxWidth: 260, display: 'block' }}>
                    {item.question || '（无关联提问）'}
                  </Typography.Text>
                  <small className="muted">买家：{item.username}</small>
                </div>
              ),
            },
            {
              title: '系统意图 / Trace',
              width: 190,
              render: (_, item) => (
                <Space direction="vertical" size={2}>
                  <span>{item.intent ? <Tag color="blue">{item.intent}</Tag> : <span className="muted">未记录意图</span>}</span>
                  {item.trace_id ? (
                    <Button
                      type="link"
                      size="small"
                      className="trace-pill"
                      style={{ padding: 0, height: 'auto' }}
                      onClick={() => onInspectTrace(item.trace_id!)}
                    >
                      {item.trace_id.slice(0, 12)}…
                    </Button>
                  ) : (
                    <span className="muted" style={{ fontSize: 12 }}>旧消息无 Trace</span>
                  )}
                </Space>
              ),
            },
            {
              title: '复盘状态',
              width: 96,
              render: (_, item) => (
                <Tag color={feedbackStatusColors[item.review_status]}>
                  {feedbackStatusNames[item.review_status]}
                </Tag>
              ),
            },
            {
              title: '更新时间',
              width: 160,
              render: (_, item) => date(item.updated_at),
            },
            {
              title: '操作',
              width: 90,
              render: (_, item) => (
                <Button type="link" size="small" onClick={() => openReview(item)}>
                  复盘处理
                </Button>
              ),
            },
          ]}
        />
      )}

      <Modal
        title={editing ? `复盘反馈 #${editing.id}` : '复盘反馈'}
        open={Boolean(editing)}
        onCancel={() => setEditing(undefined)}
        onOk={() => form.submit()}
        confirmLoading={saving}
        okText="保存"
      >
        <Form form={form} layout="vertical" onFinish={(values) => void submitReview(values)}>
          <Form.Item name="review_status" label="处理状态" rules={[{ required: true }]}>
            <Select
              options={[
                { value: 'open', label: '待处理' },
                { value: 'resolved', label: '已处理' },
                { value: 'ignored', label: '已忽略' },
              ]}
            />
          </Form.Item>
          <Form.Item name="reviewer_note" label="复盘备注（选填）">
            <Input.TextArea rows={3} maxLength={300} placeholder="记录根因分析、需补充的知识条款或后续跟进计划" />
          </Form.Item>
        </Form>
      </Modal>
    </Card>
  )
}
