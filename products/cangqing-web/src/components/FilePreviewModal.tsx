import { useEffect, useState, type ReactNode } from 'react'
import { Alert, App, Button, Modal, Spin } from 'antd'
import { CopyOutlined, DownloadOutlined, FileOutlined } from '@ant-design/icons'
import { Markdown } from '@cangqing/ui-core'
import { api } from '../api'
import type { ProjectFile } from '../types'

export const TEXT_PREVIEW_EXT = new Set([
  'md', 'markdown', 'txt', 'log', 'csv', 'json', 'yaml', 'yml',
  'py', 'ts', 'tsx', 'js', 'jsx', 'html', 'css', 'sql', 'ini',
  'toml', 'xml', 'sh',
])
export const IMAGE_PREVIEW_EXT = new Set(['png', 'jpg', 'jpeg', 'webp', 'gif', 'svg'])

export function fileExt(path: string): string {
  const name = path.split('/').pop() || path
  const index = name.lastIndexOf('.')
  return index > 0 ? name.slice(index + 1).toLowerCase() : ''
}

export function previewKind(path: string): 'pdf' | 'markdown' | 'text' | 'image' | 'none' {
  const ext = fileExt(path)
  if (ext === 'pdf') return 'pdf'
  if (ext === 'md' || ext === 'markdown') return 'markdown'
  if (IMAGE_PREVIEW_EXT.has(ext)) return 'image'
  if (TEXT_PREVIEW_EXT.has(ext)) return 'text'
  return 'none'
}

export function fileSize(size: number): string {
  const value = Number(size) || 0
  if (value < 1024) return `${value} B`
  if (value < 1024 * 1024) return `${(value / 1024).toFixed(1)} KB`
  return `${(value / 1024 / 1024).toFixed(1)} MB`
}

export async function copyText(text: string): Promise<boolean> {
  try {
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(text)
      return true
    }
  } catch {
    // 非安全上下文走 execCommand 兜底
  }
  try {
    const el = document.createElement('textarea')
    el.value = text
    el.style.position = 'fixed'
    el.style.opacity = '0'
    document.body.appendChild(el)
    el.select()
    const ok = document.execCommand('copy')
    document.body.removeChild(el)
    return ok
  } catch {
    return false
  }
}

function extractText(node: unknown): string {
  if (node === null || node === undefined || typeof node === 'boolean') return ''
  if (typeof node === 'string' || typeof node === 'number') return String(node)
  if (Array.isArray(node)) return node.map(extractText).join('')
  if (typeof node === 'object' && 'props' in (node as Record<string, any>)) {
    return extractText((node as any).props?.children)
  }
  return ''
}

export function CopyAction({ text, label = '复制' }: { text: string; label?: string }) {
  const { message } = App.useApp()
  return (
    <Button
      type="text"
      size="small"
      className="cq-copy-action"
      icon={<CopyOutlined />}
      onClick={() => {
        void copyText(text).then((ok) => (
          ok ? message.success('已复制') : message.error('复制失败')
        ))
      }}
    >
      {label}
    </Button>
  )
}

export function CodeBlock({ children }: { children?: ReactNode }) {
  const code = extractText(children)
  const first = Array.isArray(children) ? children[0] : children
  const className = first && typeof first === 'object' && 'props' in (first as Record<string, any>)
    ? String((first as any).props?.className || '')
    : ''
  const language = className.match(/language-([\w-]+)/)?.[1] || ''
  return (
    <div className="cq-code-block">
      <div className="cq-code-head">
        <span>{language || 'code'}</span>
        <CopyAction text={code} label="复制代码" />
      </div>
      <pre>{children}</pre>
    </div>
  )
}

/** 文件预览弹层：md/pdf/txt/图片；其余类型提示下载。 */
export default function FilePreviewModal({
  projectId,
  file,
  onClose,
}: {
  projectId: string
  file: ProjectFile | null
  onClose: () => void
}) {
  const { message } = App.useApp()
  const [text, setText] = useState('')
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')
  const kind = file ? previewKind(file.path) : 'none'

  useEffect(() => {
    if (!file || (kind !== 'markdown' && kind !== 'text')) {
      setText('')
      setError('')
      return
    }
    let cancelled = false
    setLoading(true)
    setError('')
    void api.projectFileText(projectId, file.path)
      .then((result) => {
        if (!cancelled) setText(result.text)
      })
      .catch((err) => {
        if (cancelled) return
        const detail = (err as Error).message
        setError(detail)
        message.error(detail)
      })
      .finally(() => {
        if (!cancelled) setLoading(false)
      })
    return () => {
      cancelled = true
    }
  }, [projectId, file, kind, message])

  return (
    <Modal
      title={file ? `${file.path.split('/').pop()} · ${fileSize(file.size)}` : '文件预览'}
      open={Boolean(file)}
      onCancel={onClose}
      footer={null}
      width={880}
      destroyOnHidden
    >
      {!file ? null : kind === 'pdf' ? (
        <iframe
          className="cq-preview-frame"
          src={api.projectFileUrl(projectId, file.path, true)}
          title={file.path}
          sandbox=""
        />
      ) : kind === 'image' ? (
        <div className="cq-preview-image">
          <img src={api.projectFileUrl(projectId, file.path, true)} alt={file.path} />
        </div>
      ) : kind === 'markdown' || kind === 'text' ? (
        loading ? (
          <div className="cq-preview-loading">
            <Spin size="small" />
            <span>正在读取…</span>
          </div>
        ) : error ? (
          <Alert type="error" showIcon message="无法预览" description={error} />
        ) : kind === 'markdown' ? (
          <div className="cq-markdown cq-preview-body">
            <Markdown components={{ pre: CodeBlock }}>{text}</Markdown>
          </div>
        ) : (
          <pre className="cq-preview-text">{text}</pre>
        )
      ) : (
        <div className="cq-preview-unsupported">
          <FileOutlined />
          <p>该类型暂不支持在线预览，请下载后查看。</p>
          <Button href={api.projectFileUrl(projectId, file.path)} icon={<DownloadOutlined />}>
            下载文件
          </Button>
        </div>
      )}
    </Modal>
  )
}
