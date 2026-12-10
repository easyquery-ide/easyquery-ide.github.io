/** Filename and SQL-derived name suggestions adapted from ODN's SQL repository. */

export function fileName(text: string): string {
  return text.trim().toLowerCase().replace(/\.sql$/, '').replace(/[^a-z0-9_-]+/g, '_').replace(/^[_-]+|[_-]+$/g, '')
    .slice(0, 80).replace(/[_-]+$/, '')
}

const WORDS = /[A-Za-z_][\w$]*/g
const SKIP = new Set(['select', 'from', 'where', 'and', 'or', 'as', 'on', 'by', 'the', 'is', 'not', 'null', 'in', 'with', 'case', 'when', 'then', 'else', 'end', 'distinct', 'asc', 'desc', 'true', 'false'])

export function suggestName(sql: string, fallbackTable?: string | null): string {
  const flat = sql.replace(/--[^\n]*/g, ' ').replace(/\/\*[\s\S]*?\*\//g, ' ').replace(/\s+/g, ' ')
  const from = /\bfrom\s+[`"[]?([\w.$-]+)[`"\]]?/i.exec(flat)?.[1]
  const table = (from ?? fallbackTable ?? 'query').split('.').pop() ?? 'query'
  const parts = [table.replace(/^(vw|v|tbl|stg)_/i, '')]
  const group = /\bgroup\s+by\s+(.+?)(?:\border\b|\blimit\b|\bhaving\b|\bqualify\b|$)/i.exec(flat)?.[1]
  if (group) {
    const cols = (group.match(WORDS) ?? []).filter((word) => !SKIP.has(word.toLowerCase()) && !/^\d+$/.test(word)).slice(0, 2)
    if (cols.length) parts.push('by', ...cols.map((column) => column.replace(/_(code|description|desc|id)$/i, '')))
  }
  const value = /\bwhere\b[^']*'([A-Za-z0-9 ]{2,12})'/i.exec(flat)?.[1]
  if (value) parts.push(value.replace(/\s+/g, '_'))
  const limit = /\border\s+by\b.*\blimit\s+(\d{1,4})\s*$/i.exec(flat.trim())?.[1]
  if (limit) parts.push(`top${limit}`)
  else if (/\bcount\s*\(/i.test(flat) && !group) parts.push('count')
  return fileName(parts.join('_')) || `query_${new Date().toISOString().slice(0, 10)}`
}
