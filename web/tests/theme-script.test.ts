import { afterEach, describe, expect, it, vi } from 'vitest'

async function load() {
  vi.resetModules()
  return (await import('../lib/theme-script')).themeScriptProps
}

describe('the theme script', () => {
  afterEach(() => vi.unstubAllGlobals())

  it('stays executable in the server HTML, so the theme is set before first paint', async () => {
    expect((await load()).type).toBeUndefined()
  })

  it('is a data block on the client, where React would warn about a script', async () => {
    vi.stubGlobal('window', {})
    expect((await load()).type).toBe('application/json')
  })
})
