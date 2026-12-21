import { useEffect, useMemo, useRef, useState } from 'react'
import type { ReactNode } from 'react'
import {
  AuditOutlined,
  ReloadOutlined,
  SearchOutlined,
} from '@ant-design/icons'
import {
  Alert,
  App,
  Button,
  Card,
  Collapse,
  DatePicker,
  Descriptions,
  Divider,
  Drawer,
  Empty,
  Input,
  Select,
  Space,
  Switch,
  Table,
  Tag,
  Tooltip,
  Typography,
} from 'antd'
import type { TableColumnsType } from 'antd'
import dayjs from 'dayjs'
import { api } from '../api'
import {
  EVENT_META,
  actorLabel,
  actorTooltip,
  channelLabel,
  cleanPreview,
  employeeDisplay,
  eventMeta,
  fullActorHint,
  summarizeEvent,
  toolLabel,
} from '../auditFormat'
import type { AuditEvent, AuditParams, Employee } from '../types'

function shortSession(value?: string | null): string {
  if (!value) return '—'
  return `#${value.slice(0, 8)}`
}

function eventTime(value: string) {
  const parsed = dayjs(value)
  if (!parsed.isValid()) return { date: value, time: '' }
  return { date: parsed.format('YYYY-MM-DD'), time: parsed.format('HH:mm:ss') }
}

function EventDetail({
  event,
  employeeNames,
  onViewSession,
}: {
  event: AuditEvent
  employeeNames: Record<string, string>
  onViewSession: (sessionId: string) => void
}) {
  const meta = eventMeta(event.event_type)
  const payload = (event.payload ?? {}) as Record<string, any>
  const time = eventTime(event.ts)

  const technical = (
    <Collapse
      items={[
        {
          key: 'technical',
          label: '技术详情（管理员排查用）',
          children: (
            <Space direction="vertical" size={8} style={{ width: '100%' }}>
              <Descriptions
                size="small"
                column={1}
                items={[
                  { key: 'event_id', label: '事件 ID', children: event.event_id },
                  {
                    key: 'actor_raw',
                    label: '发起方原始标识',
                    children: fullActorHint(event.actor) || '—',
                  },
                  {
                    key: 'schema',
                    label: '数据版本',
                    children: event.payload_schema_ver,
                  },
                  {
                    key: 'redactions',
                    label: '已脱敏字段',
                    children: event.redactions?.join('、') || '—',
                  },
                ]}
              />
              <Typography.Text strong>原始 payload</Typography.Text>
              <pre className="cq-json">{JSON.stringify(payload, null, 2)}</pre>
            </Space>
          ),
        },
      ]}
    />
  )

  let content: ReactNode = null
  if (event.event_type === 'message_in' || event.event_type === 'message_out') {
    content = (
      <Space direction="vertical" size={8} style={{ width: '100%' }}>
        <Typography.Paragraph style={{ whiteSpace: 'pre-wrap', marginBottom: 0 }}>
          {cleanPreview(payload.text_preview) || '（无内容摘要）'}
        </Typography.Paragraph>
        <Typography.Text type="secondary" style={{ fontSize: 12 }}>
          记录只保存消息摘要（前 200 字）；完整对话保存在会话中，用于追溯。
        </Typography.Text>
      </Space>
    )
  } else if (event.event_type === 'model_call') {
    const usage = payload.usage ?? {}
    content = (
      <Descriptions
        bordered
        size="small"
        column={2}
        items={[
          { key: 'provider', label: '模型服务商', children: payload.provider ?? '—' },
          { key: 'model', label: '模型', children: payload.reply_model ?? '—' },
          {
            key: 'tokens',
            label: '消耗 token',
            children: usage.total_tokens ? `${usage.total_tokens} tokens` : '—',
          },
          {
            key: 'duration',
            label: '耗时',
            children: payload.duration_ms ? `${(Number(payload.duration_ms) / 1000).toFixed(1)} 秒` : '—',
          },
          {
            key: 'tools',
            label: '本轮调用工具',
            children: Array.isArray(payload.tool_calls) && payload.tool_calls.length
              ? payload.tool_calls.map((name: string) => <Tag key={name}>{toolLabel(name)}</Tag>)
              : '无',
          },
          { key: 'turn', label: '第几轮', children: payload.turn ?? '—' },
        ]}
      />
    )
  } else if (event.event_type === 'tool_call') {
    content = (
      <Space direction="vertical" size={8} style={{ width: '100%' }}>
        <Descriptions
          bordered
          size="small"
          column={2}
          items={[
            { key: 'tool', label: '工具', children: toolLabel(payload.tool) },
            {
              key: 'status',
              label: '结果',
              children: payload.error ? <Tag color="red">失败</Tag> : <Tag color="green">完成</Tag>,
            },
            {
              key: 'duration',
              label: '耗时',
              children: payload.duration_ms ? `${Number(payload.duration_ms)} 毫秒` : '—',
            },
            { key: 'args', label: '请求内容', children: payload.args_preview ?? '—' },
          ]}
        />
        {payload.error && <Alert type="error" showIcon message={`处理失败：${payload.error}`} />}
      </Space>
    )
  } else if (event.event_type === 'permission_denied') {
    content = (
      <Alert
        type="error"
        showIcon
        message="数据访问被权限策略拦截"
        description={
          <Space direction="vertical" size={4}>
            <span>{payload.detail ?? '该员工无权查看此内容，系统没有返回数据。'}</span>
            {payload.tool && <span>涉及功能：{toolLabel(payload.tool)}</span>}
          </Space>
        }
      />
    )
  } else {
    content = (
      <Typography.Paragraph style={{ marginBottom: 0 }}>
        {summarizeEvent(event)}
      </Typography.Paragraph>
    )
  }

  return (
    <Space direction="vertical" size={16} style={{ width: '100%' }}>
      <Alert
        type="info"
        showIcon
        message={meta.label}
        description={meta.description}
      />
      <Descriptions
        bordered
        size="small"
        column={2}
        items={[
          { key: 'time', label: '发生时间', children: `${time.date} ${time.time}` },
          {
            key: 'event',
            label: '事件类型',
            children: <Tag color={meta.color}>{meta.label}</Tag>,
          },
          {
            key: 'employee',
            label: '数字员工',
            children: employeeDisplay(event.employee_id, employeeNames),
          },
          {
            key: 'actor',
            label: '发起方',
            children: actorLabel(event.actor, employeeNames),
          },
          { key: 'channel', label: '渠道', children: channelLabel(event.channel) },
          {
            key: 'session',
            label: '会话',
            children: (
              <Typography.Text copyable={event.session_id ? { text: event.session_id } : false}>
                {shortSession(event.session_id)}
              </Typography.Text>
            ),
          },
        ]}
      />
      <Card size="small" title="事件内容">
        {content}
      </Card>
      <Space>
        <Button
          type="primary"
          ghost
          disabled={!event.session_id}
          onClick={() => event.session_id && onViewSession(event.session_id)}
        >
          查看该会话全部事件
        </Button>
      </Space>
      {technical}
    </Space>
  )
}

export default function AuditPage({ initialSessionId }: { initialSessionId?: string }) {
  const { message } = App.useApp()
  const [items, setItems] = useState<AuditEvent[]>([])
  const [total, setTotal] = useState(0)
  const [loading, setLoading] = useState(false)
  const [page, setPage] = useState(1)
  const [pageSize, setPageSize] = useState(20)
  const [employees, setEmployees] = useState<Employee[]>([])
  const [eventTypes, setEventTypes] = useState<string[]>([])
  const [sessionFilter, setSessionFilter] = useState(initialSessionId ?? '')
  const [employeeFilter, setEmployeeFilter] = useState<string | undefined>(undefined)
  const [typeFilter, setTypeFilter] = useState<string | undefined>(undefined)
  const [textFilter, setTextFilter] = useState('')
  const [order, setOrder] = useState<'asc' | 'desc'>('desc')
  const [range, setRange] = useState<any>(null)
  const [detail, setDetail] = useState<AuditEvent | null>(null)
  const [live, setLive] = useState(false)
  const [liveStatus, setLiveStatus] = useState<'connecting' | 'open' | 'error'>('connecting')
  const liveRef = useRef<EventSource | null>(null)
  const liveSeenRef = useRef<Set<string>>(new Set())

  const employeeNames = useMemo(
    () => Object.fromEntries(employees.map((employee) => [employee.employee_id, employee.display_name])),
    [employees],
  )

  function closeLive() {
    liveRef.current?.close()
    liveRef.current = null
    liveSeenRef.current.clear()
  }

  function startLive() {
    closeLive()
    setLive(true)
    setLiveStatus('connecting')
    setItems([])
    setTotal(0)
    setDetail(null)
    const source = new EventSource(api.auditStreamUrl({
      session_id: sessionFilter || undefined,
      employee_id: employeeFilter,
      event_type: typeFilter,
      text: textFilter || undefined,
      ts_from: range?.[0]?.toISOString(),
      replay: 50,
    }))
    liveRef.current = source
    source.onopen = () => setLiveStatus('open')
    source.onerror = () => setLiveStatus('error')  // EventSource 会自动重连
    source.onmessage = (event) => {
      try {
        const item = JSON.parse(event.data) as AuditEvent
        if (!item?.event_id || liveSeenRef.current.has(item.event_id)) return
        liveSeenRef.current.add(item.event_id)
        setItems((prev) => [item, ...prev].slice(0, 200))
        setTotal((prev) => prev + 1)
      } catch {
        // 忽略无法解析的心跳/错误帧
      }
    }
  }

  function stopLive() {
    closeLive()
    setLive(false)
    setLiveStatus('connecting')
    setPage(1)
    void load({ offset: 0 })
  }

  async function load(overrides: Partial<AuditParams> = {}) {
    setLoading(true)
    try {
      const params: AuditParams = {
        session_id: sessionFilter || undefined,
        employee_id: employeeFilter,
        event_type: typeFilter,
        text: textFilter || undefined,
        order,
        ts_from: range?.[0]?.toISOString(),
        ts_to: range?.[1]?.toISOString(),
        limit: pageSize,
        offset: (page - 1) * pageSize,
        ...overrides,
      }
      const result = await api.auditEvents(params)
      setItems(result.items)
      setTotal(result.total)
    } catch (error) {
      message.error(`记录加载失败：${(error as Error).message}`)
    } finally {
      setLoading(false)
    }
  }

  useEffect(() => {
    void (async () => {
      try {
        const [employeeResult, typeResult] = await Promise.all([
          api.employees(),
          api.auditEventTypes(),
        ])
        setEmployees(employeeResult.items)
        setEventTypes(typeResult.items)
      } catch (error) {
        message.error(`加载筛选项失败：${(error as Error).message}`)
      }
    })()
    void load()
  }, [])

  useEffect(() => {
    if (initialSessionId) {
      setSessionFilter(initialSessionId)
      setPage(1)
      void load({ session_id: initialSessionId, offset: 0 })
    }
  }, [initialSessionId])

  useEffect(() => () => closeLive(), [])

  const typeOptions = useMemo(() => {
    const names = Array.from(new Set([...Object.keys(EVENT_META), ...eventTypes]))
    return names.map((name) => ({ value: name, label: eventMeta(name).label }))
  }, [eventTypes])

  function query() {
    setPage(1)
    setDetail(null)
    if (live) {
      startLive()
    } else {
      void load({ offset: 0 })
    }
  }

  function reset() {
    closeLive()
    setLive(false)
    setLiveStatus('connecting')
    setSessionFilter('')
    setEmployeeFilter(undefined)
    setTypeFilter(undefined)
    setTextFilter('')
    setOrder('desc')
    setRange(null)
    setPage(1)
    setDetail(null)
    void load({
      session_id: undefined,
      employee_id: undefined,
      event_type: undefined,
      text: undefined,
      order: 'desc',
      ts_from: undefined,
      ts_to: undefined,
      offset: 0,
    })
  }

  function viewSession(sessionId: string) {
    closeLive()
    setLive(false)
    setDetail(null)
    setSessionFilter(sessionId)
    setEmployeeFilter(undefined)
    setTypeFilter(undefined)
    setTextFilter('')
    setRange(null)
    setOrder('asc')
    setPage(1)
    void load({
      session_id: sessionId,
      employee_id: undefined,
      event_type: undefined,
      text: undefined,
      ts_from: undefined,
      ts_to: undefined,
      order: 'asc',
      offset: 0,
    })
  }

  const columns: TableColumnsType<AuditEvent> = [
    {
      title: '时间',
      dataIndex: 'ts',
      key: 'ts',
      width: 120,
      render: (value: string) => {
        const time = eventTime(value)
        return (
          <div style={{ fontSize: 12, lineHeight: 1.5 }}>
            <div>{time.date}</div>
            <div style={{ color: '#8a919f' }}>{time.time}</div>
          </div>
        )
      },
    },
    {
      title: '事件',
      dataIndex: 'event_type',
      key: 'event_type',
      width: 120,
      render: (value: string) => {
        const meta = eventMeta(value)
        return (
          <Tooltip title={meta.description}>
            <Tag color={meta.color}>{meta.label}</Tag>
          </Tooltip>
        )
      },
    },
    {
      title: '数字员工',
      dataIndex: 'employee_id',
      key: 'employee_id',
      width: 160,
      ellipsis: true,
      render: (value: string) => (
        <Tooltip title={`员工 ID：${value}`}>
          <span>{employeeDisplay(value, employeeNames)}</span>
        </Tooltip>
      ),
    },
    {
      title: '发起方',
      dataIndex: 'actor',
      key: 'actor',
      width: 160,
      ellipsis: true,
      render: (value: string) => (
        <Tooltip title={actorTooltip(value, employeeNames)}>
          <span>{actorLabel(value, employeeNames)}</span>
        </Tooltip>
      ),
    },
    {
      title: '渠道',
      dataIndex: 'channel',
      key: 'channel',
      width: 90,
      render: (value?: string) => <Tag>{channelLabel(value)}</Tag>,
    },
    {
      title: '会话',
      dataIndex: 'session_id',
      key: 'session_id',
      width: 105,
      render: (value?: string) => (
        <Typography.Text
          copyable={value ? { text: value, tooltips: ['复制会话编号', '已复制'] } : false}
          style={{ fontSize: 12 }}
        >
          {shortSession(value)}
        </Typography.Text>
      ),
    },
    {
      title: '内容摘要',
      key: 'summary',
      render: (_, record) => {
        const summary = summarizeEvent(record)
        return (
          <Tooltip title={summary}>
            <div className="cq-audit-summary">{summary}</div>
          </Tooltip>
        )
      },
    },
    {
      title: '操作',
      key: 'actions',
      width: 78,
      render: (_, record) => (
        <Button type="link" size="small" onClick={() => setDetail(record)}>
          详情
        </Button>
      ),
    },
  ]

  return (
    <div>
      <h2 className="cq-page-title">处理记录</h2>
      <p className="cq-page-desc">
        查看每一次对话、系统处理和权限拦截记录。记录只追加、不修改，可按员工、类型和时间追溯。
      </p>

      <Card>
        <div className="cq-filter-grid">
          <div className="cq-filter-item">
            <span>员工</span>
            <Select
              allowClear
              showSearch
              optionFilterProp="label"
              placeholder="全部员工"
              value={employeeFilter}
              onChange={setEmployeeFilter}
              options={employees.map((employee) => ({
                value: employee.employee_id,
                label: employee.display_name,
              }))}
            />
          </div>
          <div className="cq-filter-item">
            <span>事件类型</span>
            <Select
              allowClear
              placeholder="全部事件"
              value={typeFilter}
              onChange={setTypeFilter}
              options={typeOptions}
            />
          </div>
          <div className="cq-filter-item">
            <span>会话编号</span>
            <Input
              allowClear
              placeholder="输入会话编号可追踪一整段对话"
              value={sessionFilter}
              onChange={(event) => setSessionFilter(event.target.value)}
            />
          </div>
          <div className="cq-filter-item">
            <span>内容关键字</span>
            <Input
              allowClear
              placeholder="搜索消息、工具或错误内容"
              value={textFilter}
              onChange={(event) => setTextFilter(event.target.value)}
              onPressEnter={query}
            />
          </div>
          <div className="cq-filter-item cq-filter-wide">
            <span>时间范围</span>
            <DatePicker.RangePicker
              showTime
              style={{ width: '100%' }}
              value={range}
              onChange={(value) => setRange(value)}
            />
          </div>
          <div className="cq-filter-item">
            <span>排序</span>
            <Select
              value={order}
              onChange={setOrder}
              options={[
                { value: 'desc', label: '最新在前' },
                { value: 'asc', label: '时间正序' },
              ]}
            />
          </div>
          <div className="cq-filter-actions">
            <Button type="primary" icon={<SearchOutlined />} onClick={query}>
              查询
            </Button>
            <Button icon={<ReloadOutlined />} onClick={reset}>
              重置
            </Button>
            <Space size={6} style={{ marginLeft: 4 }}>
              <Switch
                size="small"
                checked={live}
                onChange={(checked) => (checked ? startLive() : stopLive())}
              />
              <span style={{ fontSize: 12 }}>实时</span>
              {live && (
                <Tag color={liveStatus === 'open' ? 'green' : liveStatus === 'error' ? 'orange' : 'blue'}>
                  {liveStatus === 'open' ? '已连接' : liveStatus === 'error' ? '重连中' : '连接中'}
                </Tag>
              )}
            </Space>
          </div>
        </div>

        <Divider style={{ margin: '16px 0' }} />

        <div className="cq-audit-hint">
          <AuditOutlined />{' '}
          {live
            ? `实时订阅中，已接收 ${total} 条新记录；仅展示最近 200 条。`
            : `共 ${total} 条记录；点击任意一行查看详情。`}
        </div>

        <Table
          rowKey="event_id"
          size="middle"
          loading={live ? false : loading}
          columns={columns}
          dataSource={items}
          rowClassName={() => 'cq-audit-row'}
          onRow={(record) => ({ onClick: () => setDetail(record) })}
          locale={{
            emptyText: (
              <Empty
                image={Empty.PRESENTED_IMAGE_SIMPLE}
                description={live ? '实时订阅已开启，等待新记录…' : '没有符合条件的记录，换个筛选条件试试'}
              />
            ),
          }}
          pagination={live ? false : {
            current: page,
            pageSize,
            total,
            showSizeChanger: true,
            showTotal: (count) => `共 ${count} 条记录`,
            onChange: (nextPage, nextSize) => {
              setPage(nextPage)
              setPageSize(nextSize)
              setDetail(null)
              void load({ offset: (nextPage - 1) * nextSize, limit: nextSize })
            },
          }}
        />
      </Card>

      <Drawer
        title={
          detail ? (
            <Space>
              <Tag color={eventMeta(detail.event_type).color}>
                {eventMeta(detail.event_type).label}
              </Tag>
              <span>事件详情</span>
            </Space>
          ) : (
            '事件详情'
          )
        }
        width={680}
        open={detail !== null}
        onClose={() => setDetail(null)}
        destroyOnHidden
      >
        {detail && (
          <EventDetail
            event={detail}
            employeeNames={employeeNames}
            onViewSession={viewSession}
          />
        )}
      </Drawer>
    </div>
  )
}
