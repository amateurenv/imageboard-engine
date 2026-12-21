// общий выбор посетителя не зависит от доски, аккаунта и клиента страницы
;(function () {
  if (globalThis.ImageboardTheme) return
  const key = 'imageboard.theme'
  const normalize = value => ['default', 'light', 'dark'].includes(value) ? value : 'default'
  let choice = 'default'
  try { choice = normalize(globalThis.localStorage?.getItem(key)) } catch {}
  let appearance = {}
  const listeners = new Set()
  const mapping = {
    '--accent-color': ['--accent'],
    '--surface-color': ['--surface', '--background'],
    '--text-color': ['--text'],
  }
  function apply() {
    const root = globalThis.document?.documentElement
    if (!root) return
    for (const names of Object.values(mapping)) for (const name of names) root.style.removeProperty(name)
    root.dataset.theme = choice === 'default'
      ? (appearance.active_theme === 'dark' ? 'dark' : 'light') : choice
    if (choice !== 'default') return
    const values = appearance.style_vars ?? {}
    for (const [key, names] of Object.entries(mapping)) {
      const value = values[key]
      if (typeof value === 'string' && value.length === 7 && /^#[a-fA-F0-9]{6}$/.test(value)) {
        for (const name of names) root.style.setProperty(name, value)
      }
    }
  }
  function notify() { for (const listener of listeners) listener(choice) }
  globalThis.ImageboardTheme = {
    getChoice: () => choice,
    choose(value) {
      const next = normalize(value)
      if (next !== choice) {
        choice = next
        try { globalThis.localStorage?.setItem(key, choice) } catch {}
      }
      apply()
      notify()
    },
    setAppearance(value) {
      appearance = value && typeof value === 'object' ? value : {}
      apply()
    },
    subscribe(listener) { listeners.add(listener); return () => listeners.delete(listener) },
  }
  globalThis.addEventListener?.('storage', event => {
    if (event.key !== key && event.key !== null) return
    try { if (event.storageArea && event.storageArea !== globalThis.localStorage) return } catch {}
    let value = event.key === null ? null : event.newValue
    // событие могло ждать в очереди после более нового выбора в другой вкладке
    try { if (globalThis.localStorage) value = globalThis.localStorage.getItem(key) } catch {}
    choice = normalize(value)
    apply()
    notify()
  })
  apply()
})()
