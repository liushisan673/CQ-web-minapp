import { Alert } from 'antd'

type Props = {
  title?: string
  description?: string
  apiDeps?: string[]
  migrationDeps?: string[]
  notes?: string[]
}

/** 模块未开通态：如实说明依赖接口/后端包，不展示 mock 数据或假成功态。 */
export default function ModuleUnavailableNotice({
  title = '该模块暂未开通（运营后端接口未就绪）',
  description,
  apiDeps = [],
  migrationDeps = [],
  notes = [],
}: Props) {
  const hasDetails = Boolean(description) || apiDeps.length > 0 || migrationDeps.length > 0 || notes.length > 0
  return (
    <Alert
      type="warning"
      showIcon
      title={title}
      description={
        hasDetails ? (
          <div className="cq-ops-stack">
            {description && <span>{description}</span>}
            {apiDeps.length > 0 && (
              <div>
                <span>依赖接口（规划）：</span>
                <ul className="cq-ops-dep-list">
                  {apiDeps.map((dep) => (
                    <li key={dep}>
                      <span className="cq-ops-code">{dep}</span>
                    </li>
                  ))}
                </ul>
              </div>
            )}
            {migrationDeps.length > 0 && (
              <div>
                <span>依赖后端/迁移（规划）：</span>
                <ul className="cq-ops-dep-list">
                  {migrationDeps.map((dep) => (
                    <li key={dep}>{dep}</li>
                  ))}
                </ul>
              </div>
            )}
            {notes.length > 0 && (
              <ul className="cq-ops-dep-list">
                {notes.map((note) => (
                  <li key={note}>{note}</li>
                ))}
              </ul>
            )}
          </div>
        ) : undefined
      }
    />
  )
}
