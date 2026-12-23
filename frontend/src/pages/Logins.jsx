import { useCallback, useEffect, useRef, useState } from 'react'
import AppMenu from '../components/AppMenu.jsx'
import { api, Unauthorized } from '../api.js'

// 🔑 登入檢查: the logins the link downloaders borrow from Firefox (PikPak: Firefox's web login and the tokens
// saved from it, v3.21.0: never an account / password; X: Firefox cookies). Opening the page (or coming back
// to the browser tab after RECHECK_AFTER s) checks every source live. Tokens never come back from the server.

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

const VIA = { firefox: 'Firefox 的登入', saved: '儲存的登入' }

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
  const [busy, setBusy] = useState(false)
  const [message, setMessage] = useState(null) // {ok, text}

  async function forget() {
    if (!window.confirm('清除儲存的 PikPak 登入？下次下載會重新讀 Firefox 的登入。')) return
    setBusy(true)
    setMessage(null)
    try {
      await api.pikpakForget()
      setMessage({ ok: true, text: '已清除儲存的登入' })
      reload()
    } catch (e) {
      if (e instanceof Unauthorized) guard(e)
      else setMessage({ ok: false, text: e.message })
    } finally {
      setBusy(false)
    }
  }

  const check = data?.check
  const firefox = data?.firefox
  const allowance = check?.allowance
  return (
    <Card title="☁️ PikPak" subtitle="分享的影片沒有登入只能下載預覽的部分；用 Firefox 的 PikPak 登入，就會轉存到你的雲端再下載完整檔案。">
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
            已用 {size(check.space.usage)} / {size(check.space.limit)}
            {check.space.trash > 0 && <span className="text-neutral-500">（含資源回收桶 {size(check.space.trash)}）</span>}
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
        <div className="space-y-1 border-t border-white/10 pt-3">
          <Row label="Firefox">
            {firefox.found && !firefox.fresh && !check?.ok ? (
              <span className="text-amber-300">
                PikPak 的登入已過期，用 Firefox 打開 mypikpak.com 重新登入<span className="text-neutral-500"> · 設定檔 {firefox.profile}</span>
              </span>
            ) : firefox.found ? (
              <>
                <span className="text-emerald-400">已登入 PikPak</span>
                <span className="text-neutral-500">
                  {' '}· {firefox.fresh ? `登入憑證 ${until(firefox.expires_at)}（Firefox 會自己更新）` : '登入憑證已過期，下載時會自動換新的'} · 設定檔 {firefox.profile}
                </span>
              </>
            ) : (
              <span className="text-amber-300">{firefox.error}</span>
            )}
          </Row>
          <Row label="儲存的登入">
            {data.saved ? (
              <>
                從 Firefox 的登入延續 · {until(data.saved.expires_at)}（過期會自動更新）
                <button onClick={forget} disabled={busy} className="ml-2 rounded-lg bg-neutral-800 px-2.5 py-1 text-xs hover:bg-neutral-700 disabled:opacity-40">
                  清除
                </button>
              </>
            ) : (
              <span className="text-neutral-400">沒有（Firefox 的登入過期時換到的新登入會存在這台電腦）</span>
            )}
          </Row>
        </div>
      )}
      {!check?.ok && data && (
        <p className="text-xs text-neutral-400">
          登入方法：在跑這個程式的電腦上用 Firefox 打開 mypikpak.com 登入，再按右上角「↻ 重新檢查」。不會用帳號密碼登入（常用密碼登入會被 PikPak 暫停帳號）。
        </p>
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
        需要登入的下載來源。打開這頁就會實際連線檢查一次；登入都是用跑這個程式的電腦上的 Firefox，不是這個瀏覽器。
      </p>
      <PikPak data={pikpak.data} loading={pikpak.loading} error={pikpak.error} reload={loadPikpak} guard={guard} />
      <X data={x.data} loading={x.loading} error={x.error} />
    </div>
  )
}
