import { CloseCircleFilled, EyeOutlined, PictureOutlined, UploadOutlined } from '@ant-design/icons'
import { Alert, App, Button, Image, Space, Spin, Tag, Typography, Upload } from 'antd'
import { useEffect, useState } from 'react'
import { opsApi, supportApi, validateAttachmentFile } from '../api/commerce'
import { normalizeError } from '../api/errors'
import type { VisionAdvice } from '../types/api'

export function AttachmentGallery({
  ids,
  size = 72,
  onRemove,
}: {
  ids: string[]
  size?: number
  onRemove?: (id: string) => void
}) {
  const [urls, setUrls] = useState<Record<string, string>>({})
  const [failed, setFailed] = useState<Record<string, boolean>>({})
  const idsKey = ids.join(',')

  useEffect(() => {
    const list = idsKey ? idsKey.split(',') : []
    if (list.length === 0) return
    const controller = new AbortController()
    const created: string[] = []

    void Promise.all(list.map(async (id) => {
      try {
        const blob = await supportApi.fetchAttachmentBlob(id, controller.signal)
        if (controller.signal.aborted) return
        const objectUrl = URL.createObjectURL(blob)
        created.push(objectUrl)
        setUrls((prev) => ({ ...prev, [id]: objectUrl }))
      } catch {
        if (!controller.signal.aborted) {
          setFailed((prev) => ({ ...prev, [id]: true }))
        }
      }
    }))

    return () => {
      controller.abort()
      for (const url of created) URL.revokeObjectURL(url)
    }
  }, [idsKey])

  if (ids.length === 0) return null

  return (
    <Image.PreviewGroup>
      <div className="attachment-grid">
        {ids.map((id) => {
          const src = urls[id]
          const isFailed = failed[id]
          return (
            <div key={id} className="attachment-thumb" style={{ width: size, height: size }}>
              {src ? (
                <Image
                  src={src}
                  width={size}
                  height={size}
                  alt={`凭证图 ${id.slice(0, 6)}`}
                  style={{ objectFit: 'cover', borderRadius: 8 }}
                />
              ) : isFailed ? (
                <div className="attachment-fallback" title="图片加载失败">
                  <PictureOutlined />
                  <span>加载失败</span>
                </div>
              ) : (
                <div className="attachment-fallback"><Spin size="small" /></div>
              )}
              {onRemove && (
                <button
                  type="button"
                  className="attachment-remove"
                  aria-label="移除图片"
                  onClick={() => onRemove(id)}
                >
                  <CloseCircleFilled />
                </button>
              )}
            </div>
          )
        })}
      </div>
    </Image.PreviewGroup>
  )
}

export function AttachmentUploader({
  value,
  onChange,
  maxCount = 3,
  disabled = false,
}: {
  value: string[]
  onChange: (next: string[]) => void
  maxCount?: number
  disabled?: boolean
}) {
  const [uploading, setUploading] = useState(false)
  const { message } = App.useApp()

  async function handleSelect(file: File) {
    if (uploading || disabled) return Upload.LIST_IGNORE
    if (value.length >= maxCount) {
      void message.warning(`最多上传 ${maxCount} 张凭证图`)
      return Upload.LIST_IGNORE
    }
    const invalid = validateAttachmentFile(file)
    if (invalid) {
      void message.error(invalid)
      return Upload.LIST_IGNORE
    }
    setUploading(true)
    try {
      const receipt = await supportApi.uploadAttachment(file)
      onChange([...value, receipt.id])
      void message.success('凭证图已上传')
    } catch {
      /* shared request notifier */
    } finally {
      setUploading(false)
    }
    return false
  }

  return (
    <div className="attachment-uploader">
      <div className="attachment-uploader-head">
        <span className="muted" style={{ fontSize: 12 }}>
          商品凭证图（选填，{value.length}/{maxCount} 张，JPG/PNG/WebP ≤ 5MB）
        </span>
        {value.length < maxCount && (
          <Upload
            accept=".jpg,.jpeg,.png,.webp,image/jpeg,image/png,image/webp"
            showUploadList={false}
            disabled={disabled || uploading}
            beforeUpload={(file) => handleSelect(file)}
          >
            <Button size="small" icon={<UploadOutlined />} loading={uploading} disabled={disabled}>
              上传图片
            </Button>
          </Upload>
        )}
      </div>
      {value.length > 0 && (
        <AttachmentGallery
          ids={value}
          size={60}
          onRemove={disabled ? undefined : (id) => onChange(value.filter((item) => item !== id))}
        />
      )}
    </div>
  )
}

export function VisionReviewBox({ caseId }: { caseId: string }) {
  const [loading, setLoading] = useState(false)
  const [advice, setAdvice] = useState<VisionAdvice>()
  const [notice, setNotice] = useState<{ type: 'info' | 'warning'; text: string }>()

  async function runReview() {
    if (loading) return
    setLoading(true)
    setNotice(undefined)
    try {
      const result = await opsApi.visionReview(caseId)
      setAdvice(result)
    } catch (failure) {
      const err = normalizeError(failure)
      setNotice({
        type: err.status === 501 ? 'info' : 'warning',
        text: err.message,
      })
    } finally {
      setLoading(false)
    }
  }

  return (
    <div className="vision-review-box">
      <div className="vision-review-head">
        <Space size={6}>
          <strong style={{ fontSize: 13 }}>AI 视觉辅助初审</strong>
          <Tag color="gold" style={{ marginInlineEnd: 0 }}>仅供参考 · 不自动审批</Tag>
        </Space>
        <Button size="small" icon={<EyeOutlined />} loading={loading} onClick={() => void runReview()}>
          {advice ? '刷新初审意见' : '生成初审意见'}
        </Button>
      </div>
      {notice && <Alert type={notice.type} showIcon title={notice.text} style={{ marginTop: 8 }} />}
      {advice && (
        <div className="vision-review-result">
          <div style={{ marginBottom: 4 }}>
            <Tag color="blue">置信度：{advice.confidence}</Tag>
          </div>
          <Typography.Paragraph style={{ marginBottom: 0, fontSize: 13, whiteSpace: 'pre-wrap' }}>
            {advice.summary}
          </Typography.Paragraph>
        </div>
      )}
    </div>
  )
}
