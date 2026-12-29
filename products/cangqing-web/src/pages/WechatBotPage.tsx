import { useCallback, useEffect, useRef, useState } from 'react'
import { App, Alert, Button, Input, Modal, Space, Spin, Switch } from 'antd'
import { QRCodeSVG } from 'qrcode.react'
import {
  DisconnectOutlined,
  LinkOutlined,
  ReloadOutlined,
  RobotOutlined,
} from '@ant-design/icons'
import { api } from '../api'
import type { ChannelAccount, ChannelConnectPayload, ChannelInfo } from '../types'

function hasWeixinToken(account: ChannelAccount): boolean {
  return (account.credential_keys || []).some((key) => (
    key === 'token' || key === 'ilink_user_id'
  ))
}

export default function WechatBotPage() {
  const { message, modal } = App.useApp()
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [channel, setChannel] = useState<ChannelInfo | null>(null)
  const [account, setAccount] = useState<ChannelAccount | null>(null)
  const [busy, setBusy] = useState(false)
  const [toggling, setToggling] = useState(false)

  const [connectOpen, setConnectOpen] = useState(false)
  const [connect, setConnect] = useState<ChannelConnectPayload | null>(null)
  const [connectError, setConnectError] = useState('')
  const [connectBusy, setConnectBusy] = useState(false)
  const [verifyCode, setVerifyCode] = useState('')
  const pollTimerRef = useRef<number | null>(null)

  const stopPolling = useCallback(() => {
    if (pollTimerRef.current !== null) {
      window.clearInterval(pollTimerRef.current)
      pollTimerRef.current = null
    }
  }, [])

  const load = useCallback(async (silent = false) => {
    if (!silent) setLoading(true)
    setError('')
    try {
      const result = await api.channels()
      const weixin = (result.channels || []).find((item) => item.name === 'weixin') || null
      setChannel(weixin)
      const accounts = (result.accounts || []).filter((item) => item.channel_name === 'weixin')
      setAccount(accounts[0] || null)
    } catch (caught) {
      setError((caught as Error).message || '微信机器人状态加载失败')
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => {
    void load()
    return () => stopPolling()
  }, [load, stopPolling])

  const poll = useCallback(async (target: ChannelAccount, sessionId: string, code?: string) => {
    try {
      const payload = await api.pollChannelAccountConnect(target.id, sessionId, code)
      setConnect((prev) => ({
        ...(prev || payload),
        ...payload,
        qr_url: payload.qr_url ?? prev?.qr_url,
      }))
      if (payload.status === 'succeeded') {
        stopPolling()
        message.success(payload.message || '微信机器人已连接')
        setConnectOpen(false)
        setConnect(null)
        setVerifyCode('')
        await load(true)
      } else if (payload.status === 'expired' || payload.status === 'failed' || payload.status === 'cancelled') {
        stopPolling()
      }
    } catch (caught) {
      setConnectError((caught as Error).message || '扫码状态查询失败')
    }
  }, [load, message, stopPolling])

  useEffect(() => {
    stopPolling()
    if (
      !connectOpen
      || !account
      || !connect?.session_id
      || connect.status !== 'pending'
      || connect.challenge
    ) return
    const sessionId = connect.session_id
    const interval = Math.max(2000, connect.interval_ms ?? 2000)
    pollTimerRef.current = window.setInterval(() => {
      void poll(account, sessionId)
    }, interval)
    return () => stopPolling()
  }, [account, connect?.session_id, connect?.status, connect?.challenge, connectOpen, poll, stopPolling])

  async function ensureAccount(): Promise<ChannelAccount | null> {
    if (account) return account
    setBusy(true)
    try {
      const created = await api.createChannelAccount({
        channel_name: 'weixin',
        label: '我的微信机器人',
        employee_id: '',
        enabled: true,
        mode: 'bot',
        scope: 'personal',
        visibility: 'private',
      })
      setAccount(created.account)
      return created.account
    } catch (caught) {
      message.error((caught as Error).message || '创建微信机器人失败')
      return null
    } finally {
      setBusy(false)
    }
  }

  async function startConnect(target: ChannelAccount | null, force = false) {
    const resolved = target || await ensureAccount()
    if (!resolved) return
    setConnectOpen(true)
    setConnect(null)
    setConnectError('')
    setVerifyCode('')
    setConnectBusy(true)
    try {
      const payload = await api.startChannelAccountConnect(resolved.id, { force })
      setConnect(payload)
      if (payload.status === 'succeeded') {
        message.success(payload.message || '微信机器人已连接')
        setConnectOpen(false)
        setConnect(null)
        await load(true)
      }
    } catch (caught) {
      setConnectError((caught as Error).message || '获取二维码失败')
    } finally {
      setConnectBusy(false)
    }
  }

  async function closeConnect() {
    stopPolling()
    if (account && connect?.session_id) {
      try {
        await api.cancelChannelAccountConnect(account.id, connect.session_id)
      } catch {
        // 忽略取消请求失败，关闭弹窗即可
      }
    }
    setConnectOpen(false)
    setConnect(null)
    setConnectError('')
    setVerifyCode('')
  }

  async function toggleEnabled(checked: boolean) {
    if (!account) return
    setToggling(true)
    try {
      const result = await api.updateChannelAccount(account.id, { enabled: checked })
      setAccount(result.account)
      message.success(checked ? '微信机器人已启用' : '微信机器人已停用')
    } catch (caught) {
      message.error((caught as Error).message || '状态切换失败')
    } finally {
      setToggling(false)
    }
  }

  function unbind() {
    if (!account) return
    modal.confirm({
      title: '解绑微信机器人？',
      content: '解绑后将删除加密保存的微信登录凭据，微信侧不再执行知题 AI 对话；可随时重新扫码绑定。',
      okText: '解绑',
      okButtonProps: { danger: true },
      cancelText: '取消',
      onOk: async () => {
        try {
          await api.deleteChannelAccount(account.id)
          setAccount(null)
          message.success('微信机器人已解绑')
        } catch (caught) {
          message.error((caught as Error).message || '解绑失败')
        }
      },
    })
  }

  const unsupported = channel !== null && (!channel.runtime_ready || !channel.connectable)
  const bound = account ? hasWeixinToken(account) : false

  return (
    <div className="cq-page">
      <div className="cq-page-inner">
        <div className="cq-page-head">
          <div>
            <h1 className="cq-page-title">我的机器人</h1>
            <p className="cq-page-desc">仅支持绑定微信个人号机器人；在微信里直接与知题 AI 对话。</p>
          </div>
          <Button icon={<ReloadOutlined />} onClick={() => void load()} loading={loading}>
            刷新
          </Button>
        </div>

        {loading ? (
          <div className="cq-empty-box"><Spin /></div>
        ) : error ? (
          <div className="cq-empty-box">
            <div className="cq-empty-title">加载失败</div>
            <div className="cq-empty-desc">{error}</div>
            <Button onClick={() => void load()}>重试</Button>
          </div>
        ) : unsupported || !channel ? (
          <div className="cq-empty-box">
            <RobotOutlined className="cq-empty-icon" />
            <div className="cq-empty-title">微信机器人暂未开通</div>
            <div className="cq-empty-desc">
              当前环境尚未启用微信个人号渠道，暂无法绑定机器人与扫码连接。
            </div>
          </div>
        ) : (
          <div className="cq-card cq-wechat-card">
            <div className="cq-row-between">
              <div className="cq-row">
                <RobotOutlined style={{ fontSize: 20 }} />
                <div>
                  <div className="cq-card-title" style={{ marginBottom: 2 }}>
                    {account?.label || '微信个人号机器人'}
                  </div>
                  <div className="cq-card-desc">
                    微信扫码绑定后，可在微信聊天中直接向知题 AI 提问；仅归属人本人可管理。
                  </div>
                </div>
              </div>
              <div className="cq-wechat-status">
                {account ? (
                  <>
                    <span className={`cq-pill ${bound ? 'is-success' : 'is-warning'}`}>
                      {bound ? '已绑定微信' : '待扫码绑定'}
                    </span>
                    <span className={`cq-pill ${account.enabled ? '' : 'is-muted'}`}>
                      {account.enabled ? '已启用' : '已停用'}
                    </span>
                  </>
                ) : (
                  <span className="cq-pill is-muted">未创建</span>
                )}
              </div>
            </div>

            {account && (
              <div className="cq-kv-list">
                <div className="cq-kv-row">
                  <span className="cq-kv-label">绑定状态</span>
                  <span className="cq-kv-value">
                    {bound ? '已完成扫码登录，微信消息可触达知题 AI' : '尚未完成扫码登录'}
                  </span>
                </div>
                <div className="cq-kv-row">
                  <span className="cq-kv-label">启用状态</span>
                  <div className="cq-row">
                    <Switch
                      checked={account.enabled}
                      loading={toggling}
                      onChange={(checked) => void toggleEnabled(checked)}
                    />
                    <span className="cq-kv-value">{account.enabled ? '已启用' : '已停用'}</span>
                  </div>
                </div>
                {Boolean((account.extra || {}).weixin_account) && (
                  <div className="cq-kv-row">
                    <span className="cq-kv-label">微信账号</span>
                    <span className="cq-kv-value">{String((account.extra || {}).weixin_account)}</span>
                  </div>
                )}
              </div>
            )}

            <div className="cq-soon-banner">
              微信机器人仅用于在微信侧与知题 AI 对话，与微信登录、微信支付相互独立；不在本页展示学习会话列表与授权管理。
            </div>

            <Space wrap>
              {!account ? (
                <Button
                  type="primary"
                  icon={<LinkOutlined />}
                  loading={busy}
                  onClick={() => void startConnect(null, false)}
                >
                  创建并扫码绑定
                </Button>
              ) : (
                <>
                  <Button
                    type={bound ? 'default' : 'primary'}
                    icon={<LinkOutlined />}
                    onClick={() => void startConnect(account, bound)}
                  >
                    {bound ? '重新扫码绑定' : '扫码绑定'}
                  </Button>
                  <Button danger icon={<DisconnectOutlined />} onClick={unbind}>
                    解绑
                  </Button>
                </>
              )}
            </Space>
          </div>
        )}
      </div>

      <Modal
        title="微信扫码绑定"
        open={connectOpen}
        onCancel={() => void closeConnect()}
        footer={null}
        width={420}
        destroyOnHidden
      >
        <div style={{ textAlign: 'center' }}>
          {connect?.status === 'succeeded' ? (
            <Alert type="success" showIcon message={connect.message || '绑定成功'} />
          ) : (
            <>
              <p className="cq-card-desc" style={{ marginBottom: 8 }}>
                {connect?.message || '请使用微信扫描下方二维码完成登录。'}
              </p>
              {connect?.qr_url ? (
                <div className="cq-qr-box">
                  <QRCodeSVG
                    value={connect.qr_url}
                    fgColor="var(--cq-qr-fg)"
                    bgColor="var(--cq-qr-bg)"
                    size={196}
                  />
                </div>
              ) : (
                <div style={{ padding: 40 }}>
                  <Spin description={connectBusy || !connect ? '正在获取二维码…' : '二维码刷新中…'} />
                </div>
              )}
              {connect?.challenge === 'verify_code' && (
                <>
                  <Space.Compact style={{ width: '100%', marginBottom: 12 }}>
                    <Input
                      value={verifyCode}
                      onChange={(event) => setVerifyCode(event.target.value)}
                      placeholder="输入微信里显示的数字验证码"
                      onPressEnter={() => {
                        if (account && connect?.session_id) {
                          void poll(account, connect.session_id, verifyCode)
                        }
                      }}
                    />
                    <Button
                      type="primary"
                      loading={connectBusy}
                      onClick={() => {
                        if (account && connect?.session_id) {
                          setConnectBusy(true)
                          void poll(account, connect.session_id, verifyCode).finally(() => setConnectBusy(false))
                        }
                      }}
                    >
                      提交验证码
                    </Button>
                  </Space.Compact>
                </>
              )}
              {connect && connect.status !== 'pending' && (
                <Alert
                  type="warning"
                  showIcon
                  message={connect.message || '二维码已失效，请重新生成'}
                  style={{ marginBottom: 12, textAlign: 'left' }}
                />
              )}
              {connectError && (
                <Alert
                  type="error"
                  showIcon
                  message={connectError}
                  style={{ marginBottom: 12, textAlign: 'left' }}
                />
              )}
              <Space style={{ marginTop: 8 }}>
                <Button onClick={() => void closeConnect()}>取消</Button>
                <Button
                  loading={connectBusy}
                  onClick={() => void startConnect(account, true)}
                >
                  重新生成二维码
                </Button>
              </Space>
            </>
          )}
        </div>
      </Modal>
    </div>
  )
}
