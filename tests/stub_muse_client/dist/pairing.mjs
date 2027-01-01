// Part of the stand-in, see index.mjs. It uses no Bluetooth and no phone. What it writes, and when,
// is as in the real one: the token is on the disk before anything else can go wrong.
import { mkdir, writeFile } from 'node:fs/promises'
import { join } from 'node:path'
import { MuseError } from './index.mjs'

export async function pairMacOS({ directory, sdkToken, signal, onProgress }) {
  await mkdir(directory, { recursive: true, mode: 0o700 })
  if (!sdkToken.startsWith('mgst_')) throw new MuseError('Invalid SDK token format')
  await writeFile(join(directory, 'identity.json'), '{}', { mode: 0o600 })
  await writeFile(join(directory, 'sdk_token'), sdkToken, { mode: 0o600 })
  if (sdkToken === 'mgst_full-disk') {
    throw Object.assign(new Error('mgst_made-up'), { code: 'ENOSPC' })
  }
  onProgress('Device: MuseGadgetABCDEF.')
  if (sdkToken === 'mgst_goes-away') {
    throw new MuseError('Phone disconnected. Run cli pair to retry.')
  }
  if (sdkToken === 'mgst_no-phone') {
    await new Promise((resolve) => {
      const waiting = setTimeout(resolve, 30_000)
      signal.addEventListener('abort', () => resolve(clearTimeout(waiting)), { once: true })
    })
    throw new MuseError(signal.aborted ? 'Pairing cancelled' : 'Pairing timed out')
  }
  await writeFile(join(directory, 'pairing.json'), '{}', { mode: 0o600 })
}
