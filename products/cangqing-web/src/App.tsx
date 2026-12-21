const PLATFORM_FACTS = [
  { label: '后端服务', value: 'products/cangqing/service（/api/*）' },
  { label: 'AI Core', value: 'packages/core（共享冻结层）' },
  { label: '共享组件', value: '@cangqing/ui-core' },
]

export default function App() {
  return (
    <main className="cq-web-shell">
      <section className="cq-web-card">
        <span className="cq-web-badge">工程骨架</span>
        <h1 className="cq-web-title">苍擎 AI · 智能体对话</h1>
        <p className="cq-web-desc">
          消费端网页版工程已拆分就绪，界面与交互待设计规划确认后实现。
        </p>
        <dl className="cq-web-meta">
          {PLATFORM_FACTS.map((item) => (
            <div className="cq-web-meta-row" key={item.label}>
              <dt>{item.label}</dt>
              <dd>{item.value}</dd>
            </div>
          ))}
        </dl>
      </section>
    </main>
  )
}
