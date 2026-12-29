import { useEffect, useState } from 'react'
import { App, Button, Modal, Spin } from 'antd'
import { ApiError, api } from '../api'
import type { PrivacyDocument } from '../types'

/** 协议只读全文弹窗：内容来自服务端当前生效版本，不写死协议文本。 */
export default function PrivacyDocModal({
  open,
  docType,
  title,
  acceptedVersion,
  onClose,
  onAccept,
}: {
  open: boolean
  docType: string
  title?: string
  acceptedVersion?: string
  onClose: () => void
  onAccept?: (doc: PrivacyDocument) => Promise<void> | void
}) {
  const { message } = App.useApp()
  const [doc, setDoc] = useState<PrivacyDocument | null>(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')
  const [notReady, setNotReady] = useState(false)
  const [accepting, setAccepting] = useState(false)

  useEffect(() => {
    if (!open || !docType) return
    let cancelled = false
    setLoading(true)
    setError('')
    setNotReady(false)
    setDoc(null)
    void api.privacyDocument(docType)
      .then((result) => {
        if (!cancelled) setDoc(result.document)
      })
      .catch((caught) => {
        if (cancelled) return
        if (caught instanceof ApiError && caught.status === 404) {
          setNotReady(true)
        } else {
          setError((caught as Error).message || '协议加载失败')
        }
      })
      .finally(() => {
        if (!cancelled) setLoading(false)
      })
    return () => { cancelled = true }
  }, [open, docType])

  async function accept() {
    if (!doc || !onAccept) return
    setAccepting(true)
    try {
      await onAccept(doc)
      message.success('已记录当前版本接受记录')
      onClose()
    } catch (caught) {
      message.error((caught as Error).message || '接受记录提交失败')
    } finally {
      setAccepting(false)
    }
  }

  const alreadyAccepted = Boolean(doc && acceptedVersion && acceptedVersion === doc.version)

  return (
    <Modal
      open={open}
      title={title || doc?.title || '协议文档'}
      onCancel={onClose}
      width={720}
      footer={doc && onAccept ? [
        <Button key="cancel" onClick={onClose}>关闭</Button>,
        <Button
          key="accept"
          type="primary"
          loading={accepting}
          disabled={alreadyAccepted}
          onClick={() => void accept()}
        >
          {alreadyAccepted ? '已接受当前版本' : '我已阅读并同意当前版本'}
        </Button>,
      ] : [<Button key="close" onClick={onClose}>关闭</Button>]}
      destroyOnHidden
    >
      {loading ? (
        <div className="cq-empty-box"><Spin description="正在加载协议…" /></div>
      ) : notReady ? (
        <div className="cq-empty-box">
          <div className="cq-empty-title">协议文本暂未开通</div>
          <div className="cq-empty-desc">运营端尚未发布当前生效版本，暂不展示占位文本。</div>
        </div>
      ) : error ? (
        <div className="cq-empty-box">
          <div className="cq-empty-title">加载失败</div>
          <div className="cq-empty-desc">{error}</div>
        </div>
      ) : doc ? (
        <>
          <div className="cq-privacy-doc-meta">
            版本：{doc.version} · 生效时间：{doc.effective_at ? new Date(doc.effective_at).toLocaleString('zh-CN', { hour12: false }) : '—'}
            {alreadyAccepted ? ' · 已接受当前版本' : ''}
          </div>
          <div className="cq-privacy-doc-body">{doc.content}</div>
        </>
      ) : null}
    </Modal>
  )
}
