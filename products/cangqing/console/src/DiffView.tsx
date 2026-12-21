import { Alert, Empty, Tag } from 'antd'
import type { ProjectDiff, StructuredDiff, StructuredDiffChange } from './types'

export interface DiffReviewActions {
  disabled?: boolean
  onHunkAction?: (hunkId: string, action: 'keep' | 'reject') => void
  onLineAction?: (lineId: string, action: 'keep' | 'reject') => void
  onStructuredAction?: (changeId: string, action: 'keep' | 'reject') => void
}

interface DiffViewProps {
  diff: ProjectDiff | null
  actions?: DiffReviewActions
}

function changeLabel(type: string): string {
  if (type === 'paragraph_changed') return '段落修改'
  if (type === 'paragraph_added') return '段落新增'
  if (type === 'paragraph_removed') return '段落删除'
  if (type === 'table_cell_changed') return '单元格修改'
  if (type === 'table_row_added') return '表格新增行'
  if (type === 'table_row_removed') return '表格删除行'
  if (type === 'table_added') return '表格新增'
  if (type === 'table_removed') return '表格删除'
  if (type === 'sheet_added') return '工作表新增'
  if (type === 'sheet_removed') return '工作表删除'
  if (type === 'cell_changed') return '单元格修改'
  if (type === 'cell_added') return '单元格新增'
  if (type === 'cell_removed') return '单元格删除'
  if (type === 'slide_changed') return '幻灯片修改'
  if (type === 'slide_added') return '幻灯片新增'
  if (type === 'slide_removed') return '幻灯片删除'
  if (type === 'page_changed') return '页面修改'
  if (type === 'page_added') return '页面新增'
  if (type === 'page_removed') return '页面删除'
  return type
}

function changeTone(type: string): string {
  if (type.includes('removed')) return 'del'
  if (type.includes('added')) return 'add'
  return 'changed'
}

function formatLabel(format: string): string {
  if (format === 'docx') return 'Word'
  if (format === 'xlsx') return 'Excel'
  if (format === 'pptx') return 'PPT'
  if (format === 'pdf') return 'PDF'
  return format.toUpperCase()
}

function StructuredChangeActions({
  changeId, actions,
}: {
  changeId?: string
  actions?: DiffReviewActions
}) {
  if (!actions?.onStructuredAction || !changeId) return null
  return (
    <span className="cq-struct-actions">
      <button
        type="button"
        className="cq-diff-act keep"
        disabled={actions.disabled}
        title="保留此块（应用到正式文件）"
        onClick={() => actions.onStructuredAction?.(changeId, 'keep')}
      >
        保留此块
      </button>
      <button
        type="button"
        className="cq-diff-act reject"
        disabled={actions.disabled}
        title="拒绝此块（保持原内容）"
        onClick={() => actions.onStructuredAction?.(changeId, 'reject')}
      >
        拒绝此块
      </button>
    </span>
  )
}

function renderDocxChange(change: StructuredDiffChange, index: number, actions?: DiffReviewActions) {
  const type = String(change.type || '')
  if (type.startsWith('table_') && type !== 'table_added' && type !== 'table_removed') {
    const oldVal = change.old ?? (Array.isArray(change.cells) ? change.cells.join(' | ') : '')
    const newVal = change.new ?? ''
    return (
      <div className={`cq-struct-card ${changeTone(type)}`} key={change.id || index}>
        <div className="cq-struct-head">
          <Tag>{changeLabel(type)}</Tag>
          <span>表格 {change.table} · 第 {change.row} 行{change.col ? ` · 第 ${change.col} 列` : ''}</span>
          <StructuredChangeActions changeId={change.id} actions={actions} />
        </div>
        {type === 'table_cell_changed' ? (
          <div className="cq-struct-values">
            <span className="old">{String(oldVal)}</span>
            <span className="arrow">→</span>
            <span className="new">{String(newVal)}</span>
          </div>
        ) : (
          <div className="cq-struct-values"><span className="new">{String(newVal || oldVal)}</span></div>
        )}
      </div>
    )
  }
  const oldText = change.old ?? ''
  const newText = change.new ?? ''
  return (
    <div className={`cq-struct-card ${changeTone(type)}`} key={change.id || index}>
      <div className="cq-struct-head">
        <Tag>{changeLabel(type)}</Tag>
        {change.kind === 'heading' && <Tag color="blue">标题</Tag>}
        {change.new_index ? <span>段落 #{change.new_index}</span> : change.old_index ? <span>段落 #{change.old_index}</span> : null}
        <StructuredChangeActions changeId={change.id} actions={actions} />
      </div>
      {type === 'table_added' || type === 'table_removed' ? (
        <div className="cq-struct-values"><span>{String(change.rows ?? 0)} 行</span></div>
      ) : (
        <div className="cq-struct-values stacked">
          {oldText && <span className="old">{String(oldText)}</span>}
          {oldText && newText && <span className="arrow">→</span>}
          {newText && <span className="new">{String(newText)}</span>}
        </div>
      )}
    </div>
  )
}

function renderXlsxChange(change: StructuredDiffChange, index: number) {
  const type = String(change.type || '')
  if (type === 'sheet_added' || type === 'sheet_removed') {
    return (
      <div className={`cq-struct-card ${changeTone(type)}`} key={index}>
        <div className="cq-struct-head">
          <Tag>{changeLabel(type)}</Tag>
          <span>{String(change.sheet || '')} · {String(change.cells ?? 0)} 个单元格</span>
        </div>
      </div>
    )
  }
  return (
    <tr key={index} className={changeTone(type)}>
      <td>{String(change.sheet || '')}</td>
      <td>{String(change.cell || '')}</td>
      <td className="old">{change.old !== undefined ? String(change.old) : '—'}</td>
      <td className="new">{change.new !== undefined ? String(change.new) : '—'}</td>
    </tr>
  )
}

function renderPptxPdfChange(change: StructuredDiffChange, index: number) {
  const type = String(change.type || '')
  const oldTitle = change.old_title ?? ''
  const newTitle = change.new_title ?? ''
  const oldText = change.old_text ?? change.old ?? ''
  const newText = change.new_text ?? change.new ?? ''
  const locator = change.slide ? `幻灯片 #${change.slide}` : change.page ? `第 ${change.page} 页` : ''
  return (
    <div className={`cq-struct-card ${changeTone(type)}`} key={index}>
      <div className="cq-struct-head">
        <Tag>{changeLabel(type)}</Tag>
        <span>{locator}</span>
      </div>
      {(oldTitle || newTitle) && (
        <div className="cq-struct-values">
          {oldTitle && <span className="old">{String(oldTitle)}</span>}
          {oldTitle && newTitle && <span className="arrow">→</span>}
          {newTitle && <span className="new">{String(newTitle)}</span>}
        </div>
      )}
      <div className="cq-struct-values stacked">
        {oldText && <span className="old">{String(oldText)}</span>}
        {oldText && newText && <span className="arrow">→</span>}
        {newText && <span className="new">{String(newText)}</span>}
      </div>
    </div>
  )
}

function StructuredView({
  structured, actions,
}: {
  structured: StructuredDiff
  actions?: DiffReviewActions
}) {
  if (structured.fallback) return null
  const changes = structured.changes || []
  return (
    <div className="cq-struct-diff">
      <div className="cq-struct-summary">
        <Tag color="blue">{formatLabel(structured.format)} 结构化差异</Tag>
        <span>{structured.summary}</span>
        {structured.truncated && <Tag>仅展示前部分变更</Tag>}
      </div>
      {changes.length === 0 ? (
        <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="没有可读的结构化差异" />
      ) : structured.format === 'xlsx' ? (
        <div className="cq-struct-table-wrap">
          <table className="cq-struct-table">
            <thead>
              <tr><th>工作表</th><th>单元格</th><th>旧值</th><th>新值</th></tr>
            </thead>
            <tbody>{changes.map(renderXlsxChange)}</tbody>
          </table>
        </div>
      ) : (
        <div className="cq-struct-list">
          {changes.map((change, index) => (
            structured.format === 'docx'
              ? renderDocxChange(change, index, actions)
              : renderPptxPdfChange(change, index)
          ))}
        </div>
      )}
    </div>
  )
}

export default function DiffView({ diff, actions }: DiffViewProps) {
  if (!diff) {
    return <div className="cq-version-empty">选择左侧文件查看变更</div>
  }
  const structured = diff.structured
  if (structured && !structured.fallback) {
    return <StructuredView structured={structured} actions={actions} />
  }
  if (diff.binary) {
    return (
      <Alert
        type="info"
        showIcon
        message={diff.message || '二进制文件已变更'}
        description={
          structured?.fallback
            ? `${structured.summary || '结构化解析失败'}；该文件按二进制处理，接受后将替换为待审查版本内容。`
            : '该文件为二进制格式，暂不展示行级差异；接受后将替换为待审查版本内容。'
        }
      />
    )
  }
  if (diff.hunks?.length) {
    return (
      <div className="cq-diff-hunks">
        {diff.hunks.map((hunk, hunkIndex) => {
          const hunkId = hunk.id || `h${hunkIndex}`
          return (
            <div className="cq-diff-hunk" key={hunkId}>
              <div className="cq-diff-hunk-head">
                <span className="cq-diff-hunk-range">
                  {hunkId} · -{hunk.old_start},{hunk.old_lines} +{hunk.new_start},{hunk.new_lines}
                </span>
                {actions && (
                  <span className="cq-diff-hunk-actions">
                    <button
                      type="button"
                      className="cq-diff-act keep"
                      disabled={actions.disabled}
                      title="保留此块（应用到正式文件）"
                      onClick={() => actions.onHunkAction?.(hunkId, 'keep')}
                    >
                      保留此块
                    </button>
                    <button
                      type="button"
                      className="cq-diff-act reject"
                      disabled={actions.disabled}
                      title="拒绝此块（保持原内容）"
                      onClick={() => actions.onHunkAction?.(hunkId, 'reject')}
                    >
                      拒绝此块
                    </button>
                  </span>
                )}
              </div>
              {hunk.lines.map((line, lineIndex) => {
                const changeLine = line.type === 'add' || line.type === 'del'
                return (
                  <div
                    className={`cq-diff-line ${line.type}${actions ? ' with-actions' : ''}`}
                    key={line.id || lineIndex}
                  >
                    <span className="cq-diff-no">{line.old_line ?? ''}</span>
                    <span className="cq-diff-no">{line.new_line ?? ''}</span>
                    <span className="cq-diff-sign">
                      {line.type === 'add' ? '+' : line.type === 'del' ? '-' : ' '}
                    </span>
                    <span className="cq-diff-text">{line.text}</span>
                    {actions && (
                      <span className="cq-diff-line-actions">
                        {changeLine && line.id ? (
                          <>
                            <button
                              type="button"
                              className="cq-diff-act keep"
                              disabled={actions.disabled}
                              title="保留此行（应用到正式文件）"
                              onClick={() => actions.onLineAction?.(String(line.id), 'keep')}
                            >
                              保留
                            </button>
                            <button
                              type="button"
                              className="cq-diff-act reject"
                              disabled={actions.disabled}
                              title="拒绝此行（保持原内容）"
                              onClick={() => actions.onLineAction?.(String(line.id), 'reject')}
                            >
                              拒绝
                            </button>
                          </>
                        ) : null}
                      </span>
                    )}
                  </div>
                )
              })}
            </div>
          )
        })}
      </div>
    )
  }
  return <div className="cq-version-empty">{diff.message || '该变更没有文本差异内容。'}</div>
}
