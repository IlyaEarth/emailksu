import { useCallback, useEffect, useRef, useState } from 'react'

const MAX_ATTACH = 15 * 1024 * 1024

function formatSize(bytes) {
  if (bytes >= 1024 * 1024) return (bytes / 1024 / 1024).toFixed(1) + ' МБ'
  if (bytes >= 1024) return Math.round(bytes / 1024) + ' КБ'
  return bytes + ' Б'
}

async function api(path, options) {
  const r = await fetch(path, options)
  const ct = r.headers.get('content-type') || ''
  if (!ct.includes('application/json')) {
    throw new Error(`сервер ответил ${r.status} — похоже, запущена старая копия программы. Закройте её (кнопка «Выключить сервер» или Cmd+Q) и запустите заново`)
  }
  return r.json()
}

export default function App() {
  const [login, setLogin] = useState('')
  const [password, setPassword] = useState('')
  const [senderName, setSenderName] = useState('')
  const [subject, setSubject] = useState('')
  const [signature, setSignature] = useState('')

  const [aiPrompt, setAiPrompt] = useState('')
  const [aiText, setAiText] = useState('')
  const [useTemplate, setUseTemplate] = useState(false)
  const [generating, setGenerating] = useState(false)

  const [table, setTable] = useState(null) // {name, count, skipped, hasText}
  const [attach, setAttach] = useState(null) // {name, size}
  const [uploading, setUploading] = useState('')

  const [running, setRunning] = useState(false)
  const [log, setLog] = useState([])
  const [done, setDone] = useState(0)
  const [total, setTotal] = useState(0)
  const [ver, setVer] = useState('')

  const logRef = useRef(null)
  const pollRef = useRef(null)
  const tableInput = useRef(null)
  const attachInput = useRef(null)

  const refresh = useCallback(async () => {
    try {
      const s = await api('/api/status')
      if (s.version) setVer(s.version)
      setLog(s.log)
      setDone(s.done)
      setTotal(s.total)
      setRunning(s.running)
      if (s.loaded > 0) {
        setTable((t) => t || { name: s.filename, count: s.loaded, skipped: 0, hasText: true })
      }
      if (s.attachment_name) {
        setAttach((a) => a || { name: s.attachment_name, size: s.attachment_size })
      }
      if (!s.running && pollRef.current) {
        clearInterval(pollRef.current)
        pollRef.current = null
      }
    } catch (e) { /* сервер перезагружается — попробуем позже */ }
  }, [])

  useEffect(() => {
    refresh()
    return () => pollRef.current && clearInterval(pollRef.current)
  }, [refresh])

  useEffect(() => {
    if (logRef.current) logRef.current.scrollTop = logRef.current.scrollHeight
  }, [log])

  function startPolling() {
    if (!pollRef.current) pollRef.current = setInterval(refresh, 1000)
  }

  async function uploadTable(file) {
    if (!file) return
    setUploading('table')
    try {
      const buf = await file.arrayBuffer()
      const s = await api('/api/upload', {
        method: 'POST',
        headers: { 'X-Filename': encodeURIComponent(file.name) },
        body: buf,
      })
      if (s.ok) setTable({ name: file.name, count: s.count, skipped: s.skipped, hasText: s.has_text })
      else { setTable(null); alert(s.error) }
    } catch (e) { alert('Ошибка загрузки файла') }
    setUploading('')
  }

  async function uploadAttach(file) {
    if (!file) return
    if (file.size > MAX_ATTACH) {
      alert(`Файл больше ${MAX_ATTACH / 1024 / 1024} МБ — почта такое вложение не пропустит`)
      return
    }
    setUploading('attach')
    try {
      const buf = await file.arrayBuffer()
      const s = await api('/api/upload_attachment', {
        method: 'POST',
        headers: { 'X-Filename': encodeURIComponent(file.name) },
        body: buf,
      })
      if (s.ok) setAttach({ name: s.name, size: s.size })
      else alert(s.error)
    } catch (e) { alert('Ошибка загрузки файла') }
    setUploading('')
  }

  async function clearAttach() {
    await api('/api/clear_attachment', { method: 'POST' })
    setAttach(null)
    if (attachInput.current) attachInput.current.value = ''
  }

  async function generate() {
    setGenerating(true)
    try {
      const s = await api('/api/generate', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ prompt: aiPrompt }),
      })
      if (s.ok) { setAiText(s.text); setUseTemplate(true) }
      else alert(s.error)
    } catch (e) { alert('ИИ не ответил: ' + (e.message || 'попробуйте ещё раз')) }
    setGenerating(false)
  }

  function creds() {
    return {
      login, password,
      sender_name: senderName,
      subject,
      signature,
    }
  }

  async function checkLogin() {
    const s = await api('/api/check', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(creds()),
    })
    alert(s.ok ? 'Вход выполнен успешно — логин и пароль приложения подходят.' : s.error)
  }

  async function startJob(mode) {
    if (!table) { alert('Сначала выберите файл с таблицей'); return }
    const tpl = useTemplate && !!aiText.trim()
    if (!tpl && table.hasText === false) {
      alert('В таблице нет колонки с текстом — сгенерируйте письмо ИИ и включите шаблон')
      return
    }
    if (mode === 'send' &&
        !confirm(`Письма будут отправлены реальным получателям (${table.count} шт.). Продолжить?`)) return
    const s = await api('/api/start', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ ...creds(), mode, use_template: tpl, template: aiText }),
    })
    if (!s.ok) { alert(s.error); return }
    setLog([])
    setDone(0)
    setTotal(table.count)
    setRunning(true)
    startPolling()
  }

  const percent = total ? Math.round((done / total) * 100) : 0

  return (
    <div className="page">
      <div className="container">
        <header className="header">
          <div className="logo">✈️</div>
          <div>
            <h1>Рассылка</h1>
            <p className="subtitle">Черновики и отправка писем через Яндекс Почту по таблице</p>
          </div>
        </header>

        <section className="card">
          <h2>Почта отправителя</h2>
          <div className="grid2">
            <label className="field">
              <span>Почта (логин)</span>
              <input type="text" value={login} autoCapitalize="off"
                     placeholder="ivan@yandex.ru"
                     onChange={(e) => setLogin(e.target.value)} />
            </label>
            <label className="field">
              <span>Пароль приложения</span>
              <input type="password" value={password} placeholder="•••• •••• •••• ••••"
                     onChange={(e) => setPassword(e.target.value)} />
            </label>
          </div>
          <p className="hint">
            Не обычный пароль! Создаётся тут:{' '}
            <a href="https://id.yandex.ru/security/app-passwords" target="_blank" rel="noreferrer">
              id.yandex.ru → Безопасность → Пароли приложений
            </a>
          </p>
          <div className="grid2">
            <label className="field">
              <span>Ваше имя (необязательно)</span>
              <input type="text" value={senderName} placeholder="Илья Липаков"
                     onChange={(e) => setSenderName(e.target.value)} />
            </label>
            <label className="field">
              <span>Тема (если нет в файле)</span>
              <input type="text" value={subject}
                     onChange={(e) => setSubject(e.target.value)} />
            </label>
          </div>
          <label className="field">
            <span>Подпись (в конец каждого письма)</span>
            <textarea rows="3" value={signature}
                      placeholder={'С уважением,\nкоманда Eco Friendly Fest 2027'}
                      onChange={(e) => setSignature(e.target.value)} />
          </label>
        </section>

        <section className="card">
          <h2>Письмо</h2>
          <div className="grid2">
            <div>
              <input ref={tableInput} type="file" accept=".xlsx,.csv" hidden
                     onChange={(e) => uploadTable(e.target.files[0])} />
              <button type="button" className="dropzone"
                      disabled={uploading === 'table' || running}
                      onClick={() => tableInput.current.click()}>
                <span className="dz-icon">📊</span>
                {uploading === 'table' ? 'Загружаю…' :
                  table ? 'Заменить таблицу' : 'Выбрать таблицу'}
                <small>.xlsx или .csv: адрес + текст письма</small>
              </button>
              {table && (
                <div className="chip ok">
                  ✓ {table.name}: адресов — {table.count}
                  {table.skipped ? `, пропущено — ${table.skipped}` : ''}
                </div>
              )}
              {table && table.hasText === false && (
                <div className="chip warn">
                  ⚠ нет колонки с текстом — сгенерируйте письмо ИИ ниже
                </div>
              )}
            </div>
            <div>
              <input ref={attachInput} type="file" hidden
                     onChange={(e) => uploadAttach(e.target.files[0])} />
              <button type="button" className="dropzone"
                      disabled={uploading === 'attach' || running}
                      onClick={() => attachInput.current.click()}>
                <span className="dz-icon">📎</span>
                {uploading === 'attach' ? 'Загружаю…' :
                  attach ? 'Заменить вложение' : 'Прикрепить файл'}
                <small>необязательно, до 15 МБ — уйдёт с каждым письмом</small>
              </button>
              {attach && (
                <div className="chip">
                  📄 {attach.name} · {formatSize(attach.size)}
                  <button className="chip-x" onClick={clearAttach} title="Убрать вложение">✕</button>
                </div>
              )}
            </div>
          </div>
        </section>

        <section className="card ai-card">
          <h2>✨ ИИ-помощник</h2>
          <label className="field">
            <span>Опишите письмо своими словами — ИИ напишет шаблон</span>
            <textarea rows="3" value={aiPrompt}
                      placeholder="Например: приглашаем компании стать партнёрами эко-фестиваля в Ташкенте в апреле 2027, ожидаем 4000 гостей, просим ответить до конца месяца"
                      onChange={(e) => setAiPrompt(e.target.value)} />
          </label>
          <button type="button" className="btn ai"
                  disabled={generating || running || !aiPrompt.trim()}
                  onClick={generate}>
            {generating ? '✨ ИИ пишет письмо…' : '✨ Сгенерировать письмо'}
          </button>
          {aiText !== '' && (
            <div className="ai-result">
              <label className="field">
                <span>Шаблон письма — можно править</span>
                <textarea rows="9" value={aiText}
                          onChange={(e) => setAiText(e.target.value)} />
              </label>
              <label className="check">
                <input type="checkbox" checked={useTemplate}
                       onChange={(e) => setUseTemplate(e.target.checked)} />
                <span>Использовать этот текст для всех писем (вместо колонки из таблицы)</span>
              </label>
              <p className="hint">
                Можно вставить {'{имя}'} — подставится имя из колонки «имя», если она есть в таблице.
              </p>
            </div>
          )}
        </section>

        <div className="actions">
          <button className="btn ghost" disabled={running} onClick={checkLogin}>
            Проверить вход
          </button>
          <button className="btn primary" disabled={running || !table}
                  onClick={() => startJob('drafts')}>
            Создать черновики
          </button>
          <button className="btn accent" disabled={running || !table}
                  onClick={() => startJob('send')}>
            Отправить письма
          </button>
        </div>

        {(log.length > 0 || running) && (
          <section className="card">
            <div className="progress">
              <div className="progress-fill" style={{ width: percent + '%' }} />
            </div>
            <div className="progress-label">
              {running ? `Выполняется… ${done}/${total}` : total ? `Готово: ${done}/${total}` : ''}
            </div>
            <div className="log" ref={logRef}>
              {log.map((line, i) => <div key={i}>{line}</div>)}
            </div>
          </section>
        )}

        <footer className="footer">
          {ver && <span>Рассылка v{ver} · </span>}
          Черновики появятся в папке «Черновики» вашей Яндекс Почты — проверьте их перед отправкой.
        </footer>
      </div>
    </div>
  )
}
