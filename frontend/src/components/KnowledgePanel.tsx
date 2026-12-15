import {
  CloudUploadOutlined, DeleteOutlined, FileTextOutlined, HistoryOutlined,
  ReloadOutlined, RollbackOutlined, SearchOutlined,
} from '@ant-design/icons'
import {
  Alert, App, Button, Card, Drawer, Empty, Form, Input, InputNumber,
  Popconfirm, Radio, Select, Space, Table, Tag, Typography, Upload,
} from 'antd'
import { useCallback, useEffect, useState } from 'react'
import { opsApi } from '../api/commerce'
import type {
  KnowledgeArticle, KnowledgeArticlesResponse, KnowledgePreviewRequest,
  KnowledgeVersionItem,
} from '../types/api'

const MAX_DOC_BYTES = 1024 * 1024
const DEFAULT_CATEGORIES = ['商品', '订单', '物流', '取消与改址', '退换货', '退款', '活动', '发票']

export function KnowledgePanel() {
  const [data, setData] = useState<KnowledgeArticlesResponse>()
  const [loading, setLoading] = useState(true)
  const [queryInput, setQueryInput] = useState('')
  const [q, setQ] = useState('')
  const [category, setCategory] = useState<string>('all')
  const [merchantFilter, setMerchantFilter] = useState<string>('all')
  const [customMerchant, setCustomMerchant] = useState('')
  const [page, setPage] = useState(1)
  const [pageSize, setPageSize] = useState(20)

  const [importOpen, setImportOpen] = useState(false)
  const [previewing, setPreviewing] = useState(false)
  const [publishing, setPublishing] = useState(false)
  const [previewChunks, setPreviewChunks] = useState<KnowledgeArticle[]>([])
  const [previewWarnings, setPreviewWarnings] = useState<string[]>([])
  const [publishMode, setPublishMode] = useState<'merge' | 'replace'>('merge')
  const [importForm] = Form.useForm<KnowledgePreviewRequest>()

  const [versionsOpen, setVersionsOpen] = useState(false)
  const [versionsLoading, setVersionsLoading] = useState(false)
  const [activating, setActivating] = useState<string>()
  const [versions, setVersions] = useState<KnowledgeVersionItem[]>([])

  const { message } = App.useApp()

  const resolvedMerchant = merchantFilter === 'all'
    ? undefined
    : merchantFilter === 'general'
      ? ''
      : customMerchant.trim() || undefined

  const fetchArticles = useCallback(async (params: {
    q: string
    category: string
    merchant?: string
    page: number
    pageSize: number
  }) => {
    try {
      const result = await opsApi.knowledgeArticles({
        q: params.q,
        ...(params.category !== 'all' ? { category: params.category } : {}),
        ...(params.merchant !== undefined ? { merchant: params.merchant } : {}),
        page: params.page,
        page_size: params.pageSize,
      })
      setData(result)
    } catch {
      /* shared request notifier */
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => {
    const controller = new AbortController()
    void opsApi.knowledgeArticles({
      q,
      ...(category !== 'all' ? { category } : {}),
      ...(resolvedMerchant !== undefined ? { merchant: resolvedMerchant } : {}),
      page,
      page_size: pageSize,
    }).then((result) => {
      if (!controller.signal.aborted) setData(result)
    }).catch(() => {
      /* shared request notifier */
    }).finally(() => {
      if (!controller.signal.aborted) setLoading(false)
    })
    return () => controller.abort()
  }, [category, page, pageSize, q, resolvedMerchant])

  function reload() {
    setLoading(true)
    void fetchArticles({ q, category, merchant: resolvedMerchant, page, pageSize })
  }

  async function loadVersions() {
    setVersionsLoading(true)
    try {
      const res = await opsApi.knowledgeVersions()
      setVersions(res.items)
    } catch {
      /* shared request notifier */
    } finally {
      setVersionsLoading(false)
    }
  }

  function openVersions() {
    setVersionsOpen(true)
    void loadVersions()
  }

  function openImport() {
    setPreviewChunks([])
    setPreviewWarnings([])
    setPublishMode('merge')
    importForm.setFieldsValue({
      filename: 'shop-policy.md',
      content: '',
      category: (data?.categories ?? DEFAULT_CATEGORIES)[0] ?? '退换货',
      merchant: '',
      channel: '',
      policy_version: '',
      max_chars: 600,
      overlap: 80,
    })
    setImportOpen(true)
  }

  async function handleFileSelect(file: File) {
    const lower = file.name.toLowerCase()
    if (!lower.endsWith('.md') && !lower.endsWith('.txt')) {
      void message.error('仅支持 UTF-8 编码的 Markdown (.md) 或 TXT (.txt) 文件')
      return Upload.LIST_IGNORE
    }
    if (file.size > MAX_DOC_BYTES) {
      void message.error('文档大小不能超过 1 MB')
      return Upload.LIST_IGNORE
    }
    try {
      const text = await file.text()
      importForm.setFieldsValue({ filename: file.name, content: text })
      setPreviewChunks([])
      setPreviewWarnings([])
      void message.success(`已读取 ${file.name}（${text.length} 字）`)
    } catch {
      void message.error('读取文件失败，请确认文件为 UTF-8 编码')
    }
    return false
  }

  async function handlePreview(values: KnowledgePreviewRequest) {
    if (previewing) return
    setPreviewing(true)
    try {
      const res = await opsApi.previewKnowledgeChunks({
        filename: values.filename.trim(),
        content: values.content,
        category: values.category,
        merchant: values.merchant?.trim() ?? '',
        channel: values.channel?.trim() ?? '',
        policy_version: values.policy_version?.trim() ?? '',
        max_chars: values.max_chars ?? 600,
        overlap: values.overlap ?? 80,
      })
      setPreviewChunks(res.chunks)
      setPreviewWarnings(res.warnings)
      void message.success(`切块预览完成，共 ${res.count} 条知识`)
    } catch {
      /* shared request notifier */
    } finally {
      setPreviewing(false)
    }
  }

  async function handlePublish() {
    if (publishing || previewChunks.length === 0) return
    setPublishing(true)
    try {
      const res = await opsApi.publishKnowledge(previewChunks, publishMode)
      if (res.reloaded) {
        void message.success(`发布并热生效成功：版本 ${res.version}（共 ${res.articles} 条）`)
      } else {
        void message.info(`语料与当前生效版本 ${res.version} 一致，无需重载`)
      }
      setImportOpen(false)
      setPreviewChunks([])
      setPreviewWarnings([])
      setPage(1)
      setLoading(true)
      void fetchArticles({ q, category, merchant: resolvedMerchant, page: 1, pageSize })
    } catch {
      /* shared request notifier */
    } finally {
      setPublishing(false)
    }
  }

  async function handleActivate(version: string) {
    if (activating) return
    setActivating(version)
    try {
      const res = await opsApi.activateKnowledgeVersion(version)
      void message.success(`已热回滚至版本 ${res.version}（共 ${res.articles} 条）`)
      await loadVersions()
      setPage(1)
      setLoading(true)
      void fetchArticles({ q, category, merchant: resolvedMerchant, page: 1, pageSize })
    } catch {
      /* shared request notifier */
    } finally {
      setActivating(undefined)
    }
  }

  const categories = data?.categories?.length ? data.categories : DEFAULT_CATEGORIES

  return (
    <div className="observability-grid">
      <div className="kpi-grid" style={{ marginBottom: 0, gridTemplateColumns: 'repeat(3, minmax(0, 1fr))' }}>
        <div className="kpi-card">
          <span className="kpi-label">当前生效版本</span>
          <span className="kpi-value" style={{ fontSize: 20 }}>
            <Typography.Text copyable={Boolean(data?.version)} className="trace-pill" style={{ fontSize: 18 }}>
              {data?.version ?? '—'}
            </Typography.Text>
          </span>
          <span className="kpi-sub">支持免重启原子热切换</span>
        </div>
        <div className="kpi-card">
          <span className="kpi-label">匹配条目数</span>
          <span className="kpi-value">{data?.total ?? 0}</span>
          <span className="kpi-sub">八大业务分类受控索引</span>
        </div>
        <div className="kpi-card">
          <span className="kpi-label">检索模式</span>
          <span className="kpi-value" style={{ fontSize: 20 }}>
            <Tag color={data?.mode === 'hybrid' ? 'teal' : 'blue'} style={{ fontSize: 13, padding: '2px 8px' }}>
              {data?.mode === 'hybrid' ? '混合检索（BM25 + Chroma）' : '词面检索（BM25）'}
            </Tag>
          </span>
          <span className="kpi-sub">发布新版本自动清空知识缓存</span>
        </div>
      </div>

      <Card
        title={`在线知识库条目（${data?.total ?? 0}）`}
        extra={
          <Space wrap>
            <Button type="primary" size="small" icon={<CloudUploadOutlined />} onClick={openImport}>
              导入文档并发布
            </Button>
            <Button size="small" icon={<HistoryOutlined />} onClick={openVersions}>
              版本历史与回滚
            </Button>
            <Button size="small" icon={<ReloadOutlined />} loading={loading} onClick={reload}>
              刷新
            </Button>
          </Space>
        }
      >
        <div className="table-toolbar">
          <Input.Search
            allowClear
            prefix={<SearchOutlined />}
            placeholder="搜索标题、关键词或正文内容"
            style={{ width: 260 }}
            value={queryInput}
            onChange={(event) => {
              const val = event.target.value
              setQueryInput(val)
              if (!val) {
                setPage(1)
                setLoading(true)
                setQ('')
              }
            }}
            onSearch={(val) => {
              setPage(1)
              setLoading(true)
              setQ(val.trim())
            }}
          />
          <Select
            aria-label="分类筛选"
            value={category}
            style={{ width: 140 }}
            onChange={(val) => { setPage(1); setLoading(true); setCategory(val) }}
            options={[
              { value: 'all', label: '全部分类' },
              ...categories.map((item) => ({ value: item, label: item })),
            ]}
          />
          <Select
            aria-label="商家范围筛选"
            value={merchantFilter}
            style={{ width: 150 }}
            onChange={(val) => { setPage(1); setLoading(true); setMerchantFilter(val) }}
            options={[
              { value: 'all', label: '全部商家范围' },
              { value: 'general', label: '仅看通用条款' },
              { value: 'custom', label: '按指定商家筛选' },
            ]}
          />
          {merchantFilter === 'custom' && (
            <Input
              allowClear
              placeholder="输入商家标识，如 jd"
              style={{ width: 160 }}
              value={customMerchant}
              onChange={(event) => { setPage(1); setLoading(true); setCustomMerchant(event.target.value) }}
            />
          )}
        </div>

        <Table
          rowKey="id"
          size="small"
          loading={loading}
          dataSource={data?.items ?? []}
          scroll={{ x: 820 }}
          pagination={{
            current: page,
            pageSize,
            total: data?.total ?? 0,
            showSizeChanger: true,
            pageSizeOptions: ['10', '20', '50'],
            onChange: (nextPage, nextSize) => {
              setLoading(true)
              setPage(nextPage)
              setPageSize(nextSize)
            },
          }}
          expandable={{
            expandedRowRender: (item) => (
              <div className="badcase-qa">
                <div className="badcase-box">
                  <strong>正文内容：</strong>
                  <div style={{ marginTop: 4 }}>{item.answer}</div>
                </div>
                {item.keywords.length > 0 && (
                  <Space wrap size={4}>
                    <span className="muted" style={{ fontSize: 12 }}>关键词：</span>
                    {item.keywords.map((kw) => <Tag key={kw}>{kw}</Tag>)}
                  </Space>
                )}
                <div className="muted" style={{ fontSize: 12 }}>
                  条目 ID：{item.id}
                  {item.document_id ? ` · 文档 ID：${item.document_id}` : ''}
                  {item.source_location ? ` · 行号：${item.source_location}` : ''}
                  {item.effective_from || item.effective_until
                    ? ` · 生效期：${item.effective_from || '不限'} ~ ${item.effective_until || '不限'}`
                    : ''}
                </div>
              </div>
            ),
          }}
          columns={[
            {
              title: '标题与编号',
              render: (_, item) => (
                <div>
                  <strong>{item.title}</strong>
                  <small className="muted" style={{ display: 'block' }}>{item.id}</small>
                </div>
              ),
            },
            {
              title: '分类',
              width: 100,
              render: (_, item) => <Tag color="blue">{item.category}</Tag>,
            },
            {
              title: '适用范围',
              width: 180,
              render: (_, item) => (
                <Space wrap size={4}>
                  {item.merchant ? <Tag color="purple">商家: {item.merchant}</Tag> : <Tag>通用</Tag>}
                  {item.channel && <Tag color="cyan">渠道: {item.channel}</Tag>}
                  {item.sku && <Tag color="orange">SKU: {item.sku}</Tag>}
                </Space>
              ),
            },
            {
              title: '来源与版本',
              width: 210,
              render: (_, item) => (
                <div>
                  <span>{item.source}</span>
                  <small className="muted" style={{ display: 'block' }}>
                    {item.policy_version ? `版本 ${item.policy_version}` : '默认版本'}
                    {item.source_location ? ` · ${item.source_location}` : ''}
                  </small>
                </div>
              ),
            },
          ]}
        />
      </Card>

      <Drawer
        title="导入 Markdown / TXT 并热发布"
        open={importOpen}
        onClose={() => !publishing && setImportOpen(false)}
        size={680}
      >
        <Form
          form={importForm}
          layout="vertical"
          onFinish={(values) => void handlePreview(values)}
        >
          <div className="knowledge-upload-row">
            <Upload
              accept=".md,.txt,text/markdown,text/plain"
              maxCount={1}
              showUploadList={false}
              beforeUpload={(file) => handleFileSelect(file)}
            >
              <Button icon={<FileTextOutlined />}>选择本地 .md / .txt 文件（≤ 1 MB）</Button>
            </Upload>
            <span className="muted" style={{ fontSize: 12 }}>也可直接在下方粘贴或编辑 Markdown 文本</span>
          </div>

          <div className="knowledge-meta-grid">
            <Form.Item
              name="filename"
              label="文件名（含 .md 或 .txt 后缀）"
              rules={[{ required: true, message: '请输入文件名' }]}
            >
              <Input maxLength={160} placeholder="如 shop-aftersales.md" />
            </Form.Item>
            <Form.Item
              name="category"
              label="知识分类"
              rules={[{ required: true, message: '请选择分类' }]}
            >
              <Select options={categories.map((item) => ({ value: item, label: item }))} />
            </Form.Item>
            <Form.Item name="merchant" label="限定商家（留空为通用）">
              <Input maxLength={100} placeholder="如 my-shop" />
            </Form.Item>
            <Form.Item name="channel" label="限定渠道（选填）">
              <Input maxLength={100} placeholder="如 app / miniapp" />
            </Form.Item>
            <Form.Item name="policy_version" label="政策版本（选填）">
              <Input maxLength={100} placeholder="如 v2026.12" />
            </Form.Item>
            <Space size={8} style={{ width: '100%' }}>
              <Form.Item name="max_chars" label="切块字数" rules={[{ required: true }]} style={{ flex: 1 }}>
                <InputNumber min={120} max={2000} precision={0} style={{ width: '100%' }} />
              </Form.Item>
              <Form.Item name="overlap" label="重叠字数" rules={[{ required: true }]} style={{ flex: 1 }}>
                <InputNumber min={0} max={999} precision={0} style={{ width: '100%' }} />
              </Form.Item>
            </Space>
          </div>

          <Form.Item
            name="content"
            label="文档正文（UTF-8 Markdown / TXT）"
            rules={[{ required: true, whitespace: true, message: '请上传或粘贴文档内容' }]}
          >
            <Input.TextArea
              rows={7}
              placeholder={'# 售后退换政策\n\n支持 7 天无理由退货，请保持吊牌与原包装完好……'}
              onChange={() => {
                if (previewChunks.length) setPreviewChunks([])
              }}
            />
          </Form.Item>

          <Button type="primary" ghost htmlType="submit" loading={previewing}>
            预览切块结果
          </Button>
        </Form>

        {previewWarnings.map((warning) => (
          <Alert key={warning} type="warning" showIcon title={warning} style={{ marginTop: 14 }} />
        ))}

        {previewChunks.length > 0 && (
          <div className="knowledge-preview-section">
            <div className="knowledge-publish-bar">
              <div>
                <strong>切块预览（{previewChunks.length} 条）</strong>
                <div className="muted" style={{ fontSize: 12 }}>核对每块标题、行号与排除条款后再发布</div>
              </div>
              <Space wrap>
                <Radio.Group
                  size="small"
                  optionType="button"
                  value={publishMode}
                  onChange={(event) => setPublishMode(event.target.value)}
                  options={[
                    { label: '合并发布（推荐）', value: 'merge' },
                    { label: '整库替换', value: 'replace' },
                  ]}
                />
                <Popconfirm
                  title={publishMode === 'replace' ? '确认整库替换？' : '确认合并发布并热生效？'}
                  description={publishMode === 'replace'
                    ? `将清空当前所有其他知识条目，仅保留本次预览的 ${previewChunks.length} 条！`
                    : `将合并 ${previewChunks.length} 条新切块（同文档旧切块自动覆盖），发布后立即热生效，无需重启服务。`}
                  okText="确认发布"
                  cancelText="取消"
                  okButtonProps={publishMode === 'replace' ? { danger: true } : undefined}
                  onConfirm={() => void handlePublish()}
                >
                  <Button type="primary" loading={publishing}>
                    发布并立即热生效
                  </Button>
                </Popconfirm>
              </Space>
            </div>

            <div className="knowledge-chunk-list">
              {previewChunks.map((chunk, index) => (
                <Card
                  key={chunk.id}
                  size="small"
                  title={
                    <Space wrap size={6}>
                      <Tag color="blue">#{index + 1}</Tag>
                      <span>{chunk.title}</span>
                      {chunk.source_location && <Tag>{chunk.source_location}</Tag>}
                    </Space>
                  }
                  extra={
                    <Button
                      type="text"
                      size="small"
                      danger
                      icon={<DeleteOutlined />}
                      disabled={previewChunks.length <= 1 || publishing}
                      onClick={() => setPreviewChunks((prev) => prev.filter((item) => item.id !== chunk.id))}
                    >
                      移除
                    </Button>
                  }
                >
                  <Typography.Paragraph style={{ marginBottom: 6, whiteSpace: 'pre-wrap', fontSize: 13 }}>
                    {chunk.answer}
                  </Typography.Paragraph>
                  <small className="muted">
                    分类：{chunk.category} · 版本：{chunk.policy_version || '默认'}
                    {chunk.merchant ? ` · 商家：${chunk.merchant}` : ' · 通用'}
                  </small>
                </Card>
              ))}
            </div>
          </div>
        )}
      </Drawer>

      <Drawer
        title="知识库版本历史与热回滚"
        open={versionsOpen}
        onClose={() => setVersionsOpen(false)}
        size={600}
        extra={<Button size="small" icon={<ReloadOutlined />} loading={versionsLoading} onClick={() => void loadVersions()}>刷新</Button>}
      >
        {!versionsLoading && versions.length === 0 ? (
          <Empty description="暂无历史版本快照" />
        ) : (
          <Table
            rowKey="version"
            size="small"
            loading={versionsLoading}
            dataSource={versions}
            pagination={false}
            columns={[
              {
                title: '版本号',
                render: (_, item) => (
                  <Space size={6}>
                    <span className="trace-pill">{item.version}</span>
                    {item.active && <Tag color="success">当前生效</Tag>}
                  </Space>
                ),
              },
              { title: '条目数', dataIndex: 'articles', width: 80 },
              {
                title: '模式',
                width: 96,
                render: (_, item) => <Tag color={item.mode === 'hybrid' ? 'teal' : 'blue'}>{item.mode === 'hybrid' ? '混合' : '词面'}</Tag>,
              },
              {
                title: '操作',
                width: 110,
                render: (_, item) => item.active ? (
                  <span className="muted" style={{ fontSize: 12 }}>使用中</span>
                ) : (
                  <Popconfirm
                    title={`确认热回滚至版本 ${item.version}？`}
                    description="回滚前后端会校验语料与索引完整性，切换后立即生效。"
                    okText="确认回滚"
                    cancelText="取消"
                    onConfirm={() => void handleActivate(item.version)}
                  >
                    <Button
                      type="link"
                      size="small"
                      icon={<RollbackOutlined />}
                      loading={activating === item.version}
                      disabled={Boolean(activating && activating !== item.version)}
                    >
                      回滚
                    </Button>
                  </Popconfirm>
                ),
              },
            ]}
          />
        )}
      </Drawer>
    </div>
  )
}
