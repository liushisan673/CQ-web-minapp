import { LockOutlined, ReloadOutlined, RocketOutlined, UploadOutlined } from '@ant-design/icons'
import {
  Alert,
  App,
  Button,
  Card,
  Col,
  Divider,
  Empty,
  Row,
  Space,
  Statistic,
  Tag,
  Tooltip,
  Typography,
  Upload,
} from 'antd'
import { useState } from 'react'
import { api } from '../api'
import type { LicenseStatus } from '../types'

const FEATURES = [
  {
    key: 'agent',
    title: '数字员工版',
    sku: 'agent',
    desc: '单员工对话、场景包上岗、处理记录、常用渠道接入',
  },
  {
    key: 'matrix',
    title: '矩阵协同版',
    sku: 'matrix',
    desc: '多员工协同、任务拆解与交接',
  },
  {
    key: 'factory',
    title: '企业平台 · 岗位工厂',
    sku: 'factory',
    desc: '按行业快速生成岗位',
  },
  {
    key: 'governance',
    title: '企业平台 · 治理中心',
    sku: 'governance',
    desc: '审批、配额、权限和报告',
  },
]

const SKU_LABELS: Record<string, string> = {
  agent: '数字员工版',
  matrix: '矩阵协同版',
  platform: '企业数字员工平台',
}

function skuLabel(sku: string): string {
  return SKU_LABELS[sku] || sku
}

function sourceLabel(source: string): string {
  if (source.startsWith('dev:')) return '本地开发授权'
  if (source === 'signed') return '正式授权文件'
  return source
}

export default function ShelfPage({
  license,
  onRefresh,
  canManage = false,
}: {
  license: LicenseStatus | null
  onRefresh: () => void
  canManage?: boolean
}) {
  const { message } = App.useApp()
  const [uploading, setUploading] = useState(false)

  async function importLicense(file: File) {
    setUploading(true)
    try {
      const result = await api.importLicense(file)
      message.success(`授权已导入：${skuLabel(result.license.sku)}`)
      onRefresh()
    } catch (error) {
      message.error((error as Error).message)
    } finally {
      setUploading(false)
    }
  }
  if (!license) {
    return (
      <div>
        <h2 className="cq-page-title">版本与能力</h2>
        <Card>
          <Empty description="版本信息加载中" image={Empty.PRESENTED_IMAGE_SIMPLE}>
            <Button onClick={onRefresh}>重试</Button>
          </Empty>
        </Card>
      </div>
    )
  }

  const enabledMap: Record<string, boolean> = {
    agent: true,
    matrix: Boolean(license.modules?.matrix),
    factory: Boolean(license.modules?.factory),
    governance: Boolean(license.modules?.governance),
  }

  return (
    <div>
      <h2 className="cq-page-title">版本与能力</h2>
      <p className="cq-page-desc">
        不同版本包含不同能力。未开通的能力会显示为未授权，可联系商务升级。
      </p>

      <Card style={{ marginBottom: 16 }}>
        <Row gutter={24} align="middle">
          <Col span={5}>
            <Statistic title="当前版本" value={skuLabel(license.sku)} />
          </Col>
          <Col span={5}>
            <Statistic title="员工位" value={license.employee_count} suffix={`/ ${license.max_employees}`} />
          </Col>
          <Col span={5}>
            <Statistic title="剩余员工位" value={license.remaining_seats} />
          </Col>
          <Col span={5}>
            <Space direction="vertical" size={2}>
              <Typography.Text type="secondary">授权来源</Typography.Text>
              <Tag color={license.expired ? 'red' : 'green'}>
                {sourceLabel(license.source)}
                {license.expired ? ' · 已到期' : ' · 有效'}
              </Tag>
            </Space>
          </Col>
          <Col span={4} style={{ textAlign: 'right' }}>
            <Space direction="vertical" size={8}>
              {canManage && (
                <Upload
                  accept=".json,application/json"
                  showUploadList={false}
                  disabled={uploading}
                  beforeUpload={(file) => {
                    void importLicense(file as File)
                    return false
                  }}
                >
                  <Button icon={<UploadOutlined />} loading={uploading}>
                    导入授权
                  </Button>
                </Upload>
              )}
              <Button icon={<ReloadOutlined />} onClick={onRefresh}>
                刷新
              </Button>
            </Space>
          </Col>
        </Row>
      </Card>

      {license.expired && (
        <Alert
          type="warning"
          showIcon
          style={{ marginBottom: 16 }}
          message="授权已到期：系统进入只读模式，服务不会中断"
          description="续期后会自动恢复。数据和历史记录不会删除。"
        />
      )}

      <Row gutter={[16, 16]} className="cq-shelf-grid">
        {FEATURES.map((feature) => {
          const enabled = enabledMap[feature.key]
          const milestone =
            feature.key === license.sku ? '当前版本' : enabled ? '已包含' : '升级版本'
          return (
            <Col span={12} key={feature.key}>
              <Card
                className={enabled ? '' : 'cq-gray-card'}
                title={
                  <Space>
                    {enabled ? <RocketOutlined /> : <LockOutlined />}
                    <span>{feature.title}</span>
                    <Tag color={enabled ? 'green' : 'default'}>{enabled ? '已解锁' : '未授权'}</Tag>
                  </Space>
                }
                extra={<Tag>{milestone}</Tag>}
              >
                <Typography.Paragraph style={{ minHeight: 44 }}>{feature.desc}</Typography.Paragraph>
                <Divider style={{ margin: '12px 0' }} />
                <Space align="center" style={{ width: '100%', justifyContent: 'space-between' }}>
                  <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                    {enabled ? '当前版本已包含' : '升级后即可使用'}
                  </Typography.Text>
                  <Tooltip title={enabled ? '当前版本已包含' : '联系商务升级'}>
                    <Button type={enabled ? 'default' : 'primary'} ghost={!enabled} disabled>
                      {enabled ? '已包含' : '升级解锁'}
                    </Button>
                  </Tooltip>
                </Space>
              </Card>
            </Col>
          )
        })}
      </Row>

      <Typography.Paragraph type="secondary" style={{ marginTop: 16, fontSize: 12 }}>
        未开通的能力会在后续版本中逐步提供；升级后无需更换系统。
      </Typography.Paragraph>
    </div>
  )
}
