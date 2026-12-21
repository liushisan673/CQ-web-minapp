/** 集成控制台页面（单文件 HTML，无外部依赖）。
 *
 * 页面由服务直接提供，访问 /console 即可打开。页面自身不含任何密钥，
 * 连接时由用户输入 Bearer 令牌或 API Key；默认地址取当前页面同源路径。
 *
 * 源文件与 docs/企微能力服务_实时控制台.html 保持一致，修改时两边同步。
 */
export function renderConsolePage(): string {
  return `<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>栈上月明企微AI智能集成系统 · 集成控制台</title>
<style>
  :root{
    --green:#07c160; --green-deep:#059a4c; --green-soft:#e8f8ef;
    --blue:#1677ff; --blue-soft:#eaf2ff;
    --ink:#111b21; --ink2:#344054; --muted:#7d8a96; --line:#e4e8ee;
    --bg:#eaeef3; --panel:#fff; --panel2:#f7f9fb;
    --danger:#d92d20; --danger-soft:#fdeceb; --warn:#b54708; --warn-soft:#fff4e5;
    --mono:ui-monospace,"SFMono-Regular",Consolas,"Liberation Mono",monospace;
    --shadow:0 1px 2px rgba(16,24,40,.04),0 4px 16px rgba(16,24,40,.05);
  }
  *{box-sizing:border-box}
  [hidden]{display:none!important}
  html,body{height:100%}
  body{margin:0;font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","Microsoft YaHei",sans-serif;background:var(--bg);color:var(--ink);font-size:14px;overflow:hidden}
  button,input,select,textarea{font-family:inherit;color:inherit}
  button{cursor:pointer;border:none;background:none}
  code{font-family:var(--mono);font-size:11.5px;background:#f1f4f8;padding:1px 5px;border-radius:4px;color:#334155;word-break:break-all}
  ::-webkit-scrollbar{width:8px;height:8px}
  ::-webkit-scrollbar-thumb{background:#cbd3dc;border-radius:8px;border:2px solid transparent;background-clip:padding-box}

  .app{height:100vh;display:flex;flex-direction:column}
  .topbar{height:56px;flex:0 0 56px;display:flex;align-items:center;gap:10px;padding:0 16px;background:#fff;border-bottom:1px solid var(--line);z-index:20}
  .brand{display:flex;align-items:center;gap:10px;min-width:0}
  .logo{width:32px;height:32px;border-radius:9px;display:grid;place-items:center;color:#fff;background:linear-gradient(135deg,#07c160,#0aa8c9);box-shadow:0 4px 12px rgba(7,193,96,.25)}
  .brand h1{font-size:15px;margin:0;font-weight:700;white-space:nowrap}
  .brand .sub{font-size:11px;color:var(--muted);margin-top:1px;white-space:nowrap}
  .pill{font-size:10.5px;font-weight:600;padding:4px 9px;border-radius:999px;background:#eef1f4;color:#5b6773;white-space:nowrap}
  .pill.ok{background:#e7f8ee;color:#067647}
  .pill.warn{background:var(--warn-soft);color:var(--warn)}
  .pill.bad{background:var(--danger-soft);color:#b42318}
  .pill.info{background:var(--blue-soft);color:#155eef}
  .caller-chip{font-size:10.5px;color:#475467;background:#f5f7fa;border:1px solid #e8ecf1;border-radius:7px;padding:4px 8px;white-space:nowrap;display:none}
  .grow{flex:1}
  .btn{border-radius:7px;padding:7px 12px;font-size:12px;background:#f1f4f8;color:#344054;font-weight:500;display:inline-flex;align-items:center;justify-content:center;gap:5px;white-space:nowrap}
  .btn:hover{filter:brightness(.97)}
  .btn.primary{background:var(--green);color:#fff;font-weight:600;box-shadow:0 3px 8px rgba(7,193,96,.2)}
  .btn.blue{background:var(--blue);color:#fff}
  .btn.ghost{background:#fff;border:1px solid #e1e6ec;color:#475467}
  .btn.danger{background:var(--danger-soft);color:#b42318}
  .btn.sm{padding:4px 9px;font-size:10.5px;border-radius:6px}
  .btn:disabled{opacity:.45;cursor:not-allowed}

  .settings{flex:0 0 auto;background:#fff;border-bottom:1px solid var(--line);padding:10px 16px 12px}
  .cfg-grid{display:grid;grid-template-columns:230px 150px minmax(260px,1fr) 230px;gap:10px}
  .cfg-grid label{display:flex;flex-direction:column;gap:4px;font-size:10.5px;color:#7d8a96}
  .input{width:100%;border:1px solid #e1e6ec;border-radius:7px;padding:7px 9px;font-size:12px;background:#fff;outline:none;font-family:inherit}
  .input:focus{border-color:#86e0ae;box-shadow:0 0 0 3px rgba(7,193,96,.1)}
  textarea.input{resize:vertical;line-height:1.55;font-family:var(--mono);font-size:11px}
  .settings-actions{display:flex;align-items:center;gap:8px;margin-top:9px;flex-wrap:wrap}
  .settings-actions .hint{font-size:10.5px;color:#98a2b3;line-height:1.6}
  .settings-actions .hint code{font-size:10px}

  .workspace{flex:1;min-height:0;display:grid;grid-template-columns:264px minmax(360px,1fr) 576px}

  /* 左侧 */
  .side{background:#f7f8fa;border-right:1px solid var(--line);display:flex;flex-direction:column;min-height:0}
  .relay-card{margin:10px 10px 4px;background:#fff;border:1px solid var(--line);border-radius:10px;padding:10px 11px;box-shadow:var(--shadow)}
  .rc-head{display:flex;align-items:center;gap:6px;font-size:12px;font-weight:700;color:#344054}
  .rc-head .pill{margin-left:auto}
  .cb-label{font-size:9.5px;color:#98a2b3;margin-top:8px;display:flex;align-items:center}
  .cb-label button{margin-left:auto;font-size:9.5px;color:var(--blue)}
  #callbackUrlInput{font-family:var(--mono);font-size:10px;padding:5px 7px;margin-top:3px}
  .rc-sub{font-size:10.5px;color:#667085;line-height:1.6;margin-top:7px}
  .rc-sub b{color:#067647}
  .rc-sub .bad{color:#b42318}
  .rc-actions{display:flex;gap:5px;margin-top:7px}
  .rc-hint{font-size:9.5px;color:#98a2b3;line-height:1.6;margin-top:6px}
  .side-head{display:flex;align-items:center;padding:10px 14px 6px;font-size:10.5px;color:#8a94a0;letter-spacing:.5px;font-weight:600}
  .side-head span:last-child{margin-left:auto;background:#eef1f5;border-radius:999px;padding:2px 7px;font-weight:500}
  #convList{flex:1;overflow-y:auto;padding:0 8px 10px}
  .conv{width:100%;display:flex;gap:9px;align-items:flex-start;text-align:left;padding:9px 8px;border-radius:10px;margin-bottom:2px}
  .conv:hover{background:#eef2f6}
  .conv.active{background:#e6f7ee}
  .conv-avatar{width:36px;height:36px;border-radius:10px;flex:0 0 36px;display:grid;place-items:center;color:#fff;font-weight:700;font-size:14px;background:#07c160}
  .conv-main{min-width:0;flex:1}
  .conv-line{display:flex;align-items:center;gap:6px}
  .conv-name{font-size:12.5px;font-weight:600;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;flex:1}
  .conv-time{font-size:9.5px;color:#a2acb7;flex:0 0 auto}
  .conv-prev{font-size:10.5px;color:#8a94a0;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;margin-top:2px}
  .unread{background:var(--danger);color:#fff;font-size:9px;min-width:15px;height:15px;border-radius:999px;display:grid;place-items:center;padding:0 4px;flex:0 0 auto}
  .conv-tags{display:flex;gap:4px;margin-top:3px;flex-wrap:wrap}
  .mini-tag{font-size:9px;background:#eef2f7;color:#7b8794;border-radius:4px;padding:1px 4px}
  .side-foot{border-top:1px solid var(--line);padding:8px 12px;display:flex;align-items:center;gap:8px;font-size:10.5px;color:#8a94a0}
  .side-foot b{color:#344054}

  /* 中间 */
  .center{display:flex;flex-direction:column;min-width:0;min-height:0;background:#f2f4f7}
  .center-head{height:66px;flex:0 0 66px;display:flex;align-items:center;gap:11px;padding:0 16px;background:#fff;border-bottom:1px solid var(--line)}
  .center-head .ttl{font-size:14.5px;font-weight:700;display:flex;align-items:center;gap:7px;min-width:0}
  .center-head .ttl span{white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
  .center-head .meta{font-size:10.5px;color:#98a2b3;margin-top:3px;display:flex;gap:8px;flex-wrap:wrap;align-items:center}
  .center-head .right{margin-left:auto;display:flex;gap:6px;align-items:center}
  .conv-key{font-family:var(--mono);font-size:9.5px;color:#667085;background:#f5f7fa;border:1px solid #e6eaef;border-radius:6px;padding:4px 7px;max-width:280px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
  .timeline{flex:1;overflow-y:auto;padding:18px 20px 10px;min-height:0}
  .time-sep{text-align:center;font-size:10px;color:#98a2b3;margin:10px 0 14px}
  .msg{display:flex;gap:8px;margin-bottom:15px;align-items:flex-start;animation:pop .16s ease}
  @keyframes pop{from{opacity:0;transform:translateY(3px)}to{opacity:1;transform:none}}
  .msg.out{flex-direction:row-reverse}
  .bubble{max-width:min(560px,80%);background:#fff;border-radius:10px;padding:9px 12px;line-height:1.7;font-size:13.5px;box-shadow:0 1px 1px rgba(16,24,40,.05);word-break:break-word;white-space:pre-wrap}
  .msg.out .bubble{background:#95ec69;color:#0d2b16;white-space:pre-wrap}
  .msg-name{font-size:9.5px;color:#98a2b3;margin-bottom:3px}
  .msg-foot{font-size:9px;color:#a2acb7;font-family:var(--mono);margin-top:4px;line-height:1.6}
  .msg.out .msg-foot{text-align:right}
  .msg-foot button{font-size:9px;color:var(--blue);margin-left:4px}
  .sys-line{text-align:center;font-size:10.5px;color:#8a94a0;margin:10px auto;background:#e8ecf1;border-radius:999px;padding:4px 11px;width:fit-content;max-width:86%;line-height:1.5}
  .attach{display:flex;align-items:center;gap:8px;background:#f5f7fa;border:1px solid #e8ecf1;border-radius:7px;padding:7px 9px;margin-top:4px;min-width:190px}
  .attach .ic{width:28px;height:28px;border-radius:6px;background:#e8f0fe;color:#155eef;display:grid;place-items:center;flex:0 0 28px;font-size:10px;font-weight:700}
  .attach b{display:block;font-size:10.5px;font-weight:600;max-width:200px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
  .attach span{font-size:9.5px;color:#98a2b3;word-break:break-all}
  .attach button,.attach a{margin-left:auto;font-size:9.5px;color:var(--blue);text-decoration:none;background:none}
  .quote{border-left:3px solid #c7d2de;background:#f7f9fb;border-radius:0 5px 5px 0;padding:5px 8px;margin-bottom:6px;font-size:10.5px;color:#667085;line-height:1.5;white-space:pre-wrap}
  .empty-state{max-width:520px;margin:6vh auto 0;text-align:center;padding:0 16px}
  .empty-icon{width:50px;height:50px;border-radius:15px;display:grid;place-items:center;margin:0 auto 13px;background:var(--green-soft);color:#067647;font-weight:700}
  .empty-state h3{font-size:16px;margin:0 0 8px}
  .empty-state p{font-size:12px;color:#7d8a96;line-height:1.85;margin:0 0 12px}
  .steps{text-align:left;background:#fff;border:1px solid var(--line);border-radius:10px;padding:11px 15px;margin:0 0 14px;box-shadow:var(--shadow)}
  .steps div{font-size:11.5px;color:#667085;line-height:2}
  .steps b{color:#111b21;margin-right:6px}
  .empty-actions{display:flex;gap:8px;justify-content:center;flex-wrap:wrap}
  .composer-wrap{flex:0 0 auto;background:#fff;border-top:1px solid var(--line);padding:9px 12px 10px}
  .composer{display:flex;gap:8px;align-items:flex-end}
  .composer textarea{flex:1;border:none;outline:none;resize:none;min-height:46px;max-height:130px;background:#f5f7fa;border-radius:8px;padding:9px 10px;font-size:13px;line-height:1.6}
  .composer .send{background:var(--green);color:#fff;border-radius:8px;padding:10px 20px;font-size:12.5px;font-weight:600;box-shadow:0 3px 8px rgba(7,193,96,.2)}
  .composer-meta{display:flex;align-items:center;gap:8px;margin-top:6px;font-size:9.5px;color:#98a2b3;flex-wrap:wrap}
  .composer-meta input{width:130px;border:1px solid #e8ecf1;border-radius:5px;padding:3px 6px;font-size:9.5px;outline:none}
  .composer-meta .media-on{color:#155eef}
  .composer-note{font-size:9.5px;color:#a2acb7;margin-top:3px}

  /* 右侧 */
  .console{display:flex;flex-direction:column;min-height:0;background:#f8fafc;border-left:1px solid var(--line)}
  .tabs{flex:0 0 auto;display:flex;gap:3px;padding:7px 9px;background:#fff;border-bottom:1px solid var(--line)}
  .tabs button{flex:1;font-size:11.5px;color:#667085;padding:7px 3px;border-radius:7px;white-space:nowrap}
  .tabs button:hover{background:#f5f7fa}
  .tabs button.active{background:var(--green-soft);color:#067647;font-weight:600}
  .tabs .n{font-size:9px;background:#e8ecf1;color:#667085;border-radius:999px;padding:1px 4px;margin-left:2px}
  .tabs button.active .n{background:#c7efd8;color:#067647}
  .console-body{flex:1;overflow-y:auto;padding:11px;min-height:0}
  .panel-head{display:flex;align-items:flex-start;gap:8px;margin-bottom:9px}
  .panel-title{font-size:12.5px;font-weight:700}
  .panel-sub{font-size:10.5px;color:#8a94a0;margin-top:2px;line-height:1.5}
  .panel-head .grow{flex:1}

  .section{background:#fff;border:1px solid var(--line);border-radius:9px;margin-bottom:8px;overflow:hidden}
  .section > summary{list-style:none;cursor:pointer;padding:8px 10px;font-size:11.5px;font-weight:600;color:#344054;display:flex;align-items:center;gap:6px;user-select:none}
  .section > summary::-webkit-details-marker{display:none}
  .section > summary::after{content:"›";margin-left:auto;color:#98a2b3;transform:rotate(90deg);transition:.2s;display:inline-block}
  .section[open] > summary::after{transform:rotate(-90deg)}
  .section > summary:hover{background:#fafbfc}
  .section .tiny{font-weight:400;color:#98a2b3;font-size:9.5px}
  .section .inner{padding:0 10px 10px}
  .field{margin-bottom:8px}
  .field label{display:block;font-size:10px;color:#7d8a96;margin-bottom:3px}
  .field .req{color:var(--danger)}
  .row{display:flex;gap:7px}.row > *{flex:1;min-width:0}
  .row-3{display:grid;grid-template-columns:1fr 1fr 1fr;gap:7px}
  .btn-row{display:flex;gap:6px;flex-wrap:wrap;margin-top:7px}
  .hint{font-size:9.5px;color:#98a2b3;line-height:1.7;margin-top:4px}
  .hint b{color:#667085}
  .kv{font-size:10.5px;color:#667085;line-height:1.8}
  .kv b{color:#344054}

  .ev-list{display:flex;flex-direction:column;gap:7px}
  .ev{background:#fff;border:1px solid var(--line);border-radius:9px;padding:8px 9px;box-shadow:var(--shadow)}
  .ev-top{display:flex;align-items:center;gap:5px;margin-bottom:3px}
  .ev-type{font-family:var(--mono);font-size:9px;color:#667085;background:#f3f6f9;border-radius:4px;padding:1px 5px;max-width:190px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
  .ev-time{margin-left:auto;font-size:9px;color:#a2acb7;font-family:var(--mono)}
  .ev-title{font-size:11.5px;font-weight:600;display:flex;align-items:center;gap:5px}
  .ev-text{font-size:10.5px;color:#667085;line-height:1.6;margin-top:2px;max-height:44px;overflow:hidden;word-break:break-word}
  .ev-meta{font-size:9px;color:#98a2b3;font-family:var(--mono);margin-top:4px;word-break:break-all}
  .ev-actions{display:flex;gap:5px;margin-top:6px;flex-wrap:wrap}
  .ev-actions button{font-size:9.5px;padding:3px 7px;border-radius:5px;background:#f1f4f8;color:#475467}
  .ev-body{margin-top:6px;border-top:1px dashed var(--line);padding-top:6px}
  .ev-body h4{font-size:9px;color:#98a2b3;margin:7px 0 3px;font-weight:600}
  .ev-body h4:first-child{margin-top:0}
  pre.json{background:#0f172a;color:#dbeafe;border-radius:7px;padding:8px 9px;font-family:var(--mono);font-size:9.5px;line-height:1.55;overflow:auto;max-height:260px;white-space:pre-wrap;word-break:break-all;margin:0}
  .jk{color:#7dd3fc}.js{color:#fca5a5}.jn{color:#fbbf24}.jb{color:#c4b5fd}

  .list{display:flex;flex-direction:column;gap:5px}
  .li{display:flex;align-items:center;gap:6px;background:#fbfcfd;border:1px solid #eef1f5;border-radius:6px;padding:5px 7px;font-size:10px}
  .li .grow{flex:1;min-width:0}
  .li b{display:block;font-size:10.5px;font-weight:600;color:#344054;word-break:break-all}
  .li span{font-size:9.5px;color:#98a2b3;word-break:break-all}
  .li .x{color:#b42318;font-size:9.5px;padding:2px 5px;border-radius:4px;background:#fdecea}
  .chips{display:flex;gap:4px;flex-wrap:wrap}
  .mini-chip{font-size:9px;background:#eef2f7;color:#667085;border-radius:4px;padding:1px 4px}
  .empty{border:1px dashed #dce2e9;border-radius:8px;background:#fbfcfd;color:#98a2b3;font-size:11px;line-height:1.8;padding:20px 12px;text-align:center}
  .empty b{display:block;color:#667085;font-size:12px;margin-bottom:3px}

  .action-item{background:#fbfcfd;border:1px solid #eef1f5;border-radius:7px;padding:7px 8px;margin-bottom:5px}
  .action-item.pending{border-color:#f5d9b5;background:#fffdf8}
  .action-top{display:flex;align-items:center;gap:5px;font-size:10.5px;font-weight:600}
  .action-top .t{margin-left:auto;font-size:9px;color:#98a2b3;font-family:var(--mono)}
  .action-desc{font-size:9.5px;color:#667085;line-height:1.6;margin-top:3px;word-break:break-all}
  .action-btns{display:flex;gap:5px;margin-top:5px}

  .audit-list{display:flex;flex-direction:column;gap:3px;max-height:360px;overflow:auto}
  .audit-item{border:1px solid #f1f4f8;border-radius:5px;background:#fbfcfd}
  .audit-item summary{list-style:none;display:flex;align-items:center;gap:5px;font-size:9px;padding:4px 6px;font-family:var(--mono);cursor:pointer;color:#475467}
  .audit-item summary::-webkit-details-marker{display:none}
  .audit-item .t{color:#98a2b3;flex:0 0 50px}
  .audit-item .a{font-weight:700;max-width:120px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
  .audit-item .r{color:#98a2b3;flex:1;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
  .audit-item .ms{color:#a2acb7}
  .audit-item pre{margin:0 6px 6px}

  .stat-grid{display:grid;grid-template-columns:repeat(3,1fr);gap:6px}
  .stat{background:#fbfcfd;border:1px solid #eef1f5;border-radius:7px;padding:6px 8px}
  .stat .n{font-size:15px;font-weight:700;font-family:var(--mono);color:#111b21}
  .stat .l{font-size:9px;color:#98a2b3;margin-top:1px}
  .banner{border-radius:7px;padding:7px 9px;font-size:10.5px;line-height:1.6;margin-bottom:5px;background:var(--blue-soft);color:#155eef;border:1px solid #d6e4ff}
  .banner.warn{background:var(--warn-soft);color:#93370d;border-color:#fde3bf}
  .banner.ok{background:var(--green-soft);color:#067647;border-color:#c7efd8}

  .tool-card{border:1px solid #eef1f5;border-radius:7px;padding:6px 8px;margin-bottom:4px;background:#fbfcfd;cursor:pointer}
  .tool-card:hover{border-color:#c7efd8;background:#f5fcf8}
  .tool-card.active{border-color:var(--green);background:#f2fbf6}
  .tool-name{font-family:var(--mono);font-size:9.5px;font-weight:700;color:#155eef;display:flex;align-items:center;gap:5px;word-break:break-all}
  .tool-desc{font-size:9.5px;color:#98a2b3;margin-top:1px}

  .api-drawer{flex:0 0 auto;border-top:1px solid var(--line);background:#0f172a;color:#dbeafe;max-height:34px;overflow:hidden;transition:max-height .2s}
  .api-drawer.open{max-height:260px;overflow:auto}
  .api-bar{height:34px;display:flex;align-items:center;gap:6px;padding:0 10px;cursor:pointer;font-size:9.5px;font-family:var(--mono);user-select:none}
  .api-bar .st{font-weight:700;border-radius:4px;padding:1px 5px;background:#334155;color:#cbd5e1}
  .api-bar .st.ok{background:#14532d;color:#86efac}
  .api-bar .st.warn{background:#78350f;color:#fcd34d}
  .api-bar .st.bad{background:#7f1d1d;color:#fca5a5}
  .api-bar .lbl{color:#e2e8f0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;max-width:200px}
  .api-bar .meta{color:#94a3b8;flex:0 0 auto}
  .api-bar .chev{color:#94a3b8;transition:.2s}
  .api-drawer.open .chev{transform:rotate(180deg)}
  .api-body{padding:0 10px 10px}
  .api-body pre.json{background:#0b1220;max-height:200px;font-size:9px}

  .toasts{position:fixed;top:64px;left:50%;transform:translateX(-50%);z-index:80;display:flex;flex-direction:column;gap:6px;align-items:center;pointer-events:none;width:100%}
  .toast{background:rgba(15,23,42,.94);color:#fff;font-size:11.5px;padding:7px 13px;border-radius:999px;box-shadow:0 8px 24px rgba(15,23,42,.28);animation:tin .2s;max-width:86vw}
  .toast.ok{background:#067647}.toast.err{background:#b42318}.toast.warn{background:#b54708}
  @keyframes tin{from{opacity:0;transform:translateY(-5px)}to{opacity:1;transform:none}}

  .modal-mask{position:fixed;inset:0;background:rgba(15,23,42,.42);z-index:90;display:grid;place-items:center;padding:20px}
  .modal{background:#fff;border-radius:13px;max-width:660px;width:100%;max-height:84vh;overflow:auto;box-shadow:0 24px 64px rgba(15,23,42,.3)}
  .modal-head{padding:14px 18px 9px;border-bottom:1px solid var(--line);display:flex;align-items:center}
  .modal-head h3{margin:0;font-size:14px}
  .modal-head button{margin-left:auto;color:#98a2b3;font-size:18px;line-height:1}
  .modal-body{padding:13px 18px 18px;font-size:12px;line-height:1.85;color:#475467}
  .modal-body h4{font-size:12px;margin:13px 0 4px;color:#111b21}
  .modal-body h4:first-child{margin-top:0}
  .modal-body ol{padding-left:17px;margin:4px 0}
  .modal-body code{font-size:10.5px}
  .modal-body pre{background:#0f172a;color:#dbeafe;border-radius:7px;padding:9px 10px;font-family:var(--mono);font-size:10px;line-height:1.6;overflow:auto}

  @media (max-width:1500px){ .workspace{grid-template-columns:244px minmax(340px,1fr) 530px} }
  @media (max-width:1280px){ .workspace{grid-template-columns:220px minmax(320px,1fr) 480px} .cfg-grid{grid-template-columns:200px 130px 1fr 200px} }
  @media (max-width:1080px){
    body{overflow:auto}
    .app{height:auto;min-height:100vh}
    .workspace{grid-template-columns:1fr;grid-auto-rows:auto}
    .side{max-height:none;border-right:none;border-bottom:1px solid var(--line)}
    #convList{display:flex;gap:6px;overflow-x:auto;padding:0 10px 10px}
    .conv{min-width:210px;margin-bottom:0;background:#fff;border:1px solid var(--line)}
    .conv.active{border-color:#c7efd8}
    .side-foot{padding:7px 12px}
    .center{height:72vh}
    .console{min-height:70vh;border-left:none;border-top:1px solid var(--line)}
    .console-body{overflow:visible}
    .cfg-grid{grid-template-columns:1fr 1fr}
  }
</style>
</head>
<body>
<div class="app">
  <header class="topbar">
    <div class="brand">
      <div class="logo">
        <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round"><path d="M4 7.5h16M4 12h10M4 16.5h7"/></svg>
      </div>
      <div>
        <h1>栈上月明企微AI智能集成系统 · 集成控制台</h1>
        <div class="sub">真实回调 · 真实收发 · 无模拟数据</div>
      </div>
    </div>
    <span class="pill" id="connPill">未连接</span>
    <span class="pill" id="relayPill">本地转发器未启动</span>
    <span class="caller-chip" id="callerChip"></span>
    <div class="grow"></div>
    <button class="btn primary" data-act="quick-setup">一键接入</button>
    <button class="btn ghost" data-act="toggle-settings">连接设置</button>
    <button class="btn ghost" data-act="open-help">使用说明</button>
  </header>

  <section class="settings" id="settings">
    <div class="cfg-grid">
      <label>能力服务地址
        <input class="input" id="baseUrl" placeholder="http://127.0.0.1:8787">
      </label>
      <label>认证方式
        <select class="input" id="authType">
          <option value="bearer">Bearer Token</option>
          <option value="apikey">X-API-Key</option>
        </select>
      </label>
      <label>凭据
        <input class="input" id="credential" type="password" placeholder="JWT 或 API Key" autocomplete="off">
      </label>
      <label>本地事件转发器（可选）
        <input class="input" id="relayBase" placeholder="http://127.0.0.1:8790">
      </label>
    </div>
    <div class="settings-actions">
      <button class="btn primary" data-act="connect">连接服务</button>
      <button class="btn ghost" data-act="save-cfg">仅保存</button>
      <button class="btn ghost" data-act="reload-relay">重连转发器</button>
      <label style="display:flex;align-items:center;gap:5px;font-size:10.5px;color:#98a2b3">事件来源
        <select class="input" id="eventSource" style="width:150px;padding:5px 7px">
          <option value="poll">服务端轮询（推荐）</option>
          <option value="relay">本地转发器 SSE</option>
        </select>
      </label>
      <span class="hint" id="authHint">Bearer 令牌：在服务目录执行 <code>npm run service:token -- 调用方ID 86400</code></span>
    </div>
  </section>

  <div class="workspace">
    <!-- 左：回调 + 会话 -->
    <aside class="side">
      <div class="relay-card">
        <div class="rc-head">本地转发器 <span class="pill" id="relayState">未启动</span></div>
        <div class="cb-label">订阅回调地址 <button data-act="reset-callback">恢复默认</button></div>
        <input class="input" id="callbackUrlInput" placeholder="http://127.0.0.1:8790/wecom/events">
        <div class="rc-sub" id="subState">订阅：未知</div>
        <div class="rc-actions" id="rcActions">
          <button class="btn primary sm" data-act="setup-sub">创建订阅</button>
          <button class="btn ghost sm" data-act="refresh-sub">刷新状态</button>
        </div>
        <div class="rc-hint" id="relayHint">可选：本地事件转发器</div>
      </div>
      <div class="side-head"><span>会话</span><span id="convCount">0</span></div>
      <div id="convList"></div>
      <div class="side-foot">
        <span>事件 <b id="eventCount">0</b> · 已发 <b id="sentCount">0</b></span>
        <button class="btn ghost sm" data-act="clear-events" style="margin-left:auto">清空</button>
      </div>
    </aside>

    <!-- 中：真实会话 -->
    <section class="center">
      <div class="center-head">
        <div class="conv-avatar" id="convAvatar">?</div>
        <div style="min-width:0">
          <div class="ttl"><span id="convTitle">未选择会话</span><span class="pill info" id="convType" hidden></span></div>
          <div class="meta" id="convMeta">收到真实回调后，这里会出现会话</div>
        </div>
        <div class="right">
          <div class="conv-key" id="convKey">—</div>
          <button class="btn ghost sm" data-act="copy-conv-key">复制</button>
        </div>
      </div>
      <div class="timeline" id="timeline"></div>
      <div class="composer-wrap">
        <div class="composer">
          <textarea id="replyText" rows="2" placeholder="回复当前会话（真实发送到企业微信）"></textarea>
          <button class="send" data-act="send-reply">发送</button>
        </div>
        <div class="composer-meta">
          <span id="replyEndpoint">POST /v1/messages</span>
          <input id="replyIdem" placeholder="幂等键（可选）">
          <span id="replyMedia">无媒体</span>
          <button class="btn sm" data-act="pick-reply-media">添加媒体</button>
          <button class="btn sm" data-act="clear-reply-media" hidden>清除</button>
        </div>
        <div class="composer-note">发送会真实调用能力服务；员工端企业微信会收到这条消息。</div>
      </div>
    </section>

    <!-- 右：操作台 -->
    <aside class="console">
      <div class="tabs" id="tabs">
        <button data-act="tab" data-tab="events" class="active">事件流<span class="n" id="tabEventN">0</span></button>
        <button data-act="tab" data-tab="send">发送</button>
        <button data-act="tab" data-tab="cap">能力</button>
        <button data-act="tab" data-tab="gov">治理</button>
        <button data-act="tab" data-tab="mcp">MCP</button>
      </div>
      <div class="console-body" id="consoleBody">
        <!-- 事件流 -->
        <section data-panel="events">
          <div class="panel-head">
            <div>
              <div class="panel-title">真实回调事件</div>
              <div class="panel-sub" id="eventSub">等待订阅投递</div>
            </div>
          </div>
          <div class="row" style="margin-bottom:7px">
            <input class="input" id="eventFilter" placeholder="过滤：事件类型 / userid / 文本">
            <button class="btn ghost sm" data-act="refresh-events">刷新</button>
          </div>
          <div id="eventList"></div>
        </section>

        <!-- 发送 -->
        <section data-panel="send" hidden>
          <div class="panel-head">
            <div>
              <div class="panel-title">出站消息</div>
              <div class="panel-sub">通过真实 REST 接口发回企业微信</div>
            </div>
          </div>
          <div class="field"><label>目标会话 <span class="req">*</span></label><select class="input" id="sendConv"></select></div>
          <div class="field"><label>文本</label><textarea class="input" id="sendText" rows="3" placeholder="要发送的文本；与媒体二选一"></textarea></div>
          <div class="row">
            <div class="field"><label>幂等键</label><input class="input" id="sendIdem" placeholder="例如 notice-001"></div>
            <div class="field"><label>媒体</label><select class="input" id="sendMedia"></select></div>
          </div>
          <div class="btn-row">
            <button class="btn primary" data-act="send-panel">发送消息</button>
            <button class="btn ghost" data-act="pick-send-media">上传媒体</button>
          </div>
          <div class="hint">文本超过 2048 字节时，服务会自动分片发送。相同的幂等键会回放首次结果。</div>

          <details class="section" style="margin-top:9px">
            <summary>模板卡片 <span class="tiny">template_card</span></summary>
            <div class="inner">
              <div class="field"><label>JSON</label><textarea class="input" id="cardJson" rows="10">{
  "card_type": "text_notice",
  "main_title": { "title": "报销审核完成", "desc": "企微能力服务" },
  "sub_title_text": "共 3 笔记录已通过审核，请查看详情。",
  "horizontal_content_list": [
    { "keyname": "发起方", "value": "外部业务系统" },
    { "keyname": "时间", "value": "2026-11-03 10:00" }
  ],
  "jump_list": [
    { "type": 1, "title": "查看详情", "url": "https://example.com" }
  ],
  "card_action": { "type": 1, "url": "https://example.com" }
}</textarea></div>
              <div class="btn-row">
                <button class="btn ghost sm" data-act="fill-card-text">填入文本卡片</button>
                <button class="btn ghost sm" data-act="fill-card-button">填入按钮卡片</button>
                <button class="btn primary sm" data-act="send-card">发送卡片</button>
              </div>
            </div>
          </details>

          <details class="section">
            <summary>主动推送 <span class="tiny">L2 · 返回 409 待确认</span></summary>
            <div class="inner">
              <div class="field"><label>users（逗号分隔 userid）</label><input class="input" id="pushUsers" placeholder="zhangsan,lisi"></div>
              <div class="row">
                <div class="field"><label>departments</label><input class="input" id="pushDepts" placeholder="1,2"></div>
                <div class="field"><label>tags</label><input class="input" id="pushTags" placeholder="2"></div>
              </div>
              <div class="field"><label>chat_ids</label><input class="input" id="pushChats" placeholder="wrOGQhDgAA..."></div>
              <div class="field"><label>推送内容</label><textarea class="input" id="pushText" rows="3">【提醒】本周五 18:00 前提交差旅报销单。</textarea></div>
              <div class="field"><label>幂等键</label><input class="input" id="pushIdem" placeholder="push-001"></div>
              <div class="btn-row"><button class="btn blue" data-act="send-push">创建推送</button></div>
              <div class="hint">高风险操作不会直接执行：服务会创建 pending_action 并返回 action_id，需在「治理 → 待确认」确认。</div>
            </div>
          </details>
        </section>

        <!-- 能力 -->
        <section data-panel="cap" hidden>
          <div class="panel-head">
            <div>
              <div class="panel-title">能力调用</div>
              <div class="panel-sub">全部走真实接口；失败会原样展示错误码</div>
            </div>
          </div>

          <details class="section" open>
            <summary>通讯录 <span class="tiny">search / get / departments / tags</span></summary>
            <div class="inner">
              <div class="row">
                <input class="input" id="dirQuery" placeholder="输入姓名或 userid，如 zhangsan">
                <button class="btn primary" data-act="dir-search">搜索</button>
                <button class="btn ghost" data-act="dir-departments">部门</button>
                <button class="btn ghost" data-act="dir-tags">标签</button>
              </div>
              <div id="dirResult" style="margin-top:7px"></div>
              <div class="hint">姓名可能重名，请确认 userid 再发送。需要应用已开通通讯录读取权限。</div>
            </div>
          </details>

          <details class="section" open>
            <summary>智能表格 <span class="tiny">query / upsert / batch-upsert</span></summary>
            <div class="inner">
              <div class="field"><label>doc_id <span class="req">*</span></label><input class="input" id="sheetDoc" placeholder="create_doc 返回的 docid"></div>
              <div class="row">
                <div class="field"><label>sheet_title <span class="req">*</span></label><input class="input" id="sheetTitle" placeholder="智能表1"></div>
                <div class="field" style="max-width:76px"><label>limit</label><input class="input" id="sheetLimit" value="20"></div>
              </div>
              <div class="row">
                <div class="field"><label>field_titles（逗号分隔）</label><input class="input" id="sheetFields" placeholder="姓名,部门"></div>
                <div class="field"><label>cursor</label><input class="input" id="sheetCursor" placeholder="可选"></div>
              </div>
              <details style="margin-bottom:6px">
                <summary style="font-size:10px;color:#667085;cursor:pointer">高级：filter / sort（JSON）</summary>
                <div class="row" style="margin-top:5px">
                  <textarea class="input" id="sheetFilter" rows="3" placeholder='{"field":"状态","value":"已通过"}'></textarea>
                  <textarea class="input" id="sheetSort" rows="3" placeholder='[{"field":"金额","order":"desc"}]'></textarea>
                </div>
              </details>
              <div class="btn-row">
                <button class="btn primary" data-act="sheet-query">查询</button>
              </div>
              <div id="sheetResult" style="margin-top:7px"></div>

              <div style="border-top:1px dashed var(--line);margin:9px 0"></div>
              <div class="field"><label>单条写入 values（JSON）</label><textarea class="input" id="upsertValues" rows="4">{ "标题": "来自控制台", "申请人": "张三" }</textarea></div>
              <div class="row">
                <div class="field"><label>record_id（更新时填）</label><input class="input" id="upsertRecordId" placeholder="留空=新增"></div>
                <div class="field"><label>idempotency_key <span class="req">*</span></label><input class="input" id="upsertIdem" placeholder="up-001"></div>
              </div>
              <div class="btn-row"><button class="btn primary" data-act="sheet-upsert">写入</button></div>

              <div style="border-top:1px dashed var(--line);margin:9px 0"></div>
              <div class="field"><label>批量写入 items（JSON 数组）</label><textarea class="input" id="batchItems" rows="5">[{ "values": { "标题": "批量 A", "申请人": "张三" } }]</textarea></div>
              <div class="btn-row"><button class="btn blue" data-act="sheet-batch">批量写入（L2）</button></div>
            </div>
          </details>

          <details class="section">
            <summary>文档读取 <span class="tiny">GET /v1/docs/{id}</span></summary>
            <div class="inner">
              <div class="field"><label>doc_id <span class="req">*</span></label><input class="input" id="docId" placeholder="Word / 智能文档 docid"></div>
              <div class="btn-row"><button class="btn primary" data-act="doc-read">读取正文</button></div>
              <div id="docResult" style="margin-top:7px"></div>
            </div>
          </details>

          <details class="section">
            <summary>微信客服 <span class="tiny">state / messages / handoff</span></summary>
            <div class="inner">
              <div class="field"><label>open_kf_id <span class="req">*</span></label><input class="input" id="kfId" placeholder="wkAJ..."></div>
              <div class="row">
                <div class="field"><label>external_user_id <span class="req">*</span></label><input class="input" id="kfUser" placeholder="客户 userid"></div>
                <div class="field"><label>servicer_user_id</label><input class="input" id="kfServicer" placeholder="转人工指定接待人"></div>
              </div>
              <div class="field"><label>回复文本</label><textarea class="input" id="kfText" rows="2">您好，正在为您处理。</textarea></div>
              <div class="btn-row">
                <button class="btn ghost" data-act="kf-state">查状态</button>
                <button class="btn primary" data-act="kf-send">发消息</button>
                <button class="btn ghost" data-act="kf-handoff">转人工</button>
              </div>
              <div id="kfResult" style="margin-top:7px"></div>
            </div>
          </details>

          <details class="section">
            <summary>智能机器人 <span class="tiny">POST /v1/bot/messages</span></summary>
            <div class="inner">
              <div class="row">
                <div class="field"><label>chat_type</label><select class="input" id="botType"><option value="single">single</option><option value="group">group</option></select></div>
                <div class="field"><label>chat_id</label><input class="input" id="botChatId" placeholder="userid 或 chatid"></div>
              </div>
              <div class="field"><label>markdown 内容</label><textarea class="input" id="botText" rows="3">**系统通知**\\n本周报销截止周五 18:00。</textarea></div>
              <div class="btn-row"><button class="btn primary" data-act="bot-send">机器人发送</button></div>
            </div>
          </details>

          <details class="section">
            <summary>媒体 <span class="tiny">upload / download</span></summary>
            <div class="inner">
              <div class="btn-row" style="margin-top:0"><button class="btn ghost" data-act="pick-media">上传媒体</button></div>
              <div id="mediaList" style="margin-top:7px"></div>
              <div class="hint">媒体上传成功后得到 media_id，可在「发送」里选择并发送；单个文件上限 20MB。</div>
            </div>
          </details>
        </section>

        <!-- 治理 -->
        <section data-panel="gov" hidden>
          <div class="panel-head">
            <div>
              <div class="panel-title">服务治理</div>
              <div class="panel-sub">待确认 · 绑定 · 订阅 · ACL · 审计 · 死信 · 状态</div>
            </div>
          </div>

          <details class="section" open>
            <summary>待确认操作 <span class="tiny" id="actionCount">0 条</span></summary>
            <div class="inner">
              <div class="row" style="margin-bottom:6px">
                <select class="input" id="actionStatus"><option value="PENDING">PENDING</option><option value="ALL">ALL</option></select>
                <button class="btn ghost sm" data-act="refresh-actions">刷新</button>
              </div>
              <div id="actionList"></div>
            </div>
          </details>

          <details class="section">
            <summary>身份绑定 <span class="tiny">bind-only</span></summary>
            <div class="inner">
              <div id="bindingList"></div>
              <div class="row" style="margin-top:6px">
                <input class="input" id="bindExt" placeholder="企微 userid">
                <input class="input" id="bindSubj" placeholder="内部 subject_id">
              </div>
              <div class="btn-row"><button class="btn primary" data-act="add-binding">新增绑定</button><button class="btn ghost" data-act="refresh-bindings">刷新</button></div>
            </div>
          </details>

          <details class="section">
            <summary>事件订阅 <span class="tiny" id="subCount">0 个</span></summary>
            <div class="inner">
              <div id="subList"></div>
              <div class="field" style="margin-top:6px"><label>URL</label><input class="input" id="subUrl" placeholder="https://... 或 http://127.0.0.1:8790/wecom/events"></div>
              <div class="field"><label>secret（至少 16 位，留空自动生成）</label><input class="input" id="subSecret" placeholder="可选"></div>
              <div class="field"><label>事件类型（逗号分隔，留空=全部）</label><input class="input" id="subTypes" placeholder="wecom.message.received,wecom.kf.message.received"></div>
              <div class="btn-row">
                <button class="btn primary" data-act="add-sub">创建订阅</button>
                <button class="btn ghost" data-act="use-relay-url">填入回调地址</button>
                <button class="btn ghost" data-act="refresh-subs">刷新</button>
              </div>
            </div>
          </details>

          <details class="section">
            <summary>资源 ACL <span class="tiny">docid 白名单</span></summary>
            <div class="inner">
              <div id="aclList"></div>
              <div class="row" style="margin-top:6px">
                <select class="input" id="aclCap">
                  <option value="smartsheet.read">smartsheet.read</option>
                  <option value="smartsheet.write">smartsheet.write</option>
                  <option value="doc.read">doc.read</option>
                </select>
                <input class="input" id="aclRes" placeholder="资源 ID">
              </div>
              <div class="btn-row"><button class="btn primary" data-act="add-acl">新增 ACL</button><button class="btn ghost" data-act="refresh-acls">刷新</button></div>
            </div>
          </details>

          <details class="section">
            <summary>审计日志 <span class="tiny" id="auditCount">0 条</span></summary>
            <div class="inner">
              <div class="row" style="margin-bottom:5px">
                <input class="input" id="auditAction" placeholder="action 精确匹配，如 MESSAGE_SEND">
                <select class="input" id="auditDecision" style="max-width:92px"><option value="">全部</option><option value="ALLOW">ALLOW</option><option value="DENY">DENY</option></select>
                <input class="input" id="auditRequestId" placeholder="request_id" style="max-width:150px">
              </div>
              <div class="btn-row" style="margin-top:0"><button class="btn ghost sm" data-act="refresh-audit">查询</button></div>
              <div class="audit-list" id="auditList" style="margin-top:6px"></div>
            </div>
          </details>

          <details class="section">
            <summary>死信与出站重试 <span class="tiny">deliveries / outbound-jobs</span></summary>
            <div class="inner">
              <div class="row" style="margin-bottom:5px">
                <select class="input" id="deliveryStatus"><option value="DEAD">DEAD</option><option value="ALL">ALL</option><option value="PENDING">PENDING</option></select>
                <button class="btn ghost sm" data-act="refresh-deliveries">刷新</button>
              </div>
              <div id="deliveryList"></div>
              <div class="hint" style="margin:7px 0 3px">出站重试队列</div>
              <div id="outboundList"></div>
            </div>
          </details>

          <details class="section" open>
            <summary>服务状态 <span class="tiny">status / metrics</span></summary>
            <div class="inner">
              <div class="stat-grid" id="statusGrid"></div>
              <div id="alertList" style="margin-top:6px"></div>
              <details style="margin-top:6px">
                <summary style="font-size:10px;color:#667085;cursor:pointer">GET /metrics</summary>
                <pre class="json" id="metricsText" style="max-height:140px;margin-top:4px">—</pre>
              </details>
            </div>
          </details>
        </section>

        <!-- MCP -->
        <section data-panel="mcp" hidden>
          <div class="panel-head">
            <div>
              <div class="panel-title">MCP · JSON-RPC</div>
              <div class="panel-sub">POST /mcp；工具按调用方 scope 过滤</div>
            </div>
          </div>
          <div class="banner">
            <span class="grow" id="mcpStatus">尚未初始化</span>
            <button class="btn ghost sm" data-act="mcp-init">initialize</button>
            <button class="btn ghost sm" data-act="mcp-list">tools/list</button>
          </div>
          <div id="toolList"></div>
          <div class="field" style="margin-top:8px"><label>tools/call 参数（JSON）</label><textarea class="input" id="mcpArgs" rows="6">{}</textarea></div>
          <div class="btn-row">
            <button class="btn primary" data-act="mcp-call">调用工具</button>
            <button class="btn ghost" data-act="mcp-fill">填入示例</button>
          </div>
          <div class="field" style="margin-top:8px"><label>JSON-RPC 响应</label><pre class="json" id="mcpResult">—</pre></div>
        </section>
      </div>

      <div class="api-drawer" id="apiDrawer">
        <div class="api-bar" data-act="toggle-drawer">
          <span class="st" id="apiStatus">—</span>
          <span class="lbl" id="apiLabel">尚无请求</span>
          <span class="meta" id="apiMeta"></span>
          <span class="grow"></span>
          <span class="chev">⌃</span>
        </div>
        <div class="api-body"><pre class="json" id="apiBody">连接服务后，这里显示最近一次真实请求的响应。</pre></div>
      </div>
    </aside>
  </div>
</div>

<div class="toasts" id="toasts"></div>
<input type="file" id="mediaPicker" hidden>
<input type="file" id="replyMediaPicker" hidden>

<div class="modal-mask" id="helpModal" hidden>
  <div class="modal">
    <div class="modal-head"><h3>真实联调使用说明</h3><button data-act="close-help">×</button></div>
    <div class="modal-body">
      <p>这个页面是<strong>真实联调台</strong>：默认连接当前服务，也可以改成其他实例地址。发出的每条消息都会真实进入企业微信，收到的事件也来自真实回调。</p>
      <h4>1. 连接服务</h4>
      <p>服务地址默认填当前页面地址。首次打开需要在「连接设置」里粘贴 Bearer 令牌或 API Key，令牌用 <code>npm run service:token</code> 签发。userid、docid、chat_id 这些测试参数需要按实际环境填写，页面不会预置。</p>
      <h4>2. 事件来源：服务端轮询（推荐）</h4>
      <p>顶部「事件来源」选择「服务端轮询」时，页面每 2.5 秒读取 <code>GET /v1/events/recent</code>，无需本地转发器，适配远端服务器。<b>该接口需要部署最新服务包。</b></p>
      <h4>3. 事件来源：本地转发器（可选）</h4>
<pre>node docs/console-relay.mjs</pre>
      <p>需要能力服务能访问转发器地址（本机 <code>127.0.0.1:8790</code>，远端请配置 <code>PUBLIC_URL</code> 隧道），并在「治理 → 事件订阅」创建指向它的订阅。</p>
      <h4>4. 回消息</h4>
      <p>选中左侧会话，在底部输入框直接回复。页面会调用 <code>POST /v1/messages</code>（客服会话自动改用 <code>/v1/kf/messages</code>），企业微信会真实收到。</p>
      <h4>5. 测试全部能力</h4>
      <p>右侧「能力」页覆盖通讯录、智能表格、文档、客服、机器人、媒体；「治理」页覆盖待确认、绑定、订阅、ACL、审计、死信；「MCP」页可直接 tools/list 与 tools/call。</p>
      <h4>注意</h4>
      <ul style="padding-left:17px;margin:4px 0">
        <li>令牌有效期由签发时指定；过期后在服务目录执行 <code>npm run service:token -- 调用方ID 604800</code> 重新签发。</li>
        <li>通讯录搜索需要应用已在企微后台开通「通讯录」读取权限；未开通时返回 60011。</li>
        <li>客服页的 <code>external_user_id</code> 请从客服回调 XML 的 <code>FromUserName</code> 读取，不预填以避免误发。</li>
      </ul>
    </div>
  </div>
</div>

<script>
"use strict";
/* =========================================================================
   基础
   ========================================================================= */
const $ = (s, r=document) => r.querySelector(s);
const $$ = (s, r=document) => Array.from(r.querySelectorAll(s));
const esc = (s="") => String(s).replace(/[&<>"']/g, c => ({ "&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;" }[c]));
const uid = (p="id") => p + "_" + Math.random().toString(36).slice(2,9) + Date.now().toString(36).slice(-4);
const fmtTime = (ts) => new Date(ts).toLocaleTimeString("zh-CN", { hour12:false });
const fmtDateTime = (ts) => new Date(ts).toLocaleString("zh-CN", { hour12:false });
const fmtAgo = (ts) => {
  const s = Math.max(0, Math.floor((Date.now()-ts)/1000));
  if (s < 5) return "刚刚";
  if (s < 60) return s + " 秒前";
  if (s < 3600) return Math.floor(s/60) + " 分钟前";
  return Math.floor(s/3600) + " 小时前";
};
const fmtSize = (n) => {
  if (!n) return "-";
  if (n < 1024) return n + " B";
  if (n < 1048576) return (n/1024).toFixed(1) + " KB";
  return (n/1048576).toFixed(1) + " MB";
};
const shortId = (v, n=10) => !v ? "-" : (v.length <= n*2 ? v : v.slice(0,n) + "…" + v.slice(-4));
const ALL_EVENTS = ["wecom.message.received","wecom.kf.message.received","wecom.bot.message.received","wecom.bot.template_card.event"];

/* 默认连接地址：控制台由服务自带，默认使用同源地址；直接打开文件时回退到本机 8787 */
function defaultBaseUrl(){
  if (location.protocol === "file:") return "http://127.0.0.1:8787";
  const path = location.pathname.replace(/\\/console\\/?$/, "");
  return location.origin + path;
}

function jsonHtml(value){
  const raw = typeof value === "string" ? value : JSON.stringify(value, null, 2);
  const safe = String(raw).replace(/&/g,"&amp;").replace(/</g,"&lt;").replace(/>/g,"&gt;");
  return safe.replace(/("(\\\\u[a-zA-Z0-9]{4}|\\\\[^u]|[^\\\\"])*"(\\s*:)?|\\b(true|false|null)\\b|-?\\d+(?:\\.\\d+)?)/g, (m)=>{
    let cls = "jn";
    if (/^"/.test(m)) cls = /:\\s*$/.test(m) ? "jk" : "js";
    else if (/^(true|false|null)$/.test(m)) cls = "jb";
    return '<span class="'+cls+'">'+m+'</span>';
  });
}
function toast(text, kind=""){
  const el = document.createElement("div");
  el.className = "toast " + kind;
  el.textContent = text;
  $("#toasts").appendChild(el);
  setTimeout(()=>{ el.style.transition="opacity .25s"; el.style.opacity="0"; setTimeout(()=>el.remove(),260); }, 2800);
}
async function copy(text){
  try { await navigator.clipboard.writeText(text); toast("已复制","ok"); }
  catch { toast("复制失败，请手动选择","err"); }
}
const LS = {
  key: (k) => "wecom_console_v2_" + k,
  get(k, d){ try { const v = localStorage.getItem(this.key(k)); return v ? JSON.parse(v) : d; } catch { return d; } },
  set(k, v){ try { localStorage.setItem(this.key(k), JSON.stringify(v)); } catch {} },
};

/* =========================================================================
   状态
   ========================================================================= */
const savedCfg = LS.get("cfg", {});
const state = {
  cfg: {
    baseUrl: savedCfg.baseUrl || defaultBaseUrl(),
    relayBase: savedCfg.relayBase || "http://127.0.0.1:8790",
    authType: savedCfg.authType || "bearer",
    credential: savedCfg.credential || "",
    eventSource: savedCfg.eventSource || "poll",
  },
  connected: false,
  connecting: false,
  caller: "",
  scopes: [],
  tokenExp: null,
  relay: null,
  sse: null,
  sseState: "idle",
  events: [],
  sent: LS.get("sent", []),
  media: LS.get("media", []),
  lastSeen: LS.get("lastSeen", {}),
  conversations: [],
  activeConv: "",
  subscriptions: [],
  actions: [],
  bindings: [],
  acls: [],
  audit: [],
  status: null,
  metricsText: "",
  deliveries: [],
  outboundJobs: [],
  mcpTools: [],
  mcpSelected: "",
  mcpStatus: "尚未初始化",
  replyMediaId: "",
  tab: "events",
  eventFilter: "",
  polling: null,
  pollTimer: null,
  pollBusy: false,
  pollWarned: false,
  pollHydrated: false,
  silentIngest: false,
  eventCutoff: 0,
};

/* =========================================================================
   工具
   ========================================================================= */
function baseUrl(){ return String(state.cfg.baseUrl || "").replace(/\\/+$/,""); }
function relayBase(){ return String(state.cfg.relayBase || "").replace(/\\/+$/,""); }
function authHeaders(extra){
  const h = Object.assign({}, extra || {});
  if (state.cfg.credential){
    if (state.cfg.authType === "bearer") h["Authorization"] = "Bearer " + state.cfg.credential;
    else h["X-API-Key"] = state.cfg.credential;
  }
  return h;
}
function decodeJwt(token){
  const parts = String(token || "").split(".");
  if (parts.length !== 3) return null;
  try {
    const b64 = parts[1].replace(/-/g,"+").replace(/_/g,"/");
    const pad = "=".repeat((4 - b64.length % 4) % 4);
    const bin = atob(b64 + pad);
    const bytes = Uint8Array.from(bin, c => c.charCodeAt(0));
    return JSON.parse(new TextDecoder().decode(bytes));
  } catch { return null; }
}
function readCfgFromForm(){
  state.cfg.baseUrl = $("#baseUrl").value.trim() || defaultBaseUrl();
  state.cfg.relayBase = $("#relayBase").value.trim() || "http://127.0.0.1:8790";
  state.cfg.authType = $("#authType").value;
  state.cfg.credential = $("#credential").value.trim() || "";
  state.cfg.eventSource = $("#eventSource").value || "poll";
  LS.set("cfg", state.cfg);
}
function fillCfgForm(){
  $("#baseUrl").value = state.cfg.baseUrl;
  $("#relayBase").value = state.cfg.relayBase;
  $("#authType").value = state.cfg.authType;
  $("#credential").value = state.cfg.credential;
  $("#eventSource").value = state.cfg.eventSource;
}

/* =========================================================================
   真实 API
   ========================================================================= */
async function api(method, path, body, opts={}){
  const url = baseUrl() + path;
  const headers = authHeaders();
  if (body !== undefined) headers["Content-Type"] = "application/json";
  if (opts.idempotencyKey) headers["Idempotency-Key"] = opts.idempotencyKey;
  const t0 = performance.now();
  let res = null, data = null, text = "";
  try {
    res = await fetch(url, {
      method,
      headers,
      body: body === undefined ? undefined : JSON.stringify(body),
    });
    text = await res.text();
    try { data = text ? JSON.parse(text) : {}; } catch { data = { raw:text }; }
  } catch (err){
    data = { code:"NETWORK_ERROR", message:String(err && err.message || err) };
  }
  const ms = Math.max(1, Math.round(performance.now() - t0));
  const status = res ? res.status : 0;
  if (!opts.silent) showApi({ method, path, status, ms, data });
  if (status === 401){
    state.connected = false;
    renderHeader();
    toast("认证失败或令牌已过期（401）","err");
  }
  return { status, data, ms };
}
function showApi(info){
  const cls = info.status === 0 ? "bad" : info.status < 300 ? "ok" : info.status < 500 ? "warn" : "bad";
  $("#apiStatus").textContent = info.status === 0 ? "ERR" : info.status;
  $("#apiStatus").className = "st " + cls;
  $("#apiLabel").textContent = info.method + " " + info.path;
  $("#apiMeta").textContent = info.ms + " ms · " + fmtTime(Date.now());
  $("#apiBody").innerHTML = jsonHtml(info.data);
  $("#apiDrawer").classList.add("open");
}

/* =========================================================================
   连接
   ========================================================================= */
async function connect(){
  readCfgFromForm();
  if (!state.cfg.credential){
    openSettings(true);
    toast("请先填入 Bearer Token 或 API Key","warn");
    $("#credential").focus();
    return false;
  }
  state.connecting = true;
  renderHeader();
  let health = null;
  try {
    health = await fetch(baseUrl() + "/healthz");
  } catch {}
  if (!health || !health.ok){
    state.connecting = false;
    state.connected = false;
    renderHeader();
    toast("连不上能力服务：" + baseUrl() + "（先 npm run service）","err");
    return false;
  }
  const r = await api("GET","/v1/status");
  if (r.status === 401){
    state.connecting = false;
    state.connected = false;
    renderHeader();
    return false;
  }
  if (r.status !== 200){
    toast("服务已启动，但状态接口返回 " + r.status + "：" + (r.data && r.data.message || ""),"warn");
  }
  state.connected = true;
  state.connecting = false;
  const claims = state.cfg.authType === "bearer" ? decodeJwt(state.cfg.credential) : null;
  state.caller = claims && claims.iss ? claims.iss : (r.status === 200 ? "已验证" : "未知调用方");
  state.scopes = claims && Array.isArray(claims.scope) ? claims.scope : [];
  state.tokenExp = claims && claims.exp ? claims.exp * 1000 : null;
  $("#callerChip").style.display = "inline-block";
  $("#callerChip").textContent = state.caller + (state.scopes.length ? " · " + state.scopes.length + " scopes" : "");
  openSettings(false);
  renderHeader();
  await refreshAll();
  startEventSource();
  toast("已连接 " + baseUrl(), "ok");
  return true;
}

async function refreshAll(){
  if (!state.connected) return;
  await Promise.all([
    refreshSubs(true),
    refreshActions(true),
    refreshBindings(true),
    refreshAcls(true),
    refreshAudit(true),
    refreshStatus(true),
    refreshDeliveries(true),
    refreshOutbound(true),
  ]);
  mcpList(true);
}

/* =========================================================================
   Relay / SSE
   ========================================================================= */
async function loadRelayInfo(){
  try {
    const res = await fetch(relayBase() + "/relay/info");
    if (!res.ok) throw new Error("HTTP " + res.status);
    state.relay = await res.json();
    const input = $("#callbackUrlInput");
    if (document.activeElement !== input || !input.value){
      input.value = state.relay.callback_url || "";
    }
    state.sseState = state.sseState === "connected" ? "connected" : "ready";
  } catch (err){
    state.relay = null;
    state.sseState = "error";
    if (!$("#callbackUrlInput").value && location.protocol.startsWith("http")){
      $("#callbackUrlInput").value = relayBase() + "/wecom/events";
    }
  }
  renderRelayCard();
}
function connectSSE(){
  if (state.sse) { try { state.sse.close(); } catch {} }
  try {
    const es = new EventSource(relayBase() + "/relay/stream");
    es.addEventListener("hello", (e)=>{
      try { state.relay = JSON.parse(e.data).info; } catch {}
      state.sseState = "connected";
      renderRelayCard();
    });
    es.addEventListener("snapshot", (e)=>{
      try {
        const d = JSON.parse(e.data);
        state.events = Array.isArray(d.events) ? d.events : [];
        rebuildConversations();
        renderAll();
      } catch {}
    });
    es.addEventListener("wecom", (e)=>{
      try { ingestEvent(JSON.parse(e.data).event); } catch {}
    });
    es.addEventListener("clear", ()=>{
      state.events = [];
      rebuildConversations();
      renderAll();
      toast("事件已清空");
    });
    es.onopen = ()=>{ state.sseState = "connected"; renderRelayCard(); };
    es.onerror = ()=>{ state.sseState = "error"; renderRelayCard(); };
    state.sse = es;
    state.sseState = "connecting";
  } catch {
    state.sseState = "error";
  }
  renderRelayCard();
}
function ingestEvent(ev){
  if (!ev || state.events.some(e => e.id === ev.id)) return;
  state.events.unshift(ev);
  if (state.events.length > 500) state.events.length = 500;
  const j = ev.json || {};
  if (!state.activeConv && j.conversation_key) state.activeConv = j.conversation_key;
  rebuildConversations();
  if (!state.silentIngest && j.conversation_key && j.conversation_key !== state.activeConv){
    toast("收到新消息：" + convTitle(j.conversation_key) + " · " + (j.text || ("[" + (j.msg_type||"事件") + "]")).slice(0, 28));
  }
  renderAll();
}

/* 事件来源二选一：服务端轮询（默认，适配已部署服务）/ 本地转发器 SSE */
function startEventSource(){
  if (state.pollTimer){ clearInterval(state.pollTimer); state.pollTimer = null; }
  if (state.cfg.eventSource === "relay"){
    state.sseState = "idle";
    loadRelayInfo();
    connectSSE();
    return;
  }
  if (state.sse){ try { state.sse.close(); } catch {} state.sse = null; }
  state.sseState = "connected";
  renderRelayCard();
  pollEvents();
  state.pollTimer = setInterval(pollEvents, 2500);
}
async function pollEvents(){
  if (!state.connected || state.cfg.eventSource !== "poll" || state.pollBusy) return;
  state.pollBusy = true;
  try {
    const r = await api("GET","/v1/events/recent?limit=100", undefined, { silent:true });
    if (r.status === 404){
      if (!state.pollWarned){
        state.pollWarned = true;
        toast("服务端还没有事件流接口：请部署最新服务包，或把「事件来源」切到本地转发器","warn");
      }
      return;
    }
    if (r.status !== 200 || !Array.isArray(r.data.items)) return;
    const rows = r.data.items.slice()
      .filter((row) => (Date.parse(row.created_at) || 0) > (state.eventCutoff || 0))
      .sort((a,b)=> String(a.created_at).localeCompare(String(b.created_at)));
    state.silentIngest = !state.pollHydrated;
    for (const row of rows){
      ingestEvent({
        id: row.id,
        received_at: Date.parse(row.created_at) || Date.now(),
        json: row.event || {},
        body: JSON.stringify(row.event || {}),
        headers: {},
        signature_ok: null,
        source: "poll",
      });
    }
    state.silentIngest = false;
    state.pollHydrated = true;
  } finally {
    state.pollBusy = false;
  }
}

/* =========================================================================
   会话
   ========================================================================= */
function parseConvKey(key){
  const parts = String(key || "").split(":");
  if (parts[0] !== "wecom") return { kind:"unknown", userId:"", chatId:"", kfId:"" };
  if (parts[2] === "user") return { kind:"dm", userId:parts.slice(3).join(":"), chatId:"", kfId:"" };
  if (parts[2] === "chat") return { kind:"group", userId:"", chatId:parts.slice(3).join(":"), kfId:"" };
  if (parts[2] === "kf") return { kind:"kf", userId:parts.slice(4).join(":"), chatId:"", kfId:parts[3] || "" };
  return { kind:"unknown", userId:"", chatId:"", kfId:"" };
}
function convTitle(key){
  const c = state.conversations.find(x => x.key === key);
  if (c) return c.title;
  const meta = parseConvKey(key);
  if (meta.kind === "group") return "群聊 · " + shortId(meta.chatId);
  if (meta.kind === "kf") return "微信客户 · " + (meta.userId || "-");
  if (meta.kind === "dm") return "单聊 · " + (meta.userId || "-");
  return key || "未知会话";
}
function rebuildConversations(){
  const map = new Map();
  const ensure = (key, seed={})=>{
    if (!key) return null;
    if (!map.has(key)){
      const meta = parseConvKey(key);
      map.set(key, {
        key,
        kind: seed.kind || meta.kind,
        userId: seed.userId || meta.userId,
        chatId: seed.chatId || meta.chatId,
        kfId: seed.kfId || meta.kfId,
        subjectId: seed.subjectId || "",
        title: convTitleFromMeta(meta, seed),
        lastAt: 0,
        lastText: "",
        count: 0,
      });
    }
    return map.get(key);
  };
  for (const ev of state.events){
    const j = ev.json || {};
    const key = j.conversation_key;
    if (!key) continue;
    const c = ensure(key, {
      userId: j.external_user_id || "",
      chatId: j.external_chat_id || "",
      subjectId: j.subject_id || "",
    });
    c.count++;
    c.lastAt = Math.max(c.lastAt, ev.received_at || 0);
    if (j.text) c.lastText = j.text;
    else if (j.msg_type) c.lastText = "[" + j.msg_type + "]";
    if (j.subject_id) c.subjectId = j.subject_id;
  }
  for (const s of state.sent){
    const c = ensure(s.conversation_key);
    if (!c) continue;
    c.lastAt = Math.max(c.lastAt, s.sent_at || 0);
    c.lastText = "我：" + (s.text || ("[" + (s.kind || "媒体") + "]"));
  }
  state.conversations = Array.from(map.values()).sort((a,b)=> b.lastAt - a.lastAt);
  if (state.activeConv && !state.conversations.some(c => c.key === state.activeConv)) state.activeConv = "";
  if (!state.activeConv && state.conversations.length) state.activeConv = state.conversations[0].key;
}
function convTitleFromMeta(meta, seed){
  if (seed && seed.title) return seed.title;
  if (meta.kind === "group") return "群聊 · " + shortId(meta.chatId || seed.chatId);
  if (meta.kind === "kf") return "微信客户 · " + (meta.userId || seed.userId || "-");
  if (meta.kind === "dm") return "单聊 · " + (meta.userId || seed.userId || "-");
  return "未知会话";
}
function unreadCount(c){
  if (!c || c.key === state.activeConv) return 0;
  const seen = state.lastSeen[c.key] || 0;
  return state.events.filter(ev => (ev.json && ev.json.conversation_key === c.key) && ev.received_at > seen).length;
}
function selectConv(key){
  state.activeConv = key;
  state.lastSeen[key] = Date.now();
  LS.set("lastSeen", state.lastSeen);
  const c = state.conversations.find(x => x.key === key);
  if (c){
    if (c.kind === "kf"){
      if (!$("#kfId").value) $("#kfId").value = c.kfId || "";
      if (!$("#kfUser").value) $("#kfUser").value = c.userId || "";
    }
    if (!$("#sendConv").value){ renderSendConvOptions(); }
  }
  renderAll();
}
function activeConversation(){ return state.conversations.find(c => c.key === state.activeConv) || null; }

/* =========================================================================
   渲染
   ========================================================================= */
function renderAll(){
  renderHeader();
  renderRelayCard();
  renderConvList();
  renderCenter();
  renderEvents();
  renderSendConvOptions();
  renderMediaOptions();
  renderMediaList();
  renderActions();
  renderBindings();
  renderSubs();
  renderAcls();
  renderAudit();
  renderStatus();
  renderDeliveries();
  renderOutbound();
  renderMcpTools();
  updateCounts();
}
function renderHeader(){
  const cp = $("#connPill");
  if (state.connecting){ cp.className = "pill info"; cp.textContent = "连接中…"; }
  else if (state.connected){ cp.className = "pill ok"; cp.textContent = "服务已连接"; }
  else { cp.className = "pill"; cp.textContent = "未连接"; }

  const rp = $("#relayPill");
  if (state.cfg.eventSource === "poll"){
    rp.className = "pill " + (state.connected ? "ok" : "warn");
    rp.textContent = state.connected ? "事件流 · 服务端轮询" : "事件流待连接";
  } else if (state.sseState === "connected"){ rp.className = "pill ok"; rp.textContent = "回调通道已连接"; }
  else if (state.sseState === "connecting"){ rp.className = "pill info"; rp.textContent = "回调通道连接中"; }
  else if (state.sseState === "ready"){ rp.className = "pill warn"; rp.textContent = "回调通道待连接"; }
  else { rp.className = "pill bad"; rp.textContent = "回调通道未启动"; }

  const chip = $("#callerChip");
  if (state.connected && state.caller){
    chip.style.display = "inline-block";
    let s = state.caller + (state.scopes.length ? " · " + state.scopes.length + " scopes" : "");
    if (state.tokenExp){
      const left = Math.max(0, Math.round((state.tokenExp - Date.now())/60000));
      s += " · 令牌 " + (left > 0 ? left + " 分钟后过期" : "已过期");
    }
    chip.textContent = s;
  } else {
    chip.style.display = "none";
  }
}
function renderRelayCard(){
  const st = $("#relayState");
  if (state.cfg.eventSource === "poll"){
    st.className = "pill " + (state.connected ? "ok" : "warn");
    st.textContent = state.connected ? "轮询中" : "待连接";
    $("#subState").innerHTML = state.connected
      ? "服务端事件流 · 每 2.5 秒自动刷新"
      : "连接服务后自动开始轮询";
    $("#rcActions").hidden = true;
    $("#relayHint").innerHTML = "读取 <code>GET /v1/events/recent</code>；无需启动本地转发器。";
    return;
  }
  $("#rcActions").hidden = false;
  if (state.sseState === "connected"){ st.className = "pill ok"; st.textContent = "已连接"; }
  else if (state.sseState === "connecting"){ st.className = "pill info"; st.textContent = "连接中"; }
  else if (state.sseState === "ready"){ st.className = "pill warn"; st.textContent = "待连接"; }
  else { st.className = "pill bad"; st.textContent = "未启动"; }

  const input = $("#callbackUrlInput");
  if (!input.value && state.relay) input.value = state.relay.callback_url || "";
  const cb = input.value.trim();
  const matches = state.subscriptions.filter(s => normalizeUrl(s.url) === normalizeUrl(cb));
  const sub = $("#subState");
  if (!state.connected){
    sub.innerHTML = "订阅：连接服务后检查";
  } else if (matches.length){
    sub.innerHTML = '订阅：<b>已存在</b> · ' + esc(shortId(matches[0].id, 8)) + ' · ' + esc((matches[0].event_types||[]).length) + ' 类事件';
  } else {
    sub.innerHTML = '订阅：<span class="bad">未创建</span>（点击下方“创建订阅”）';
  }
  const hint = $("#relayHint");
  if (!state.relay){
    hint.innerHTML = '转发器未启动：<code>node docs/console-relay.mjs</code>';
  } else if (state.relay.secret_configured){
    hint.innerHTML = '签名校验：<b style="color:#067647">已开启</b> · 事件缓存 ' + state.relay.event_count + ' 条';
  } else {
    hint.innerHTML = '签名校验：未开启（创建订阅后会自动设置 secret）';
  }
  $('[data-act="setup-sub"]').textContent = matches.length ? "重建订阅" : "创建订阅";
}
function renderConvList(){
  const box = $("#convList");
  if (!state.conversations.length){
    box.innerHTML = '<div class="empty" style="margin:6px 8px"><b>还没有会话</b>在企业微信里给应用发一条消息，真实回调会创建会话。</div>';
    return;
  }
  box.innerHTML = state.conversations.map(c=>{
    const unread = unreadCount(c);
    const glyph = c.kind === "group" ? "群" : c.kind === "kf" ? "客" : "人";
    const color = c.kind === "group" ? "#3b82f6" : c.kind === "kf" ? "#8b5cf6" : "#07c160";
    const tags = [];
    if (c.kind === "group") tags.push("群聊");
    if (c.kind === "kf") tags.push("微信客服");
    if (c.subjectId) tags.push(c.subjectId);
    return '<button class="conv ' + (c.key === state.activeConv ? "active" : "") + '" data-act="select-conv" data-key="' + esc(c.key) + '">'
      + '<span class="conv-avatar" style="background:' + color + '">' + glyph + '</span>'
      + '<span class="conv-main">'
        + '<span class="conv-line"><span class="conv-name">' + esc(c.title) + '</span><span class="conv-time">' + (c.lastAt ? fmtAgo(c.lastAt) : "") + '</span></span>'
        + '<span class="conv-prev">' + esc((c.lastText || "无消息").slice(0, 40)) + '</span>'
        + '<span class="conv-tags">' + tags.map(t => '<span class="mini-tag">' + esc(t) + '</span>').join("") + (unread ? '<span class="unread">' + unread + '</span>' : '') + '</span>'
      + '</span>'
    + '</button>';
  }).join("");
}
function renderCenter(){
  const c = activeConversation();
  const head = $("#convTitle");
  const meta = $("#convMeta");
  const keyEl = $("#convKey");
  const typeEl = $("#convType");
  if (!c){
    head.textContent = "未选择会话";
    meta.textContent = "收到真实回调后，这里会出现会话";
    keyEl.textContent = "—";
    typeEl.hidden = true;
    $("#replyEndpoint").textContent = "POST /v1/messages";
  } else {
    head.textContent = c.title;
    keyEl.textContent = c.key;
    typeEl.hidden = false;
    typeEl.textContent = c.kind === "group" ? "群聊" : c.kind === "kf" ? "微信客服" : "单聊";
    typeEl.className = "pill " + (c.kind === "group" ? "info" : c.kind === "kf" ? "warn" : "ok");
    meta.innerHTML = [
      c.userId ? "external_user_id: <code>" + esc(c.userId) + "</code>" : "",
      c.chatId ? "chat_id: <code>" + esc(c.chatId) + "</code>" : "",
      c.kfId ? "open_kf_id: <code>" + esc(c.kfId) + "</code>" : "",
      c.subjectId ? "subject_id: <code>" + esc(c.subjectId) + "</code>" : "",
    ].filter(Boolean).join(" · ");
    $("#replyEndpoint").textContent = c.kind === "kf" ? "POST /v1/kf/messages" : "POST /v1/messages";
  }
  const box = $("#timeline");
  const items = c ? timelineItems(c.key) : [];
  if (!c){
    box.innerHTML = '<div class="empty-state">'
      + '<div class="empty-icon">真</div>'
      + '<h3>等待第一条真实回调</h3>'
      + '<p>这不是模拟器。页面会接收能力服务投递的真实 Webhook，并把你的回复通过真实 REST 接口发回企业微信。</p>'
      + '<div class="steps">'
        + '<div><b>1</b>启动能力服务与回调转发器</div>'
        + '<div><b>2</b>点击右上角「一键接入」，创建订阅</div>'
        + '<div><b>3</b>在企业微信里给应用或机器人发消息</div>'
        + '<div><b>4</b>在下方输入框回复，企业微信真实收到</div>'
      + '</div>'
      + '<div class="empty-actions">'
        + '<button class="btn primary" data-act="toggle-settings">打开连接设置</button>'
        + '<button class="btn ghost" data-act="open-help">查看完整步骤</button>'
      + '</div>'
      + '</div>';
  } else if (!items.length){
    box.innerHTML = '<div class="empty-state"><div class="empty-icon">空</div><h3>这个会话还没有消息</h3><p>等待该会话的下一条真实回调，或在下方直接发送一条回复。</p></div>';
  } else {
    const nearBottom = box.scrollHeight - box.scrollTop - box.clientHeight < 100;
    let html = "", prev = 0;
    for (const item of items){
      if (item.at - prev > 5 * 60000) html += '<div class="time-sep">' + fmtDateTime(item.at) + '</div>';
      prev = item.at;
      html += item.dir === "in" ? renderInbound(item.ev) : renderSent(item.s);
    }
    box.innerHTML = html;
    if (nearBottom) box.scrollTop = box.scrollHeight;
  }
}
function timelineItems(key){
  const inbound = state.events
    .filter(ev => ev.json && ev.json.conversation_key === key)
    .map(ev => ({ dir:"in", at: ev.received_at || 0, ev }));
  const outbound = state.sent
    .filter(s => s.conversation_key === key)
    .map(s => ({ dir:"out", at: s.sent_at || 0, s }));
  return inbound.concat(outbound).sort((a,b)=> a.at - b.at);
}
function renderInbound(ev){
  const j = ev.json || {};
  const type = j.msg_type || "unknown";
  const isEvent = type === "event" || String(ev.headers && ev.headers["x-wecom-event"] || "") === "wecom.bot.template_card.event";
  if (isEvent){
    return '<div class="sys-line">' + esc(ev.headers && ev.headers["x-wecom-event"] || "事件") + ' · ' + esc(j.event || j.event_type || j.key || "无详情") + '</div>';
  }
  let inner = "";
  if (j.quote && j.quote.text) inner += '<div class="quote">引用：' + esc(j.quote.text) + '</div>';
  if (type === "image"){
    inner += '<div class="attach"><span class="ic">IMG</span><div><b>图片</b><span>' + esc((j.media && (j.media.file_name || j.media.media_id)) || "media_id 未知") + '</span></div>'
      + (j.media && j.media.media_id ? '<button data-act="download-media" data-id="' + esc(j.media.media_id) + '" data-name="image">下载</button>' : '') + '</div>';
  } else if (type === "file" || type === "video"){
    const m = j.media || {};
    inner += '<div class="attach"><span class="ic">' + (type === "video" ? "VID" : "FILE") + '</span><div><b>' + esc(m.file_name || type) + '</b><span>' + esc(m.media_id || "") + '</span></div>'
      + (m.media_id ? '<button data-act="download-media" data-id="' + esc(m.media_id) + '" data-name="' + esc(m.file_name || type) + '">下载</button>' : '') + '</div>';
    if (j.text) inner += '<div style="margin-top:4px">' + esc(j.text) + '</div>';
  } else if (type === "voice"){
    inner += '<div>' + esc(j.text || "[语音]") + '</div><div class="hint">语音消息（优先使用企微转写文本）</div>';
  } else {
    inner += esc(j.text || j.content || "[无文本]");
  }
  const sig = ev.signature_ok === true ? "已验签" : ev.signature_ok === false ? "签名不匹配" : "未校验签名";
  return '<div class="msg">'
    + '<div class="conv-avatar" style="width:30px;height:30px;flex:0 0 30px;font-size:11px;background:' + (state.activeConv.includes(":kf:") ? "#8b5cf6" : "#07c160") + '">收</div>'
    + '<div><div class="msg-name">企业微信 · ' + esc(j.external_user_id || "未知发送者") + ' · ' + esc(type) + '</div>'
      + '<div class="bubble">' + inner + '</div>'
      + '<div class="msg-foot">' + fmtTime(ev.received_at) + ' · ' + esc(sig)
        + (j.external_message_id ? " · msgid " + esc(j.external_message_id) : "")
        + ' <button data-act="event-raw" data-id="' + esc(ev.id) + '">查看报文</button>'
      + '</div>'
    + '</div>'
  + '</div>';
}
function renderSent(s){
  let inner = "";
  if (s.kind === "card") inner = '<div class="quote">模板卡片已发送：' + esc((s.card && s.card.main_title && s.card.main_title.title) || "template_card") + '</div>';
  else if (s.media_id) inner = '<div class="attach"><span class="ic">' + esc((s.media_type || "file").slice(0,3).toUpperCase()) + '</span><div><b>' + esc(s.media_name || s.media_id) + '</b><span>' + esc(s.media_id) + '</span></div></div>';
  else inner = esc(s.text || "");
  return '<div class="msg out">'
    + '<div class="conv-avatar" style="width:30px;height:30px;flex:0 0 30px;font-size:11px;background:#07c160">发</div>'
    + '<div><div class="msg-name">外部系统 · 已真实发送</div>'
      + '<div class="bubble">' + inner + '</div>'
      + '<div class="msg-foot">' + fmtTime(s.sent_at) + (s.request_id ? " · " + esc(s.request_id) : "") + '</div>'
    + '</div>'
  + '</div>';
}

/* 事件流 */
function renderEvents(){
  const box = $("#eventList");
  const kw = ($("#eventFilter").value || "").trim().toLowerCase();
  const list = state.events.filter(ev=>{
    if (!kw) return true;
    const j = ev.json || {};
    return String(ev.headers && ev.headers["x-wecom-event"] || "").toLowerCase().includes(kw)
      || String(j.text || "").toLowerCase().includes(kw)
      || String(j.external_user_id || "").toLowerCase().includes(kw)
      || String(j.conversation_key || "").toLowerCase().includes(kw);
  });
  $("#eventSub").textContent = "共 " + state.events.length + " 条 · 通道 " + (state.sseState === "connected" ? "在线" : "未连接") + (state.relay && state.relay.secret_configured ? " · 签名校验开启" : "");
  if (!list.length){
    box.innerHTML = '<div class="empty"><b>暂无事件</b>' + (state.sseState === "connected" ? "在企业微信里发一条消息，回调会实时出现。" : "先启动回调转发器并创建订阅。") + '</div>';
    return;
  }
  box.innerHTML = list.slice(0, 80).map(ev=>{
    const j = ev.json || {};
    const type = String(ev.headers && ev.headers["x-wecom-event"] || (j.event_type || "unknown"));
    const sig = ev.signature_ok === true ? ["ok","已验签"] : ev.signature_ok === false ? ["bad","签名不匹配"] : ["gray","未校验"];
    const title = j.conversation_key ? convTitle(j.conversation_key) : "未知会话";
    return '<article class="ev">'
      + '<div class="ev-top"><span class="ev-type">' + esc(type) + '</span><span class="pill ' + sig[0] + '">' + sig[1] + '</span><span class="ev-time">' + fmtTime(ev.received_at) + '</span></div>'
      + '<div class="ev-title">' + esc(title) + (j.subject_id ? '<span class="mini-chip">' + esc(j.subject_id) + '</span>' : '') + '</div>'
      + '<div class="ev-text">' + esc(j.text || ("[" + (j.msg_type || "事件") + "]")) + '</div>'
      + '<div class="ev-meta">event_id ' + esc(ev.id) + (j.external_message_id ? ' · msgid ' + esc(j.external_message_id) : '') + '</div>'
      + '<div class="ev-actions">'
        + '<button data-act="ev-expand" data-id="' + esc(ev.id) + '">展开报文</button>'
        + (j.conversation_key ? '<button data-act="ev-select" data-key="' + esc(j.conversation_key) + '">选中会话</button>' : '')
        + '<button data-act="ev-copy" data-id="' + esc(ev.id) + '">复制 payload</button>'
      + '</div>'
      + '<div class="ev-body" id="ev-body-' + esc(ev.id) + '" hidden>'
        + '<h4>响应头 / 投递头</h4><pre class="json">' + jsonHtml(ev.headers || {}) + '</pre>'
        + '<h4 style="margin-top:6px">事件 payload</h4><pre class="json">' + jsonHtml(ev.json || ev.body || {}) + '</pre>'
      + '</div>'
    + '</article>';
  }).join("");
}

/* 发送目标 / 媒体 */
function renderSendConvOptions(){
  const sel = $("#sendConv");
  const prev = sel.value;
  if (!state.conversations.length){
    sel.innerHTML = '<option value="">（暂无会话，先收到一条真实消息）</option>';
    return;
  }
  sel.innerHTML = state.conversations.map(c => '<option value="' + esc(c.key) + '">' + esc(c.title) + " · " + esc(c.key) + '</option>').join("");
  if (prev && Array.from(sel.options).some(o => o.value === prev)) sel.value = prev;
  else if (state.activeConv) sel.value = state.activeConv;
}
function renderMediaOptions(){
  const sel = $("#sendMedia");
  const prev = sel.value;
  sel.innerHTML = '<option value="">（不发送媒体）</option>' + state.media.map(m => '<option value="' + esc(m.media_id) + '">' + esc(m.media_type) + " · " + esc(m.file_name) + '</option>').join("");
  if (prev && Array.from(sel.options).some(o => o.value === prev)) sel.value = prev;
  const rm = $("#replyMedia");
  const m = state.media.find(x => x.media_id === state.replyMediaId);
  rm.textContent = m ? ("媒体：" + m.file_name) : "无媒体";
  rm.className = m ? "media-on" : "";
  $('[data-act="clear-reply-media"]').hidden = !m;
}
function renderMediaList(){
  const box = $("#mediaList");
  if (!state.media.length){ box.innerHTML = '<div class="hint">还没有上传过媒体。</div>'; return; }
  box.innerHTML = '<div class="list">' + state.media.slice(0, 20).map(m =>
    '<div class="li"><div class="grow"><b>' + esc(m.file_name) + '</b><span>' + esc(m.media_type) + " · " + fmtSize(m.size) + " · " + esc(m.media_id) + '</span></div>'
      + '<button class="btn sm ghost" data-act="download-media" data-id="' + esc(m.media_id) + '" data-name="' + esc(m.file_name) + '">下载</button>'
      + '<button class="btn sm" data-act="use-media" data-id="' + esc(m.media_id) + '">用于发送</button>'
    + '</div>'
  ).join("") + '</div>';
}

/* 治理 */
function renderActions(){
  const box = $("#actionList");
  if (!state.actions.length){
    box.innerHTML = '<div class="hint">没有记录。创建一个主动推送或批量写入后，这里会出现待确认操作。</div>';
    $("#actionCount").textContent = "0 条";
    return;
  }
  const pending = state.actions.filter(a => a.status === "PENDING").length;
  $("#actionCount").textContent = state.actions.length + " 条 · " + pending + " 待确认";
  box.innerHTML = state.actions.map(a=>{
    const status = {
      PENDING:["warn","待确认"], EXECUTING:["info","执行中"], SUCCEEDED:["ok","已执行"],
      CANCELED:["gray","已取消"], EXPIRED:["gray","已过期"], FAILED:["bad","失败"],
    }[a.status] || ["gray", a.status];
    const left = a.expires_at ? Math.max(0, Math.floor((new Date(a.expires_at).getTime() - Date.now())/1000)) : 0;
    return '<div class="action-item ' + (a.status === "PENDING" ? "pending" : "") + '">'
      + '<div class="action-top"><span>' + esc(a.action || a.type || "操作") + '</span><span class="pill ' + status[0] + '">' + status[1] + '</span>'
        + '<span class="t">' + esc(shortId(a.action_id, 8)) + '</span></div>'
      + '<div class="action-desc">resource: ' + esc(a.resource || "-") + (a.status === "PENDING" ? " · 剩余 " + Math.ceil(left/60) + " 分钟" : "") + '</div>'
      + (a.error_code ? '<div class="action-desc" style="color:#b42318">' + esc(a.error_code) + '</div>' : '')
      + (a.status === "PENDING"
        ? '<div class="action-btns"><button class="btn primary sm" data-act="confirm-action" data-id="' + esc(a.action_id) + '">确认</button><button class="btn sm" data-act="cancel-action" data-id="' + esc(a.action_id) + '">取消</button></div>'
        : "")
      + '</div>';
  }).join("");
}
function renderBindings(){
  const box = $("#bindingList");
  if (!state.bindings.length){ box.innerHTML = '<div class="hint">暂无绑定。未绑定员工的入站消息会被服务拒绝。</div>'; return; }
  box.innerHTML = '<div class="list">' + state.bindings.map(b =>
    '<div class="li"><div class="grow"><b>' + esc(b.external_user_id) + '</b><span>subject_id: ' + esc(b.subject_id) + '</span></div>'
      + '<button class="x" data-act="del-binding" data-id="' + esc(b.id) + '">删除</button></div>'
  ).join("") + '</div>';
}
function renderSubs(){
  const box = $("#subList");
  $("#subCount").textContent = state.subscriptions.length + " 个";
  if (!state.subscriptions.length){ box.innerHTML = '<div class="hint">暂无订阅。没有订阅时，入站消息会停在 UNROUTED。</div>'; return; }
  const cb = ($("#callbackUrlInput").value || "").trim();
  box.innerHTML = '<div class="list">' + state.subscriptions.map(s => {
    const mine = normalizeUrl(s.url) === normalizeUrl(cb);
    return '<div class="li" style="' + (mine ? 'border-color:#c7efd8;background:#f5fcf8' : '') + '">'
      + '<div class="grow"><b>' + esc(s.url) + (mine ? ' <span class="mini-chip" style="background:#c7efd8;color:#067647">本机回调</span>' : '') + '</b>'
      + '<span>' + esc(shortId(s.id, 8)) + ' · ' + (s.event_types||[]).length + ' 类事件 · ' + (s.active ? "active" : "inactive") + '</span>'
      + '<div class="chips" style="margin-top:2px">' + (s.event_types||[]).map(t => '<span class="mini-chip">' + esc(String(t).split(".").slice(1).join(".")) + '</span>').join("") + '</div></div>'
      + '<button class="x" data-act="del-sub" data-id="' + esc(s.id) + '">删除</button></div>';
  }).join("") + '</div>';
}
function renderAcls(){
  const box = $("#aclList");
  if (!state.acls.length){ box.innerHTML = '<div class="hint">未配置 ACL 时，该能力不限制资源。</div>'; return; }
  box.innerHTML = '<div class="list">' + state.acls.map(a =>
    '<div class="li"><div class="grow"><b>' + esc(a.capability) + '</b><span>' + esc(a.caller) + " · " + esc(a.resource) + '</span></div>'
      + '<button class="x" data-act="del-acl" data-id="' + esc(a.id) + '">删除</button></div>'
  ).join("") + '</div>';
}
function renderAudit(){
  const box = $("#auditList");
  $("#auditCount").textContent = state.audit.length + " 条";
  if (!state.audit.length){ box.innerHTML = '<div class="hint">没有审计记录。</div>'; return; }
  box.innerHTML = state.audit.map(a=>{
    const cls = a.decision === "ALLOW" ? (a.result === "SUCCESS" ? "ok" : "warn") : "bad";
    return '<details class="audit-item">'
      + '<summary><span class="t">' + esc(fmtTime(a.created_at || Date.now())) + '</span>'
        + '<span class="a">' + esc(a.action) + '</span>'
        + '<span class="pill ' + cls + '">' + esc(a.decision) + '</span>'
        + '<span class="r">' + esc(a.resource || "-") + '</span>'
        + '<span class="ms">' + esc(a.latency_ms || 0) + 'ms</span></summary>'
      + '<pre class="json">' + jsonHtml(a) + '</pre>'
    + '</details>';
  }).join("");
}
function renderStatus(){
  const box = $("#statusGrid");
  if (!state.status){
    box.innerHTML = '<div class="hint">连接服务后加载。</div>';
    $("#alertList").innerHTML = "";
    return;
  }
  const stats = state.status.stats || {};
  const inbound = stats.inbound || {};
  const delivery = stats.delivery || {};
  const outbound = stats.outbound || {};
  const pendingActions = state.actions.filter(a => a.status === "PENDING").length;
  const cards = [
    [inbound.PENDING || 0, "入站队列"],
    [inbound.UNROUTED || 0, "UNROUTED"],
    [delivery.DEAD || 0, "投递死信"],
    [outbound.DEAD || 0, "出站死信"],
    [pendingActions, "待确认"],
    [stats.subscriptions || 0, "活跃订阅"],
  ];
  box.innerHTML = cards.map(([n,l]) => '<div class="stat"><div class="n">' + n + '</div><div class="l">' + l + '</div></div>').join("");
  const alerts = state.status.alerts || [];
  $("#alertList").innerHTML = alerts.length
    ? alerts.map(a => '<div class="banner ' + (a.severity === "critical" || a.severity === "warning" ? "warn" : "") + '">' + esc(a.message || a.text || a) + '</div>').join("")
    : '<div class="banner ok">无告警</div>';
  $("#metricsText").textContent = state.metricsText || "—";
}
function renderDeliveries(){
  const box = $("#deliveryList");
  if (!state.deliveries.length){ box.innerHTML = '<div class="hint">没有匹配的投递记录。</div>'; return; }
  box.innerHTML = '<div class="list">' + state.deliveries.map(d =>
    '<div class="li"><div class="grow"><b>' + esc(d.event_type) + ' · ' + esc(d.status) + '</b>'
      + '<span>attempts ' + esc(d.attempts) + '/' + esc(d.max_attempts) + (d.last_error ? " · " + esc(d.last_error) : "") + '</span>'
      + '<span>' + esc(d.id) + '</span></div>'
      + (d.status === "DEAD" ? '<button class="btn sm" data-act="replay-delivery" data-id="' + esc(d.id) + '">重放</button>' : '')
    + '</div>'
  ).join("") + '</div>';
}
function renderOutbound(){
  const box = $("#outboundList");
  if (!state.outboundJobs.length){ box.innerHTML = '<div class="hint">出站重试队列为空。</div>'; return; }
  box.innerHTML = '<div class="list">' + state.outboundJobs.map(j =>
    '<div class="li"><div class="grow"><b>' + esc(j.status) + ' · ' + esc(j.last_error || "等待重试") + '</b><span>' + esc(j.conversation_key) + '</span></div>'
      + (j.status !== "SUCCEEDED" ? '<button class="btn sm" data-act="replay-outbound" data-id="' + esc(j.id) + '">重放</button>' : '')
    + '</div>'
  ).join("") + '</div>';
}
function renderMcpTools(){
  const box = $("#toolList");
  $("#mcpStatus").textContent = state.mcpStatus;
  if (!state.mcpTools.length){
    box.innerHTML = '<div class="hint">点上方 tools/list 拉取当前 scope 下可用的工具。</div>';
    return;
  }
  box.innerHTML = state.mcpTools.map(t =>
    '<div class="tool-card ' + (state.mcpSelected === t.name ? "active" : "") + '" data-act="select-tool" data-name="' + esc(t.name) + '">'
      + '<div class="tool-name">' + esc(t.name) + '</div>'
      + '<div class="tool-desc">' + esc(t.description || "") + '</div>'
    + '</div>'
  ).join("");
}
function updateCounts(){
  $("#eventCount").textContent = state.events.length;
  $("#sentCount").textContent = state.sent.length;
  $("#convCount").textContent = state.conversations.length;
  $("#tabEventN").textContent = state.events.length;
  $("#subCount").textContent = state.subscriptions.length + " 个";
}

/* =========================================================================
   刷新
   ========================================================================= */
async function refreshSubs(silent){
  if (!state.connected) return;
  const r = await api("GET","/v1/subscriptions", undefined, { silent });
  if (r.status === 200) state.subscriptions = r.data.items || [];
  renderSubs(); renderRelayCard();
}
async function refreshActions(silent){
  if (!state.connected) return;
  const status = $("#actionStatus").value || "PENDING";
  const r = await api("GET","/v1/actions?status=" + encodeURIComponent(status) + "&limit=100", undefined, { silent });
  if (r.status === 200) state.actions = r.data.items || [];
  renderActions();
}
async function refreshBindings(silent){
  if (!state.connected) return;
  const r = await api("GET","/v1/bindings", undefined, { silent });
  if (r.status === 200) state.bindings = r.data.items || [];
  renderBindings();
}
async function refreshAcls(silent){
  if (!state.connected) return;
  const r = await api("GET","/v1/resource-acls", undefined, { silent });
  if (r.status === 200) state.acls = r.data.items || [];
  renderAcls();
}
async function refreshAudit(silent){
  if (!state.connected) return;
  const q = new URLSearchParams();
  const action = $("#auditAction").value.trim();
  const decision = $("#auditDecision").value;
  const rid = $("#auditRequestId").value.trim();
  if (action) q.set("action", action);
  if (decision) q.set("decision", decision);
  if (rid) q.set("request_id", rid);
  q.set("limit", "60");
  const r = await api("GET","/v1/audit?" + q.toString(), undefined, { silent });
  if (r.status === 200) state.audit = r.data.items || [];
  renderAudit();
}
async function refreshStatus(silent){
  if (!state.connected) return;
  const r = await api("GET","/v1/status", undefined, { silent });
  if (r.status === 200) state.status = r.data;
  const m = await api("GET","/metrics", undefined, { silent });
  if (m.status === 200) state.metricsText = m.data.text || m.data.raw || JSON.stringify(m.data);
  renderStatus();
}
async function refreshDeliveries(silent){
  if (!state.connected) return;
  const status = $("#deliveryStatus").value || "DEAD";
  const r = await api("GET","/v1/deliveries?status=" + encodeURIComponent(status) + "&limit=50", undefined, { silent });
  if (r.status === 200) state.deliveries = r.data.items || [];
  renderDeliveries();
}
async function refreshOutbound(silent){
  if (!state.connected) return;
  const r = await api("GET","/v1/outbound-jobs?status=ALL&limit=50", undefined, { silent });
  if (r.status === 200) state.outboundJobs = r.data.items || [];
  renderOutbound();
}

/* =========================================================================
   订阅 / 回调
   ========================================================================= */
function normalizeUrl(u){ return String(u || "").trim().replace(/\\/+$/, "").toLowerCase(); }
function currentCallbackUrl(){
  return ($("#callbackUrlInput").value || "").trim();
}
async function setupSubscription(force){
  if (!state.connected){ toast("请先连接能力服务","warn"); return; }
  const cb = currentCallbackUrl();
  if (!cb){ toast("请填写订阅回调地址","warn"); return; }
  const existing = state.subscriptions.filter(s => normalizeUrl(s.url) === normalizeUrl(cb));
  if (existing.length){
    if (!force){
      toast("该回调地址已有订阅；需要重新生成签名 secret 时点「重建订阅」","warn");
      return;
    }
    for (const s of existing) await api("DELETE","/v1/subscriptions/" + s.id, undefined, { silent:true });
  }
  const secret = randomSecret();
  const r = await api("POST","/v1/subscriptions", {
    url: cb,
    secret,
    event_types: ALL_EVENTS,
  });
  if (r.status !== 201 && r.status !== 200){
    const msg = r.data && r.data.message || "创建订阅失败";
    toast(msg, "err");
    return;
  }
  try {
    await fetch(relayBase() + "/relay/secret", {
      method:"POST",
      headers:{ "Content-Type":"application/json" },
      body: JSON.stringify({ secret }),
    });
    toast("已创建订阅，并启用回调签名校验","ok");
  } catch {
    toast("订阅已创建，但转发器未启动，签名校验未启用","warn");
  }
  await refreshSubs(true);
  loadRelayInfo();
}
function randomSecret(){
  const bytes = new Uint8Array(24);
  (crypto.getRandomValues ? crypto : { getRandomValues:(a)=>{ for(let i=0;i<a.length;i++) a[i]=Math.floor(Math.random()*256); return a; } }).getRandomValues(bytes);
  return Array.from(bytes, b => b.toString(16).padStart(2,"0")).join("");
}

/* =========================================================================
   发送
   ========================================================================= */
async function sendReply(){
  const c = activeConversation();
  if (!c){ toast("先选择一个会话","warn"); return; }
  const text = $("#replyText").value.trim();
  const media = state.media.find(m => m.media_id === state.replyMediaId);
  if (!text && !media){ toast("请输入文本或选择媒体","warn"); return; }
  if (text && media){ toast("文本与媒体只能二选一","warn"); return; }
  const idem = $("#replyIdem").value.trim();
  let r;
  if (c.kind === "kf"){
    const body = { open_kf_id:c.kfId, external_user_id:c.userId };
    if (media){ body.media_id = media.media_id; body.media_type = media.media_type; }
    else body.text = text;
    if (idem) body.idempotency_key = idem;
    r = await api("POST","/v1/kf/messages", body);
  } else {
    const body = { conversation_key:c.key };
    if (media){ body.media_id = media.media_id; body.media_type = media.media_type; }
    else body.text = text;
    if (idem) body.idempotency_key = idem;
    r = await api("POST","/v1/messages", body);
  }
  if (r.status === 200){
    recordSent({
      conversation_key:c.key,
      text: media ? "" : text,
      media_id: media ? media.media_id : "",
      media_type: media ? media.media_type : "",
      media_name: media ? media.file_name : "",
      kind: media ? "media" : "text",
      request_id: r.data && r.data.request_id,
    });
    $("#replyText").value = "";
    $("#replyIdem").value = "";
    state.replyMediaId = "";
    renderMediaOptions();
    toast("已真实发送到企业微信","ok");
  } else {
    toast((r.data && r.data.code || "发送失败") + "：" + (r.data && r.data.message || ""),"err");
  }
}
function recordSent(data){
  state.sent.unshift(Object.assign({ id:uid("sent"), sent_at:Date.now() }, data));
  state.sent = state.sent.slice(0, 300);
  LS.set("sent", state.sent);
  rebuildConversations();
  renderAll();
}
async function sendFromPanel(){
  const ck = $("#sendConv").value;
  if (!ck){ toast("请选择一个会话","warn"); return; }
  const text = $("#sendText").value.trim();
  const mediaId = $("#sendMedia").value;
  const idem = $("#sendIdem").value.trim();
  if (!text && !mediaId){ toast("输入文本或选择媒体","warn"); return; }
  if (text && mediaId){ toast("文本与媒体只能二选一","warn"); return; }
  const media = state.media.find(m => m.media_id === mediaId);
  const conv = state.conversations.find(c => c.key === ck);
  let r;
  if (conv && conv.kind === "kf"){
    const body = { open_kf_id:conv.kfId, external_user_id:conv.userId };
    if (media){ body.media_id = media.media_id; body.media_type = media.media_type; }
    else body.text = text;
    if (idem) body.idempotency_key = idem;
    r = await api("POST","/v1/kf/messages", body);
  } else {
    const body = { conversation_key:ck };
    if (media){ body.media_id = media.media_id; body.media_type = media.media_type; }
    else body.text = text;
    if (idem) body.idempotency_key = idem;
    r = await api("POST","/v1/messages", body);
  }
  if (r.status === 200){
    recordSent({
      conversation_key: ck, text: media ? "" : text,
      media_id: media ? media.media_id : "", media_type: media ? media.media_type : "",
      media_name: media ? media.file_name : "", kind: media ? "media" : "text",
      request_id: r.data && r.data.request_id,
    });
    toast("已发送","ok");
  } else {
    toast((r.data && r.data.code || "发送失败") + "：" + (r.data && r.data.message || ""),"err");
  }
}
async function sendCard(){
  const ck = $("#sendConv").value;
  if (!ck){ toast("请选择一个会话","warn"); return; }
  let card;
  try { card = JSON.parse($("#cardJson").value); }
  catch { toast("卡片 JSON 格式错误","err"); return; }
  const r = await api("POST","/v1/messages/card", { conversation_key:ck, template_card:card, idempotency_key:"card-" + Date.now() });
  if (r.status === 200){
    recordSent({ conversation_key:ck, kind:"card", card, request_id:r.data && r.data.request_id });
    toast("卡片已发送","ok");
  } else {
    toast((r.data && r.data.code || "发送失败") + "：" + (r.data && r.data.message || ""),"err");
  }
}
async function sendPush(){
  const users = splitList($("#pushUsers").value);
  const depts = splitList($("#pushDepts").value).map(Number).filter(n => Number.isFinite(n));
  const tags = splitList($("#pushTags").value).map(Number).filter(n => Number.isFinite(n));
  const chats = splitList($("#pushChats").value);
  const text = $("#pushText").value.trim();
  if (!users.length && !depts.length && !tags.length && !chats.length){ toast("至少填一个推送目标","warn"); return; }
  if (!text){ toast("推送内容不能为空","warn"); return; }
  const r = await api("POST","/v1/messages/push", {
    users, departments:depts, tags, chat_ids:chats, text,
    idempotency_key: $("#pushIdem").value.trim() || ("push-" + Date.now()),
  });
  if (r.status === 409){
    toast("已创建待确认操作：" + (r.data.action_id || ""),"warn");
    refreshActions(true);
  } else if (r.status === 200){
    toast("推送已执行","ok");
  } else {
    toast((r.data && r.data.code || "推送失败") + "：" + (r.data && r.data.message || ""),"err");
  }
}
function splitList(v){ return String(v || "").split(/[,，\\s]+/).map(s => s.trim()).filter(Boolean); }

/* =========================================================================
   能力
   ========================================================================= */
function renderDirResult(r){
  const box = $("#dirResult");
  if (r.status !== 200){
    box.innerHTML = '<div class="banner warn">' + esc((r.data && r.data.code) || "查询失败") + " · " + esc((r.data && r.data.message) || "") + '</div>';
    return;
  }
  const items = Array.isArray(r.data.items) ? r.data.items : [];
  if (!items.length){ box.innerHTML = '<div class="hint">没有匹配结果</div>'; return; }
  box.innerHTML = items.map(item => {
    if (item.userid){
      const dept = Array.isArray(item.department_ids) && item.department_ids.length ? item.department_ids.join(",") : "-";
      return '<div class="row" style="align-items:center;border-bottom:1px dashed var(--line);padding:5px 0">'
        + '<div style="flex:1;min-width:0"><b>' + esc(item.name || "-") + '</b> <code>' + esc(item.userid) + '</code>'
        + '<div class="hint" style="margin:2px 0 0">部门 ' + esc(dept) + (item.position ? " · " + esc(item.position) : "") + '</div></div>'
        + '<button class="btn sm" data-act="dir-pick" data-user="' + esc(item.userid) + '" data-name="' + esc(item.name || item.userid) + '">发消息</button>'
        + '</div>';
    }
    return '<div class="row" style="padding:4px 0;border-bottom:1px dashed var(--line)"><div><b>' + esc(item.name || "-") + '</b> <code>' + esc(item.id) + '</code></div></div>';
  }).join("");
}
async function dirSearch(){
  const q = $("#dirQuery").value.trim();
  const path = "/v1/directory/users?limit=20" + (q ? "&query=" + encodeURIComponent(q) : "");
  renderDirResult(await api("GET", path));
}
async function dirDepartments(){ renderDirResult(await api("GET","/v1/directory/departments")); }
async function dirTags(){ renderDirResult(await api("GET","/v1/directory/tags")); }
async function dirPick(userid, name){
  const text = prompt("发给 " + name + " 的消息内容：", "【测试】来自能力服务的消息");
  if (!text || !text.trim()) return;
  const r = await api("POST","/v1/messages", {
    to_user_id: userid,
    text: text.trim(),
    idempotency_key: "dir-" + Date.now(),
  });
  toast(r.status === 200 ? "已发送给 " + name : ((r.data && r.data.message) || "发送失败"), r.status === 200 ? "ok" : "err");
}

async function sheetQuery(){
  const doc_id = $("#sheetDoc").value.trim();
  const sheet_title = $("#sheetTitle").value.trim();
  if (!doc_id || !sheet_title){ toast("doc_id 与 sheet_title 必填","warn"); return; }
  const body = { doc_id, sheet_title, limit: Number($("#sheetLimit").value) || 20 };
  const fields = splitList($("#sheetFields").value);
  if (fields.length) body.field_titles = fields;
  if ($("#sheetCursor").value.trim()) body.cursor = $("#sheetCursor").value.trim();
  try { if ($("#sheetFilter").value.trim()) body.filter = JSON.parse($("#sheetFilter").value); } catch { toast("filter JSON 格式错误","err"); return; }
  try { if ($("#sheetSort").value.trim()) body.sort = JSON.parse($("#sheetSort").value); } catch { toast("sort JSON 格式错误","err"); return; }
  const r = await api("POST","/v1/smartsheet/query", body);
  if (r.status !== 200){
    $("#sheetResult").innerHTML = '<div class="banner warn">' + esc((r.data && r.data.code) || "查询失败") + " · " + esc((r.data && r.data.message) || "") + '</div>';
    return;
  }
  const rows = r.data.records || [];
  if (!rows.length){ $("#sheetResult").innerHTML = '<div class="hint">没有记录。</div>'; return; }
  const keys = Array.from(new Set(rows.flatMap(rec => Object.keys(rec.values || {}))));
  $("#sheetResult").innerHTML = '<div class="hint">返回 ' + rows.length + ' 条' + (r.data.next_cursor ? " · 有下一页" : "") + '</div>'
    + '<div style="overflow:auto"><table style="width:100%;border-collapse:collapse;font-size:9.5px">'
      + '<thead><tr><th style="text-align:left;color:#98a2b3;padding:3px 4px;border-bottom:1px solid #eef1f5">record_id</th>'
      + keys.map(k => '<th style="text-align:left;color:#98a2b3;padding:3px 4px;border-bottom:1px solid #eef1f5">' + esc(k) + '</th>').join("")
      + '</tr></thead><tbody>'
      + rows.map(rec => '<tr><td style="padding:3px 4px;border-bottom:1px solid #f4f6f9;font-family:var(--mono);color:#98a2b3">' + esc(rec.record_id) + '</td>'
        + keys.map(k => '<td style="padding:3px 4px;border-bottom:1px solid #f4f6f9;color:#475467">' + esc(rec.values && rec.values[k] != null ? rec.values[k] : "-") + '</td>').join("") + '</tr>').join("")
      + '</tbody></table></div>';
}
async function sheetUpsert(){
  const doc_id = $("#sheetDoc").value.trim();
  const sheet_title = $("#sheetTitle").value.trim();
  const idempotency_key = $("#upsertIdem").value.trim();
  if (!doc_id || !sheet_title || !idempotency_key){ toast("doc_id、sheet_title、幂等键必填","warn"); return; }
  let values;
  try { values = JSON.parse($("#upsertValues").value); } catch { toast("values JSON 格式错误","err"); return; }
  const body = { doc_id, sheet_title, values, idempotency_key };
  if ($("#upsertRecordId").value.trim()) body.record_id = $("#upsertRecordId").value.trim();
  const r = await api("POST","/v1/smartsheet/upsert", body);
  if (r.status === 200) toast((r.data.created ? "新增" : "更新") + "成功：" + (r.data.record_id || ""),"ok");
  else toast((r.data && r.data.code || "写入失败") + "：" + (r.data && r.data.message || ""),"err");
}
async function sheetBatch(){
  const doc_id = $("#sheetDoc").value.trim();
  const sheet_title = $("#sheetTitle").value.trim();
  if (!doc_id || !sheet_title){ toast("doc_id 与 sheet_title 必填","warn"); return; }
  let items;
  try { items = JSON.parse($("#batchItems").value); } catch { toast("items JSON 格式错误","err"); return; }
  const r = await api("POST","/v1/smartsheet/batch-upsert", { doc_id, sheet_title, items, idempotency_key:"batch-" + Date.now() });
  if (r.status === 409){ toast("已创建待确认批量写入：" + (r.data.action_id || ""),"warn"); refreshActions(true); }
  else if (r.status === 200) toast("批量写入已执行","ok");
  else toast((r.data && r.data.code || "失败") + "：" + (r.data && r.data.message || ""),"err");
}
async function docRead(){
  const id = $("#docId").value.trim();
  if (!id){ toast("请填写 doc_id","warn"); return; }
  const r = await api("GET","/v1/docs/" + encodeURIComponent(id));
  if (r.status !== 200){
    $("#docResult").innerHTML = '<div class="banner warn">' + esc((r.data && r.data.code) || "读取失败") + " · " + esc((r.data && r.data.message) || "") + '</div>';
    return;
  }
  $("#docResult").innerHTML = '<div class="kv"><b>' + esc(r.data.title || id) + '</b></div>'
    + '<pre class="json" style="max-height:300px">' + esc(r.data.content || "") + '</pre>';
}
async function kfState(){
  const q = "?open_kf_id=" + encodeURIComponent($("#kfId").value.trim()) + "&external_user_id=" + encodeURIComponent($("#kfUser").value.trim());
  const r = await api("GET","/v1/kf/state" + q);
  $("#kfResult").innerHTML = '<pre class="json">' + jsonHtml(r.data) + '</pre>';
}
async function kfSend(){
  const body = { open_kf_id:$("#kfId").value.trim(), external_user_id:$("#kfUser").value.trim(), text:$("#kfText").value };
  const r = await api("POST","/v1/kf/messages", body);
  if (r.status === 200){ toast("客服消息已发送","ok"); $("#kfResult").innerHTML = '<pre class="json">' + jsonHtml(r.data) + '</pre>'; }
  else toast((r.data && r.data.message) || "发送失败","err");
}
async function kfHandoff(){
  const body = { open_kf_id:$("#kfId").value.trim(), external_user_id:$("#kfUser").value.trim() };
  if ($("#kfServicer").value.trim()) body.servicer_user_id = $("#kfServicer").value.trim();
  const r = await api("POST","/v1/kf/handoff", body);
  $("#kfResult").innerHTML = '<pre class="json">' + jsonHtml(r.data) + '</pre>';
  if (r.status === 200) toast("已转人工","ok");
}
async function botSend(){
  const body = { chat_type:$("#botType").value, chat_id:$("#botChatId").value.trim(), text:$("#botText").value };
  const r = await api("POST","/v1/bot/messages", body);
  if (r.status === 200) toast("机器人消息已发送","ok");
  else toast((r.data && r.data.message) || "发送失败","err");
}

/* =========================================================================
   媒体
   ========================================================================= */
function pickFile(input, onFile){
  input.value = "";
  input.onchange = async ()=>{
    const file = input.files && input.files[0];
    if (!file) return;
    if (file.size > 20 * 1024 * 1024){ toast("文件超过 20MB 上限","err"); return; }
    try { await onFile(file); } catch (err){ toast(String(err && err.message || err),"err"); }
  };
  input.click();
}
function fileToBase64(file){
  return new Promise((resolve, reject)=>{
    const r = new FileReader();
    r.onload = ()=>{ const s = String(r.result); resolve(s.includes(",") ? s.slice(s.indexOf(",")+1) : s); };
    r.onerror = reject;
    r.readAsDataURL(file);
  });
}
function mediaTypeOf(file){
  if (file.type.startsWith("image/")) return "image";
  if (file.type.startsWith("audio/")) return "voice";
  if (file.type.startsWith("video/")) return "video";
  return "file";
}
async function uploadMedia(file){
  const content_base64 = await fileToBase64(file);
  const type = mediaTypeOf(file);
  const r = await api("POST","/v1/media/upload", { media_type:type, file_name:file.name, content_base64 });
  if (r.status !== 200) throw new Error((r.data && r.data.message) || "上传失败");
  const m = { media_id:r.data.media_id, media_type:r.data.media_type || type, file_name:file.name, size:file.size || 0, uploaded_at:Date.now() };
  state.media.unshift(m);
  state.media = state.media.slice(0, 50);
  LS.set("media", state.media);
  renderMediaOptions(); renderMediaList();
  toast("媒体上传成功：" + m.media_id,"ok");
  return m;
}
async function downloadMedia(id, name){
  if (!id) return;
  try {
    const res = await fetch(baseUrl() + "/v1/media/" + encodeURIComponent(id), { headers: authHeaders() });
    if (!res.ok){
      const t = await res.text();
      toast("下载失败：" + res.status + " " + t.slice(0,80),"err");
      return;
    }
    const blob = await res.blob();
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = name || ("media_" + id);
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(()=>URL.revokeObjectURL(url), 5000);
  } catch (err){
    toast("下载失败：" + String(err && err.message || err),"err");
  }
}

/* =========================================================================
   MCP
   ========================================================================= */
async function mcpRequest(method, params){
  state.rpcId = (state.rpcId || 0) + 1;
  const body = { jsonrpc:"2.0", id:state.rpcId, method };
  if (params !== undefined) body.params = params;
  const r = await api("POST","/mcp", body);
  state.mcpResult = r;
  $("#mcpResult").innerHTML = jsonHtml(r.data);
  return r;
}
async function mcpInit(){
  const r = await mcpRequest("initialize", {
    protocolVersion:"2024-11-05",
    capabilities:{},
    clientInfo:{ name:"wecom-external-console", version:"1.0.0" },
  });
  if (r.status === 200 && r.data.result){
    state.mcpStatus = "已初始化 · " + (r.data.result.serverInfo ? r.data.result.serverInfo.name : "MCP Server");
    toast("MCP 初始化成功","ok");
  } else {
    state.mcpStatus = "初始化失败";
    toast("MCP 初始化失败：" + (r.data && r.data.message || ""),"err");
  }
  renderMcpTools();
}
async function mcpList(silent){
  const r = await mcpRequest("tools/list", {});
  if (r.status === 200 && r.data.result){
    state.mcpTools = r.data.result.tools || [];
    state.mcpStatus = "已加载 " + state.mcpTools.length + " 个工具";
  } else if (!silent){
    state.mcpStatus = "tools/list 失败";
  }
  renderMcpTools();
}
async function mcpCall(){
  if (!state.mcpSelected){ toast("先选择一个工具","warn"); return; }
  let args;
  try { args = JSON.parse($("#mcpArgs").value || "{}"); }
  catch { toast("参数不是合法 JSON","err"); return; }
  const r = await mcpRequest("tools/call", { name:state.mcpSelected, arguments:args });
  if (r.status === 200 && r.data.result && r.data.result.isError) toast("工具返回错误，详见响应","err");
  else if (r.status === 200) toast("工具调用完成","ok");
}
function fillMcpSample(){
  const tool = state.mcpTools.find(t => t.name === state.mcpSelected);
  if (!tool){ toast("先选择工具","warn"); return; }
  const conv = state.activeConv || (state.conversations[0] && state.conversations[0].key) || "";
  const media = state.media[0];
  const samples = {
    wecom_message_send: { conversation_key:conv, text:"收到，已为你处理", idempotency_key:"mcp-msg-" + Date.now() },
    wecom_message_send_media: { conversation_key:conv, media_id:media ? media.media_id : "", media_type:media ? media.media_type : "image", idempotency_key:"mcp-media-" + Date.now() },
    wecom_message_send_card: { conversation_key:conv, template_card:{ card_type:"text_notice", main_title:{ title:"通知", desc:"来自 MCP" }, sub_title_text:"这是一条卡片消息" } },
    wecom_media_upload: { media_type:"image", file_name:"demo.png", content_base64:"" },
    wecom_message_push: { users:["zhangsan"], text:"全员提醒：本周五截止报销", idempotency_key:"mcp-push-" + Date.now() },
    wecom_smartsheet_query: { doc_id:"", sheet_title:"", limit:20 },
    wecom_smartsheet_upsert: { doc_id:"", sheet_title:"", values:{ "标题":"来自 MCP" }, idempotency_key:"mcp-up-" + Date.now() },
    wecom_smartsheet_batch_upsert: { doc_id:"", sheet_title:"", items:[{ values:{ "标题":"来自 MCP 批量" } }], idempotency_key:"mcp-batch-" + Date.now() },
    wecom_doc_read: { doc_id:"" },
    wecom_kf_state: { open_kf_id:"", external_user_id:"" },
    wecom_kf_send: { open_kf_id:"", external_user_id:"", text:"您好" },
    wecom_kf_handoff: { open_kf_id:"", external_user_id:"", servicer_user_id:"" },
  };
  $("#mcpArgs").value = JSON.stringify(samples[tool.name] || {}, null, 2);
}

/* =========================================================================
   交互
   ========================================================================= */
function openSettings(open){
  $("#settings").hidden = !open;
}
function setTab(name){
  state.tab = name;
  $$("#tabs button").forEach(b => b.classList.toggle("active", b.dataset.tab === name));
  $$("[data-panel]").forEach(p => { p.hidden = p.dataset.panel !== name; });
  $("#consoleBody").scrollTop = 0;
}
document.addEventListener("change", (e)=>{
  if (e.target.id === "actionStatus") refreshActions();
  if (e.target.id === "deliveryStatus") refreshDeliveries();
});
document.addEventListener("input", (e)=>{
  if (e.target.id === "eventFilter") renderEvents();
  if (e.target.id === "replyText"){
    e.target.style.height = "auto";
    e.target.style.height = Math.min(e.target.scrollHeight, 130) + "px";
  }
});
document.addEventListener("keydown", (e)=>{
  if (e.target.id === "replyText" && e.key === "Enter" && !e.shiftKey){
    e.preventDefault();
    sendReply();
  }
});
document.addEventListener("click", async (e)=>{
  const el = e.target.closest("[data-act]");
  if (!el) return;
  const act = el.dataset.act;
  try {
    switch (act){
      case "toggle-settings": openSettings($("#settings").hidden); break;
      case "open-help": $("#helpModal").hidden = false; break;
      case "close-help": $("#helpModal").hidden = true; break;
      case "save-cfg": readCfgFromForm(); toast("配置已保存","ok"); break;
      case "connect": await connect(); break;
      case "quick-setup": {
        openSettings(true);
        if (!state.connected){
          const ok = await connect();
          if (!ok) return;
        }
        if (state.cfg.eventSource === "relay") await setupSubscription(false);
        else toast("已连接，事件流会自动刷新", "ok");
        break;
      }
      case "reload-relay": {
        readCfgFromForm();
        if (state.cfg.eventSource === "relay") await loadRelayInfo();
        startEventSource();
        toast(state.cfg.eventSource === "poll" ? "已重启服务端轮询" : "已重连回调通道","ok");
        break;
      }
      case "reset-callback": {
        if (state.relay && state.relay.callback_url) $("#callbackUrlInput").value = state.relay.callback_url;
        renderRelayCard();
        break;
      }
      case "setup-sub": await setupSubscription(true); break;
      case "refresh-sub": await refreshSubs(); renderRelayCard(); break;
      case "clear-events": {
        if (state.cfg.eventSource === "relay" && !confirm("清空转发器里的事件缓存？能力服务侧的审计与死信不受影响。")) return;
        if (state.cfg.eventSource === "relay"){
          try { await fetch(relayBase() + "/relay/clear", { method:"POST" }); } catch {}
        }
        state.eventCutoff = Date.now();
        state.events = [];
        rebuildConversations();
        renderAll();
        break;
      }
      case "select-conv": selectConv(el.dataset.key); break;
      case "copy-conv-key": {
        const c = activeConversation();
        if (c) copy(c.key); else toast("没有选中会话","warn");
        break;
      }
      case "tab": setTab(el.dataset.tab); break;
      case "toggle-drawer": $("#apiDrawer").classList.toggle("open"); break;

      case "ev-expand": {
        const body = document.getElementById("ev-body-" + el.dataset.id);
        if (body) body.hidden = !body.hidden;
        break;
      }
      case "ev-select": selectConv(el.dataset.key); setTab("events"); break;
      case "ev-copy": {
        const ev = state.events.find(x => x.id === el.dataset.id);
        if (ev) copy(JSON.stringify(ev.json || ev.body, null, 2));
        break;
      }
      case "event-raw": {
        const ev = state.events.find(x => x.id === el.dataset.id);
        if (!ev) break;
        setTab("events");
        $("#eventFilter").value = "";
        renderEvents();
        const body = document.getElementById("ev-body-" + ev.id);
        if (body) body.hidden = false;
        toast("已在右侧展开该事件的原始报文");
        break;
      }
      case "refresh-events": loadRelayInfo(); break;

      case "send-reply": await sendReply(); break;
      case "pick-reply-media": {
        const input = $("#replyMediaPicker");
        pickFile(input, async (file)=>{
          const m = await uploadMedia(file);
          state.replyMediaId = m.media_id;
          renderMediaOptions();
        });
        break;
      }
      case "clear-reply-media": state.replyMediaId = ""; renderMediaOptions(); break;
      case "send-panel": await sendFromPanel(); break;
      case "pick-send-media": {
        pickFile($("#mediaPicker"), async (file)=>{
          const m = await uploadMedia(file);
          renderMediaOptions();
          $("#sendMedia").value = m.media_id;
        });
        break;
      }
      case "send-card": await sendCard(); break;
      case "fill-card-text": {
        $("#cardJson").value = JSON.stringify({
          card_type:"text_notice",
          main_title:{ title:"通知", desc:"企微能力服务" },
          sub_title_text:"这是一条文本通知卡片。",
          horizontal_content_list:[{ keyname:"发起方", value:"外部系统" }],
          jump_list:[{ type:1, title:"查看详情", url:"https://example.com" }],
          card_action:{ type:1, url:"https://example.com" },
        }, null, 2);
        break;
      }
      case "fill-card-button": {
        $("#cardJson").value = JSON.stringify({
          card_type:"button_interaction",
          main_title:{ title:"请选择", desc:"企微能力服务" },
          sub_title_text:"点击按钮后，回调会以 template_card.event 事件回到外部系统。",
          button_list:[
            { text:"同意", style:1, key:"agree" },
            { text:"拒绝", style:2, key:"reject" },
          ],
        }, null, 2);
        break;
      }
      case "send-push": await sendPush(); break;

      case "sheet-query": await sheetQuery(); break;
      case "dir-search": await dirSearch(); break;
      case "dir-departments": await dirDepartments(); break;
      case "dir-tags": await dirTags(); break;
      case "dir-pick": await dirPick(el.dataset.user, el.dataset.name); break;
      case "sheet-upsert": await sheetUpsert(); break;
      case "sheet-batch": await sheetBatch(); break;
      case "doc-read": await docRead(); break;
      case "kf-state": await kfState(); break;
      case "kf-send": await kfSend(); break;
      case "kf-handoff": await kfHandoff(); break;
      case "bot-send": await botSend(); break;
      case "pick-media": pickFile($("#mediaPicker"), async (file)=>{ await uploadMedia(file); }); break;
      case "download-media": await downloadMedia(el.dataset.id, el.dataset.name); break;
      case "use-media": {
        setTab("send");
        renderMediaOptions();
        $("#sendMedia").value = el.dataset.id;
        toast("已选中媒体，选择会话后发送");
        break;
      }

      case "refresh-actions": await refreshActions(); break;
      case "confirm-action": {
        const r = await api("POST","/v1/actions/" + el.dataset.id + "/confirm");
        toast(r.status === 200 ? "已确认执行" : ((r.data && r.data.message) || "确认失败"), r.status === 200 ? "ok" : "err");
        await refreshActions(true);
        break;
      }
      case "cancel-action": {
        const r = await api("POST","/v1/actions/" + el.dataset.id + "/cancel");
        toast(r.status === 200 ? "已取消" : ((r.data && r.data.message) || "取消失败"), r.status === 200 ? "ok" : "err");
        await refreshActions(true);
        break;
      }
      case "add-binding": {
        const r = await api("POST","/v1/bindings", { external_user_id:$("#bindExt").value.trim(), subject_id:$("#bindSubj").value.trim() });
        if (r.status === 201 || r.status === 200){ toast("绑定成功","ok"); $("#bindExt").value=""; $("#bindSubj").value=""; }
        else toast((r.data && r.data.message) || "绑定失败","err");
        await refreshBindings(true);
        break;
      }
      case "del-binding": {
        const r = await api("DELETE","/v1/bindings/" + el.dataset.id);
        toast(r.status === 200 ? "已删除" : ((r.data && r.data.message) || "删除失败"), r.status === 200 ? "ok" : "err");
        await refreshBindings(true);
        break;
      }
      case "refresh-bindings": await refreshBindings(); break;
      case "add-sub": {
        const types = splitList($("#subTypes").value);
        const body = { url:$("#subUrl").value.trim() };
        if ($("#subSecret").value.trim()) body.secret = $("#subSecret").value.trim();
        if (types.length) body.event_types = types;
        const r = await api("POST","/v1/subscriptions", body);
        if (r.status === 201 || r.status === 200){
          toast("订阅已创建" + (r.data.secret ? "，secret 仅显示这一次，请保存" : ""),"ok");
          if (r.data.secret){ copy(r.data.secret); try { await fetch(relayBase() + "/relay/secret", { method:"POST", headers:{"Content-Type":"application/json"}, body:JSON.stringify({secret:r.data.secret}) }); } catch {} }
          $("#subSecret").value = "";
          await refreshSubs(true);
        } else toast((r.data && r.data.message) || "创建失败","err");
        break;
      }
      case "use-relay-url": $("#subUrl").value = currentCallbackUrl(); break;
      case "refresh-subs": await refreshSubs(); break;
      case "del-sub": {
        const r = await api("DELETE","/v1/subscriptions/" + el.dataset.id);
        toast(r.status === 200 ? "已删除订阅" : ((r.data && r.data.message) || "删除失败"), r.status === 200 ? "ok" : "err");
        await refreshSubs(true);
        break;
      }
      case "add-acl": {
        const r = await api("POST","/v1/resource-acls", { capability:$("#aclCap").value, resource:$("#aclRes").value.trim() });
        if (r.status === 201 || r.status === 200) toast("ACL 已添加","ok");
        else toast((r.data && r.data.message) || "添加失败","err");
        await refreshAcls(true);
        break;
      }
      case "del-acl": {
        const r = await api("DELETE","/v1/resource-acls/" + el.dataset.id);
        toast(r.status === 200 ? "已删除 ACL" : ((r.data && r.data.message) || "删除失败"), r.status === 200 ? "ok" : "err");
        await refreshAcls(true);
        break;
      }
      case "refresh-acls": await refreshAcls(); break;
      case "refresh-audit": await refreshAudit(); break;
      case "refresh-deliveries": await refreshDeliveries(); break;
      case "replay-delivery": {
        const r = await api("POST","/v1/deliveries/" + el.dataset.id + "/replay");
        toast(r.status === 200 ? "已重放，等待 Worker 投递" : ((r.data && r.data.message) || "重放失败"), r.status === 200 ? "ok" : "err");
        await refreshDeliveries(true);
        break;
      }
      case "replay-outbound": {
        const r = await api("POST","/v1/outbound-jobs/" + el.dataset.id + "/replay");
        toast(r.status === 200 ? "已重放出站任务" : ((r.data && r.data.message) || "重放失败"), r.status === 200 ? "ok" : "err");
        await refreshOutbound(true);
        break;
      }

      case "mcp-init": await mcpInit(); break;
      case "mcp-list": await mcpList(false); break;
      case "select-tool": state.mcpSelected = el.dataset.name; renderMcpTools(); fillMcpSample(); break;
      case "mcp-fill": fillMcpSample(); break;
      case "mcp-call": await mcpCall(); break;
      default: break;
    }
  } catch (err){
    console.error(err);
    toast(String(err && err.message || err), "err");
  }
});

/* =========================================================================
   启动
   ========================================================================= */
function applyPrefill(){
  const set = (sel, v) => { const el = $(sel); if (el && !el.value) el.value = v; };
  set("#subTypes", ALL_EVENTS.join(","));
}
function init(){
  fillCfgForm();
  applyPrefill();
  $("#settings").hidden = Boolean(state.cfg.credential);
  $("#callbackUrlInput").value = state.cfg.relayBase + "/wecom/events";
  rebuildConversations();
  renderAll();
  if (state.cfg.credential){
    connect();
  } else {
    openSettings(true);
  }
  // 定期刷新待确认与状态，保证审批台实时
  state.polling = setInterval(()=>{
    if (!state.connected) return;
    refreshActions(true);
    refreshStatus(true);
  }, 15000);
}
init();
</script>
</body>
</html>
`;
}
