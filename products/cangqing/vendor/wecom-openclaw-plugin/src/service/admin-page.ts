/** 管理控制台页面（单文件 HTML，无外部依赖）。
 *
 * 通过 /setup 访问：首次使用粘贴启动日志中的一次性 setup 码兑换管理令牌，
 * 或直接粘贴具备 admin.manage 的 Bearer 令牌；令牌保存在浏览器本地，之后免登录。
 * 页面内含系统概览、会话记录、消息发送、能力矩阵、治理中心、事件订阅、
 * 审计日志、MCP 调试与系统配置九个板块，全部数据来自服务真实 REST 接口。
 *
 * 可编辑源文件为 docs/管理后台.html，修改后需重新生成本文件并保持两边同步。
 */
export function renderAdminPage(): string {
  return `<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>栈上月明企微AI智能集成系统 · 管理控制台</title>
<style>
  :root{
    --side:#1c2733; --side2:#243342; --side-line:#2e3d4d;
    --brand:#2f6fed; --brand-weak:#eaf1ff;
    --ok:#16a34a; --ok-soft:#e7f7ec; --warn:#b45309; --warn-soft:#fff4e5;
    --bad:#dc2626; --bad-soft:#fdecec;
    --ink:#1f2937; --muted:#6b7280; --line:#e5e9f0; --bg:#f4f6f9; --panel:#fff;
    --mono:ui-monospace,Consolas,"Courier New",monospace;
  }
  *{box-sizing:border-box}
  [hidden]{display:none!important}
  html,body{height:100%}
  body{margin:0;font-family:-apple-system,"Segoe UI","Microsoft YaHei",sans-serif;background:var(--bg);color:var(--ink);font-size:14px}
  button{cursor:pointer;font-family:inherit}
  code{font-family:var(--mono);font-size:12px;background:#eef2f7;padding:1px 5px;border-radius:4px;word-break:break-all}

  /* ---------- 锁屏 ---------- */
  .lock-wrap{min-height:100vh;display:grid;place-items:center;background:linear-gradient(160deg,#1c2733 0%,#24384f 60%,#1c2733 100%)}
  .lock-card{width:420px;background:#fff;border-radius:14px;padding:34px 36px;box-shadow:0 20px 60px rgba(8,15,26,.45)}
  .lock-logo{display:flex;align-items:center;gap:12px;margin-bottom:6px}
  .lock-logo .mark{width:42px;height:42px;border-radius:10px;background:linear-gradient(135deg,#2f6fed,#22b8cf);display:grid;place-items:center;color:#fff;font-weight:800;font-size:18px}
  .lock-logo b{font-size:17px}
  .lock-sub{color:var(--muted);font-size:12.5px;margin:0 0 20px}
  .lock-card label{display:block;font-size:12.5px;color:var(--muted);margin:14px 0 6px}
  .lock-card input{width:100%;border:1px solid var(--line);border-radius:8px;padding:10px 12px;font-size:14px;outline:none}
  .lock-card input:focus{border-color:var(--brand)}
  .lock-btn{width:100%;margin-top:20px;background:var(--brand);color:#fff;border:none;border-radius:8px;padding:11px;font-size:14.5px}
  .lock-btn:hover{filter:brightness(1.05)}
  .lock-sec{display:flex;align-items:center;gap:10px;color:#cbd5e1;font-size:11px;margin:18px 0 4px}
  .lock-sec::before,.lock-sec::after{content:"";flex:1;height:1px;background:var(--side-line)}
  .lock-msg{margin-top:12px;font-size:12.5px;min-height:18px}
  .lock-msg.err{color:var(--bad)} .lock-msg.ok{color:var(--ok)}
  .lock-tip{margin-top:16px;background:#f6f8fb;border-radius:8px;padding:10px 12px;font-size:12px;color:var(--muted);line-height:1.8}

  /* ---------- 框架 ---------- */
  .app{display:flex;height:100vh;overflow:hidden}
  aside{width:208px;flex:0 0 208px;background:var(--side);color:#c8d3de;display:flex;flex-direction:column}
  .brand{display:flex;align-items:center;gap:10px;padding:18px 16px 14px;border-bottom:1px solid var(--side-line)}
  .brand .mark{width:36px;height:36px;border-radius:9px;background:linear-gradient(135deg,#2f6fed,#22b8cf);display:grid;place-items:center;color:#fff;font-weight:800;font-size:15px;flex:0 0 36px}
  .brand b{color:#fff;font-size:14.5px;display:block;line-height:1.3}
  .brand span{font-size:11px;color:#7d8fa3}
  nav{flex:1;padding:10px 10px;overflow-y:auto}
  nav button{display:flex;align-items:center;gap:10px;width:100%;text-align:left;background:none;border:none;color:#b9c6d3;padding:10px 12px;border-radius:8px;font-size:13.5px;margin-bottom:2px}
  nav button:hover{background:var(--side2);color:#fff}
  nav button.active{background:var(--brand);color:#fff;font-weight:600}
  nav button svg{width:16px;height:16px;flex:0 0 16px}
  .side-foot{padding:12px 16px;border-top:1px solid var(--side-line);font-size:11px;color:#7d8fa3}
  .side-foot button{background:none;border:1px solid var(--side-line);color:#b9c6d3;border-radius:6px;padding:6px 10px;font-size:12px;width:100%;margin-top:8px}
  .side-foot button:hover{color:#fff;border-color:#4a5c6e}

  main{flex:1;display:flex;flex-direction:column;min-width:0}
  .topbar{height:56px;flex:0 0 56px;background:var(--panel);border-bottom:1px solid var(--line);display:flex;align-items:center;gap:12px;padding:0 20px}
  .topbar h1{font-size:16px;margin:0;font-weight:600}
  .pill{font-size:11.5px;padding:2px 10px;border-radius:999px;background:#eef2f7;color:var(--muted);white-space:nowrap}
  .pill.ok{background:var(--ok-soft);color:var(--ok)}
  .pill.warn{background:var(--warn-soft);color:var(--warn)}
  .pill.bad{background:var(--bad-soft);color:var(--bad)}
  .pill.info{background:var(--brand-weak);color:var(--brand)}
  .grow{flex:1}
  .caller{font-size:12px;color:var(--muted)}
  .content{flex:1;overflow-y:auto;padding:20px 22px}

  /* ---------- 组件 ---------- */
  .card{background:var(--panel);border:1px solid var(--line);border-radius:12px;padding:18px 20px;margin-bottom:16px}
  .card h2{font-size:15px;margin:0 0 4px}
  .card .desc{color:var(--muted);font-size:12.5px;margin:0 0 14px;line-height:1.7}
  .stat-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(140px,1fr));gap:12px}
  .stat{background:#f8fafc;border:1px solid var(--line);border-radius:10px;padding:14px 16px}
  .stat .n{font-size:24px;font-weight:700;color:var(--brand);line-height:1.2}
  .stat .n.zero{color:#334155}
  .stat .l{font-size:12px;color:var(--muted);margin-top:3px}
  table{width:100%;border-collapse:collapse;font-size:13px}
  th,td{text-align:left;padding:8px 10px;border-bottom:1px solid var(--line);vertical-align:top}
  th{color:var(--muted);font-weight:600;font-size:12px;background:#fafbfd;white-space:nowrap}
  td.wrap{word-break:break-all}
  .btn{border:1px solid var(--line);background:#fff;border-radius:7px;padding:7px 14px;font-size:13px;color:var(--ink)}
  .btn:hover{border-color:var(--brand);color:var(--brand)}
  .btn.primary{background:var(--brand);border-color:var(--brand);color:#fff}
  .btn.primary:hover{filter:brightness(1.06);color:#fff}
  .btn.danger{color:var(--bad);border-color:#f3c1c1}
  .btn.sm{padding:4px 10px;font-size:12px}
  .btn:disabled{opacity:.5;cursor:default}
  .frm{display:grid;grid-template-columns:repeat(auto-fill,minmax(240px,1fr));gap:12px 16px;margin:10px 0}
  .frm .f{display:flex;flex-direction:column;gap:5px}
  .frm .f.full{grid-column:1/-1}
  .frm label{font-size:12px;color:var(--muted)}
  .frm input,.frm select,.frm textarea{border:1px solid var(--line);border-radius:7px;padding:8px 10px;font-size:13px;outline:none;font-family:inherit;width:100%}
  .frm textarea{font-family:var(--mono);font-size:12px;resize:vertical}
  .frm input:focus,.frm select:focus,.frm textarea:focus{border-color:var(--brand)}
  .banner{border-radius:8px;padding:9px 14px;font-size:13px;margin-bottom:10px}
  .banner.ok{background:var(--ok-soft);color:#166534}
  .banner.warn{background:var(--warn-soft);color:#92400e}
  .banner.bad{background:var(--bad-soft);color:#991b1b}
  .banner.info{background:var(--brand-weak);color:#1e40af}
  .chips{display:flex;flex-wrap:wrap;gap:8px}
  .chip{border:1px solid var(--line);border-radius:8px;padding:6px 12px;font-size:12.5px;color:var(--muted);background:#f8fafc}
  .chip.ok{color:var(--ok);border-color:#b7e4c3;background:var(--ok-soft)}
  .chip.off{color:var(--warn);border-color:#ecd9b0;background:var(--warn-soft)}
  pre.json{background:#0f172a;color:#e2e8f0;padding:12px;border-radius:8px;overflow:auto;font-family:var(--mono);font-size:12px;line-height:1.6;max-height:340px;white-space:pre-wrap;word-break:break-all}
  pre.json .jk{color:#7dd3fc} pre.json .js{color:#fca5a5} pre.json .jn{color:#fbbf24} pre.json .jb{color:#c4b5fd}
  .tabs{display:flex;gap:6px;border-bottom:1px solid var(--line);margin-bottom:14px}
  .tabs button{background:none;border:none;padding:8px 14px;font-size:13.5px;color:var(--muted);border-bottom:2px solid transparent;margin-bottom:-1px}
  .tabs button.active{color:var(--brand);border-bottom-color:var(--brand);font-weight:600}
  .hint{color:var(--muted);font-size:12.5px;line-height:1.8}
  .toolbar{display:flex;gap:10px;align-items:center;flex-wrap:wrap;margin-bottom:12px}
  .toolbar input,.toolbar select{border:1px solid var(--line);border-radius:7px;padding:7px 10px;font-size:13px}
  .empty{color:var(--muted);font-size:13px;padding:18px;text-align:center}
  details.audit summary{cursor:pointer;display:flex;gap:10px;align-items:center;font-size:12.5px;padding:7px 0;flex-wrap:wrap}
  details.audit pre{margin:6px 0 2px}
  .meta-line{font-size:12px;color:var(--muted);margin-top:4px}
  .meta-line.db{color:var(--ok)}
  ul.steps{margin:6px 0 0;padding-left:18px;color:var(--muted);font-size:13px;line-height:1.9}
  .log{white-space:pre-wrap;font-family:var(--mono);font-size:12px;color:var(--muted);background:#f8fafc;border:1px solid var(--line);border-radius:8px;padding:10px 12px;max-height:180px;overflow:auto;min-height:38px}
  details.cfg-adv{margin-top:4px}
  details.cfg-adv>summary{cursor:pointer;font-size:12.5px;color:var(--muted);user-select:none;padding:4px 0}
  details.cfg-adv>summary:hover{color:var(--ink)}
  .caller-row{border:1px solid var(--line);border-radius:10px;padding:10px 12px;margin-bottom:10px;background:#fbfcfe}
  .caller-head{display:flex;align-items:center;gap:10px;margin-bottom:6px}
  .caller-head input.caller-id{width:220px;border:1px solid var(--line);border-radius:7px;padding:8px 10px;font-size:13px;outline:none;font-family:inherit}
  .caller-head input.caller-id:focus{border-color:var(--brand)}
  .scope-item input[type="checkbox"]{width:auto;accent-color:var(--brand)}
  .caller-head .grow{flex:1}
  .scope-groups{display:flex;flex-wrap:wrap;gap:6px 20px;padding:6px 0}
  .scope-group{min-width:150px}
  .scope-group-name{font-size:12px;color:var(--muted);margin-bottom:2px}
  .scope-item{display:flex;align-items:center;gap:5px;font-size:12.5px;color:var(--ink);line-height:1.8;font-weight:normal}
  .caller-empty{color:var(--muted);font-size:12.5px;padding:8px 0}
  .toast-box{position:fixed;top:16px;right:16px;z-index:99;display:flex;flex-direction:column;gap:8px}
  .toast{background:#111827;color:#f9fafb;border-radius:8px;padding:10px 16px;font-size:13px;box-shadow:0 8px 24px rgba(0,0,0,.25);max-width:420px}
  .toast.ok{background:#14532d}.toast.err{background:#7f1d1d}.toast.warn{background:#78350f}
  .tl{display:flex;flex-direction:column;gap:10px}
  .tl .msg{max-width:76%;border-radius:10px;padding:9px 13px;font-size:13px;line-height:1.6}
  .tl .msg.in{align-self:flex-start;background:#fff;border:1px solid var(--line)}
  .tl .msg .t{font-size:11px;color:var(--muted);margin-bottom:3px}
  .pager{display:flex;gap:8px;align-items:center;font-size:12.5px;color:var(--muted);margin-top:10px}
</style>
</head>
<body>

<!-- ================= 锁屏 ================= -->
<div class="lock-wrap" id="lock">
  <div class="lock-card">
    <div class="lock-logo"><div class="mark">企</div><div><b>栈上月明企微AI智能集成系统</b><br><span style="font-size:12px;color:#6b7280">管理控制台</span></div></div>
    <p class="lock-sub">首次使用输入启动日志中的一次性 setup 码；已有管理令牌可直接粘贴，无需重复登录。</p>
    <label>一次性 setup 码（服务首次启动时打印一次，30 分钟有效）</label>
    <input id="lockCode" placeholder="粘贴 setup_code" autocomplete="off">
    <button class="lock-btn" id="btnExchange">兑换并进入系统</button>
    <div class="lock-sec">或者</div>
    <label>管理令牌（具备 admin.manage 权限的 Bearer Token）</label>
    <input id="lockToken" placeholder="粘贴 Bearer 令牌" autocomplete="off">
    <button class="lock-btn" id="btnUseToken" style="background:#334155">使用该令牌进入</button>
    <div class="lock-msg" id="lockMsg"></div>
    <div class="lock-tip">
      令牌签发：在服务目录执行 <code>npm run service:token -- 调用方ID 86400</code><br>
      登录状态保存在本浏览器，令牌过期后需重新输入。
    </div>
  </div>
</div>

<!-- ================= 主框架 ================= -->
<div class="app" id="app" hidden>
  <aside>
    <div class="brand">
      <div class="mark">企</div>
      <div><b>企微AI智能集成系统</b><span>管理控制台</span></div>
    </div>
    <nav id="nav">
      <button data-page="dash" class="active"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><rect x="3" y="3" width="7" height="9" rx="1.5"/><rect x="14" y="3" width="7" height="5" rx="1.5"/><rect x="14" y="12" width="7" height="9" rx="1.5"/><rect x="3" y="16" width="7" height="5" rx="1.5"/></svg>系统概览</button>
      <button data-page="convs"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M21 12a8 8 0 0 1-8 8H5l-2 2V12a8 8 0 0 1 8-8h2a8 8 0 0 1 8 8z"/></svg>会话记录</button>
      <button data-page="send"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M22 2 11 13"/><path d="M22 2 15 22l-4-9-9-4z"/></svg>消息发送</button>
      <button data-page="caps"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.7 1.7 0 0 0 .34 1.87l.06.06a2 2 0 1 1-2.83 2.83l-.06-.06a1.7 1.7 0 0 0-1.87-.34 1.7 1.7 0 0 0-1 1.55V21a2 2 0 1 1-4 0v-.09a1.7 1.7 0 0 0-1-1.55 1.7 1.7 0 0 0-1.87.34l-.06.06a2 2 0 1 1-2.83-2.83l.06-.06a1.7 1.7 0 0 0 .34-1.87 1.7 1.7 0 0 0-1.55-1H3a2 2 0 1 1 0-4h.09a1.7 1.7 0 0 0 1.55-1 1.7 1.7 0 0 0-.34-1.87l-.06-.06a2 2 0 1 1 2.83-2.83l.06.06a1.7 1.7 0 0 0 1.87.34h0a1.7 1.7 0 0 0 1-1.55V3a2 2 0 1 1 4 0v.09a1.7 1.7 0 0 0 1 1.55h0a1.7 1.7 0 0 0 1.87-.34l.06-.06a2 2 0 1 1 2.83 2.83l-.06.06a1.7 1.7 0 0 0-.34 1.87v0a1.7 1.7 0 0 0 1.55 1H21a2 2 0 1 1 0 4h-.09a1.7 1.7 0 0 0-1.55 1z"/></svg>能力矩阵</button>
      <button data-page="gov"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"/></svg>治理中心</button>
      <button data-page="subs"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M4 11a9 9 0 0 1 9 9"/><path d="M4 4a16 16 0 0 1 16 16"/><circle cx="5" cy="19" r="1"/></svg>事件订阅</button>
      <button data-page="audit"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><path d="M14 2v6h6"/><path d="M9 13h6M9 17h6"/></svg>审计日志</button>
      <button data-page="mcp"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><polyline points="16 18 22 12 16 6"/><polyline points="8 6 2 12 8 18"/></svg>MCP 调试</button>
      <button data-page="setup"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.7 1.7 0 0 0 .34 1.87l.06.06a2 2 0 1 1-2.83 2.83l-.06-.06a1.7 1.7 0 0 0-1.87-.34 1.7 1.7 0 0 0-1 1.55V21a2 2 0 1 1-4 0v-.09a1.7 1.7 0 0 0-1-1.55 1.7 1.7 0 0 0-1.87.34l-.06.06a2 2 0 1 1-2.83-2.83l.06-.06a1.7 1.7 0 0 0 .34-1.87 1.7 1.7 0 0 0-1.55-1H3a2 2 0 1 1 0-4h.09a1.7 1.7 0 0 0 1.55-1 1.7 1.7 0 0 0-.34-1.87l-.06-.06a2 2 0 1 1 2.83-2.83l.06.06a1.7 1.7 0 0 0 1.87.34h0a1.7 1.7 0 0 0 1-1.55V3a2 2 0 1 1 4 0v.09a1.7 1.7 0 0 0 1 1.55h0a1.7 1.7 0 0 0 1.87-.34l.06-.06a2 2 0 1 1 2.83 2.83l-.06.06a1.7 1.7 0 0 0-.34 1.87v0a1.7 1.7 0 0 0 1.55 1H21a2 2 0 1 1 0 4h-.09a1.7 1.7 0 0 0-1.55 1z"/></svg>系统配置</button>
    </nav>
    <div class="side-foot">
      <div id="verText">服务版本 —</div>
      <button id="btnLogout">退出登录</button>
    </div>
  </aside>

  <main>
    <div class="topbar">
      <h1 id="pageTitle">系统概览</h1>
      <span class="pill" id="connPill">未连接</span>
      <div class="grow"></div>
      <span class="caller" id="callerInfo"></span>
      <button class="btn sm" id="btnRefreshAll">刷新</button>
    </div>
    <div class="content">

      <!-- ============ 系统概览 ============ -->
      <section data-page="dash">
        <div id="dashAlerts"></div>
        <div class="card">
          <h2>运行状态</h2>
          <p class="desc">队列、死信与确认操作的实时快照，每 5 秒自动刷新。数据来自 <code>GET /v1/status</code>。</p>
          <div class="stat-grid" id="dashStats"></div>
        </div>
        <div class="card">
          <h2>通道状态</h2>
          <p class="desc">各企微通道的配置与验签能力，绿色表示已就绪。明细见「系统配置」。</p>
          <div class="chips" id="dashChannels"></div>
          <div class="meta-line" id="dashCallback" style="margin-top:10px"></div>
        </div>
        <div class="card">
          <h2>当前调用方</h2>
          <p class="desc">本次登录令牌的身份与权限范围。</p>
          <div id="dashCaller"></div>
        </div>
      </section>

      <!-- ============ 会话记录 ============ -->
      <section data-page="convs" hidden>
        <div class="card">
          <h2>会话列表</h2>
          <p class="desc">来自真实回调的入站消息会话，数据来自 <code>GET /v1/events/recent</code>，每 5 秒刷新。</p>
          <div class="toolbar">
            <select id="convTypeFilter">
              <option value="">全部类型</option>
              <option value="dm">单聊</option>
              <option value="group">群聊</option>
              <option value="kf">微信客服</option>
            </select>
            <input id="convSearch" placeholder="搜索 userid / 文本" style="width:240px">
            <button class="btn sm" id="btnConvRefresh">刷新</button>
          </div>
          <table>
            <thead><tr><th style="width:34%">会话标识</th><th>类型</th><th>对象</th><th>消息数</th><th>最近活跃</th><th>最近消息</th><th>操作</th></tr></thead>
            <tbody id="convRows"></tbody>
          </table>
          <div class="pager"><span id="convPager"></span></div>
        </div>
        <div class="card" id="convDetail" hidden>
          <h2 id="convDetailTitle">会话详情</h2>
          <p class="desc" id="convDetailKey"></p>
          <div class="tl" id="convTimeline"></div>
        </div>
      </section>

      <!-- ============ 消息发送 ============ -->
      <section data-page="send" hidden>
        <div class="card">
          <h2>消息发送</h2>
          <p class="desc">直接调用能力服务的真实发送接口，员工端企业微信会收到消息。写操作支持幂等键，重复提交只执行一次。</p>
          <div class="tabs" id="sendTabs">
            <button data-tab="msg" class="active">发送消息</button>
            <button data-tab="card">模板卡片</button>
            <button data-tab="push">主动推送（L2）</button>
          </div>

          <div data-sendtab="msg">
            <div class="frm">
              <div class="f full"><label>conversation_key（优先；例如 wecom:企业ID:user:userid）</label><input id="msgConv" placeholder="wecom:ww...:user:zhangsan"></div>
              <div class="f"><label>或按成员发送 user_id</label><input id="msgUser" placeholder="zhangsan"></div>
              <div class="f"><label>或按群发送 chat_id</label><input id="msgChat" placeholder="wrt..."></div>
              <div class="f full"><label>文本内容</label><textarea id="msgText" rows="3" placeholder="要发送的文本，超过 2048 字节自动分片"></textarea></div>
              <div class="f"><label>幂等键（可选）</label><input id="msgIdem" placeholder="msg-001"></div>
            </div>
            <button class="btn primary" id="btnSendMsg">发送消息</button>
          </div>

          <div data-sendtab="card" hidden>
            <div class="frm">
              <div class="f full"><label>conversation_key</label><input id="cardConv" placeholder="wecom:ww...:user:zhangsan"></div>
              <div class="f full"><label>卡片 JSON（card_type 必填）</label><textarea id="cardJson" rows="8">{
  "card_type": "text_notice",
  "main_title": { "title": "任务提醒", "desc": "来自管理控制台" },
  "sub_title_text": "请及时处理",
  "source": { "icon_url": "", "desc": "企微集成系统", "desc_color": 1 }
}</textarea></div>
              <div class="f"><label>幂等键（可选）</label><input id="cardIdem" placeholder="card-001"></div>
            </div>
            <button class="btn primary" id="btnSendCard">发送卡片</button>
          </div>

          <div data-sendtab="push" hidden>
            <div class="banner warn">主动推送属于 L2 高风险操作：接口不会直接发送，而是创建待确认操作（15 分钟有效），需要在「治理中心」确认后才执行。</div>
            <div class="frm">
              <div class="f"><label>成员 userid（逗号分隔）</label><input id="pushUsers" placeholder="zhangsan,lisi"></div>
              <div class="f"><label>部门 id（逗号分隔）</label><input id="pushDepts" placeholder="1,2"></div>
              <div class="f"><label>标签 id（逗号分隔）</label><input id="pushTags" placeholder="10"></div>
              <div class="f"><label>群聊 chat_id（逗号分隔）</label><input id="pushChats" placeholder="wrt..."></div>
              <div class="f full"><label>文本内容</label><textarea id="pushText" rows="3"></textarea></div>
              <div class="f"><label>幂等键（必填）</label><input id="pushIdem" placeholder="push-001"></div>
            </div>
            <button class="btn primary" id="btnSendPush">创建推送（待确认）</button>
          </div>

          <pre class="json" id="sendResult" style="margin-top:14px" hidden></pre>
        </div>
      </section>

      <!-- ============ 能力矩阵 ============ -->
      <section data-page="caps" hidden>
        <div class="card">
          <h2>通道能力</h2>
          <p class="desc">来自 <code>GET /v1/capabilities</code>：available 表示服务端配置是否就绪，allowed 表示当前调用方是否具备对应 scope。</p>
          <table>
            <thead><tr><th>通道</th><th>配置就绪</th><th>已授权</th><th>scope</th><th>说明</th></tr></thead>
            <tbody id="capChannelRows"></tbody>
          </table>
        </div>
        <div class="card">
          <h2>能力清单</h2>
          <table>
            <thead><tr><th>能力</th><th>scope</th><th>配置就绪</th><th>已授权</th><th>说明</th></tr></thead>
            <tbody id="capItemRows"></tbody>
          </table>
          <div class="meta-line" id="capConfirm" style="margin-top:10px"></div>
        </div>
      </section>

      <!-- ============ 治理中心 ============ -->
      <section data-page="gov" hidden>
        <div class="card">
          <h2>待确认操作</h2>
          <p class="desc">L2 高风险操作（主动推送、批量写表格）的确认队列，确认后执行，超时自动失效。</p>
          <table>
            <thead><tr><th>action_id</th><th>动作</th><th>资源</th><th>状态</th><th>剩余</th><th>操作</th></tr></thead>
            <tbody id="actionRows"></tbody>
          </table>
        </div>
        <div class="card">
          <h2>身份绑定</h2>
          <p class="desc">企微 userid 与内部主体的绑定关系。未绑定员工的消息会被拒绝，不会自动建号。</p>
          <div class="frm">
            <div class="f"><label>企微 userid</label><input id="bindExt" placeholder="zhangsan"></div>
            <div class="f"><label>内部主体 ID</label><input id="bindSubj" placeholder="user-1001"></div>
          </div>
          <button class="btn primary sm" id="btnBindAdd">添加绑定</button>
          <table style="margin-top:12px">
            <thead><tr><th>企微 userid</th><th>内部主体</th><th>绑定时间</th><th>操作</th></tr></thead>
            <tbody id="bindRows"></tbody>
          </table>
        </div>
        <div class="card">
          <h2>资源白名单</h2>
          <p class="desc">配置后调用方只能访问名单内的表格或文档（按 docid）；未配置时沿用 scope 授权。</p>
          <div class="frm">
            <div class="f"><label>调用方 ID</label><input id="aclCaller" placeholder="ai-platform"></div>
            <div class="f"><label>能力（如 smartsheet.read）</label><input id="aclCap" placeholder="smartsheet.read"></div>
            <div class="f"><label>资源 docid</label><input id="aclRes" placeholder="docid"></div>
          </div>
          <button class="btn primary sm" id="btnAclAdd">添加白名单</button>
          <table style="margin-top:12px">
            <thead><tr><th>调用方</th><th>能力</th><th>资源</th><th>操作</th></tr></thead>
            <tbody id="aclRows"></tbody>
          </table>
        </div>
        <div class="card">
          <h2>投递死信</h2>
          <p class="desc">事件投递重试耗尽后保留的失败记录，可手工重放。</p>
          <table>
            <thead><tr><th>事件类型</th><th>状态</th><th>重试</th><th>最近错误</th><th>操作</th></tr></thead>
            <tbody id="deliveryRows"></tbody>
          </table>
        </div>
        <div class="card">
          <h2>出站重试队列</h2>
          <p class="desc">消息发送失败后的重试任务，成功后自动落库；耗尽后进入死信，可重放。</p>
          <table>
            <thead><tr><th>会话</th><th>状态</th><th>最近错误</th><th>操作</th></tr></thead>
            <tbody id="outboundRows"></tbody>
          </table>
        </div>
      </section>

      <!-- ============ 事件订阅 ============ -->
      <section data-page="subs" hidden>
        <div class="card">
          <h2>订阅列表</h2>
          <p class="desc">服务把入站消息按订阅关系推送给下游系统，请求带 HMAC-SHA256 签名，订阅方按 event_id 幂等。</p>
          <table>
            <thead><tr><th>订阅地址</th><th>事件类型</th><th>状态</th><th>操作</th></tr></thead>
            <tbody id="subRows"></tbody>
          </table>
        </div>
        <div class="card">
          <h2>创建订阅</h2>
          <div class="frm">
            <div class="f full"><label>订阅方地址（生产环境必须 HTTPS）</label><input id="subUrl" placeholder="https://your-system.example.com/wecom/events"></div>
            <div class="f full"><label>签名密钥（至少 16 位，用于 HMAC 签名，请妥善保存）</label><input id="subSecret" placeholder="at-least-16-chars"></div>
            <div class="f full"><label>事件类型（逗号分隔，留空表示全部）</label><input id="subTypes" placeholder="wecom.message.received,wecom.bot.message.received"></div>
          </div>
          <button class="btn primary sm" id="btnSubAdd">创建订阅</button>
        </div>
      </section>

      <!-- ============ 审计日志 ============ -->
      <section data-page="audit" hidden>
        <div class="card">
          <h2>审计查询</h2>
          <p class="desc">每次接口调用都会落审计：调用方、动作、资源、决策、结果与耗时。默认保留 180 天。密钥与完整正文不入审计。</p>
          <div class="frm">
            <div class="f"><label>request_id</label><input id="auditReq" placeholder="req_..."></div>
            <div class="f"><label>调用方</label><input id="auditCaller" placeholder="ai-platform"></div>
            <div class="f"><label>动作</label><input id="auditAction" placeholder="MESSAGE_SEND"></div>
            <div class="f"><label>决策</label>
              <select id="auditDecision"><option value="">全部</option><option>ALLOW</option><option>DENY</option></select>
            </div>
            <div class="f"><label>条数</label><input id="auditLimit" type="number" value="50" min="1" max="200"></div>
          </div>
          <button class="btn primary sm" id="btnAuditQuery">查询</button>
          <div style="margin-top:12px" id="auditList"></div>
        </div>
      </section>

      <!-- ============ MCP 调试 ============ -->
      <section data-page="mcp" hidden>
        <div class="card">
          <h2>MCP 会话</h2>
          <p class="desc">直接与 <code>POST /mcp</code> 交互，验证工具注册与权限过滤。工具列表按当前令牌 scope 过滤，无权限的工具不会出现。</p>
          <div class="toolbar">
            <button class="btn sm" id="btnMcpInit">初始化会话</button>
            <button class="btn sm" id="btnMcpList">刷新工具列表</button>
            <span class="hint" id="mcpStatus">尚未初始化</span>
          </div>
          <table>
            <thead><tr><th style="width:26%">工具</th><th>说明</th></tr></thead>
            <tbody id="mcpToolRows"></tbody>
          </table>
        </div>
        <div class="card">
          <h2>工具调用</h2>
          <div class="frm">
            <div class="f full"><label>工具名</label><input id="mcpTool" placeholder="从上方工具列表点击选择"></div>
            <div class="f full"><label>调用参数（JSON）</label><textarea id="mcpArgs" rows="7">{}</textarea></div>
          </div>
          <button class="btn primary sm" id="btnMcpCall">调用工具</button>
          <pre class="json" id="mcpResult" style="margin-top:12px" hidden></pre>
        </div>
      </section>

      <!-- ============ 系统配置 ============ -->
      <section data-page="setup" hidden>
        <div class="card">
          <h2>配置状态</h2>
          <p class="desc">配置保存在数据库并优先于 .env 生效，保存后热更新，无需重启进程。密钥字段只写不读。</p>
          <div class="toolbar">
            <span class="pill" id="cfgState">加载中</span>
            <span class="meta-line" id="cfgSummary" style="margin:0"></span>
          </div>
          <div class="chips" id="cfgChannels" style="margin-top:8px"></div>
          <ul class="steps" id="cfgSteps"></ul>
        </div>
        <div class="card">
          <h2>参数配置</h2>
          <div id="cfgGroups"></div>
          <div class="toolbar" style="margin-top:16px">
            <button class="btn primary" id="btnCfgSave">保存并热生效</button>
            <button class="btn" id="btnCfgTest">测试连接</button>
            <button class="btn danger" id="btnCfgReset">清空配置覆盖</button>
            <button class="btn danger" id="btnCfgRevoke">吊销引导凭据</button>
          </div>
          <div class="log" id="cfgLog">—</div>
        </div>
      </section>

    </div>
  </main>
</div>

<div class="toast-box" id="toasts"></div>

<script>
"use strict";
/* =========================================================================
   工具
   ========================================================================= */
var $ = function(id){ return document.getElementById(id); };
function esc(s){ return String(s === undefined || s === null ? "" : s).replace(/&/g,"&amp;").replace(/</g,"&lt;").replace(/>/g,"&gt;").replace(/"/g,"&quot;"); }
function fmtTime(v){
  if (!v) return "-";
  var d = typeof v === "number" ? new Date(v) : new Date(String(v));
  if (isNaN(d.getTime())) return String(v);
  function p(n){ return (n < 10 ? "0" : "") + n; }
  return d.getFullYear() + "-" + p(d.getMonth()+1) + "-" + p(d.getDate()) + " " + p(d.getHours()) + ":" + p(d.getMinutes()) + ":" + p(d.getSeconds());
}
function toast(text, kind){
  var el = document.createElement("div");
  el.className = "toast " + (kind || "");
  el.textContent = text;
  $("toasts").appendChild(el);
  setTimeout(function(){ el.remove(); }, 3200);
}
function jsonHtml(value){
  var raw = typeof value === "string" ? value : JSON.stringify(value, null, 2);
  var safe = String(raw).replace(/&/g,"&amp;").replace(/</g,"&lt;").replace(/>/g,"&gt;");
  return safe.replace(/("(\\\\u[a-zA-Z0-9]{4}|\\\\[^u]|[^\\\\"])*"(\\s*:)?|\\b(true|false|null)\\b|-?\\d+(?:\\.\\d+)?)/g, function(m){
    var cls = "jn";
    if (/^"/.test(m)) cls = /:\\s*$/.test(m) ? "jk" : "js";
    else if (/^(true|false|null)$/.test(m)) cls = "jb";
    return '<span class="' + cls + '">' + m + '</span>';
  });
}
function decodeJwt(token){
  var parts = String(token || "").split(".");
  if (parts.length !== 3) return null;
  try {
    var b64 = parts[1].replace(/-/g,"+").replace(/_/g,"/");
    var pad = "=".repeat((4 - b64.length % 4) % 4);
    var bin = atob(b64 + pad);
    var bytes = Uint8Array.from(bin, function(c){ return c.charCodeAt(0); });
    return JSON.parse(new TextDecoder().decode(bytes));
  } catch (e) { return null; }
}
function csv(v){
  return String(v || "").split(",").map(function(x){ return x.trim(); }).filter(Boolean);
}

/* =========================================================================
   状态
   ========================================================================= */
var LS_KEY = "wecom_admin_auth";
var state = {
  token: "",
  tokenExp: null,
  caller: "",
  scopes: [],
  page: "dash",
  status: null,
  caps: null,
  setup: null,
  events: [],
  convs: [],
  activeConv: "",
  actions: [],
  bindings: [],
  acls: [],
  subs: [],
  deliveries: [],
  outbound: [],
  audit: [],
  mcpSession: "",
  mcpTools: [],
  timer: null,
};

/* =========================================================================
   API
   ========================================================================= */
async function api(method, path, body, opts){
  opts = opts || {};
  var headers = { "Content-Type": "application/json" };
  if (state.token) headers["Authorization"] = "Bearer " + state.token;
  if (state.mcpSession && path === "/mcp") headers["Mcp-Session-Id"] = state.mcpSession;
  var res, text, data;
  try {
    res = await fetch(path, { method: method, headers: headers, body: body === undefined ? undefined : JSON.stringify(body) });
    text = await res.text();
    try { data = text ? JSON.parse(text) : {}; } catch (e) { data = { raw: text }; }
  } catch (err) {
    data = { code: "NETWORK_ERROR", message: String(err && err.message || err) };
    return { status: 0, data: data };
  }
  var sess = res.headers.get("mcp-session-id");
  if (sess) state.mcpSession = sess;
  if (res.status === 401 && !opts.keepAuth) {
    logout("登录状态已失效（401），请重新输入令牌。");
  }
  return { status: res.status, data: data };
}

/* =========================================================================
   登录 / 登出
   ========================================================================= */
function loadAuth(){
  try {
    var raw = localStorage.getItem(LS_KEY);
    if (!raw) return;
    var saved = JSON.parse(raw);
    if (saved && saved.token && (!saved.exp || saved.exp > Date.now() + 60000)) {
      state.token = saved.token;
      state.tokenExp = saved.exp || null;
    }
  } catch (e) {}
}
function saveAuth(){
  localStorage.setItem(LS_KEY, JSON.stringify({ token: state.token, exp: state.tokenExp }));
}
function logout(msg){
  state.token = ""; state.tokenExp = null; state.mcpSession = "";
  localStorage.removeItem(LS_KEY);
  if (state.timer) { clearInterval(state.timer); state.timer = null; }
  $("app").hidden = true;
  $("lock").hidden = false;
  $("lockMsg").textContent = msg || "";
  $("lockMsg").className = "lock-msg" + (msg ? " err" : "");
}
function claims(){
  var c = decodeJwt(state.token);
  return c || {};
}
async function enterApp(){
  var probe = await api("GET", "/v1/setup/status", undefined, { keepAuth: true });
  if (probe.status === 401) { return false; }
  if (probe.status === 403) {
    logout("该令牌没有 admin.manage 权限，无法进入管理控制台。");
    return false;
  }
  if (probe.status !== 200) {
    logout("服务不可用：HTTP " + probe.status);
    return false;
  }
  state.setup = probe.data;
  var c = claims();
  state.caller = c.iss || "admin";
  state.scopes = Array.isArray(c.scope) ? c.scope : [];
  state.tokenExp = c.exp ? c.exp * 1000 : state.tokenExp;
  saveAuth();
  $("lock").hidden = true;
  $("app").hidden = false;
  $("verText").textContent = "服务版本 " + ((state.caps && state.caps.service && state.caps.service.version) || "-");
  $("callerInfo").textContent = state.caller + " · " + (state.tokenExp ? "令牌至 " + fmtTime(state.tokenExp) : "令牌长期有效");
  $("connPill").textContent = "已连接";
  $("connPill").className = "pill ok";
  switchPage("dash");
  if (!state.timer) state.timer = setInterval(autoRefresh, 5000);
  return true;
}
async function boot(){
  loadAuth();
  var params = new URLSearchParams(location.search);
  var code = params.get("code");
  if (code) { $("lockCode").value = code; }
  if (state.token) {
    var okEnter = await enterApp();
    if (okEnter) return;
  }
  $("lock").hidden = false;
  if (code) { $("btnExchange").click(); }
}
$("btnExchange").addEventListener("click", async function(){
  var code = $("lockCode").value.trim();
  if (!code) { $("lockMsg").textContent = "请输入 setup 码。"; $("lockMsg").className = "lock-msg err"; return; }
  $("btnExchange").disabled = true;
  try {
    var res = await fetch("/v1/setup/exchange", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ code: code }) });
    var data = await res.json().catch(function(){ return {}; });
    if (res.status !== 200 || !data.token) {
      $("lockMsg").textContent = "兑换失败：" + (data.message || ("HTTP " + res.status)) + "。注意 setup 码只能使用一次。";
      $("lockMsg").className = "lock-msg err";
      return;
    }
    state.token = data.token;
    var c = decodeJwt(state.token);
    state.tokenExp = c && c.exp ? c.exp * 1000 : Date.now() + 30 * 60000;
    $("lockMsg").textContent = "兑换成功，正在进入系统…";
    $("lockMsg").className = "lock-msg ok";
    await enterApp();
  } finally {
    $("btnExchange").disabled = false;
  }
});
$("btnUseToken").addEventListener("click", async function(){
  var value = $("lockToken").value.trim();
  if (!value) { $("lockMsg").textContent = "请粘贴 Bearer 令牌。"; $("lockMsg").className = "lock-msg err"; return; }
  state.token = value;
  state.tokenExp = null;
  var okEnter = await enterApp();
  if (!okEnter && !$("lock").hidden) {
    $("lockMsg").textContent = "令牌无效或服务不可达，请检查后重试。";
    $("lockMsg").className = "lock-msg err";
  }
});
$("btnLogout").addEventListener("click", function(){ logout("已退出登录。"); });

/* =========================================================================
   页面切换
   ========================================================================= */
var PAGE_TITLES = { dash:"系统概览", convs:"会话记录", send:"消息发送", caps:"能力矩阵", gov:"治理中心", subs:"事件订阅", audit:"审计日志", mcp:"MCP 调试", setup:"系统配置" };
function switchPage(page){
  state.page = page;
  var btns = document.querySelectorAll("#nav button");
  for (var i = 0; i < btns.length; i++) btns[i].className = btns[i].dataset.page === page ? "active" : "";
  var secs = document.querySelectorAll("main section[data-page]");
  for (var j = 0; j < secs.length; j++) secs[j].hidden = secs[j].dataset.page !== page;
  $("pageTitle").textContent = PAGE_TITLES[page] || page;
  refreshPage(page);
}
document.querySelectorAll("#nav button").forEach(function(b){
  b.addEventListener("click", function(){ switchPage(b.dataset.page); });
});
$("btnRefreshAll").addEventListener("click", function(){ refreshPage(state.page); toast("已刷新","ok"); });

function autoRefresh(){
  if ($("app").hidden) return;
  refreshPage(state.page, true);
}
function refreshPage(page, silent){
  if (page === "dash") refreshDash(silent);
  else if (page === "convs") refreshConvs(silent);
  else if (page === "caps") refreshCaps(silent);
  else if (page === "gov") refreshGov(silent);
  else if (page === "subs") refreshSubs(silent);
  else if (page === "audit") refreshAudit(silent);
  else if (page === "setup") refreshSetup();
}
async function refreshSetup(){
  var r = await api("GET", "/v1/setup/status", undefined, { silent: true, keepAuth: true });
  if (r.status === 200) state.setup = r.data;
  if (state.setup) renderSetup();
}

/* =========================================================================
   系统概览
   ========================================================================= */
async function refreshDash(silent){
  var r = await api("GET", "/v1/status", undefined, { silent: true, keepAuth: true });
  if (r.status === 200) state.status = r.data;
  var rc = await api("GET", "/v1/capabilities", undefined, { silent: true, keepAuth: true });
  if (rc.status === 200) state.caps = rc.data;
  renderDash();
}
function statCard(n, l, warn){
  return '<div class="stat"><div class="n' + (n ? (warn ? '' : '') : ' zero') + '">' + esc(n) + '</div><div class="l">' + esc(l) + '</div></div>';
}
function renderDash(){
  var st = state.status;
  if (st) {
    var s = st.stats || {};
    var inbound = s.inbound || {}, delivery = s.delivery || {}, outbound = s.outbound || {};
    var pendingActions = state.actions.filter(function(a){ return a.status === "PENDING"; }).length;
    var p95 = (st.metrics && st.metrics.histograms && st.metrics.histograms["wecom_callback_duration_ms"]) ? st.metrics.histograms["wecom_callback_duration_ms"].p95 : 0;
    $("dashStats").innerHTML = [
      statCard(inbound.PENDING || 0, "入站队列待处理"),
      statCard(inbound.UNROUTED || 0, "入站待路由"),
      statCard(pendingActions, "待确认 L2 操作", true),
      statCard(delivery.DEAD || 0, "投递死信", true),
      statCard(outbound.DEAD || 0, "出站死信", true),
      statCard(s.subscriptions || 0, "活跃订阅"),
      statCard((p95 || 0) + "ms", "回调 P95 时延")
    ].join("");
    var alerts = st.alerts || [];
    $("dashAlerts").innerHTML = alerts.length
      ? alerts.map(function(a){ return '<div class="banner ' + (a.severity === "critical" ? "bad" : "warn") + '">' + esc(a.message) + '</div>'; }).join("")
      : '<div class="banner ok">无告警，队列与死信均在正常范围。</div>';
  } else {
    $("dashStats").innerHTML = '<div class="empty">状态加载失败或缺少 admin.manage 权限。</div>';
    $("dashAlerts").innerHTML = "";
  }
  var setup = state.setup;
  if (setup) {
    var ch = setup.channels || {};
    var chip = function(name, ok){ return '<span class="chip ' + (ok ? "ok" : "off") + '">' + name + (ok ? " 已就绪" : " 未就绪") + '</span>'; };
    $("dashChannels").innerHTML = [
      chip("自建应用", !!(ch.app && ch.app.configured)),
      chip("应用回调验签", !!(ch.app && ch.app.inbound)),
      chip("智能机器人", !!(ch.bot && ch.bot.configured)),
      chip("微信客服", !!(ch.kf && ch.kf.configured)),
      chip("机器人文档", !!(ch.robot && ch.robot.doc)),
      chip("机器人邮件", !!(ch.robot && ch.robot.mail)),
      chip("机器人日程", !!(ch.robot && ch.robot.schedule)),
      chip("机器人待办", !!(ch.robot && ch.robot.todo)),
      chip("机器人会议", !!(ch.robot && ch.robot.meeting)),
      chip("机器人通讯录", !!(ch.robot && ch.robot.contact))
    ].join("");
    var links = setup.links || {};
    $("dashCallback").innerHTML = "应用回调：" + esc(links.callback_url || links.callback_path || "-")
      + " · 客服回调：" + esc(links.kf_callback_path || "-")
      + " · 机器人回调：" + esc(links.bot_callback_path || "-");
  }
  var scopes = state.scopes.length ? state.scopes : ((state.caps && state.caps.caller && state.caps.caller.scopes) || []);
  $("dashCaller").innerHTML = '<div class="chips">' + scopes.map(function(s){ return '<span class="chip">' + esc(s) + '</span>'; }).join("") + '</div>'
    + '<div class="meta-line">调用方：' + esc(state.caller) + (state.tokenExp ? " · 令牌有效期至 " + fmtTime(state.tokenExp) : "") + '</div>';
}

/* =========================================================================
   会话记录
   ========================================================================= */
function parseConvKey(key){
  var parts = String(key || "").split(":");
  if (parts[0] !== "wecom") return { kind:"unknown", userId:"", chatId:"", kfId:"" };
  if (parts[2] === "user") return { kind:"dm", userId:parts.slice(3).join(":"), chatId:"", kfId:"" };
  if (parts[2] === "chat") return { kind:"group", userId:"", chatId:parts.slice(3).join(":"), kfId:"" };
  if (parts[2] === "kf") return { kind:"kf", userId:parts.slice(4).join(":"), chatId:"", kfId:parts[3] || "" };
  return { kind:"unknown", userId:"", chatId:"", kfId:"" };
}
var KIND_NAMES = { dm:"单聊", group:"群聊", kf:"微信客服", unknown:"未知" };
async function refreshConvs(silent){
  var r = await api("GET", "/v1/events/recent?limit=100", undefined, { silent: true, keepAuth: true });
  if (r.status === 200 && Array.isArray(r.data.items)) {
    state.events = r.data.items.slice().reverse();
    rebuildConvs();
    renderConvs();
    if (state.activeConv) renderConvDetail();
  } else if (!silent) {
    toast("事件读取失败：HTTP " + r.status, "err");
  }
}
function rebuildConvs(){
  var map = new Map();
  state.events.forEach(function(row){
    var j = row.event || {};
    var key = j.conversation_key;
    if (!key) return;
    var meta = parseConvKey(key);
    var c = map.get(key);
    if (!c) {
      c = { key: key, kind: meta.kind, who: meta.kind === "group" ? meta.chatId : (meta.kind === "kf" ? meta.kfId + " / " + meta.userId : meta.userId), count: 0, lastAt: 0, lastText: "" };
      map.set(key, c);
    }
    c.count++;
    var at = Date.parse(row.created_at) || 0;
    if (at > c.lastAt) c.lastAt = at;
    if (j.text) c.lastText = j.text; else if (j.msg_type) c.lastText = "[" + j.msg_type + "]";
  });
  state.convs = Array.from(map.values()).sort(function(a,b){ return b.lastAt - a.lastAt; });
}
function renderConvs(){
  var type = $("convTypeFilter").value;
  var q = $("convSearch").value.trim().toLowerCase();
  var rows = state.convs.filter(function(c){
    if (type && c.kind !== type) return false;
    if (q && c.key.toLowerCase().indexOf(q) < 0 && String(c.lastText).toLowerCase().indexOf(q) < 0) return false;
    return true;
  });
  var size = 20, page = 1;
  var total = rows.length;
  var shown = rows.slice(0, size * page);
  $("convRows").innerHTML = shown.length ? shown.map(function(c){
    return '<tr><td class="wrap">' + esc(c.key) + '</td><td>' + esc(KIND_NAMES[c.kind] || c.kind) + '</td><td class="wrap">' + esc(c.who || "-") + '</td>'
      + '<td>' + esc(c.count) + '</td><td>' + esc(fmtTime(c.lastAt)) + '</td><td class="wrap">' + esc(String(c.lastText || "-").slice(0, 60)) + '</td>'
      + '<td><button class="btn sm" data-act="view-conv" data-key="' + esc(c.key) + '">查看</button></td></tr>';
  }).join("") : '<tr><td colspan="7"><div class="empty">暂无会话。员工给应用发消息后，这里会出现记录。</div></td></tr>';
  $("convPager").textContent = "共 " + total + " 个会话";
}
$("convTypeFilter").addEventListener("change", renderConvs);
$("convSearch").addEventListener("input", renderConvs);
$("btnConvRefresh").addEventListener("click", function(){ refreshConvs(false); });
document.addEventListener("click", async function(el){
  var t = el.target.closest("[data-act]");
  if (!t) return;
  var act = t.dataset.act;
  try {
    if (act === "view-conv") {
      state.activeConv = t.dataset.key;
      $("convDetail").hidden = false;
      renderConvDetail();
      $("convDetail").scrollIntoView({ behavior: "smooth" });
    }
  } catch (err) { toast(String(err && err.message || err), "err"); }
});
function renderConvDetail(){
  var key = state.activeConv;
  $("convDetailTitle").textContent = "会话详情 · " + (KIND_NAMES[parseConvKey(key).kind] || "");
  $("convDetailKey").textContent = key;
  var rows = state.events.filter(function(row){ return row.event && row.event.conversation_key === key; });
  $("convTimeline").innerHTML = rows.length ? rows.map(function(row){
    var j = row.event || {};
    var body = j.text ? esc(j.text) : '<span class="hint">[' + esc(j.msg_type || "event") + ']' + (j.media && j.media.url ? ' <a href="' + esc(j.media.url) + '" target="_blank">查看媒体</a>' : "") + '</span>';
    return '<div class="msg in"><div class="t">' + esc(fmtTime(row.created_at)) + ' · ' + esc(j.msg_type || "event") + (j.subject_id ? " · " + esc(j.subject_id) : "") + '</div><div>' + body + '</div>'
      + '<details class="audit"><summary class="hint">原始事件</summary><pre class="json">' + jsonHtml(j) + '</pre></details></div>';
  }).join("") : '<div class="empty">该会话暂无缓存事件。</div>';
}

/* =========================================================================
   消息发送
   ========================================================================= */
document.querySelectorAll("#sendTabs button").forEach(function(b){
  b.addEventListener("click", function(){
    var btns = document.querySelectorAll("#sendTabs button");
    for (var i = 0; i < btns.length; i++) btns[i].className = btns[i].dataset.tab === b.dataset.tab ? "active" : "";
    var panes = document.querySelectorAll("[data-sendtab]");
    for (var j = 0; j < panes.length; j++) panes[j].hidden = panes[j].dataset.sendtab !== b.dataset.tab;
  });
});
function showSendResult(data){
  $("sendResult").hidden = false;
  $("sendResult").innerHTML = jsonHtml(data);
}
$("btnSendMsg").addEventListener("click", async function(){
  var payload = {};
  var conv = $("msgConv").value.trim(), user = $("msgUser").value.trim(), chat = $("msgChat").value.trim();
  if (conv) payload.conversation_key = conv;
  else if (user) payload.user_id = user;
  else if (chat) payload.chat_id = chat;
  payload.text = $("msgText").value;
  var idem = $("msgIdem").value.trim();
  if (idem) payload.idempotency_key = idem;
  var r = await api("POST", "/v1/messages", payload);
  showSendResult(r.status === 0 ? r.data : { http_status: r.status, response: r.data });
  toast(r.status === 200 ? "发送成功" : "发送失败：" + (r.data.message || r.status), r.status === 200 ? "ok" : "err");
});
$("btnSendCard").addEventListener("click", async function(){
  var card;
  try { card = JSON.parse($("cardJson").value); } catch (e) { toast("卡片 JSON 不合法：" + e.message, "err"); return; }
  var payload = { conversation_key: $("cardConv").value.trim(), template_card: card };
  var idem = $("cardIdem").value.trim();
  if (idem) payload.idempotency_key = idem;
  var r = await api("POST", "/v1/messages/card", payload);
  showSendResult(r.status === 0 ? r.data : { http_status: r.status, response: r.data });
  toast(r.status === 200 ? "卡片发送成功" : "发送失败：" + (r.data.message || r.status), r.status === 200 ? "ok" : "err");
});
$("btnSendPush").addEventListener("click", async function(){
  var payload = { text: $("pushText").value };
  var users = csv($("pushUsers").value), depts = csv($("pushDepts").value).map(Number), tags = csv($("pushTags").value).map(Number), chats = csv($("pushChats").value);
  if (users.length) payload.users = users;
  if (depts.length) payload.departments = depts;
  if (tags.length) payload.tags = tags;
  if (chats.length) payload.chat_ids = chats;
  payload.idempotency_key = $("pushIdem").value.trim() || ("push-" + Date.now());
  var r = await api("POST", "/v1/messages/push", payload);
  showSendResult(r.status === 0 ? r.data : { http_status: r.status, response: r.data });
  if (r.status === 409 && r.data.action_id) {
    toast("已创建待确认操作 " + r.data.action_id + "，请到治理中心确认", "warn");
  } else {
    toast(r.status === 200 ? "推送完成" : "推送失败：" + (r.data.message || r.status), r.status === 200 ? "ok" : "err");
  }
});

/* =========================================================================
   能力矩阵
   ========================================================================= */
async function refreshCaps(silent){
  var r = await api("GET", "/v1/capabilities", undefined, { silent: true, keepAuth: true });
  if (r.status === 200) { state.caps = r.data; renderCaps(); }
  else if (!silent) toast("能力读取失败：HTTP " + r.status, "err");
}
function yesno(v){
  return v ? '<span class="pill ok">是</span>' : '<span class="pill bad">否</span>';
}
function renderCaps(){
  var caps = state.caps;
  if (!caps) { $("capChannelRows").innerHTML = '<tr><td colspan="5"><div class="empty">加载失败。</div></td></tr>'; return; }
  var channelNames = Object.keys(caps.channels || {});
  $("capChannelRows").innerHTML = channelNames.map(function(name){
    var c = caps.channels[name];
    return '<tr><td><b>' + esc(name) + '</b></td><td>' + yesno(c.available) + '</td><td>' + yesno(c.allowed) + '</td><td>' + esc(c.scope || "-") + '</td><td class="wrap">' + esc(c.reason || "-") + '</td></tr>';
  }).join("");
  $("capItemRows").innerHTML = (caps.capabilities || []).map(function(c){
    return '<tr><td>' + esc(c.name) + '</td><td>' + esc(c.scope) + '</td><td>' + yesno(c.available) + '</td><td>' + yesno(c.allowed) + '</td><td class="wrap">' + esc(c.reason || "-") + '</td></tr>';
  }).join("");
  var cf = caps.confirmation;
  if (cf) $("capConfirm").textContent = "人工确认：确认人" + (cf.approvers_configured ? "已配置（" + cf.approver_count + " 人）" : "未配置") + "，待确认有效期 " + cf.ttl_seconds + " 秒。";
}

/* =========================================================================
   治理中心
   ========================================================================= */
async function refreshGov(silent){
  var results = await Promise.all([
    api("GET", "/v1/actions", undefined, { silent: true, keepAuth: true }),
    api("GET", "/v1/bindings", undefined, { silent: true, keepAuth: true }),
    api("GET", "/v1/resource-acls", undefined, { silent: true, keepAuth: true }),
    api("GET", "/v1/deliveries", undefined, { silent: true, keepAuth: true }),
    api("GET", "/v1/outbound-jobs", undefined, { silent: true, keepAuth: true })
  ]);
  if (results[0].status === 200) state.actions = results[0].data.items || [];
  if (results[1].status === 200) state.bindings = results[1].data.items || [];
  if (results[2].status === 200) state.acls = results[2].data.items || [];
  if (results[3].status === 200) state.deliveries = results[3].data.items || [];
  if (results[4].status === 200) state.outbound = results[4].data.items || [];
  renderGov();
}
function renderGov(){
  $("actionRows").innerHTML = state.actions.length ? state.actions.map(function(a){
    var left = a.expires_at ? Math.ceil((Date.parse(a.expires_at) - Date.now()) / 60000) : null;
    var cls = a.status === "PENDING" ? "warn" : a.status === "SUCCEEDED" ? "ok" : a.status === "FAILED" ? "bad" : "";
    return '<tr><td class="wrap">' + esc(a.action_id) + '</td><td>' + esc(a.action || a.type || "-") + '</td><td class="wrap">' + esc(a.resource || "-") + '</td>'
      + '<td><span class="pill ' + cls + '">' + esc(a.status) + '</span></td>'
      + '<td>' + (a.status === "PENDING" && left !== null ? left + " 分钟" : "-") + '</td>'
      + '<td>' + (a.status === "PENDING"
        ? '<button class="btn primary sm" data-act="confirm-action" data-id="' + esc(a.action_id) + '">确认</button> <button class="btn sm" data-act="cancel-action" data-id="' + esc(a.action_id) + '">取消</button>'
        : '-') + '</td></tr>';
  }).join("") : '<tr><td colspan="6"><div class="empty">没有待确认操作。</div></td></tr>';

  $("bindRows").innerHTML = state.bindings.length ? state.bindings.map(function(b){
    return '<tr><td class="wrap">' + esc(b.external_user_id) + '</td><td class="wrap">' + esc(b.subject_id) + '</td><td>' + esc(fmtTime(b.created_at)) + '</td>'
      + '<td><button class="btn danger sm" data-act="del-bind" data-id="' + esc(b.id) + '">删除</button></td></tr>';
  }).join("") : '<tr><td colspan="4"><div class="empty">暂无绑定。员工使用前需要先绑定。</div></td></tr>';

  $("aclRows").innerHTML = state.acls.length ? state.acls.map(function(a){
    return '<tr><td>' + esc(a.caller) + '</td><td>' + esc(a.capability) + '</td><td class="wrap">' + esc(a.resource) + '</td>'
      + '<td><button class="btn danger sm" data-act="del-acl" data-id="' + esc(a.id) + '">删除</button></td></tr>';
  }).join("") : '<tr><td colspan="4"><div class="empty">未配置白名单，沿用 scope 授权。</div></td></tr>';

  $("deliveryRows").innerHTML = state.deliveries.length ? state.deliveries.slice(0, 30).map(function(d){
    return '<tr><td>' + esc(d.event_type || "-") + '</td><td><span class="pill ' + (d.status === "DEAD" ? "bad" : "info") + '">' + esc(d.status) + '</span></td>'
      + '<td>' + esc((d.attempts || 0) + "/" + (d.max_attempts || "-")) + '</td><td class="wrap">' + esc(d.last_error || "-") + '</td>'
      + '<td>' + (d.status === "DEAD" ? '<button class="btn sm" data-act="replay-delivery" data-id="' + esc(d.id) + '">重放</button>' : '-') + '</td></tr>';
  }).join("") : '<tr><td colspan="5"><div class="empty">投递队列为空。</div></td></tr>';

  $("outboundRows").innerHTML = state.outbound.length ? state.outbound.slice(0, 30).map(function(j){
    return '<tr><td class="wrap">' + esc(j.conversation_key || "-") + '</td><td><span class="pill ' + (j.status === "DEAD" ? "bad" : "warn") + '">' + esc(j.status) + '</span></td>'
      + '<td class="wrap">' + esc(j.last_error || "-") + '</td>'
      + '<td>' + (j.status !== "SUCCEEDED" ? '<button class="btn sm" data-act="replay-outbound" data-id="' + esc(j.id) + '">重放</button>' : '-') + '</td></tr>';
  }).join("") : '<tr><td colspan="4"><div class="empty">出站重试队列为空。</div></td></tr>';
}
$("btnBindAdd").addEventListener("click", async function(){
  var ext = $("bindExt").value.trim(), subj = $("bindSubj").value.trim();
  if (!ext || !subj) { toast("请填写 userid 与内部主体 ID", "warn"); return; }
  var r = await api("POST", "/v1/bindings", { external_user_id: ext, subject_id: subj });
  toast(r.status === 200 ? "绑定成功" : "绑定失败：" + (r.data.message || r.status), r.status === 200 ? "ok" : "err");
  if (r.status === 200) { $("bindExt").value = ""; $("bindSubj").value = ""; refreshGov(true); }
});
$("btnAclAdd").addEventListener("click", async function(){
  var caller = $("aclCaller").value.trim(), cap = $("aclCap").value.trim(), res = $("aclRes").value.trim();
  if (!caller || !cap || !res) { toast("请填写调用方、能力与资源", "warn"); return; }
  var r = await api("POST", "/v1/resource-acls", { caller: caller, capability: cap, resource: res });
  toast(r.status === 200 ? "已添加白名单" : "添加失败：" + (r.data.message || r.status), r.status === 200 ? "ok" : "err");
  if (r.status === 200) refreshGov(true);
});
document.addEventListener("click", async function(el){
  var t = el.target.closest("[data-act]");
  if (!t) return;
  var act = t.dataset.act, id = t.dataset.id;
  try {
    if (act === "confirm-action") {
      var r1 = await api("POST", "/v1/actions/" + id + "/confirm", {});
      toast(r1.status === 200 ? "已确认并执行" : "确认失败：" + (r1.data.message || r1.status), r1.status === 200 ? "ok" : "err");
      refreshGov(true);
    } else if (act === "cancel-action") {
      var r2 = await api("POST", "/v1/actions/" + id + "/cancel", {});
      toast(r2.status === 200 ? "已取消" : "取消失败：" + (r2.data.message || r2.status), r2.status === 200 ? "ok" : "err");
      refreshGov(true);
    } else if (act === "del-bind") {
      if (!confirm("确定删除该绑定？")) return;
      var r3 = await api("DELETE", "/v1/bindings/" + id);
      toast(r3.status === 200 ? "已删除" : "删除失败：" + (r3.data.message || r3.status), r3.status === 200 ? "ok" : "err");
      refreshGov(true);
    } else if (act === "del-acl") {
      if (!confirm("确定删除该白名单？")) return;
      var r4 = await api("DELETE", "/v1/resource-acls/" + id);
      toast(r4.status === 200 ? "已删除" : "删除失败：" + (r4.data.message || r4.status), r4.status === 200 ? "ok" : "err");
      refreshGov(true);
    } else if (act === "replay-delivery") {
      var r5 = await api("POST", "/v1/deliveries/" + id + "/replay", {});
      toast(r5.status === 200 ? "已重放" : "重放失败：" + (r5.data.message || r5.status), r5.status === 200 ? "ok" : "err");
      refreshGov(true);
    } else if (act === "replay-outbound") {
      var r6 = await api("POST", "/v1/outbound-jobs/" + id + "/replay", {});
      toast(r6.status === 200 ? "已重放" : "重放失败：" + (r6.data.message || r6.status), r6.status === 200 ? "ok" : "err");
      refreshGov(true);
    }
  } catch (err) { toast(String(err && err.message || err), "err"); }
});

/* =========================================================================
   事件订阅
   ========================================================================= */
var ALL_EVENTS = ["wecom.message.received","wecom.kf.message.received","wecom.bot.message.received","wecom.bot.template_card.event"];
async function refreshSubs(silent){
  var r = await api("GET", "/v1/subscriptions", undefined, { silent: true, keepAuth: true });
  if (r.status === 200) { state.subs = r.data.items || []; renderSubs(); }
  else if (!silent) toast("订阅读取失败：HTTP " + r.status, "err");
}
function renderSubs(){
  $("subRows").innerHTML = state.subs.length ? state.subs.map(function(s){
    return '<tr><td class="wrap">' + esc(s.url) + '</td><td class="wrap">' + esc((s.event_types || []).join("、") || "全部事件") + '</td>'
      + '<td><span class="pill ' + (s.active ? "ok" : "bad") + '">' + (s.active ? "active" : "inactive") + '</span></td>'
      + '<td><button class="btn danger sm" data-act="del-sub" data-id="' + esc(s.id) + '">删除</button></td></tr>';
  }).join("") : '<tr><td colspan="4"><div class="empty">暂无订阅。创建后服务才会把入站消息推送给下游。</div></td></tr>';
}
$("btnSubAdd").addEventListener("click", async function(){
  var url = $("subUrl").value.trim(), secret = $("subSecret").value.trim(), types = csv($("subTypes").value);
  if (!url || secret.length < 16) { toast("地址必填，密钥至少 16 位", "warn"); return; }
  var payload = { url: url, secret: secret };
  if (types.length) payload.event_types = types;
  var r = await api("POST", "/v1/subscriptions", payload);
  toast(r.status === 200 ? "订阅已创建" : "创建失败：" + (r.data.message || r.status), r.status === 200 ? "ok" : "err");
  if (r.status === 200) { $("subUrl").value = ""; $("subSecret").value = ""; refreshSubs(true); }
});
document.addEventListener("click", async function(el){
  var t = el.target.closest("[data-act='del-sub']");
  if (!t) return;
  if (!confirm("确定删除该订阅？")) return;
  var r = await api("DELETE", "/v1/subscriptions/" + t.dataset.id);
  toast(r.status === 200 ? "已删除" : "删除失败", r.status === 200 ? "ok" : "err");
  refreshSubs(true);
});

/* =========================================================================
   审计日志
   ========================================================================= */
async function refreshAudit(silent){
  var q = "?limit=" + ($("auditLimit").value || 50);
  var req = $("auditReq").value.trim(), caller = $("auditCaller").value.trim(), act = $("auditAction").value.trim(), dec = $("auditDecision").value;
  if (req) q += "&request_id=" + encodeURIComponent(req);
  if (caller) q += "&caller=" + encodeURIComponent(caller);
  if (act) q += "&action=" + encodeURIComponent(act);
  if (dec) q += "&decision=" + encodeURIComponent(dec);
  var r = await api("GET", "/v1/audit" + q, undefined, { silent: true, keepAuth: true });
  if (r.status === 200) { state.audit = r.data.items || []; renderAudit(); }
  else if (!silent) toast("审计读取失败：HTTP " + r.status, "err");
}
$("btnAuditQuery").addEventListener("click", function(){ refreshAudit(false); });
function renderAudit(){
  var list = $("auditList");
  if (!state.audit.length) { list.innerHTML = '<div class="empty">没有匹配的审计记录。</div>'; return; }
  list.innerHTML = state.audit.map(function(a){
    var cls = a.decision === "ALLOW" ? (a.result === "SUCCESS" ? "ok" : "warn") : "bad";
    return '<details class="audit"><summary>'
      + '<span>' + esc(fmtTime(a.created_at)) + '</span>'
      + '<span style="font-weight:600">' + esc(a.action) + '</span>'
      + '<span class="pill ' + cls + '">' + esc(a.decision) + '</span>'
      + '<span class="hint">' + esc(a.resource || "-") + '</span>'
      + '<span class="hint">' + esc(a.caller || "") + '</span>'
      + '<span class="hint">' + esc((a.latency_ms || 0) + "ms") + '</span></summary>'
      + '<pre class="json">' + jsonHtml(a) + '</pre></details>';
  }).join("");
}

/* =========================================================================
   MCP 调试
   ========================================================================= */
async function mcpRpc(method, params, keepSession){
  var body = { jsonrpc: "2.0", id: ("mcp-" + Date.now()), method: method };
  if (params !== undefined) body.params = params;
  var headers = { "Content-Type": "application/json", "Authorization": "Bearer " + state.token };
  if (keepSession && state.mcpSession) headers["Mcp-Session-Id"] = state.mcpSession;
  var res = await fetch("/mcp", { method: "POST", headers: headers, body: JSON.stringify(body) });
  var sess = res.headers.get("mcp-session-id");
  if (sess) state.mcpSession = sess;
  var data = await res.json().catch(function(){ return {}; });
  return { status: res.status, data: data };
}
$("btnMcpInit").addEventListener("click", async function(){
  var r = await mcpRpc("initialize", { protocolVersion: "2024-11-05", capabilities: {}, clientInfo: { name: "admin-console", version: "1.0" } });
  var info = r.data && r.data.result && r.data.result.serverInfo;
  $("mcpStatus").textContent = info ? ("已连接 " + info.name + " v" + info.version) : ("初始化失败 HTTP " + r.status);
  toast(info ? "MCP 会话已建立" : "初始化失败", info ? "ok" : "err");
});
$("btnMcpList").addEventListener("click", async function(){
  if (!state.mcpSession) { await mcpRpc("initialize", { protocolVersion: "2024-11-05", capabilities: {}, clientInfo: { name: "admin-console", version: "1.0" } }); }
  var r = await mcpRpc("tools/list", {}, true);
  var tools = r.data && r.data.result && r.data.result.tools;
  if (!Array.isArray(tools)) { toast("工具列表获取失败", "err"); return; }
  state.mcpTools = tools;
  $("mcpToolRows").innerHTML = tools.map(function(t){
    return '<tr><td><a href="javascript:void(0)" data-act="pick-tool" data-name="' + esc(t.name) + '"><b>' + esc(t.name) + '</b></a></td><td class="wrap">' + esc(String(t.description || "").slice(0, 160)) + '</td></tr>';
  }).join("");
  $("mcpStatus").textContent = "共 " + tools.length + " 个工具（按当前令牌 scope 过滤）";
});
document.addEventListener("click", function(el){
  var t = el.target.closest("[data-act='pick-tool']");
  if (!t) return;
  $("mcpTool").value = t.dataset.name;
  var tool = state.mcpTools.find(function(x){ return x.name === t.dataset.name; });
  if (tool && tool.inputSchema) {
    var sample = {};
    var props = tool.inputSchema.properties || {};
    Object.keys(props).slice(0, 4).forEach(function(k){ sample[k] = props[k].type === "object" ? {} : (props[k].type === "string" ? "" : null); });
    $("mcpArgs").value = JSON.stringify(sample, null, 2);
  }
});
$("btnMcpCall").addEventListener("click", async function(){
  var name = $("mcpTool").value.trim();
  if (!name) { toast("请先选择工具", "warn"); return; }
  var args;
  try { args = JSON.parse($("mcpArgs").value || "{}"); } catch (e) { toast("参数 JSON 不合法：" + e.message, "err"); return; }
  if (!state.mcpSession) { await mcpRpc("initialize", { protocolVersion: "2024-11-05", capabilities: {}, clientInfo: { name: "admin-console", version: "1.0" } }); }
  var r = await mcpRpc("tools/call", { name: name, arguments: args }, true);
  $("mcpResult").hidden = false;
  $("mcpResult").innerHTML = jsonHtml(r.data);
});

/* =========================================================================
   系统配置（setup 向导能力并入后台）
   ========================================================================= */
function cfgLogAppend(text){
  var box = $("cfgLog");
  box.textContent = fmtTime(Date.now()) + "  " + text + "\\n" + (box.textContent === "—" ? "" : box.textContent);
}
function renderSetup(){
  var s = state.setup;
  if (!s) return;
  $("cfgState").textContent = s.configured ? "已配置" : "待配置";
  $("cfgState").className = "pill " + (s.configured ? "ok" : "warn");
  $("cfgSummary").textContent = "租户：" + (s.tenant_id || "(未设置)") + " · 回调：" + (s.links && s.links.callback_url ? s.links.callback_url : s.links.callback_path);
  var ch = s.channels || {};
  var chip = function(name, ok){ return '<span class="chip ' + (ok ? "ok" : "off") + '">' + name + (ok ? " 已配置" : " 未配置") + '</span>'; };
  $("cfgChannels").innerHTML = [
    chip("自建应用", !!(ch.app && ch.app.configured)),
    chip("应用回调验签", !!(ch.app && ch.app.inbound)),
    chip("智能机器人", !!(ch.bot && ch.bot.configured)),
    chip("微信客服", !!(ch.kf && ch.kf.configured)),
    chip("机器人文档", !!(ch.robot && ch.robot.doc)),
    chip("机器人邮件", !!(ch.robot && ch.robot.mail)),
    chip("机器人日程", !!(ch.robot && ch.robot.schedule)),
    chip("机器人待办", !!(ch.robot && ch.robot.todo)),
    chip("机器人会议", !!(ch.robot && ch.robot.meeting)),
    chip("机器人通讯录", !!(ch.robot && ch.robot.contact))
  ].join("");
  $("cfgSteps").innerHTML = (s.next_steps || []).map(function(t){ return "<li>" + esc(t) + "</li>"; }).join("");
  var host = $("cfgGroups");
  host.innerHTML = "";
  (s.groups || []).forEach(function(group){
    // callers 字段已单独渲染成结构化编辑器，不在通用表单里出现
    var fields = (group.fields || []).filter(function(f){ return f.key !== "callers"; });
    if (fields.length === 0) return;
    var wrap = document.createElement("div");
    wrap.style.marginBottom = "18px";
    var h = document.createElement("h2");
    h.style.fontSize = "13.5px";
    h.textContent = group.label;
    wrap.appendChild(h);
    var hint = document.createElement("p");
    hint.className = "hint";
    hint.style.margin = "2px 0 10px";
    hint.textContent = group.hint || "";
    wrap.appendChild(hint);
    var grid = document.createElement("div");
    grid.className = "frm";
    var optional = [];
    fields.forEach(function(f){
      if (f.required) grid.appendChild(fieldCell(f));
      else optional.push(f);
    });
    if (optional.length) {
      var det = document.createElement("details");
      det.className = "cfg-adv";
      var configuredCount = optional.filter(function(f){ return f.configured; }).length;
      if (configuredCount < optional.length) det.open = true;
      var sum = document.createElement("summary");
      sum.textContent = "可选配置（" + optional.length + " 项，已配置 " + configuredCount + " 项）";
      det.appendChild(sum);
      var grid2 = document.createElement("div");
      grid2.className = "frm";
      optional.forEach(function(f){ grid2.appendChild(fieldCell(f)); });
      det.appendChild(grid2);
      wrap.appendChild(det);
    }
    wrap.appendChild(grid);
    host.appendChild(wrap);
  });
  renderCallersSection(host, s);
}
var SELECT_LABELS = {
  ws: "长连接模式（推荐，无需公网服务器）",
  callback: "HTTP 回调模式（需要公网回调地址）",
  open: "开放：所有成员和群聊都可用",
  allowlist: "白名单：仅绑定的成员/群可用",
  disabled: "关闭",
  auto: "自动：首次消息自动绑定成员身份",
  strict: "严格：必须先绑定成员身份"
};
function fieldCell(f){
  var cell = document.createElement("div");
  cell.className = "f";
  var label = document.createElement("label");
  label.textContent = f.label + (f.required ? "（必填）" : "");
  cell.appendChild(label);
  var input;
  if (f.type === "select") {
    input = document.createElement("select");
    var blank = document.createElement("option");
    blank.value = ""; blank.textContent = "（默认 / 未配置）";
    input.appendChild(blank);
    (f.options || []).forEach(function(o){
      var opt = document.createElement("option");
      opt.value = o; opt.textContent = SELECT_LABELS[o] || o;
      input.appendChild(opt);
    });
    input.value = f.value || "";
  } else {
    input = document.createElement("input");
    input.type = f.type === "password" ? "password" : "text";
    input.value = f.secret ? "" : f.value;
    input.placeholder = f.secret ? (f.value || "未配置") : "";
  }
  input.dataset.key = f.key;
  input.dataset.secret = f.secret ? "1" : "0";
  cell.appendChild(input);
  var meta = document.createElement("div");
  meta.className = "meta-line" + (f.configured && f.source === "db" ? " db" : "");
  meta.textContent = (f.hint || "") + (f.configured ? " · 来源：" + f.source : " · 未配置");
  cell.appendChild(meta);
  return cell;
}

/* =========================================================================
   调用方凭据编辑器
   密钥接口只回掩码，因此「留空 = 沿用旧密钥」；旧密钥由服务端在保存时合并。
   ========================================================================= */
var callerDraft = [];
function callerDraftFromStatus(){
  var s = state.setup;
  callerDraft = ((s && s.callers) || []).filter(function(c){ return !c.setup_owner; }).map(function(c){
    return { id: c.id, scopes: (c.scopes || []).slice(), secret: "", configured: true, hasApiKey: !!c.has_api_key };
  });
}
function scopeGroupsHtml(selected){
  var catalog = (state.setup && state.setup.scopes) || [];
  var byGroup = {};
  var order = [];
  catalog.forEach(function(sc){
    if (!byGroup[sc.group]) { byGroup[sc.group] = []; order.push(sc.group); }
    byGroup[sc.group].push(sc);
  });
  return order.map(function(g){
    return '<div class="scope-group"><div class="scope-group-name">' + esc(g) + '</div>' +
      byGroup[g].map(function(sc){
        return '<label class="scope-item"><input type="checkbox" class="caller-scope" data-sid="' + esc(sc.id) + '"' +
          (selected.indexOf(sc.id) >= 0 ? " checked" : "") + '>' + esc(sc.label) + '</label>';
      }).join("") + '</div>';
  }).join("");
}
function callerRowEl(row, i){
  var el = document.createElement("div");
  el.className = "caller-row";
  el.dataset.i = String(i);
  var head = document.createElement("div");
  head.className = "caller-head";
  var id = document.createElement("input");
  id.className = "caller-id";
  id.value = row.id;
  id.placeholder = "调用方标识，如 partner";
  head.appendChild(id);
  var badge = document.createElement("span");
  badge.className = "pill " + (row.configured ? "ok" : "warn");
  badge.textContent = row.configured ? "已配置" : "新增";
  head.appendChild(badge);
  if (row.hasApiKey) {
    var k = document.createElement("span");
    k.className = "pill";
    k.textContent = "含 REST Key";
    head.appendChild(k);
  }
  var spacer = document.createElement("span");
  spacer.className = "grow";
  head.appendChild(spacer);
  var all = document.createElement("button");
  all.type = "button"; all.className = "btn sm caller-all"; all.textContent = "授予全部能力";
  head.appendChild(all);
  var del = document.createElement("button");
  del.type = "button"; del.className = "btn danger sm caller-del"; del.textContent = "移除";
  head.appendChild(del);
  el.appendChild(head);

  var grid = document.createElement("div");
  grid.className = "frm";
  var sec = document.createElement("div");
  sec.className = "f";
  var sl = document.createElement("label");
  sl.textContent = row.configured ? "调用密钥（留空保持不变）" : "调用密钥（至少 16 位）";
  sec.appendChild(sl);
  var sp = document.createElement("input");
  sp.type = "password"; sp.className = "caller-secret";
  sp.placeholder = row.configured ? "留空保持现有密钥" : "建议 32 位以上随机字符串";
  sec.appendChild(sp);
  grid.appendChild(sec);
  var sc = document.createElement("div");
  sc.className = "f full";
  var scl = document.createElement("label");
  scl.textContent = "能力范围（勾选后该调用方才能使用对应能力）";
  sc.appendChild(scl);
  var sg = document.createElement("div");
  sg.className = "scope-groups";
  sg.innerHTML = scopeGroupsHtml(row.scopes);
  sc.appendChild(sg);
  grid.appendChild(sc);
  el.appendChild(grid);
  return el;
}
function renderCallersSection(host, s){
  callerDraftFromStatus();
  var wrap = document.createElement("div");
  wrap.style.marginBottom = "18px";
  var h = document.createElement("h2");
  h.style.fontSize = "13.5px";
  h.textContent = "调用方凭据（外部系统接入）";
  wrap.appendChild(h);
  var hint = document.createElement("p");
  hint.className = "hint";
  hint.style.margin = "2px 0 10px";
  hint.textContent = "每个调用方 = 一个标识 + 一把密钥，外部 Agent 平台用它调用本服务；能力范围决定它能做什么。密钥只写不读，留空表示保持不变；修改后请同步更新调用方系统。";
  wrap.appendChild(hint);
  var owners = ((s && s.callers) || []).filter(function(c){ return c.setup_owner; }).length;
  if (owners) {
    var own = document.createElement("p");
    own.className = "hint";
    own.style.margin = "0 0 10px";
    own.textContent = "另有 " + owners + " 个首次引导凭据受保护，不在此展示；确认配置完成后可点击下方「吊销引导凭据」。";
    wrap.appendChild(own);
  }
  var box = document.createElement("div");
  box.id = "cfgCallers";
  wrap.appendChild(box);
  var bar = document.createElement("div");
  bar.className = "toolbar";
  var add = document.createElement("button");
  add.type = "button"; add.className = "btn sm"; add.id = "btnCallerAdd"; add.textContent = "添加调用方";
  bar.appendChild(add);
  wrap.appendChild(bar);
  host.appendChild(wrap);
  renderCallerRows();
}
function renderCallerRows(){
  var box = $("cfgCallers");
  if (!box) return;
  box.innerHTML = "";
  if (callerDraft.length === 0) {
    box.innerHTML = '<div class="caller-empty">还没有调用方。点击下方「添加调用方」，为每个需要接入的外部系统发一把钥匙。</div>';
    return;
  }
  callerDraft.forEach(function(row, i){ box.appendChild(callerRowEl(row, i)); });
}
$("cfgGroups").addEventListener("input", function(ev){
  var t = ev.target;
  var rowEl = t.closest ? t.closest(".caller-row") : null;
  if (!rowEl) return;
  var i = Number(rowEl.dataset.i);
  if (t.classList.contains("caller-id")) callerDraft[i].id = t.value;
  else if (t.classList.contains("caller-secret")) callerDraft[i].secret = t.value;
});
$("cfgGroups").addEventListener("change", function(ev){
  var t = ev.target;
  if (!t.classList || !t.classList.contains("caller-scope")) return;
  var rowEl = t.closest(".caller-row");
  var i = Number(rowEl.dataset.i);
  var checked = [];
  rowEl.querySelectorAll(".caller-scope:checked").forEach(function(cb){ checked.push(cb.dataset.sid); });
  callerDraft[i].scopes = checked;
});
$("cfgGroups").addEventListener("click", function(ev){
  var t = ev.target;
  if (t.id === "btnCallerAdd") {
    callerDraft.push({ id: "", scopes: [], secret: "", configured: false, hasApiKey: false });
    renderCallerRows();
    return;
  }
  if (t.classList.contains("caller-del")) {
    var rowEl = t.closest(".caller-row");
    callerDraft.splice(Number(rowEl.dataset.i), 1);
    renderCallerRows();
    return;
  }
  if (t.classList.contains("caller-all")) {
    var rowEl = t.closest(".caller-row");
    var i = Number(rowEl.dataset.i);
    callerDraft[i].scopes = ((state.setup && state.setup.scopes) || []).map(function(sc){ return sc.id; });
    renderCallerRows();
  }
});
function cfgFields(){
  var fields = cfgCollect();
  if (callersChangedFromStatus()) {
    for (var i = 0; i < callerDraft.length; i++){
      var row = callerDraft[i];
      var id = row.id.trim();
      if (!/^[a-zA-Z0-9._-]{1,64}$/.test(id)) { toast("调用方标识只能包含字母、数字、点、下划线和短横线", "err"); return null; }
      if (!row.configured && !row.secret.trim()) { toast("新调用方 " + id + " 还没有设置调用密钥", "err"); return null; }
      if (row.secret.trim() && row.secret.trim().length < 16) { toast("调用方 " + id + " 的密钥至少 16 位", "err"); return null; }
      if (!row.configured && row.scopes.length === 0) { toast("请为调用方 " + id + " 勾选至少一项能力范围", "err"); return null; }
    }
    fields.callers = callerDraft.map(function(row){
      var out = { id: row.id.trim(), scopes: row.scopes.slice() };
      if (row.secret.trim()) out.secret = row.secret.trim();
      return out;
    });
  }
  return fields;
}
function callersChangedFromStatus(){
  var s = state.setup;
  var existing = ((s && s.callers) || []).filter(function(c){ return !c.setup_owner; });
  if (callerDraft.length !== existing.length) return true;
  for (var i = 0; i < existing.length; i++){
    if (callerDraft[i].id !== existing[i].id) return true;
    if (callerDraft[i].secret.trim()) return true;
    var a = callerDraft[i].scopes.slice().sort().join(",");
    var b = (existing[i].scopes || []).slice().sort().join(",");
    if (a !== b) return true;
  }
  return false;
}
function cfgCollect(){
  var fields = {};
  document.querySelectorAll("#cfgGroups [data-key]").forEach(function(el){
    var v = el.value;
    if (el.dataset.secret === "1" && v === "") return;
    fields[el.dataset.key] = v;
  });
  return fields;
}
$("btnCfgSave").addEventListener("click", async function(){
  var fields = cfgFields();
  if (!fields) return;
  var r = await api("POST", "/v1/setup/save", { fields: fields });
  if (r.status === 200) { state.setup = r.data; renderSetup(); cfgLogAppend("保存成功，配置已热生效"); toast("配置已保存并热生效", "ok"); }
  else { cfgLogAppend("保存失败：" + (r.data.message || r.status)); toast("保存失败", "err"); }
});
$("btnCfgTest").addEventListener("click", async function(){
  var fields = cfgFields();
  if (!fields) return;
  cfgLogAppend("开始测试连接…");
  var r = await api("POST", "/v1/setup/test", { fields: fields });
  if (r.status === 200) {
    var line = r.data.steps.map(function(s){ return s.name + (s.ok ? "=ok" : "=" + (s.detail || "fail")); }).join(" | ");
    cfgLogAppend((r.data.ok ? "测试通过：" : "测试未通过：") + line);
  } else {
    cfgLogAppend("测试失败：" + (r.data.message || r.status));
  }
});
$("btnCfgReset").addEventListener("click", async function(){
  if (!confirm("确定清空本服务写入的全部配置覆盖？env 兜底值仍会生效。")) return;
  var r = await api("POST", "/v1/setup/reset", {});
  if (r.status === 200) { state.setup = r.data; renderSetup(); cfgLogAppend("已清空配置覆盖"); }
});
$("btnCfgRevoke").addEventListener("click", async function(){
  if (!confirm("吊销后引导 owner 立即失效，确定继续？")) return;
  var r = await api("POST", "/v1/setup/revoke-owner", {});
  if (r.status === 200) { state.setup = r.data; renderSetup(); cfgLogAppend("已吊销引导凭据"); }
  else cfgLogAppend("吊销失败：" + (r.data.message || r.status));
});

/* =========================================================================
   启动
   ========================================================================= */
boot();
</script>
</body>
</html>
`;
}
