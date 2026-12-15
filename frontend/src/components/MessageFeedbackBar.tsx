import { DislikeFilled, DislikeOutlined, LikeFilled, LikeOutlined } from '@ant-design/icons'
import { App, Button, Input, Popover, Space, Tag, Tooltip } from 'antd'
import { useState } from 'react'
import { feedbackReasons, supportApi } from '../api/commerce'
import type { FeedbackReason, MessageFeedback } from '../types/api'

interface MessageFeedbackBarProps {
  messageId: number
  feedback?: MessageFeedback | null
  onChange: (next: MessageFeedback | null) => void
}

export function MessageFeedbackBar({ messageId, feedback, onChange }: MessageFeedbackBarProps) {
  const [open, setOpen] = useState(false)
  const [busy, setBusy] = useState(false)
  const [reason, setReason] = useState<FeedbackReason | null>(feedback?.reason_tag ?? null)
  const [comment, setComment] = useState(feedback?.comment ?? '')
  const { message } = App.useApp()

  const isUp = feedback?.rating === 'up'
  const isDown = feedback?.rating === 'down'

  async function toggleUp() {
    if (busy) return
    setBusy(true)
    try {
      if (isUp) {
        await supportApi.clearFeedback(messageId)
        onChange(null)
        void message.info('已取消评价')
      } else {
        const receipt = await supportApi.setFeedback(messageId, { rating: 'up' })
        onChange({ rating: receipt.rating, reason_tag: receipt.reason_tag, comment: receipt.comment })
        setOpen(false)
        void message.success('感谢反馈')
      }
    } catch {
      /* handled by global request notifier */
    } finally {
      setBusy(false)
    }
  }

  function handlePopoverOpen(nextOpen: boolean) {
    if (nextOpen) {
      setReason(feedback?.rating === 'down' ? (feedback.reason_tag ?? null) : null)
      setComment(feedback?.rating === 'down' ? (feedback.comment ?? '') : '')
    }
    setOpen(nextOpen)
  }

  async function submitDown() {
    if (busy) return
    setBusy(true)
    try {
      const trimmed = comment.trim()
      const receipt = await supportApi.setFeedback(messageId, {
        rating: 'down',
        reason_tag: reason,
        comment: trimmed || null,
      })
      onChange({ rating: receipt.rating, reason_tag: receipt.reason_tag, comment: receipt.comment })
      setOpen(false)
      void message.success('已记录问题反馈，感谢帮助我们改进')
    } catch {
      /* handled by global request notifier */
    } finally {
      setBusy(false)
    }
  }

  async function clearDown() {
    if (busy) return
    setBusy(true)
    try {
      await supportApi.clearFeedback(messageId)
      onChange(null)
      setOpen(false)
      void message.info('已撤销反馈')
    } catch {
      /* handled by global request notifier */
    } finally {
      setBusy(false)
    }
  }

  const downForm = (
    <div className="feedback-popover">
      <div className="feedback-popover-title">这条回答哪里不够理想？（可选）</div>
      <Space wrap size={[6, 6]} style={{ marginBottom: 10 }}>
        {feedbackReasons.map((tag) => (
          <Tag.CheckableTag
            key={tag}
            checked={reason === tag}
            onChange={(checked) => setReason(checked ? tag : null)}
            className="feedback-reason-chip"
          >
            {tag}
          </Tag.CheckableTag>
        ))}
      </Space>
      <Input.TextArea
        rows={2}
        maxLength={300}
        placeholder="补充说明（最多 300 字，选填）"
        value={comment}
        onChange={(event) => setComment(event.target.value)}
        style={{ marginBottom: 10 }}
      />
      <div className="feedback-popover-actions">
        {isDown ? (
          <Button size="small" type="text" danger loading={busy} onClick={() => void clearDown()}>
            撤销点踩
          </Button>
        ) : <span />}
        <Space size={6}>
          <Button size="small" onClick={() => setOpen(false)} disabled={busy}>取消</Button>
          <Button size="small" type="primary" loading={busy} onClick={() => void submitDown()}>
            提交反馈
          </Button>
        </Space>
      </div>
    </div>
  )

  return (
    <span className="turn-feedback">
      <Tooltip title={isUp ? '取消有帮助' : '有帮助'}>
        <Button
          type="text"
          size="small"
          aria-label="有帮助"
          className={`turn-copy-btn ${isUp ? 'active-up' : ''}`}
          disabled={busy}
          icon={isUp ? <LikeFilled /> : <LikeOutlined />}
          onClick={() => void toggleUp()}
        />
      </Tooltip>
      <Popover
        trigger="click"
        placement="bottomLeft"
        open={open}
        onOpenChange={handlePopoverOpen}
        content={downForm}
      >
        <Tooltip title={isDown ? '修改或撤销反馈' : '没解决 / 报告问题'}>
          <Button
            type="text"
            size="small"
            aria-label="没解决"
            className={`turn-copy-btn ${isDown ? 'active-down' : ''}`}
            disabled={busy}
            icon={isDown ? <DislikeFilled /> : <DislikeOutlined />}
          />
        </Tooltip>
      </Popover>
      {isDown && feedback?.reason_tag && (
        <span className="feedback-pill">{feedback.reason_tag}</span>
      )}
    </span>
  )
}
