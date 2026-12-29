import { useCallback, useEffect, useState } from 'react'
import { Alert, App, Button, Modal, Spin, Tooltip } from 'antd'
import { DownloadOutlined, HistoryOutlined, RollbackOutlined } from '@ant-design/icons'
import { api } from '../api'
import { fileSize } from './FilePreviewModal'
import type { ProjectFile, ProjectFileVersion } from '../types'

function formatTime(value?: string | null): string {
  if (!value) return '—'
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return String(value)
  return date.toLocaleString('zh-CN', { hour12: false })
}

/**
 * 输出文件历史版本弹层（P2/M3 唯一例外能力）：
 * 仅智能体生成的输出文件可查看历史版本、预览内容并回退；不做 Diff 对比、
 * 版本标签、删除版本与修订恢复。后端强校验仅输出文件可回退。
 */
export default function FileVersionModal({
  projectId,
  file,
  onClose,
  onRolledBack,
}: {
  projectId: string
  file: ProjectFile | null
  onClose: () => void
  onRolledBack?: () => void
}) {
  const { message, modal } = App.useApp()
  const [versions, setVersions] = useState<ProjectFileVersion[]>([])
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')
  const [rollingBack, setRollingBack] = useState('')

  const refresh = useCallback(async () => {
    if (!file?.file_id) {
      setVersions([])
      return
    }
    setLoading(true)
    setError('')
    try {
      const result = await api.projectFileVersions(projectId, file.file_id)
      setVersions(result.items || [])
    } catch (caught) {
      setError((caught as Error).message || '版本列表加载失败')
    } finally {
      setLoading(false)
    }
  }, [projectId, file])

  useEffect(() => {
    if (file) void refresh()
  }, [file, refresh])

  function rollback(version: ProjectFileVersion) {
    if (!file?.file_id) return
    modal.confirm({
      title: '回退到此版本？',
      content: (
        <div>
          <p>
            将把「{file.path}」回退到 {formatTime(version.created_at)} 的版本
            （{fileSize(Number(version.size) || 0)}），当前内容会另存为新版本。
          </p>
          <p style={{ color: 'var(--cq-text-secondary, #666)' }}>
            仅智能体生成的输出文件支持回退；普通文件与上传文件不提供回退，也不提供版本间 Diff 对比。
          </p>
        </div>
      ),
      okText: '回退',
      okButtonProps: { danger: true },
      cancelText: '取消',
      onOk: async () => {
        setRollingBack(String(version.version_id || version.id || ''))
        try {
          await api.rollbackProjectFile(projectId, {
            file_id: file.file_id as string,
            version_id: String(version.version_id || version.id || ''),
            ...(version.revision_no ? { expected_revision_no: version.revision_no } : {}),
          })
          message.success('已回退到所选版本')
          onRolledBack?.()
          await refresh()
        } catch (caught) {
          const error = caught as Error & { code?: string }
          const detail = error.code === 'rollback_not_output_file'
            ? '仅智能体生成的输出文件支持回退'
            : error.message || '回退失败'
          message.error(detail)
        } finally {
          setRollingBack('')
        }
      },
    })
  }

  return (
    <Modal
      title={(
        <span className="cq-row" style={{ gap: 8 }}>
          <HistoryOutlined />
          {file ? `${file.path.split('/').pop()} · 历史版本` : '历史版本'}
        </span>
      )}
      open={Boolean(file)}
      onCancel={onClose}
      footer={null}
      width={720}
      destroyOnHidden
    >
      {!file ? null : !file.file_id ? (
        <Alert
          type="info"
          showIcon
          message="该文件暂不支持历史版本查看"
          description="仅智能体生成的输出文件提供历史版本查看与回退。"
        />
      ) : loading ? (
        <div className="cq-empty-box"><Spin /></div>
      ) : error ? (
        <div className="cq-empty-box">
          <div className="cq-empty-title">版本列表加载失败</div>
          <div className="cq-empty-desc">{error}</div>
          <Button onClick={() => void refresh()}>重试</Button>
        </div>
      ) : versions.length === 0 ? (
        <div className="cq-empty-box">
          <div className="cq-empty-title">暂无历史版本</div>
          <div className="cq-empty-desc">该文件还没有可查看的历史版本。</div>
        </div>
      ) : (
        <div className="cq-file-list">
          {versions.map((version) => {
            const versionId = String(version.version_id || version.id || '')
            return (
              <div className="cq-file-row" key={versionId}>
                <div className="cq-file-main">
                  <div className="cq-file-name">
                    版本 {version.revision_no || '—'}
                    {version.is_current && <span className="cq-pill">当前</span>}
                    {version.deleted && <span className="cq-pill is-warning">已清理</span>}
                  </div>
                  <div className="cq-file-meta">
                    {formatTime(version.created_at)} · {fileSize(Number(version.size) || 0)}
                    {version.summary ? ` · ${version.summary}` : ''}
                  </div>
                </div>
                <div className="cq-file-actions">
                  <Tooltip title={version.deleted ? '该版本内容已过期清理' : '下载此版本'}>
                    <Button
                      type="text"
                      size="small"
                      icon={<DownloadOutlined />}
                      aria-label={`下载版本 ${version.revision_no || versionId}`}
                      disabled={Boolean(version.deleted)}
                      href={`/api/consumer/projects/${encodeURIComponent(projectId)}/files/version${`?version_id=${encodeURIComponent(versionId)}&inline=0`}`}
                    />
                  </Tooltip>
                  <Tooltip title={version.deleted || version.is_current ? '不可回退' : '回退到此版本'}>
                    <Button
                      type="text"
                      size="small"
                      icon={<RollbackOutlined />}
                      aria-label={`回退到版本 ${version.revision_no || versionId}`}
                      disabled={Boolean(version.deleted) || Boolean(version.is_current)}
                      loading={rollingBack === versionId}
                      onClick={() => rollback(version)}
                    />
                  </Tooltip>
                </div>
              </div>
            )
          })}
        </div>
      )}
    </Modal>
  )
}
