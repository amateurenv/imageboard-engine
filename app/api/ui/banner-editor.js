// общий редактор используется публичной страницей и админкой
globalThis.ImageboardBannerEditor = function (host, options) {
  const { slug, request, changed, removalOnly = false } = options
  const path = '/board-banners/' + encodeURIComponent(slug.toLowerCase())
  const t = key => ImageboardLocale.text('common.banner_' + key)
  const node = (tag, cls) => { const el = document.createElement(tag); if (cls) el.className = cls; return el }
  const button = key => { const el = node('button'); el.type = 'button'; el.dataset.text = key; return el }
  const label = (key, control) => { const el = node('label'); const text = node('span'); text.dataset.text = key; el.append(text, control); return el }
  const heading = node('h3'); heading.dataset.text = 'heading'
  const status = node('p', 'banner-editor-status'); status.setAttribute('role', 'status')
  const current = node('img', 'banner-editor-current'); current.alt = ''; current.hidden = true
  const input = node('input'); input.type = 'file'; input.accept = 'image/jpeg,image/png,image/webp'; input.hidden = removalOnly
  const inputLabel = label('choose', input); inputLabel.hidden = removalOnly
  const canvas = node('canvas', 'banner-crop'); canvas.width = 1600; canvas.height = 400; canvas.hidden = true
  const sliders = ['zoom', 'horizontal', 'vertical'].map(key => {
    const range = node('input'); range.type = 'range'; range.min = key === 'zoom' ? '1' : '-100'; range.max = key === 'zoom' ? '4' : '100'; range.step = key === 'zoom' ? '.01' : '1'; range.value = key === 'zoom' ? '1' : '0'; range.dataset.control = key
    return [range, label(key, range)]
  })
  const controls = node('div', 'banner-crop-controls'); controls.hidden = true; controls.append(...sliders.map(pair => pair[1]))
  const save = button('save'); save.hidden = true
  const remove = button('remove'); remove.hidden = true
  const reason = node('input'); reason.maxLength = 500; reason.required = removalOnly
  const reasonLabel = label('reason', reason); reasonLabel.hidden = !removalOnly
  const hint = node('p'); hint.dataset.text = 'hint'; hint.hidden = removalOnly
  host.classList.add('banner-editor')
  host.replaceChildren(heading, current, hint, inputLabel, canvas, controls, save, reasonLabel, remove, status)
  let bitmap, disposed = false, busy = false, sequence = 0
  const updateText = () => host.querySelectorAll('[data-text]').forEach(el => { el.textContent = t(el.dataset.text) })
  updateText()
  const unsubscribe = ImageboardLocale.subscribe(updateText)
  const message = (key, isError = false) => { status.textContent = t(key); status.setAttribute('role', isError ? 'alert' : 'status') }
  current.addEventListener('error', () => message('load_error', true))
  function setBusy(value) { busy = value; for (const el of host.querySelectorAll('input,button')) el.disabled = value }
  function clearImage() { bitmap?.close(); bitmap = undefined; canvas.hidden = controls.hidden = save.hidden = true; input.value = '' }
  function draw() {
    if (!bitmap) return
    const zoom = Number(sliders[0][0].value), scale = Math.max(1600 / bitmap.width, 400 / bitmap.height) * zoom
    const width = bitmap.width * scale, height = bitmap.height * scale
    const x = (1600 - width) * (Number(sliders[1][0].value) + 100) / 200
    const y = (400 - height) * (Number(sliders[2][0].value) + 100) / 200
    const ctx = canvas.getContext('2d'); if (!ctx) throw Error('canvas unavailable')
    ctx.fillStyle = '#fff'; ctx.fillRect(0, 0, 1600, 400); ctx.drawImage(bitmap, x, y, width, height)
  }
  async function refresh() {
    const result = await request(path, 'GET')
    if (disposed) return
    current.hidden = !result?.url; remove.hidden = !result?.url
    if (result?.url) current.src = result.url; else current.removeAttribute('src')
  }
  input.addEventListener('change', async () => {
    const file = input.files?.[0]; const token = ++sequence
    bitmap?.close(); bitmap = undefined; canvas.hidden = controls.hidden = save.hidden = true
    if (!file) return
    if (file.size > 20 * 1024 * 1024 || !['image/jpeg', 'image/png', 'image/webp'].includes(file.type)) { message('invalid', true); return }
    setBusy(true); message('loading')
    try {
      const decoded = await createImageBitmap(file)
      if (disposed || token !== sequence) { decoded.close(); return }
      if (!decoded.width || !decoded.height || decoded.width * decoded.height > 20000000) { decoded.close(); throw Error('image too large') }
      bitmap = decoded; sliders[0][0].value = '1'; sliders[1][0].value = sliders[2][0].value = '0'
      canvas.hidden = controls.hidden = save.hidden = false; draw(); status.textContent = ''
    } catch { if (!disposed) message('invalid', true) }
    finally { if (!disposed && token === sequence) setBusy(false) }
  })
  sliders.forEach(([slider]) => slider.addEventListener('input', draw))
  let drag
  canvas.addEventListener('pointerdown', event => { drag = { x: event.clientX, y: event.clientY, a: Number(sliders[1][0].value), b: Number(sliders[2][0].value) }; canvas.setPointerCapture(event.pointerId) })
  canvas.addEventListener('pointermove', event => {
    if (!drag || !bitmap) return
    const box = canvas.getBoundingClientRect(), scale = Math.max(1600 / bitmap.width, 400 / bitmap.height) * Number(sliders[0][0].value)
    const excessX = bitmap.width * scale - 1600, excessY = bitmap.height * scale - 400
    if (excessX > 0) sliders[1][0].value = String(Math.max(-100, Math.min(100, drag.a - (event.clientX - drag.x) * 1600 / box.width * 200 / excessX)))
    if (excessY > 0) sliders[2][0].value = String(Math.max(-100, Math.min(100, drag.b - (event.clientY - drag.y) * 400 / box.height * 200 / excessY)))
    draw()
  })
  canvas.addEventListener('pointerup', () => { drag = undefined }); canvas.addEventListener('pointercancel', () => { drag = undefined })
  save.addEventListener('click', async () => {
    if (!bitmap || busy) return
    setBusy(true); message('saving')
    try {
      let blob
      for (const quality of [.88, .75, .6, .45, .3]) {
        blob = await new Promise(resolve => canvas.toBlob(resolve, 'image/jpeg', quality))
        if (blob?.type === 'image/jpeg' && blob.size <= 1024 * 1024) break
      }
      if (!blob || blob.type !== 'image/jpeg' || blob.size > 1024 * 1024) throw Error('jpeg unavailable')
      if (disposed) return
      await request(path, 'PUT', blob)
      if (disposed) return
      clearImage(); changed?.()
      try { await refresh(); message('saved') } catch { message('refresh_error', true) }
    } catch { if (!disposed) message('save_error', true) }
    finally { if (!disposed) setBusy(false) }
  })
  remove.addEventListener('click', async () => {
    if (busy) return
    if (removalOnly && !reason.value.trim()) { reason.setCustomValidity(t('reason_required')); reason.reportValidity(); return }
    reason.setCustomValidity('')
    if (!confirm(t('confirm'))) return
    setBusy(true); message('saving')
    try {
      await request(path + (removalOnly ? '?reason=' + encodeURIComponent(reason.value.trim()) : ''), 'DELETE')
      if (disposed) return
      clearImage(); reason.value = ''; changed?.()
      try { await refresh(); message('removed') } catch { message('refresh_error', true) }
    } catch { if (!disposed) message('save_error', true) }
    finally { if (!disposed) setBusy(false) }
  })
  setBusy(true); message('loading')
  refresh().then(() => { if (!disposed) status.textContent = '' })
    .catch(() => { if (!disposed) message('load_error', true) })
    .finally(() => { if (!disposed) setBusy(false) })
  return () => { disposed = true; sequence++; bitmap?.close(); unsubscribe(); host.replaceChildren() }
}
