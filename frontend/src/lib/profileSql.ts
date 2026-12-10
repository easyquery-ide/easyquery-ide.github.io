type Dialect = 'postgres' | 'bigquery'

function quoted(value: string, dialect: Dialect): string {
  if (!value || [...value].some((char) => char.charCodeAt(0) < 32 || char.charCodeAt(0) === 127)) throw new Error('Unsupported catalog identifier')
  return dialect === 'postgres'
    ? `"${value.replace(/"/g, '""')}"`
    : `\`${value.replace(/\\/g, '\\\\').replace(/`/g, '\\`')}\``
}

export function profileSql(dialect: Dialect, project: string | null, path: string[], columns: string[]): string {
  if (path.length !== 2 || !columns.length) throw new Error('A table and at least one column are required')
  let table: string
  if (dialect === 'bigquery') {
    if (!project || [project, ...path].some((part) => !part || /[.`\\]/.test(part))) {
      throw new Error('Unsupported BigQuery table identifier')
    }
    table = quoted([project, ...path].join('.'), dialect)
  } else {
    table = path.map((part) => quoted(part, dialect)).join('.')
  }
  const fields = columns.map((column) =>
    `  COUNT(${quoted(column, dialect)}) AS ${quoted(`filled: ${column}`, dialect)}`)
  return `SELECT\n  COUNT(*) AS ${quoted('profile row count', dialect)},\n${fields.join(',\n')}\nFROM ${table}`
}
