import { useEffect, useRef, useState, type ReactNode } from 'react'
import { setReauthHandler } from '../api/client'
import { opsAuthApi } from '../api/opsAuth'
import ReauthModal from '../components/sensitive/ReauthModal'
import { useAuth } from './AuthContext'

type Pending = {
  resolve: (token: string) => void
  reject: (error: Error) => void
}

/**
 * 全局敏感操作再验证：API 客户端收到 `ops_reauth_required` 时调用
 * 注册的处理器，弹出 ReauthModal 换取短时令牌（仅内存），随后客户端用
 * `X-Ops-Reauth` 自动重放原请求一次。
 */
export default function ReauthProvider({ children }: { children: ReactNode }) {
  const { devMode } = useAuth()
  const [open, setOpen] = useState(false)
  const pendingRef = useRef<Pending | null>(null)

  useEffect(() => {
    if (devMode) {
      setReauthHandler(null)
      return undefined
    }
    setReauthHandler(
      () =>
        new Promise<string>((resolve, reject) => {
          pendingRef.current = { resolve, reject }
          setOpen(true)
        }),
    )
    return () => {
      setReauthHandler(null)
    }
  }, [devMode])

  async function handleSubmit(password: string, totp?: string) {
    const response = await opsAuthApi.reauth({ password, totp })
    const token = response.token ?? response.reauth_token
    if (!token) throw new Error('未获取到再验证令牌，请重试')
    const pending = pendingRef.current
    pendingRef.current = null
    setOpen(false)
    pending?.resolve(token)
  }

  function handleCancel() {
    const pending = pendingRef.current
    pendingRef.current = null
    setOpen(false)
    pending?.reject(new Error('已取消再验证，操作未执行'))
  }

  return (
    <>
      {children}
      <ReauthModal
        open={open}
        title="敏感操作再验证"
        description="该操作会变更运营账号/权限或导出审计数据，需要再次输入当前密码确认；验证令牌仅在内存中短时有效。"
        onCancel={handleCancel}
        onSubmit={handleSubmit}
      />
    </>
  )
}
