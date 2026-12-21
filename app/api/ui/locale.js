// общий runtime не связывает язык клиента с серверной бизнес-логикой
;(globalThis.createImageboardLocale = function () {
  if (globalThis.ImageboardLocale) return
  const dictionaries = globalThis.ImageboardDictionaries
  if (!dictionaries) return
  const listeners = new Set()
  const registered = new Map(Object.entries(dictionaries).map(([code, dictionary]) => [code, { name: dictionary.common?.native_name || code, dictionary }]))
  const key = 'imageboard.locale'
  const normalize = value => registered.has(value) ? value : 'ru'
  let choice = 'ru'
  try { choice = normalize(localStorage.getItem(key)) } catch {}
  const lookup = (dictionary, path) => path.split('.').reduce((value, part) => value?.[part], dictionary)
  function flatten(value, prefix = '', result = {}) {
    for (const [key, item] of Object.entries(value)) {
      const path = prefix ? prefix + '.' + key : key
      if (typeof item === 'string') result[path] = item
      else if (item && typeof item === 'object' && !Array.isArray(item)) flatten(item, path, result)
      else throw new TypeError('Invalid dictionary value')
    }
    return result
  }
  const parameters = text => [...text.matchAll(/\{([a-zA-Z0-9_]+)\}/g)].map(x => x[1]).sort().join(',')
  function validate(dictionary) {
    const expected = flatten(dictionaries.ru), actual = flatten(dictionary)
    if (Object.keys(expected).length !== Object.keys(actual).length) throw new TypeError('Invalid dictionary keys')
    for (const [key, value] of Object.entries(expected)) {
      if (!actual[key]?.trim() || parameters(value) !== parameters(actual[key])) throw new TypeError('Invalid dictionary translation: ' + key)
    }
  }
  function apply() {
    if (globalThis.document) document.documentElement.lang = choice
    for (const listener of listeners) listener(choice)
  }
  for (const [code, dictionary] of Object.entries(dictionaries)) if (code !== 'ru') validate(dictionary)
  function intl(type, options) {
    try { return new Intl[type](Intl[type].supportedLocalesOf([choice]).length ? choice : 'ru', options) } catch { return new Intl[type]('ru', options) }
  }
  const api = globalThis.ImageboardLocale = {
    getChoice: () => choice,
    languages: () => [...registered].map(([code, value]) => ({ code, name: value.name })),
    register(code, name, dictionary) { validate(dictionary); registered.set(code, { name, dictionary }); apply() },
    choose(value) {
      const next = normalize(value)
      if (next !== choice) { choice = next; try { localStorage.setItem(key, choice) } catch {} }
      apply()
    },
    subscribe(listener) { listeners.add(listener); return () => listeners.delete(listener) },
    text(path, params = {}) {
      let value = lookup(registered.get(choice).dictionary, path) ?? lookup(dictionaries.ru, path)
      if (value && typeof value === 'object') {
        const form = intl('PluralRules').select(Number(params.count))
        value = value[form] || value.other || lookup(dictionaries.ru, path)?.[form]
      }
      return typeof value === 'string' ? value.replace(/\{([a-zA-Z0-9_]+)\}/g, (_, key) => String(params[key] ?? '')) : ''
    },
    number: (value, options) => intl('NumberFormat', options).format(value),
    date: (value, options) => intl('DateTimeFormat', options).format(new Date(value)),
    validate,
  }
  globalThis.addEventListener?.('storage', event => {
    if (event.key !== key && event.key !== null) return
    let value = event.newValue
    try { if (event.storageArea && event.storageArea !== localStorage) return; value = localStorage.getItem(key) } catch {}
    choice = normalize(value); apply()
  })
  apply()
  if (globalThis.document) document.addEventListener('DOMContentLoaded', () => {
    if (dictionaries.ru.admin) api.subscribe(() => { document.title = api.text('admin.imageboard_upravlenie') })
    const walker = document.createTreeWalker(document.body, 128)
    while (walker.nextNode()) {
      const marker = walker.currentNode, match = /^l10n:(.+)$/.exec(marker.textContent)
      if (match && marker.nextSibling?.nodeType === 3) {
        const node = marker.nextSibling, key = match[1]
        api.subscribe(() => { node.textContent = api.text(key) })
      }
    }
  }, { once: true })
  return api
})()
