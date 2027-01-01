// What a person does once, in a terminal: node setup.mjs pair | check | unpair
import { existsSync } from 'node:fs'
import { join } from 'node:path'
import { createInterface } from 'node:readline'
import { Writable } from 'node:stream'
import { PAIRING, Told, connect, isPaired, library, ready, words } from './muse.mjs'

const PAGE = 'https://gadgets.muse.ai/settings/sdk-tokens'
const stop = new AbortController()
process.once('SIGINT', () => stop.abort())

/** Typed or pasted, and never shown. Not an argument: those are in the history of the shell. */
async function secret(question) {
  if (!process.stdin.isTTY) throw new Told('run this in a terminal: it asks for the SDK token')
  const output = new Writable({ write: (_chunk, _encoding, done) => done() })
  // This switches the echo off, so it comes before the question: a quick paste would be shown.
  const input = createInterface({ input: process.stdin, output, terminal: true })
  process.stderr.write(question)
  try {
    return await new Promise((resolve, reject) => {
      input.question('', resolve)
      input.once('close', () => reject(new Told('stopped'))) // Also after Ctrl-C.
    })
  } finally {
    input.close()
    process.stderr.write('\n')
  }
}

const COMMANDS = {
  async pair() {
    await library()
    if (isPaired()) {
      const others = 'that also ends it for other programs that use muse-client'
      return `This computer is paired already. To pair it anew, run unpair first; ${others}.`
    }
    const { pairMacOS } = await import('muse-client/pairing')
    const how = 'Paste it here (it is not shown) and press Return: '
    const sdkToken = await secret(`Make an SDK token at ${PAGE}\n${how}`)
    const onProgress = (line) => console.error(line)
    await pairMacOS({ directory: PAIRING, sdkToken, signal: stop.signal, onProgress })
    return 'Paired. Now try: node setup.mjs check'
  },
  async check() {
    const client = await connect(await ready(), stop.signal)
    if (!client) throw new Told('stopped')
    client.close()
    return 'Connected to Muse. Nothing was sent.'
  },
  async unpair() {
    const muse = await library()
    const gone = await muse.unpair(PAIRING)
    const said = gone
      ? 'The pairing on this computer is deleted, also for other programs that use muse-client.'
      : 'There was no pairing.'
    const rest = 'Also remove the device in the Muse app (Settings > Devices) and the token at'
    return `${said} ${rest} ${PAGE}.`
  },
}

const command = process.argv.length === 3 && COMMANDS[process.argv[2]]
try {
  if (!command) throw new Told('usage: node setup.mjs pair | check | unpair')
  console.log(await command())
} catch (error) {
  // muse-client names the commands of its own example.
  const why = stop.signal.aborted ? 'stopped' : words(error)
  console.error(`setup.mjs: ${why.replace(/\bcli (?=pair|unpair)/g, 'node setup.mjs ')}`)
  process.exitCode = 1
}
// muse-client saves the token before it looks for the phone, and leaves it when it unpairs.
if (command && !isPaired() && existsSync(join(PAIRING, 'sdk_token'))) {
  const advice = 'delete that folder if you do not pair again'
  console.error(`The token is still in "${PAIRING}", not encrypted: ${advice}.`)
}
