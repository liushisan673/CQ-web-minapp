import { useEffect, useState } from 'react'

export type HashLocation = {
  path: string
  query: URLSearchParams
}

export function parseHash(hash: string = window.location.hash): HashLocation {
  const raw = hash.replace(/^#/, '')
  const value = raw || '/'
  const [pathPart, queryPart = ''] = value.split('?', 2)
  let path = pathPart || '/'
  if (!path.startsWith('/')) path = `/${path}`
  return { path, query: new URLSearchParams(queryPart) }
}

export function navigate(path: string, options: { replace?: boolean } = {}): void {
  const normalized = path.startsWith('/') ? path : `/${path}`
  const nextHash = `#${normalized}`
  if (window.location.hash === nextHash) return
  if (options.replace) {
    window.location.replace(nextHash)
  } else {
    window.location.hash = normalized
  }
}

export function useHashLocation(): HashLocation {
  const [location, setLocation] = useState<HashLocation>(() => parseHash())

  useEffect(() => {
    const onChange = () => setLocation(parseHash())
    window.addEventListener('hashchange', onChange)
    if (!window.location.hash) {
      window.location.hash = '/'
    }
    return () => window.removeEventListener('hashchange', onChange)
  }, [])

  return location
}
