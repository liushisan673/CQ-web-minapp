import ReactMarkdown, { type Components } from 'react-markdown'
import remarkGfm from 'remark-gfm'

/**
 * 统一的 Markdown 渲染入口。
 *
 * 控制台对话、员工技能预览、文件预览都要求同一套 GFM 行为；代码块样式属于
 * 各应用的样式表，所以这里只提供 `components` 注入点，不绑定具体皮肤。
 */
export function Markdown({
  children,
  components,
}: {
  children: string
  components?: Components
}) {
  return (
    <ReactMarkdown remarkPlugins={[remarkGfm]} components={components}>
      {children}
    </ReactMarkdown>
  )
}
