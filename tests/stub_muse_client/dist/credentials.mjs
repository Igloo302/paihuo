// Part of the stand-in, see index.mjs.
import { readFile, unlink } from 'node:fs/promises'
import { join } from 'node:path'

export async function loadCredentials(folder) {
  return JSON.parse(await readFile(join(folder, 'pairing.json'), 'utf8'))
}

export async function loadAccountOptions(folder) {
  return { credentials: await loadCredentials(folder) }
}

export async function unpair(folder) {
  return unlink(join(folder, 'pairing.json')).then(() => true, () => false)
}
