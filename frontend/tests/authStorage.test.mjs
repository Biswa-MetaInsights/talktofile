import assert from 'node:assert/strict'
import { beforeEach, test } from 'node:test'
import { startLtiSession, endLtiSession, isLtiSession, readAuthToken, writeAuthToken, clearAuthToken } from '../src/lib/authStorage.ts'

function storage() {
  const data = new Map()
  return { getItem: key => data.get(key) ?? null,
    setItem: (key, value) => data.set(key, String(value)),
    removeItem: key => data.delete(key) }
}

beforeEach(() => {
  Object.defineProperty(globalThis, 'localStorage', { value: storage(), configurable: true })
  Object.defineProperty(globalThis, 'sessionStorage', { value: storage(), configurable: true })
})

test('Moodle launch and refresh preserve a standalone account', () => {
  writeAuthToken('standalone-account')
  startLtiSession('moodle-launch')
  assert.equal(readAuthToken(), 'moodle-launch')
  writeAuthToken('refreshed-moodle-launch')
  assert.equal(readAuthToken(), 'refreshed-moodle-launch')
  assert.equal(localStorage.getItem('ttf_token'), 'standalone-account')
  endLtiSession()
  assert.equal(isLtiSession(), false)
  assert.equal(readAuthToken(), 'standalone-account')
})

test('another tab keeps its own login while Moodle is open', () => {
  writeAuthToken('standalone-account')
  startLtiSession('moodle-launch')
  const moodleTabStorage = sessionStorage
  Object.defineProperty(globalThis, 'sessionStorage', { value: storage(), configurable: true })
  assert.equal(isLtiSession(), false)
  assert.equal(readAuthToken(), 'standalone-account')
  Object.defineProperty(globalThis, 'sessionStorage', { value: moodleTabStorage, configurable: true })
  assert.equal(readAuthToken(), 'moodle-launch')
})

test('clearing an LMS token never falls through to another account', () => {
  writeAuthToken('standalone-account')
  startLtiSession('moodle-launch')
  clearAuthToken()
  assert.equal(readAuthToken(), null)
  assert.equal(isLtiSession(), true)
  assert.equal(localStorage.getItem('ttf_token'), 'standalone-account')
})

test('normal legacy sign-out still clears its stored token', () => {
  writeAuthToken('standalone-account')
  clearAuthToken()
  assert.equal(readAuthToken(), null)
})
