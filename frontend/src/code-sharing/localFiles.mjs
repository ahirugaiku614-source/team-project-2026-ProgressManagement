import { ApiError } from './api.mjs'

const MiB = 1024 * 1024
const encoder = new TextEncoder()
const invalid = () => { throw new ApiError(422, 'LOCAL_FILE_INVALID') }
const limited = () => { throw new ApiError(413, 'REVIEW_LIMIT_EXCEEDED') }
export const acceptedExtensions = '.html,.htm,.css,.js,.mjs,.ts,.jsx,.tsx,.vue,.md,.txt,.py,.java,.c,.cpp,.h,.json'
const allowed = new Set(acceptedExtensions.split(','))
const forbiddenSuffix = /(?:^|\.)(?:lnk|url|symlink|zip|rar|7z|tgz|tar|gz|bz2|xz|zst|jar|iso|pem|key|env|pfx|p12|war|git)(?:\.|$)/i
const unsafeType = /^(?:image\/|audio\/|video\/|inode\/|application\/(?:octet-stream|pdf|zip|gzip|x-(?:tar|7z-compressed|rar-compressed|zip-compressed|symlink|ms-shortcut)|vnd\.rar)(?:;|$))/i
const privateName = /credential|secret|password|passwd|firebase|token|private[-_]?key|service[-_]?account|id_(?:rsa|ed25519)|^(?:config|package(?:-lock)?|tsconfig)\.json$/i
const privateValue = /-----BEGIN [A-Z0-9 ]*PRIVATE KEY|(?:api[-_]?key|access[-_]?key|password|passwd|token|secret|private[-_]?key)["']?\s*[:=]\s*\S|bearer\s+\S|AIza[\w-]{35}|gh[pousr]_\w{20,}|AKIA[A-Z0-9]{16}|eyJ[\w-]+\.[\w-]+\.[\w-]+|:\/\/[^/\s]+:[^/\s]+@/i

export function localOrigin(origin, base) {
  try {
    const current = new URL(origin)
    return ['localhost', '127.0.0.1', '[::1]'].includes(current.hostname)
      && ['http:', 'https:'].includes(current.protocol) && new URL(base || '/', origin).origin === current.origin
  } catch { return false }
}

function pathKey(path) {
  if (typeof path !== 'string' || path !== path.normalize('NFC') || path.length > 512
    || /[\x00-\x1f\x7f\\:*?"<>|%\u202a-\u202e\u2066-\u2069]/u.test(path)
    || !allowed.has(path.slice(path.lastIndexOf('.')).toLowerCase())) invalid()
  for (const part of path.split('/')) {
    if (!part || part.startsWith('.') || part.trim() !== part || part.endsWith('.') || part.length > 255
      || /[\p{Cf}\p{Cc}\p{Cs}]/u.test(part) || privateName.test(part) || forbiddenSuffix.test(part)
      || part.normalize('NFKC') !== part
      || /^(?:con|nul|aux|prn|clock\$|conin\$|conout\$|com[\d¹²³]|lpt[\d¹²³]|node_modules|__pycache__)(?:\.|$)/i.test(part)) invalid()
  }
  return path.toLowerCase()
}

function checkTree(paths) {
  const aliases = new Map(), names = new Set(paths)
  for (const path of paths) {
    const parts = path.split('/')
    for (let i = 1; i <= parts.length; i++) {
      const prefix = parts.slice(0, i).join('/'), key = prefix.toLowerCase()
      if ((aliases.has(key) && aliases.get(key) !== prefix) || (i < parts.length && names.has(prefix))) invalid()
      aliases.set(key, prefix)
    }
  }
}

export async function checkedFiles(entries, exported = false) {
  if (!Array.isArray(entries) || entries.length > 1000) limited()
  const keys = new Set(), result = []
  let size = 0
  for (const entry of entries) {
    const fields = exported ? ['path', 'content', 'sha256'] : ['path', 'file']
    if (!entry || Object.keys(entry).some(k => !fields.includes(k))) invalid()
    const { path, file } = entry
    const key = pathKey(path)
    if (keys.has(key)) invalid()
    keys.add(key)
    if (!exported) {
      // File APIには元のinodeやリンク種別がない。パスの展開・リンク情報の転送を行わない。
      if (!(file instanceof File) || file.name !== path.split('/').at(-1) || file.webkitRelativePath
        || unsafeType.test(file.type) || 'isSymbolicLink' in file || 'linkTarget' in file) invalid()
      if (file.size > MiB || file.size + size > 10 * MiB) limited()
    }
    let content = entry.content
    if (!exported) {
      try { content = new TextDecoder('utf-8', { fatal: true, ignoreBOM: true }).decode(await file.arrayBuffer()) }
      catch { invalid() }
    }
    if (typeof content !== 'string' || /[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]|\p{Cs}|^\uFEFF?(?:Rar!|%PDF-|GIF8[79]a|!<arch>\n)/u.test(content) || privateValue.test(content)) invalid()
    const bytes = encoder.encode(content)
    if (new TextDecoder().decode(bytes.subarray(257, 262)) === 'ustar') invalid()
    size += bytes.length
    if (size > 10 * MiB || bytes.length > MiB) limited()
    if (exported) {
      const hash = new Uint8Array(await crypto.subtle.digest('SHA-256', bytes))
      if (Array.from(hash, n => n.toString(16).padStart(2, '0')).join('') !== entry.sha256) invalid()
    }
    result.push({ path, content })
  }
  checkTree(result.map(f => f.path))
  return result
}

export function checkSelection(payload, original) {
  const keys = new Set(payload.files.map(f => pathKey(f.path)))
  for (const path of payload.deletions) {
    const key = pathKey(path)
    if (keys.has(key) || !original.some(f => f.path === path)) invalid()
    keys.add(key)
  }
  if (!keys.size) invalid()
  checkTree([...original, ...payload.files].map(f => f.path))
  if (keys.size > 1000 || encoder.encode(JSON.stringify(payload)).length + 256 > 12 * MiB) limited()
}

export function checkedDiff(result, payload) {
  const rows = result?.diff?.files
  const changed = new Set()
  if (!Array.isArray(rows) || !rows.length || result.diff.truncated !== false || !Array.isArray(result.changes)
    || rows.length !== result.changes.length || !/^[0-9a-f]{64}$/.test(result.handoff_digest)) invalid()
  for (const row of rows) {
    const key = pathKey(row.path)
    const action = ({ A: 'add', M: 'update', D: 'delete' })[row.change]
    if (!action || row.binary !== false || row.truncated !== false || typeof row.patch !== 'string'
      || changed.has(key) || !result.changes.some(c => c.path === row.path && c.action === action)
      || !(action === 'delete' ? payload.deletions.includes(row.path) : payload.files.some(f => f.path === row.path))) invalid()
    changed.add(key)
  }
  return rows
}
