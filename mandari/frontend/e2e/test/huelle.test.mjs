/**
 * Tests für die zusätzliche Hülle um die Schlüsselsicherung (`frontend/e2e/huelle.ts`, Issue #1940).
 *
 * - Rundlauf: Einhüllen und Auspacken ergibt dasselbe Paket; jedes Einhüllen nutzt einen neuen IV.
 * - Der Schlüssel hängt an Passphrase, Organisation und Identität.
 * - Falscher Schlüssel, andere Sitzung, anderer Raum, andere Identität oder verändertes Chiffrat öffnen nicht.
 * - Ableitung und Hülle stimmen mit einer unabhängigen Rechnung überein (`node:crypto`: HKDF-SHA-256 ohne Salz mit
 *   dem Zweck in `info`, AES-256-GCM mit Raum und Sitzung als Zusatzdaten).
 * - Ein Paket der Bibliothek ohne Hülle gilt nicht als eingehüllt, auch nicht mit ähnlichen Feldern.
 * - Der Tresor öffnet und schließt weiter wie bisher (er teilt die Base64-Helfer mit der Hülle).
 *
 * Ausführen mit: npm run test:e2e-huelle (baut huelle.ts und tresor.ts via esbuild nach CJS; WebCrypto kommt von Node)
 */

import assert from 'node:assert/strict'
import { execSync } from 'node:child_process'
import { createDecipheriv, hkdfSync } from 'node:crypto'
import { createRequire } from 'node:module'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'

const here = dirname(fileURLToPath(import.meta.url))
const projectRoot = join(here, '..', '..', '..')
const build = join(here, 'build')
for (const modul of ['huelle', 'tresor']) {
  execSync(
    `npx esbuild frontend/e2e/${modul}.ts --bundle --format=cjs --platform=node --log-level=error --outfile="${join(build, `${modul}.cjs`)}"`,
    { cwd: projectRoot, stdio: 'inherit' },
  )
}
const require = createRequire(import.meta.url)
const { auspacken, einhuellen, huellschluessel, istEingehuellt, HUELLE, VERFAHREN } = require('./build/huelle.cjs')
const { oeffnen, passphraseErzeugen, passphraseLesen, verschliessen } = require('./build/tresor.cjs')

let bestanden = 0
async function test(name, ablauf) {
  await ablauf()
  bestanden += 1
  console.log(`ok ${name}`)
}

const ORG = '3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c'
const KENNUNG = '@7a1b2c3d-0000-4000-8000-000000000001:e2e.mandari'
const RAUM = `!kommentare-${ORG}:e2e.mandari`
const ORT = { organisation: ORG, kennung: KENNUNG, raum: RAUM, sitzung: 'SITZUNG+EINS' }
/** Paket, wie es die Bibliothek für eine Sitzung liefert (`m.megolm_backup.v1.curve25519-aes-sha2`) */
const PAKET = { ephemeral: 'ZXBoZW1lcmFs', mac: 'bWFj', ciphertext: 'Y2hpZmZyYXQgZGVyIEJpYmxpb3RoZWs' }
const PASSPHRASE = 'ABCDEFGHJKLMNPQRSTUVWXYZ23456789'

await test('Rundlauf mit neuem IV je Paket', async () => {
  const schluessel = await huellschluessel(PASSPHRASE, ORG, KENNUNG)
  const eins = await einhuellen(PAKET, schluessel, ORT)
  const zwei = await einhuellen(PAKET, schluessel, ORT)
  assert.deepEqual(Object.keys(eins).sort(), ['ciphertext', 'huelle', 'iv', 'v'])
  assert.equal(eins.huelle, HUELLE)
  assert.equal(eins.v, 1)
  assert.notEqual(eins.iv, zwei.iv)
  assert.notEqual(eins.ciphertext, zwei.ciphertext)
  assert.deepEqual(await auspacken(eins, schluessel, ORT), PAKET)
  assert.deepEqual(await auspacken(zwei, schluessel, ORT), PAKET)
  // Das Paket der Bibliothek steht nicht lesbar in der Hülle
  assert.ok(!JSON.stringify(eins).includes(PAKET.ciphertext))
})

await test('Schlüssel hängt an Passphrase, Organisation und Identität', async () => {
  const schluessel = await huellschluessel(PASSPHRASE, ORG, KENNUNG)
  assert.equal(Buffer.from(schluessel, 'base64').length, 32)
  assert.equal(await huellschluessel(PASSPHRASE, ORG, KENNUNG), schluessel)
  const andere = [
    await huellschluessel(`${PASSPHRASE.slice(0, -1)}A`, ORG, KENNUNG),
    await huellschluessel(PASSPHRASE, ORG.replace('3f', '4f'), KENNUNG),
    await huellschluessel(PASSPHRASE, ORG, KENNUNG.replace('0001', '0002')),
  ]
  assert.equal(new Set([schluessel, ...andere]).size, 4)
})

await test('Ableitung und Hülle stimmen mit einer unabhängigen Rechnung überein', async () => {
  const schluessel = await huellschluessel(PASSPHRASE, ORG, KENNUNG)
  const erwartet = Buffer.from(
    hkdfSync('sha256', PASSPHRASE, Buffer.alloc(0), `mandari-e2e-sicherung-huelle|v1|${ORG}|${KENNUNG}`, 32),
  )
  assert.equal(schluessel, erwartet.toString('base64'))
  // Der Tresor leitet mit anderem Zweck ab: Derselbe Aufruf mit dessen `info` ergibt einen anderen Schlüssel
  const tresor = Buffer.from(
    hkdfSync('sha256', PASSPHRASE, Buffer.alloc(0), `mandari-e2e-tresor|v1|${ORG}|${KENNUNG}`, 32),
  )
  assert.notEqual(schluessel, tresor.toString('base64'))
  // AES-256-GCM: Chiffrat und 16 Byte Prüfwert, Zusatzdaten nennen Raum und Sitzung
  const huelle = await einhuellen(PAKET, schluessel, ORT)
  const roh = Buffer.from(huelle.ciphertext, 'base64')
  const iv = Buffer.from(huelle.iv, 'base64')
  assert.equal(iv.length, 12)
  const aes = createDecipheriv('aes-256-gcm', erwartet, iv)
  aes.setAAD(Buffer.from(`mandari-e2e-sicherung|v1|${ORG}|${KENNUNG}|${RAUM}|${ORT.sitzung}`))
  aes.setAuthTag(roh.subarray(roh.length - 16))
  const klar = Buffer.concat([aes.update(roh.subarray(0, roh.length - 16)), aes.final()])
  assert.deepEqual(JSON.parse(klar.toString('utf8')), PAKET)
})

await test('Falscher Schlüssel, andere Stelle oder verändertes Chiffrat öffnen nicht', async () => {
  const schluessel = await huellschluessel(PASSPHRASE, ORG, KENNUNG)
  const huelle = await einhuellen(PAKET, schluessel, ORT)
  const falsch = await huellschluessel(passphraseErzeugen(), ORG, KENNUNG)
  await assert.rejects(auspacken(huelle, falsch, ORT))
  await assert.rejects(auspacken(huelle, schluessel, { ...ORT, sitzung: 'SITZUNG+ZWEI' }))
  await assert.rejects(auspacken(huelle, schluessel, { ...ORT, raum: '!kommentare-anders:e2e.mandari' }))
  await assert.rejects(auspacken(huelle, schluessel, { ...ORT, kennung: KENNUNG.replace('0001', '0002') }))
  await assert.rejects(auspacken(huelle, schluessel, { ...ORT, organisation: ORG.replace('3f', '4f') }))
  const roh = Buffer.from(huelle.ciphertext, 'base64')
  roh[0] ^= 1
  await assert.rejects(auspacken({ ...huelle, ciphertext: roh.toString('base64') }, schluessel, ORT))
  await assert.rejects(auspacken({ ...huelle, v: 2 }, schluessel, ORT), /Unbekanntes Format/)
})

await test('Paket ohne Hülle gilt nicht als eingehüllt', async () => {
  assert.equal(istEingehuellt(PAKET), false)
  assert.equal(istEingehuellt(null), false)
  assert.equal(istEingehuellt('A256GCM'), false)
  assert.equal(istEingehuellt({ huelle: 'A128GCM', v: 1, iv: 'aXY=', ciphertext: 'Yw==' }), false)
  assert.equal(istEingehuellt({ huelle: HUELLE, v: 2, iv: 'aXY=', ciphertext: 'Yw==' }), false)
  assert.equal(istEingehuellt({ huelle: HUELLE, v: 1, iv: 'aXY=' }), false)
  assert.equal(istEingehuellt({ huelle: HUELLE, v: 1, iv: 'aXY=', ciphertext: 'Yw==' }), true)
  assert.equal(VERFAHREN, 'de.mandari.megolm_backup.v1.a256gcm.curve25519-aes-sha2')
})

await test('Tresor öffnet und schließt wie bisher', async () => {
  const passphrase = passphraseErzeugen()
  assert.equal(passphraseLesen(passphrase.toLowerCase().replace(/(.{4})/g, '$1 ')), passphrase)
  const tresor = await verschliessen('{"geheim":true}', passphrase, ORG, KENNUNG)
  assert.equal(await oeffnen(tresor, passphrase, ORG, KENNUNG), '{"geheim":true}')
  await assert.rejects(oeffnen(tresor, passphraseErzeugen(), ORG, KENNUNG))
  await assert.rejects(oeffnen(tresor, passphrase, ORG, KENNUNG.replace('0001', '0002')))
})

console.log(`${bestanden} Tests bestanden`)
