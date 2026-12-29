import { Tag } from 'antd'
import type { ReactNode } from 'react'

type Props = {
  label: ReactNode
  color?: string
}

export default function StatusTag({ label, color = 'default' }: Props) {
  return <Tag color={color}>{label}</Tag>
}
