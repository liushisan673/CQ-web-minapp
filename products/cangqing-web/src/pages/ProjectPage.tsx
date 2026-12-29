import { useCallback, useEffect, useRef, useState } from 'react'
import { App, Button, Modal, Spin, Tooltip } from 'antd'
import {
  ArrowLeftOutlined,
  DeleteOutlined,
  DownloadOutlined,
  EditOutlined,
  EyeOutlined,
  FileOutlined,
  HistoryOutlined,
  PlusOutlined,
  ReloadOutlined,
  UploadOutlined,
} from '@ant-design/icons'
import { api } from '../api'
import FilePreviewModal, { fileSize, previewKind } from '../components/FilePreviewModal'
import FileVersionModal from '../components/FileVersionModal'
import { navigate } from '../router'
import type { ProjectFile, ProjectSession } from '../types'
import { useWorkspace } from '../workspace'

function formatTime(value?: string | null): string {
  if (!value) return '—'
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return String(value)
  return date.toLocaleString('zh-CN', { hour12: false })
}

export default function ProjectPage({ projectId }: { projectId: string }) {
  const { message, modal } = App.useApp()
  const {
    projects,
    sessionsByProject,
    loading: workspaceLoading,
    patchProject,
    removeProject,
    createSession,
    refreshSessions,
  } = useWorkspace()
  const project = projects.find((item) => item.id === projectId)
  const sessions: ProjectSession[] = sessionsByProject[projectId] || []

  const [files, setFiles] = useState<ProjectFile[]>([])
  const [filesLoading, setFilesLoading] = useState(true)
  const [filesError, setFilesError] = useState('')
  const [uploading, setUploading] = useState(false)
  const [previewFile, setPreviewFile] = useState<ProjectFile | null>(null)
  const [editOpen, setEditOpen] = useState(false)
  const [editName, setEditName] = useState('')
  const [editDescription, setEditDescription] = useState('')
  const [saving, setSaving] = useState(false)
  const [versionFile, setVersionFile] = useState<ProjectFile | null>(null)
  const fileInputRef = useRef<HTMLInputElement | null>(null)

  const archived = project?.status === 'archived'

  const refreshFiles = useCallback(async () => {
    setFilesLoading(true)
    setFilesError('')
    try {
      const result = await api.projectFiles(projectId)
      setFiles(result.items || [])
    } catch (caught) {
      setFilesError((caught as Error).message || '文件列表加载失败')
    } finally {
      setFilesLoading(false)
    }
  }, [projectId])

  useEffect(() => {
    void refreshFiles()
    void refreshSessions(projectId)
  }, [projectId, refreshFiles, refreshSessions])

  async function uploadFiles(fileList: FileList | null) {
    if (!fileList || !fileList.length) return
    if (archived) {
      message.warning('项目已归档，请先恢复后再上传文件')
      return
    }
    setUploading(true)
    try {
      for (const file of Array.from(fileList)) {
        await api.uploadProjectFile(projectId, file, file.name)
      }
      message.success('文件已上传')
      await refreshFiles()
    } catch (caught) {
      message.error((caught as Error).message || '上传失败')
    } finally {
      setUploading(false)
      if (fileInputRef.current) fileInputRef.current.value = ''
    }
  }

  function deleteFile(file: ProjectFile) {
    modal.confirm({
      title: `删除文件「${file.path}」？`,
      content: '文件将移入回收站，保留期内可恢复；到期后由系统清理消费端自身数据，Core 执行记录按现有机制保留。',
      okText: '移入回收站',
      okButtonProps: { danger: true },
      cancelText: '取消',
      onOk: async () => {
        try {
          await api.deleteProjectFile(projectId, file.path)
          message.success('文件已移入回收站')
          await refreshFiles()
        } catch (caught) {
          message.error((caught as Error).message || '删除失败')
        }
      },
    })
  }

  function openEdit() {
    if (!project) return
    setEditName(project.name)
    setEditDescription(project.description || '')
    setEditOpen(true)
  }

  async function saveEdit() {
    const name = editName.trim()
    if (!name) {
      message.warning('项目名称不能为空')
      return
    }
    setSaving(true)
    try {
      await patchProject(projectId, { name, description: editDescription.trim() })
      message.success('项目已更新')
      setEditOpen(false)
    } catch (caught) {
      message.error((caught as Error).message || '保存失败')
    } finally {
      setSaving(false)
    }
  }

  function toggleArchive() {
    if (!project) return
    const nextStatus = archived ? 'active' : 'archived'
    modal.confirm({
      title: archived ? '恢复项目？' : '归档项目？',
      content: archived
        ? '恢复后可在该项目中继续新建对话与上传文件。'
        : '归档后项目文件保留只读，不能在该项目中发起新对话；可随时恢复。',
      okText: archived ? '恢复' : '归档',
      cancelText: '取消',
      onOk: async () => {
        try {
          await patchProject(projectId, { status: nextStatus })
          message.success(archived ? '项目已恢复' : '项目已归档')
        } catch (caught) {
          message.error((caught as Error).message || '操作失败')
        }
      },
    })
  }

  function deleteProject() {
    if (!project) return
    if (project.is_default || project.project_kind === 'default') {
      message.warning('默认项目不可删除，仅可归档')
      return
    }
    modal.confirm({
      title: `删除项目「${project.name}」？`,
      content: '项目将移入回收站（保留期内可恢复）；到期后系统清理该项目消费端数据，Core 执行记录按现有机制保留。',
      okText: '移入回收站',
      okButtonProps: { danger: true },
      cancelText: '取消',
      onOk: async () => {
        try {
          await removeProject(projectId)
          message.success('项目已移入回收站')
          navigate('/')
        } catch (caught) {
          const error = caught as Error & { code?: string }
          if (error.code === 'default_project_undeletable') {
            message.warning('默认项目不可删除，仅可归档')
          } else {
            message.error(error.message || '删除失败')
          }
        }
      },
    })
  }

  async function newChat() {
    if (!project || archived) return
    try {
      const session = await createSession(projectId)
      navigate(`/chat/${encodeURIComponent(session.session_id)}`)
    } catch (caught) {
      message.error((caught as Error).message || '新建对话失败')
    }
  }

  if (!project) {
    return (
      <div className="cq-page">
        <div className="cq-page-inner">
          <div className="cq-empty-box">
            {workspaceLoading ? (
              <Spin />
            ) : (
              <>
                <div className="cq-empty-title">项目不存在或已删除</div>
                <div className="cq-empty-desc">请从左侧重新选择项目，或返回首页新建项目。</div>
                <Button type="primary" onClick={() => navigate('/')}>返回首页</Button>
              </>
            )}
          </div>
        </div>
      </div>
    )
  }

  return (
    <div className="cq-page">
      <div className="cq-page-inner">
        <div className="cq-page-head">
          <div>
            <Button
              type="text"
              size="small"
              icon={<ArrowLeftOutlined />}
              style={{ marginBottom: 4 }}
              onClick={() => navigate('/')}
            >
              返回对话
            </Button>
            <div className="cq-row">
              <h1 className="cq-page-title">{project.name}</h1>
              {archived && <span className="cq-pill is-warning">已归档</span>}
            </div>
            <p className="cq-page-desc">
              {project.description || '个人工作区项目：管理项目文件与对话。'}
            </p>
          </div>
          <div className="cq-row">
            <Button icon={<EditOutlined />} onClick={openEdit}>编辑</Button>
            <Button onClick={toggleArchive}>{archived ? '恢复项目' : '归档项目'}</Button>
            <Button danger icon={<DeleteOutlined />} onClick={deleteProject}>删除项目</Button>
          </div>
        </div>

        <div className="cq-card">
          <div className="cq-row-between" style={{ marginBottom: 12 }}>
            <h2 className="cq-section-title" style={{ margin: 0 }}>对话</h2>
            <Button
              type="primary"
              icon={<PlusOutlined />}
              disabled={archived}
              onClick={() => void newChat()}
            >
              新建对话
            </Button>
          </div>
          {sessions.length === 0 ? (
            <div className="cq-empty-box">
              <div className="cq-empty-title">暂无对话</div>
              <div className="cq-empty-desc">点击「新建对话」在该项目中开始与知题 AI 交流。</div>
            </div>
          ) : (
            <div className="cq-file-list">
              {sessions.map((session) => (
                <div className="cq-file-row" key={session.session_id}>
                  <div className="cq-file-main">
                    <div className="cq-file-name">{session.title || '未命名对话'}</div>
                    <div className="cq-file-meta">更新于 {formatTime(session.updated_at)}</div>
                  </div>
                  <div className="cq-file-actions">
                    <Button
                      type="link"
                      size="small"
                      onClick={() => navigate(`/chat/${encodeURIComponent(session.session_id)}`)}
                    >
                      打开
                    </Button>
                  </div>
                </div>
              ))}
            </div>
          )}
        </div>

        <div className="cq-card">
          <div className="cq-row-between" style={{ marginBottom: 12 }}>
            <div>
              <h2 className="cq-section-title" style={{ margin: 0 }}>项目文件</h2>
              <p className="cq-card-desc">支持上传、预览、下载与删除文件；对话生成的产物也会保存在这里。</p>
            </div>
            <div className="cq-row">
              <Button icon={<ReloadOutlined />} loading={filesLoading} onClick={() => void refreshFiles()}>
                刷新
              </Button>
              <Tooltip title={archived ? '项目已归档，恢复后可上传' : ''}>
                <span>
                  <Button
                    type="primary"
                    icon={<UploadOutlined />}
                    loading={uploading}
                    disabled={archived}
                    onClick={() => fileInputRef.current?.click()}
                  >
                    上传文件
                  </Button>
                </span>
              </Tooltip>
              <input
                ref={fileInputRef}
                type="file"
                multiple
                style={{ display: 'none' }}
                onChange={(event) => void uploadFiles(event.target.files)}
              />
            </div>
          </div>

          {filesLoading ? (
            <div className="cq-empty-box"><Spin /></div>
          ) : filesError ? (
            <div className="cq-empty-box">
              <div className="cq-empty-title">文件加载失败</div>
              <div className="cq-empty-desc">{filesError}</div>
              <Button onClick={() => void refreshFiles()}>重试</Button>
            </div>
          ) : files.length === 0 ? (
            <div className="cq-empty-box">
              <FileOutlined className="cq-empty-icon" />
              <div className="cq-empty-title">暂无文件</div>
              <div className="cq-empty-desc">上传学习资料，或在对话中让 AI 帮你生成文档。</div>
            </div>
          ) : (
            <div className="cq-file-list">
              {files.map((file) => {
                const kind = previewKind(file.path)
                return (
                  <div className="cq-file-row" key={file.path}>
                    <FileOutlined className="cq-file-icon" />
                    <div className="cq-file-main">
                      <div className="cq-file-name" title={file.path}>{file.path}</div>
                      <div className="cq-file-meta">
                        {fileSize(file.size)} · 更新于 {formatTime(file.updated_at || file.created_at)}
                      </div>
                    </div>
                    <div className="cq-file-actions">
                      {kind !== 'none' && (
                        <Tooltip title="预览">
                          <Button
                            type="text"
                            size="small"
                            icon={<EyeOutlined />}
                            aria-label={`预览 ${file.path}`}
                            onClick={() => setPreviewFile(file)}
                          />
                        </Tooltip>
                      )}
                      <Tooltip title={file.file_id ? '历史版本（仅输出文件可回退）' : '历史版本暂不可用'}>
                        <Button
                          type="text"
                          size="small"
                          icon={<HistoryOutlined />}
                          aria-label={`历史版本 ${file.path}`}
                          disabled={!file.file_id}
                          onClick={() => setVersionFile(file)}
                        />
                      </Tooltip>
                      <Tooltip title="下载">
                        <Button
                          type="text"
                          size="small"
                          icon={<DownloadOutlined />}
                          aria-label={`下载 ${file.path}`}
                          href={api.projectFileUrl(projectId, file.path)}
                        />
                      </Tooltip>
                      <Tooltip title="删除">
                        <Button
                          type="text"
                          size="small"
                          danger
                          icon={<DeleteOutlined />}
                          aria-label={`删除 ${file.path}`}
                          onClick={() => deleteFile(file)}
                        />
                      </Tooltip>
                    </div>
                  </div>
                )
              })}
            </div>
          )}
        </div>
      </div>

      <FilePreviewModal
        projectId={projectId}
        file={previewFile}
        onClose={() => setPreviewFile(null)}
      />

      <FileVersionModal
        projectId={projectId}
        file={versionFile}
        onClose={() => setVersionFile(null)}
        onRolledBack={() => void refreshFiles()}
      />

      <Modal
        title="编辑项目"
        open={editOpen}
        onCancel={() => setEditOpen(false)}
        onOk={() => void saveEdit()}
        confirmLoading={saving}
        okText="保存"
        cancelText="取消"
        destroyOnHidden
      >
        <div className="cq-login-field">
          <label className="cq-login-label" htmlFor="cq-project-edit-name">项目名称</label>
          <div className="cq-login-input">
            <input
              id="cq-project-edit-name"
              value={editName}
              maxLength={120}
              onChange={(event) => setEditName(event.target.value)}
            />
          </div>
        </div>
        <div className="cq-login-field">
          <label className="cq-login-label" htmlFor="cq-project-edit-desc">项目说明</label>
          <div className="cq-login-input">
            <input
              id="cq-project-edit-desc"
              value={editDescription}
              maxLength={500}
              onChange={(event) => setEditDescription(event.target.value)}
            />
          </div>
        </div>
      </Modal>
    </div>
  )
}
