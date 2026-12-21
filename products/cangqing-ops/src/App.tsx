const OPS_FACTS = [
  { label: '定位', value: '平台运营后台（跨租户），与租户控制台分离' },
  { label: '身份', value: '独立运营入口/会话（待实现），不共享租户 Cookie' },
  { label: '接口', value: '复用 products/cangqing/service（/api/ops/*、/api/billing/ops/*）' },
]

export default function App() {
  return (
    <main className="cq-ops-shell">
      <section className="cq-ops-card">
        <span className="cq-ops-badge">工程骨架</span>
        <h1 className="cq-ops-title">苍擎 AI · 平台运营后台</h1>
        <p className="cq-ops-desc">
          平台运营后台工程已建立占位，页面与接口设计待规划确认后实现。
        </p>
        <dl className="cq-ops-meta">
          {OPS_FACTS.map((item) => (
            <div className="cq-ops-meta-row" key={item.label}>
              <dt>{item.label}</dt>
              <dd>{item.value}</dd>
            </div>
          ))}
        </dl>
      </section>
    </main>
  )
}
