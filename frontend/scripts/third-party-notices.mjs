import { existsSync, readFileSync, readdirSync, writeFileSync } from 'node:fs'
import { join } from 'node:path'

const lock = JSON.parse(readFileSync('package-lock.json', 'utf8'))
const notices = ['Third-party frontend dependency notices\n']

for (const [path, metadata] of Object.entries(lock.packages)) {
  if (!path.startsWith('node_modules/') || metadata.dev) continue
  if (!existsSync(path)) {
    if (metadata.optional || metadata.devOptional) continue
    throw new Error(`Missing installed production dependency: ${path}`)
  }
  const files = readdirSync(path)
    .filter((name) => /^(license|licence|notice|copying)(\.|$)/i.test(name))
    .sort()
  const name = path.slice(path.lastIndexOf('node_modules/') + 'node_modules/'.length)
  if (!files.length && metadata.license !== 'CC0-1.0') {
    throw new Error(`No license notice found for ${name}`)
  }
  notices.push(`\n${name} ${metadata.version} (${metadata.license || 'license not specified'})\n`)
  for (const file of files) notices.push(`\n${file}:\n${readFileSync(join(path, file), 'utf8')}\n`)
  if (!files.length) notices.push('CC0-1.0: https://creativecommons.org/publicdomain/zero/1.0/\n')
}

writeFileSync('dist/third-party-notices.txt', notices.join(''))
