import { useEffect, useState } from 'react'

export interface RouteInfo {
  /** 不含查询串的路径，如 /chat/abc */
  path: string
  /** 路径分段，如 ['chat', 'abc'] */
  parts: string[]
  query: URLSearchParams
  raw: string
}

const ROUTE_EVENT = 'cq:route'

export function parseHash(hash: string): RouteInfo {
  const raw = String(hash || '').replace(/^#/, '') || '/'
  const [pathPart, queryPart = ''] = raw.split('?', 2)
  const path = pathPart.startsWith('/') ? pathPart : `/${pathPart}`
  const clean = path.length > 1 ? path.replace(/\/+$/, '') : path
  return {
    path: clean,
    parts: clean.split('/').filter(Boolean),
    query: new URLSearchParams(queryPart),
    raw,
  }
}

export function navigate(to: string, replace = false): void {
  const target = to.startsWith('/') ? to : `/${to}`
  const next = `#${target}`
  if (window.location.hash === next) return
  if (replace) window.history.replaceState(null, '', next)
  else window.history.pushState(null, '', next)
  window.dispatchEvent(new Event(ROUTE_EVENT))
}

export function useRoute(): RouteInfo {
  const [route, setRoute] = useState<RouteInfo>(() => parseHash(window.location.hash))
  useEffect(() => {
    const sync = () => setRoute(parseHash(window.location.hash))
    window.addEventListener('hashchange', sync)
    window.addEventListener('popstate', sync)
    window.addEventListener(ROUTE_EVENT, sync)
    return () => {
      window.removeEventListener('hashchange', sync)
      window.removeEventListener('popstate', sync)
      window.removeEventListener(ROUTE_EVENT, sync)
    }
  }, [])
  return route
}
