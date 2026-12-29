import { Card, Tag } from 'antd'
import ModuleUnavailableNotice from '../components/common/ModuleUnavailableNotice'
import type { RouteMeta } from '../router/routes'

type Props = {
  route: RouteMeta
}

/**
 * O1–O6 模块页面骨架：后端接口未就绪时如实展示未开通说明与规划范围，
 * 不展示 mock 数据、不伪造成功态；接入后端后在此实现真实列表/表单/操作。
 */
export default function ModuleSkeletonPage({ route }: Props) {
  const module = route.module
  const permissions = route.permission ?? []

  return (
    <div className="cq-ops-page">
      <ModuleUnavailableNotice
        title={`「${route.title}」暂未开通（规划阶段 ${route.phase}）`}
        description={module?.summary ?? '该页面为运营端重建后的页面骨架，待后端对应接口落地后接入。'}
        apiDeps={module?.apiDeps}
        migrationDeps={module?.migrationDeps}
        notes={['界面仅展示页面结构与规划范围，不展示 mock 数据、不伪造成功态。']}
      />

      {module && (
        <Card title="页面规划范围">
          <ul className="cq-ops-dep-list">
            {module.features.map((feature) => (
              <li key={feature}>{feature}</li>
            ))}
          </ul>
        </Card>
      )}

      <Card title="路由与权限">
        <div className="cq-ops-stack">
          <div className="cq-ops-row">
            <Tag color="blue">规划阶段：{route.phase}</Tag>
            <Tag>{`入口：#${route.path}`}</Tag>
            <Tag color="default">状态：规划未实现 / 暂未开通</Tag>
          </div>
          <div className="cq-ops-row">
            <span className="cq-ops-page-desc">访问权限：</span>
            {permissions.length > 0 ? (
              permissions.map((code) => <Tag key={code}>{code}</Tag>)
            ) : (
              <Tag>已登录运营账号</Tag>
            )}
          </div>
        </div>
      </Card>
    </div>
  )
}
