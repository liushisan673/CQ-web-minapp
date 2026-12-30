import { useCallback, useEffect, useMemo, useState } from 'react'
import {
  Alert, App, Button, Descriptions, Space, Table, Tag,
} from 'antd'
import type { ColumnsType } from 'antd/es/table'
import { ArrowLeftOutlined, ReloadOutlined } from '@ant-design/icons'
import { billingOpsApi, type BillingPackage } from '../../api/billingOps'
import PackageEditor from './BillingPackageEditorModal'
import { errorMessage } from '../../api/client'
import { useAuth } from '../../auth/AuthContext'
import PageHeader from '../../components/common/PageHeader'
import DetailPanel from '../../components/common/DetailPanel'
import RelatedLinks from '../../components/common/RelatedLinks'
import SensitiveAction from '../../components/sensitive/SensitiveAction'
import { navigate } from '../../router/hash'
import { opsLink } from '../../utils/links'
import { formatCentsToYuan, formatCreditsUnit, formatDateTime } from '../../utils/format'

const TYPE_LABEL: Record<string, string> = { member: '会员套餐', credits: '积分套餐' }

const STATUS_COLOR: Record<string, string> = {
  draft: 'default',
  on_sale: 'green',
  off_sale: 'orange',
}

const STATUS_LABEL: Record<string, string> = {
  draft: '草稿',
  on_sale: '在售',
  off_sale: '已下架',
}

function clientsLabel(clients?: string[]): string {
  const list = clients ?? []
  return list.map((item) => (item === 'web' ? 'Web 网页端' : item === 'miniapp' ? '微信小程序' : item)).join(' / ') || '—'
}

function limitLabel(item: BillingPackage): string {
  if (item.purchase_limit <= 0) return '不限购'
  return `${item.purchase_limit_window_days} 天内限购 ${item.purchase_limit} 次`
}

function benefitsEntries(benefits?: Record<string, unknown>) {
  if (!benefits) return []
  return Object.entries(benefits).map(([key, value]) => ({
    key,
    value: typeof value === 'string' ? value : JSON.stringify(value),
  }))
}

/** 会员套餐独立详情页：基本信息 / 权益 / 购买限制 / 版本记录 / 关联业务。 */
export default function BillingPackageDetailPage({ packageId }: { packageId: string }) {
  const { message } = App.useApp()
  const { hasPerm } = useAuth()
  const canManage = hasPerm('billing.product.manage')

  const [record, setRecord] = useState<BillingPackage | null>(null)
  const [versions, setVersions] = useState<BillingPackage[]>([])
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [editorOpen, setEditorOpen] = useState(false)

  const loadVersions = useCallback(async (code: string): Promise<BillingPackage[]> => {
    const all: BillingPackage[] = []
    let page = 1
    const pageSize = 100
    // 列表按 code 精确过滤；分页拉全，避免同编码版本被分页截断。
    for (let guard = 0; guard < 20; guard += 1) {
      const res = await billingOpsApi.listPackages({ code, page, page_size: pageSize })
      all.push(...res.items)
      if (res.items.length < pageSize || all.length >= res.total) break
      page += 1
    }
    return all.sort((a, b) => b.version - a.version)
  }, [])

  const load = useCallback(async () => {
    if (!packageId) return
    setLoading(true)
    setError(null)
    try {
      const res = await billingOpsApi.getPackage(packageId)
      setRecord(res.package)
      const list = await loadVersions(res.package.code)
      setVersions(list)
    } catch (err) {
      setRecord(null)
      setVersions([])
      setError(errorMessage(err, '套餐详情加载失败'))
    } finally {
      setLoading(false)
    }
  }, [packageId, loadVersions])

  useEffect(() => { void load() }, [load])

  const sameCodeOnSale = useMemo(
    () => versions.find((item) => item.status === 'on_sale') || null,
    [versions],
  )
  const drafts = useMemo(
    () => versions.filter((item) => item.status === 'draft'),
    [versions],
  )

  async function runAction(action: () => Promise<unknown>, successText: string) {
    try {
      await action()
      message.success(successText)
      await load()
    } catch (err) {
      message.error(errorMessage(err, '操作失败'))
      throw err
    }
  }

  const isDraft = record?.status === 'draft'

  const versionColumns: ColumnsType<BillingPackage> = [
    {
      title: '版本',
      key: 'version',
      width: 220,
      render: (_, item) => (
        <Space size={6} wrap>
          <strong>v{item.version}</strong>
          <Tag color={STATUS_COLOR[item.status] ?? 'default'}>
            {STATUS_LABEL[item.status] ?? item.status}
          </Tag>
          {item.package_id === record?.package_id && <Tag color="blue">当前查看</Tag>}
          {sameCodeOnSale?.package_id === item.package_id && <Tag color="green">当前在售</Tag>}
        </Space>
      ),
    },
    {
      title: '售价 / 积分',
      key: 'price',
      width: 200,
      render: (_, item) => (
        <div className="cq-ops-stack-tight">
          <span className="cq-ops-num">{formatCentsToYuan(item.price_cents)}</span>
          <span className="cq-ops-inline-muted">
            {item.credits_micro > 0 ? formatCreditsUnit(item.credits_micro) : '不含积分'}
            {item.validity_days > 0 ? ` · 有效 ${item.validity_days} 天` : ' · 长期有效'}
          </span>
        </div>
      ),
    },
    {
      title: '会员周期',
      key: 'member',
      width: 110,
      render: (_, item) => (item.member_days > 0 ? `${item.member_days} 天` : '—'),
    },
    {
      title: '限购',
      key: 'limit',
      width: 170,
      render: (_, item) => limitLabel(item),
    },
    {
      title: '更新时间',
      dataIndex: 'updated_at',
      key: 'updated_at',
      width: 170,
      render: (value: string) => formatDateTime(value),
    },
    {
      title: '操作',
      key: 'actions',
      width: 110,
      fixed: 'right',
      render: (_, item) => (
        <Button
          size="small"
          disabled={item.package_id === record?.package_id}
          onClick={() => navigate(`/billing/packages/${encodeURIComponent(item.package_id)}`)}
        >
          {item.package_id === record?.package_id ? '当前查看' : '查看该版本'}
        </Button>
      ),
    },
  ]

  if (error) {
    return (
      <div className="cq-ops-page">
        <PageHeader
          title="套餐详情"
          actions={<Button icon={<ArrowLeftOutlined />} onClick={() => navigate('/billing/packages')}>返回列表</Button>}
        />
        <Alert
          type="error"
          showIcon
          title="套餐详情加载失败"
          description={(
            <div className="cq-ops-stack">
              <span>{error}</span>
              <div className="cq-ops-row">
                <Button icon={<ReloadOutlined />} onClick={() => void load()}>重试</Button>
                <Button onClick={() => navigate('/billing/packages')}>返回套餐列表</Button>
              </div>
            </div>
          )}
        />
      </div>
    )
  }

  return (
    <div className="cq-ops-page">
      <PageHeader
        title={record ? record.name : '套餐详情'}
        description={record ? (
          <>
            套餐编码 <span className="cq-ops-code">{record.code}</span>
            {' '}· {TYPE_LABEL[record.type] ?? record.type}
            {' '}· 当前查看 v{record.version}
            {' '}· 状态 {STATUS_LABEL[record.status] ?? record.status}
          </>
        ) : '正在加载套餐信息…'}
        actions={(
          <>
            <Button icon={<ArrowLeftOutlined />} onClick={() => navigate('/billing/packages')}>返回列表</Button>
            <Button icon={<ReloadOutlined />} loading={loading} onClick={() => void load()}>刷新</Button>
            {record && canManage && isDraft && (
              <Button onClick={() => setEditorOpen(true)}>编辑草稿</Button>
            )}
            {record && canManage && record.status !== 'on_sale' && (
              <SensitiveAction
                buttonText="发布上架"
                type="primary"
                size="middle"
                title={`发布套餐：${record.name}（${record.code} v${record.version}）`}
                description="发布后用户可购买该版本；同编码其他在售版本会自动下架。已发布版本不可修改价格。"
                impact={(
                  <Alert
                    type="info"
                    showIcon
                    title="订单会保存下单时的套餐快照；后续改价请复制新版本，不影响已支付订单。"
                  />
                )}
                confirmText="确认发布"
                onConfirm={async (reason) => {
                  await runAction(
                    () => billingOpsApi.publishPackage(record.package_id, reason),
                    `套餐 v${record.version} 已上架`,
                  )
                }}
              />
            )}
            {record && canManage && record.status === 'on_sale' && (
              <SensitiveAction
                buttonText="下架"
                danger
                title={`下架套餐：${record.name}（${record.code} v${record.version}）`}
                description="下架后新用户不可再购买；已有订单与快照不受影响。"
                confirmText="确认下架"
                onConfirm={async (reason) => {
                  await runAction(
                    () => billingOpsApi.unpublishPackage(record.package_id, reason),
                    `套餐 v${record.version} 已下架`,
                  )
                }}
              />
            )}
            {record && canManage && (
              <SensitiveAction
                buttonText="复制为新版本"
                title={`复制新版本：${record.name}（${record.code}）`}
                description="基于当前版本复制一个草稿新版本，原版本保持不变；改价后对新订单生效。"
                confirmText="创建新版本"
                onConfirm={async (reason) => {
                  let nextId = ''
                  await runAction(async () => {
                    const res = await billingOpsApi.newPackageVersion(record.package_id, reason)
                    nextId = res.package.package_id
                  }, '已创建草稿新版本')
                  if (nextId) {
                    navigate(`/billing/packages/${encodeURIComponent(nextId)}`)
                  }
                }}
              />
            )}
          </>
        )}
      />

      {loading && !record ? (
        <Alert type="info" showIcon title="正在加载套餐详情…" />
      ) : record && (
        <>
          {isDraft && sameCodeOnSale && (
            <Alert
              type="info"
              showIcon
              title={`当前编码已有在售版本 v${sameCodeOnSale.version}；本页查看的是草稿 v${record.version}`}
              description="草稿不影响用户端销售；发布本版本后同编码原在售版本会自动下架。"
              action={(
                <Button
                  size="small"
                  onClick={() => navigate(`/billing/packages/${encodeURIComponent(sameCodeOnSale.package_id)}`)}
                >
                  查看在售版本
                </Button>
              )}
            />
          )}
          {record.status === 'off_sale' && sameCodeOnSale && (
            <Alert
              type="info"
              showIcon
              title={`当前编码在售版本为 v${sameCodeOnSale.version}`}
              description={`本页查看的是已下架版本 v${record.version}，仅作历史查看。`}
              action={(
                <Button
                  size="small"
                  onClick={() => navigate(`/billing/packages/${encodeURIComponent(sameCodeOnSale.package_id)}`)}
                >
                  查看在售版本
                </Button>
              )}
            />
          )}

          <div className="cq-ops-split">
            <div className="cq-ops-stack">
              <DetailPanel title="基本信息">
                <Descriptions
                  bordered
                  size="small"
                  column={2}
                  items={[
                    { key: 'name', label: '套餐名称', children: record.name },
                    { key: 'code', label: '套餐编码', children: <span className="cq-ops-code">{record.code}</span> },
                    { key: 'type', label: '套餐类型', children: TYPE_LABEL[record.type] ?? record.type },
                    {
                      key: 'version',
                      label: '当前版本',
                      children: (
                        <Space size={6} wrap>
                          <span>v{record.version}</span>
                          <Tag color={STATUS_COLOR[record.status] ?? 'default'}>
                            {STATUS_LABEL[record.status] ?? record.status}
                          </Tag>
                        </Space>
                      ),
                    },
                    { key: 'clients', label: '适用端', children: clientsLabel(record.applicable_clients) },
                    { key: 'sort', label: '排序', children: String(record.sort_order ?? 0) },
                    { key: 'created_by', label: '创建人', children: record.created_by || '—' },
                    { key: 'created_at', label: '创建时间', children: formatDateTime(record.created_at) },
                    { key: 'updated_at', label: '更新时间', children: formatDateTime(record.updated_at) },
                    { key: 'package_id', label: '套餐版本 ID', children: <span className="cq-ops-code">{record.package_id}</span> },
                  ]}
                />
              </DetailPanel>

              <DetailPanel title="权益配置">
                <Descriptions
                  bordered
                  size="small"
                  column={2}
                  items={[
                    {
                      key: 'credits',
                      label: '积分权益',
                      children: record.credits_micro > 0
                        ? formatCreditsUnit(record.credits_micro)
                        : '不含积分',
                    },
                    {
                      key: 'validity',
                      label: '积分有效期',
                      children: record.validity_days > 0 ? `${record.validity_days} 天` : '长期有效',
                    },
                    {
                      key: 'member',
                      label: '会员周期',
                      children: record.member_days > 0 ? `${record.member_days} 天（手动续费，不自动续费）` : '不含会员周期',
                    },
                    { key: 'desc', label: '套餐说明', children: record.description || '—' },
                    {
                      key: 'benefits',
                      label: '权益/附加参数',
                      span: 2,
                      children: benefitsEntries(record.benefits).length > 0 ? (
                        <div className="cq-ops-stack-tight">
                          {benefitsEntries(record.benefits).map((entry) => (
                            <div key={entry.key}>
                              <span className="cq-ops-code">{entry.key}</span>
                              {' '}：{entry.value}
                            </div>
                          ))}
                        </div>
                      ) : '未配置',
                    },
                  ]}
                />
              </DetailPanel>

              <DetailPanel title="购买限制">
                <Descriptions
                  bordered
                  size="small"
                  column={2}
                  items={[
                    { key: 'limit', label: '限购规则', children: limitLabel(record) },
                    { key: 'limit_window', label: '限购窗口', children: `${record.purchase_limit_window_days} 天` },
                    { key: 'clients', label: '适用条件', children: `仅限 ${clientsLabel(record.applicable_clients)} 下单购买` },
                    { key: 'price', label: '售价', children: formatCentsToYuan(record.price_cents) },
                  ]}
                />
              </DetailPanel>

              <DetailPanel
                title={`版本记录（同一编码共 ${versions.length} 个版本）`}
                description="按版本号倒序展示；在售版本 / 草稿 / 历史版本均来自后端真实状态。"
                flush
              >
                <Table<BillingPackage>
                  rowKey="package_id"
                  size="small"
                  loading={loading}
                  columns={versionColumns}
                  dataSource={versions}
                  pagination={false}
                  scroll={{ x: 980 }}
                />
              </DetailPanel>
            </div>

            <div className="cq-ops-stack">
              <DetailPanel
                title="商品展示预览"
                description="仅按当前真实套餐字段生成的商品信息摘要，非用户端页面截图。"
              >
                <div className="cq-ops-key-value">
                  <div className="cq-ops-key-value-item">
                    <span className="cq-ops-key-value-label">商品名称</span>
                    <span className="cq-ops-key-value-value">{record.name}</span>
                  </div>
                  <div className="cq-ops-key-value-item">
                    <span className="cq-ops-key-value-label">售价</span>
                    <span className="cq-ops-key-value-value">{formatCentsToYuan(record.price_cents)}</span>
                  </div>
                  <div className="cq-ops-key-value-item">
                    <span className="cq-ops-key-value-label">获得积分</span>
                    <span className="cq-ops-key-value-value">
                      {record.credits_micro > 0 ? formatCreditsUnit(record.credits_micro) : '不含积分'}
                    </span>
                  </div>
                  <div className="cq-ops-key-value-item">
                    <span className="cq-ops-key-value-label">会员周期</span>
                    <span className="cq-ops-key-value-value">
                      {record.member_days > 0 ? `${record.member_days} 天` : '不含会员'}
                    </span>
                  </div>
                  <div className="cq-ops-key-value-item">
                    <span className="cq-ops-key-value-label">有效期</span>
                    <span className="cq-ops-key-value-value">
                      {record.credits_micro > 0
                        ? (record.validity_days > 0 ? `${record.validity_days} 天` : '长期有效')
                        : '—'}
                    </span>
                  </div>
                  <div className="cq-ops-key-value-item">
                    <span className="cq-ops-key-value-label">适用端</span>
                    <span className="cq-ops-key-value-value">{clientsLabel(record.applicable_clients)}</span>
                  </div>
                  <div className="cq-ops-key-value-item">
                    <span className="cq-ops-key-value-label">限购</span>
                    <span className="cq-ops-key-value-value">{limitLabel(record)}</span>
                  </div>
                  <div className="cq-ops-key-value-item">
                    <span className="cq-ops-key-value-label">商品说明</span>
                    <span className="cq-ops-key-value-value">{record.description || '—'}</span>
                  </div>
                </div>
              </DetailPanel>

              <DetailPanel title="草稿情况" description="来自当前编码的版本记录">
                {drafts.length > 0 ? (
                  <div className="cq-ops-stack-tight">
                    {drafts.map((item) => (
                      <div key={item.package_id} className="cq-ops-row">
                        <Tag>草稿</Tag>
                        <span>v{item.version}</span>
                        <span className="cq-ops-muted">{formatDateTime(item.updated_at)}</span>
                        {item.package_id !== record.package_id && (
                          <Button
                            size="small"
                            type="link"
                            onClick={() => navigate(`/billing/packages/${encodeURIComponent(item.package_id)}`)}
                          >
                            查看
                          </Button>
                        )}
                      </div>
                    ))}
                  </div>
                ) : (
                  <div className="cq-ops-muted">该套餐编码当前没有草稿版本。</div>
                )}
              </DetailPanel>

              <DetailPanel title="关联业务">
                <RelatedLinks
                  items={[
                    {
                      key: 'orders',
                      title: '订单管理',
                      description: '当前订单列表接口不支持按套餐/编码筛选，无法在此列出关联订单；可前往订单列表按订单号/用户查询',
                      meta: `套餐编码 ${record.code}`,
                      onClick: () => navigate('/billing/orders'),
                    },
                    {
                      key: 'pricing',
                      title: '定价管理',
                      description: 'Token 消耗倍率、兑换比例与资源定价在定价管理配置；套餐售价与积分在本页配置',
                      onClick: () => navigate(opsLink('/billing/pricing')),
                    },
                    {
                      key: 'simulator',
                      title: '计费模拟器',
                      description: '按当前生效价格版本进行 dry-run 试算，验证 Token→积分口径',
                      onClick: () => navigate(opsLink('/billing/simulator')),
                    },
                  ]}
                />
              </DetailPanel>
            </div>
          </div>
        </>
      )}

      {editorOpen && record && (
        <PackageEditor
          open={editorOpen}
          mode="edit"
          record={record}
          onClose={() => setEditorOpen(false)}
          onSaved={() => { void load() }}
        />
      )}
    </div>
  )
}
