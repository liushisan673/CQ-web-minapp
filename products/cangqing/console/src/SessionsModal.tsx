import { useCallback, useEffect, useState } from 'react'
import { App, Button, Empty, Modal, Space, Table, Tag, Typography } from 'antd'
import type { ColumnsType } from 'antd/es/table'
import dayjs from 'dayjs'
import { api } from './api'
import type { AuthSession } from './types'

interface SessionsModalProps {
  open: boolean
  onClose: () => void
}

/** 登录设备管理：列出服务端会话，支持单设备下线与下线其他设备。 */
export default function SessionsModal({ open, onClose }: SessionsModalProps) {
  const { message, modal } = App.useApp()
  const [items, setItems] = useState<AuthSession[]>([])
  const [loading, setLoading] = useState(false)

  const load = useCallback(async () => {
    setLoading(true)
    try {
      const result = await api.authSessions()
      setItems(result.items)
    } catch (error) {
      message.error((error as Error).message || '登录设备加载失败')
    } finally {
      setLoading(false)
    }
  }, [message])

  useEffect(() => {
    if (open) void load()
  }, [open, load])

  async function revoke(item: AuthSession) {
    try {
      await api.revokeAuthSession(item.id)
      message.success('该设备已下线')
      await load()
    } catch (error) {
      message.error((error as Error).message || '下线失败')
    }
  }

  function revokeOthers() {
    modal.confirm({
      title: '下线其他所有设备？',
      content: '其他设备的登录会话将立即失效，当前设备保持登录。',
      okText: '下线其他设备',
      okButtonProps: { danger: true },
      cancelText: '取消',
      onOk: async () => {
        try {
          const result = await api.revokeOtherSessions()
          message.success(`已下线 ${result.revoked} 个会话`)
          await load()
        } catch (error) {
          message.error((error as Error).message || '下线失败')
        }
      },
    })
  }

  const columns: ColumnsType<AuthSession> = [
    {
      title: '设备',
      dataIndex: 'user_agent',
      key: 'user_agent',
      ellipsis: true,
      render: (value: string, row) => (
        <Space direction="vertical" size={0}>
          <Typography.Text strong={row.current}>
            {value || '未知客户端'}
          </Typography.Text>
          <Typography.Text type="secondary" style={{ fontSize: 12 }}>
            来源 {row.source || '未知'}
          </Typography.Text>
        </Space>
      ),
    },
    {
      title: '登录时间',
      dataIndex: 'created_at',
      key: 'created_at',
      width: 170,
      render: (value: string) => (value ? dayjs(value).format('YYYY-MM-DD HH:mm') : '—'),
    },
    {
      title: '最近活动',
      dataIndex: 'last_seen_at',
      key: 'last_seen_at',
      width: 170,
      render: (value: string) => (value ? dayjs(value).format('YYYY-MM-DD HH:mm') : '—'),
    },
    {
      title: '状态',
      key: 'status',
      width: 110,
      render: (_, row) => (
        <Tag color={row.current ? 'green' : 'default'}>
          {row.current ? '当前设备' : '在线'}
        </Tag>
      ),
    },
    {
      title: '操作',
      key: 'actions',
      width: 100,
      render: (_, row) => (
        <Button
          type="text"
          size="small"
          danger
          disabled={row.current}
          onClick={() => void revoke(row)}
        >
          下线
        </Button>
      ),
    },
  ]

  return (
    <Modal
      open={open}
      title="登录设备"
      width={760}
      onCancel={onClose}
      footer={(
        <Space>
          <Button danger onClick={revokeOthers} disabled={items.length <= 1}>
            下线其他设备
          </Button>
          <Button onClick={onClose}>关闭</Button>
        </Space>
      )}
      destroyOnHidden
    >
      <Typography.Paragraph type="secondary" style={{ fontSize: 12 }}>
        会话由服务端记录；下线后该设备需重新登录。重置密码或停用账号也会使会话立即失效。
      </Typography.Paragraph>
      <Table
        size="small"
        rowKey="id"
        loading={loading}
        dataSource={items}
        columns={columns}
        pagination={false}
        locale={{ emptyText: <Empty description="暂无登录设备" /> }}
      />
    </Modal>
  )
}
