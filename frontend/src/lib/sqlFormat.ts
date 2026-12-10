import { format, type SqlLanguage } from 'sql-formatter'

const language: Record<'postgres' | 'bigquery', SqlLanguage> = {
  postgres: 'postgresql',
  bigquery: 'bigquery',
}

export function formatSql(text: string, dialect: 'postgres' | 'bigquery'): string {
  return format(text, {
    language: language[dialect],
    keywordCase: 'upper',
    functionCase: 'upper',
    dataTypeCase: 'upper',
    tabWidth: 2,
    linesBetweenQueries: 2,
  })
}
