import { useCallback, useMemo } from 'react'
import { navigate, useHashLocation } from '../router/hash'

export type QueryPatchValue = string | number | boolean | null | undefined

/**
 * 运营端筛选/分页 URL 查询参数读写：
 * - 读取当前 hash query，用于刷新、返回、分享时保留页面上下文；
 * - setParams 默认 replace 写入，避免筛选操作塞满浏览器历史；
 * - 空值 / false 会从 query 中移除。
 */
export function useUrlQuery() {
  const location = useHashLocation()
  const queryString = location.query.toString()

  const get = useCallback(
    (key: string, fallback = ''): string => {
      const query = new URLSearchParams(queryString)
      const value = query.get(key)
      return value === null || value === '' ? fallback : value
    },
    [queryString],
  )

  const getNumber = useCallback(
    (key: string, fallback: number): number => {
      const raw = get(key, '')
      if (!raw) return fallback
      const parsed = Number(raw)
      return Number.isFinite(parsed) ? parsed : fallback
    },
    [get],
  )

  const setParams = useCallback(
    (patch: Record<string, QueryPatchValue>, options: { replace?: boolean } = {}) => {
      const next = new URLSearchParams(queryString)
      for (const [key, value] of Object.entries(patch)) {
        if (value === null || value === undefined || value === '' || value === false) {
          next.delete(key)
        } else {
          next.set(key, String(value))
        }
      }
      const search = next.toString()
      navigate(`${location.path}${search ? `?${search}` : ''}`, {
        replace: options.replace ?? true,
      })
    },
    [location.path, queryString],
  )

  return useMemo(
    () => ({
      path: location.path,
      query: new URLSearchParams(queryString),
      get,
      getNumber,
      setParams,
    }),
    [location.path, queryString, get, getNumber, setParams],
  )
}
