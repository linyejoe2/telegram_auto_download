import { useCallback, useEffect, useRef, useState } from 'react'
import AppMenu from '../components/AppMenu.jsx'
import { api, Unauthorized } from '../api.js'

// 🔑 登入檢查: the logins the link downloaders borrow or keep (PikPak: Firefox's web login, saved tokens,
// account / password in .env; X: Firefox cookies). Opening the page (or coming back to the browser tab after
// RECHECK_AFTER s) checks every source live; the automatic check never logs in to PikPak with the password
// (that is the 「用帳號密碼登入」 button, at most once per 10 minutes) so opening the page often can't get
// the account held for review. Tokens / passwords never come back from the server.

const RECHECK_AFTER = 30 // s: coming back to the tab after this long checks again

function size(bytes) {
  if (bytes == null) return '無限制'
  if (bytes >= 1024 ** 4) return `${(bytes / 1024 ** 4).toFixed(2)} TB`
  if (bytes >= 1024 ** 3) return `${(bytes / 1024 ** 3).toFixed(2)} GB`
  return `${(bytes / 1024 ** 2).toFixed(1)} MB`
}

function until(ts) {
  if (!ts) return ''
  const s = ts - Date.now() / 1000
  const abs = Math.abs(s)
  const text = abs < 3600 ? `${Math.max(1, Math.round(abs / 60))} 分鐘` : abs < 86400 * 2 ? `${Math.round(abs / 3600)} 小時` : `${Math.round(abs / 86400)} 天`
  return s >= 0 ? `${text}後到期` : `${text}前到期`
}

function date(ts) {
  return ts ? new Date(ts * 1000).toLocaleDateString() : ''
}

function Dot({ state }) {
  const color = state === 'ok' ? 'bg-emerald-400' : state === 'warn' ? 'bg-amber-400' : state === 'busy' ? 'bg-neutral-500 animate-pulse' : 'bg-red-500'
  return <span className={`mt-1.5 h-2.5 w-2.5 shrink-0 rounded-full ${color}`} />
}

function Card({ title, subtitle, children }) {
  return (
    <section className="mb-6 space-y-3">
      <div>
        <h2 className="font-semibold">{title}</h2>
        {subtitle && <p className="text-xs text-neutral-400">{subtitle}</p>}
      </div>
      <div className="space-y-4 rounded-lg bg-neutral-900 px-3 py-3 ring-1 ring-white/10">{children}</div>
    </section>
  )
}

function Row({ label, children }) {
  return (
    <div className="flex flex-wrap gap-x-3 gap-y-0.5 text-sm">
      <span className="w-24 shrink-0 text-neutral-500">{label}</span>
      <span className="min-w-0 flex-1 break-words">{children}</span>
    </div>
  )
}

function Part({ title, children }) {
  return (
    <div className="space-y-2 border-t border-white/10 pt-3">
      <h3 className="text-sm font-medium text-neutral-300">{title}</h3>
      {children}
    </div>
  )
}

const VIA = { firefox: 'Firefox 的登入', saved: '儲存的登入', password: '帳號密碼' }
const SOURCE = { firefox: '從 Firefox 的登入延續', password: '帳號密碼登入' }

function Status({ loading, ok, warn, text, error }) {
  if (loading) {
    return (
      <p className="flex items-start gap-2 text-sm text-neutral-400">
        <Dot state="busy" />
        檢查中…
      </p>
    )
  }
  return (
    <div className="flex items-start gap-2 text-sm">
      <Dot state={ok ? (warn ? 'warn' : 'ok') : 'error'} />
      <div className="min-w-0">
        <p className={ok ? (warn ? 'text-amber-300' : 'text-emerald-400') : 'text-red-400'}>{text}</p>
        {error && <p className="mt-0.5 break-words text-xs text-neutral-400">{error}</p>}
      </div>
    </div>
  )
}

function PikPak({ data, loading, error, reload, guard }) {
  const [account, setAccount] = useState('')
  const [password, setPassword] = useState('')
  const [busy, setBusy] = useState('')
  const [message, setMessage] = useState(null) // {ok, text}
  const [test, setTest] = useState(null) // result of 用帳號密碼登入

  async function run(name, fn, okText) {
    setBusy(name)
    setMessage(null)
    try {
      await fn()
      if (okText) setMessage({ ok: true, text: okText })
      return true
    } catch (e) {
      if (e instanceof Unauthorized) guard(e)
      else setMessage({ ok: false, text: e.message })
      return false
    } finally {
      setBusy('')
    }
  }

  async function save(e) {
    e.preventDefault()
    if (await run('save', () => api.pikpakSaveAccount(account.trim(), password), '已儲存帳號密碼（寫入 .env，下次下載就會用）')) {
      setAccount('')
      setPassword('')
      reload()
    }
  }

  async function clear() {
    if (!window.confirm('清除儲存在 .env 的 PikPak 帳號密碼？')) return
    if (await run('clear', () => api.pikpakSaveAccount('', ''), '已清除帳號密碼')) reload()
  }

  async function passwordTest() {
    if (!window.confirm('用帳號密碼登入 PikPak 一次？\n太常用密碼登入 PikPak 會暫停帳號（安全審查），所以 10 分鐘內只能試一次。')) return
    setTest(null)
    let result = null
    if (await run('test', async () => (result = await api.pikpakPasswordTest()))) {
      setTest(result.check)
      reload(result)
    }
  }

  async function toggleFirefox(on) {
    if (await run('firefox', () => api.pikpakFirefox(on))) reload()
  }

  async function forget() {
    if (!window.confirm('清除儲存的 PikPak 登入？下次下載會重新登入（先用 Firefox 的登入）。')) return
    if (await run('forget', () => api.pikpakForget(), '已清除儲存的登入')) reload()
  }

  const check = data?.check
  const firefox = data?.firefox
  const acc = data?.account
  const allowance = check?.allowance
  return (
    <Card title="☁️ PikPak" subtitle="分享的影片沒有登入只能下載預覽的部分，登入後會轉存到你的雲端再下載完整檔案。">
      {error ? (
        <Status ok={false} text="無法檢查" error={error} />
      ) : (
        <Status
          loading={loading && !data}
          ok={check?.ok}
          text={check?.ok ? `已登入（用${VIA[check.via] || check.via}）${check.user ? ` · ${check.user}` : ''}` : '沒有可用的登入：只開放預覽的影片會略過'}
          error={check?.ok ? '' : check?.error}
        />
      )}
      {check?.ok && (
        <div className="space-y-1">
          <Row label="雲端空間">
            已用 {size(check.space.usage + check.space.trash)} / {size(check.space.limit)}
            {check.space.trash > 0 && <span className="text-neutral-500">（垃圾桶 {size(check.space.trash)}）</span>}
          </Row>
          {allowance && (
            <>
              <Row label="今天下載額度">剩 {size(allowance.day)} / {size(allowance.day_total)}</Row>
              <Row label="本月下載額度">剩 {size(allowance.month)} / {size(allowance.month_total)}</Row>
            </>
          )}
        </div>
      )}

      {data && (
        <>
          <Part title="1. Firefox 的登入">
            <label className="flex items-center gap-2 text-sm">
              <input
                type="checkbox"
                checked={!!firefox.enabled}
                disabled={!!busy}
                onChange={(e) => toggleFirefox(e.target.checked)}
                className="accent-[var(--color-accent)]"
              />
              使用 Firefox 的 PikPak 登入（不用密碼，最不容易被 PikPak 擋）
            </label>
            {firefox.found ? (
              <Row label="狀態">
                <span className="text-emerald-400">Firefox 已登入 PikPak</span>
                <span className="text-neutral-500">
                  {' '}· {firefox.fresh ? `登入憑證 ${until(firefox.expires_at)}（Firefox 會自己更新）` : '登入憑證已過期，下載時會自動更新'} · 設定檔 {firefox.profile}
                </span>
              </Row>
            ) : (
              <Row label="狀態">
                <span className="text-amber-300">{firefox.error}</span>
              </Row>
            )}
          </Part>

          <Part title="2. 儲存的登入">
            {data.saved ? (
              <div className="flex flex-wrap items-center gap-2">
                <Row label="狀態">
                  {SOURCE[data.saved.source] || data.saved.source} · {until(data.saved.expires_at)}（過期會自動更新）
                </Row>
                <button onClick={forget} disabled={!!busy} className="rounded-lg bg-neutral-800 px-2.5 py-1 text-xs hover:bg-neutral-700 disabled:opacity-40">
                  清除儲存的登入
                </button>
              </div>
            ) : (
              <Row label="狀態">
                <span className="text-neutral-400">沒有（Firefox 的登入過期或用密碼登入後會存在這台電腦的 pikpak_session.json）</span>
              </Row>
            )}
          </Part>

          <Part title="3. 帳號密碼（上面都不能用時才會用）">
            <Row label="狀態">
              {acc.set ? (
                <>
                  已設定 <span className="font-mono">{acc.account}</span>
                  <button onClick={clear} disabled={!!busy} className="ml-2 rounded-lg bg-neutral-800 px-2.5 py-1 text-xs hover:bg-neutral-700 disabled:opacity-40">
                    清除
                  </button>
                </>
              ) : (
                <span className="text-neutral-400">沒有設定</span>
              )}
            </Row>
            <form onSubmit={save} className="flex flex-wrap gap-2" autoComplete="off">
              <input
                value={account}
                onChange={(e) => setAccount(e.target.value)}
                placeholder={acc.set ? '新的帳號（Email / 手機）' : '帳號（Email / 手機）'}
                autoComplete="off"
                className="min-w-0 flex-1 rounded-lg bg-neutral-800 px-3 py-1.5 text-sm outline-none ring-1 ring-white/10 focus:ring-accent"
              />
              <input
                type="password"
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                placeholder="密碼"
                autoComplete="new-password"
                className="min-w-0 flex-1 rounded-lg bg-neutral-800 px-3 py-1.5 text-sm outline-none ring-1 ring-white/10 focus:ring-accent"
              />
              <button
                type="submit"
                disabled={!!busy || !account.trim() || !password}
                className="rounded-lg bg-accent px-3 py-1.5 text-sm font-medium text-white hover:bg-accent-hover disabled:opacity-40"
              >
                {busy === 'save' ? '儲存中…' : '儲存'}
              </button>
            </form>
            <div className="flex flex-wrap items-center gap-2">
              <button
                onClick={passwordTest}
                disabled={!!busy || !acc.set || acc.wait > 0}
                className="rounded-lg bg-neutral-800 px-3 py-1.5 text-sm hover:bg-neutral-700 disabled:opacity-40"
              >
                {busy === 'test' ? '登入中…' : '🔐 用帳號密碼登入'}
              </button>
              <span className="text-xs text-neutral-500">
                {acc.wait > 0 ? `${Math.ceil(acc.wait / 60)} 分鐘後才能再用密碼登入` : '打開這頁不會用密碼登入；按這個才會試一次（10 分鐘內最多一次）'}
              </span>
            </div>
            {test && (
              <Status
                ok={test.ok}
                text={test.ok ? `帳號密碼登入成功${test.user ? ` · ${test.user}` : ''}` : '帳號密碼登入失敗'}
                error={test.ok ? '' : test.error}
              />
            )}
            <p className="text-xs text-neutral-500">帳號密碼存在電腦上程式資料夾的 .env，不會顯示在網頁上。</p>
          </Part>
        </>
      )}
      {message && <p className={`text-sm ${message.ok ? 'text-emerald-400' : 'text-red-400'}`}>{message.text}</p>}
    </Card>
  )
}

function X({ data, loading, error }) {
  const check = data?.check
  const tools = data?.tools
  const firefox = data?.firefox
  return (
    <Card title="𝕏 X (Twitter)" subtitle="X 的影片下載和帳號掃描都用 Firefox 的 X 登入（cookie）。">
      {error ? (
        <Status ok={false} text="無法檢查" error={error} />
      ) : (
        <Status
          loading={loading && !data}
          ok={check?.ok}
          text={check?.ok ? `已登入 ${check.user}${check.name ? `（${check.name}）` : ''}${check.protected ? ' · 私人帳號' : ''}` : check?.suspended ? `${check.user} 被停用` : 'X 沒有登入'}
          error={check?.ok ? '' : check?.error}
        />
      )}
      {data && (
        <div className="space-y-1">
          <Row label="Firefox">
            {firefox.found ? (
              <>
                有 X 的登入 cookie<span className="text-neutral-500"> · 到期 {date(firefox.expires)} · 設定檔 {firefox.profile}</span>
              </>
            ) : (
              <span className="text-amber-300">{firefox.error}</span>
            )}
          </Row>
          <Row label="yt-dlp">{tools.yt_dlp || <span className="text-red-400">沒有安裝</span>}<span className="text-neutral-500"> · 單篇貼文的影片</span></Row>
          <Row label="gallery-dl">
            {tools.gallery_dl || <span className="text-red-400">沒有安裝</span>}
            <span className="text-neutral-500"> · 整個帳號的掃描</span>
            {tools.gallery_dl && !tools.gallery_dl_ok && (
              <span className="block text-xs text-amber-300">
                版本太舊（需要 {tools.gallery_dl_min} 以上），X 帳號掃描會失敗：重新打包安裝檔（package_windows.bat 會更新），從原始碼執行的話用 pip install -U gallery-dl
              </span>
            )}
          </Row>
        </div>
      )}
    </Card>
  )
}

export default function Logins({ guard, onLogout }) {
  const [pikpak, setPikpak] = useState({ data: null, loading: true, error: '' })
  const [x, setX] = useState({ data: null, loading: true, error: '' })
  const checkedAt = useRef(0)
  const alive = useRef(true)

  const loadPikpak = useCallback(
    (preset) => {
      if (preset) return setPikpak({ data: preset, loading: false, error: '' })
      setPikpak((s) => ({ ...s, loading: true }))
      api
        .pikpakLogin()
        .then((data) => alive.current && setPikpak({ data, loading: false, error: '' }))
        .catch((e) => {
          if (e instanceof Unauthorized) return guard(e)
          if (alive.current) setPikpak((s) => ({ ...s, loading: false, error: e.message }))
        })
    },
    [guard],
  )

  const loadX = useCallback(() => {
    setX((s) => ({ ...s, loading: true }))
    api
      .xLogin()
      .then((data) => alive.current && setX({ data, loading: false, error: '' }))
      .catch((e) => {
        if (e instanceof Unauthorized) return guard(e)
        if (alive.current) setX((s) => ({ ...s, loading: false, error: e.message }))
      })
  }, [guard])

  const checkAll = useCallback(() => {
    checkedAt.current = Date.now()
    loadPikpak()
    loadX()
  }, [loadPikpak, loadX])

  useEffect(() => {
    alive.current = true
    checkAll()
    const onVisible = () => {
      if (document.visibilityState === 'visible' && Date.now() - checkedAt.current > RECHECK_AFTER * 1000) checkAll()
    }
    document.addEventListener('visibilitychange', onVisible)
    return () => {
      alive.current = false
      document.removeEventListener('visibilitychange', onVisible)
    }
  }, [checkAll])

  const busy = pikpak.loading || x.loading
  return (
    <div className="mx-auto max-w-2xl px-4 pb-16">
      <header className="sticky top-0 z-10 -mx-4 mb-4 flex items-center gap-3 bg-neutral-950/90 px-4 py-3 backdrop-blur">
        <h1 className="text-lg font-semibold">登入檢查</h1>
        <button
          onClick={checkAll}
          disabled={busy}
          className="ml-auto rounded-lg bg-neutral-800 px-3 py-1.5 text-sm hover:bg-neutral-700 disabled:opacity-40"
        >
          {busy ? '檢查中…' : '↻ 重新檢查'}
        </button>
        <AppMenu onLogout={onLogout} />
      </header>
      <p className="mb-6 rounded-lg bg-neutral-900 px-3 py-2 text-xs text-neutral-400 ring-1 ring-white/10">
        需要登入的下載來源。打開這頁就會實際連線檢查一次；登入都是用電腦上的 Firefox（或儲存的帳號密碼），不是這個瀏覽器。
      </p>
      <PikPak data={pikpak.data} loading={pikpak.loading} error={pikpak.error} reload={loadPikpak} guard={guard} />
      <X data={x.data} loading={x.loading} error={x.error} />
    </div>
  )
}
