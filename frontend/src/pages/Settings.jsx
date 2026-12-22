import { useEffect, useRef, useState } from 'react'
import AppMenu from '../components/AppMenu.jsx'
import { api, BOT_STATES } from '../api.js'
import {
  defaultQuality, fillScreen, kbpsText, LEVELS, ORIGINAL, perHourText, setDefaultQuality, setFillScreen,
} from '../settings.js'

// 設定: 服務 (the Telegram Bot and the Windows app on the PC: state, restart) and the playback
// preferences of this browser (stored in localStorage, so every device keeps its own)

function since(seconds) {
  if (!seconds) return ''
  const s = Math.max(0, Date.now() / 1000 - seconds)
  if (s < 60) return '不到 1 分鐘'
  if (s < 3600) return `${Math.floor(s / 60)} 分鐘`
  if (s < 86400) return `${Math.floor(s / 3600)} 小時 ${Math.floor((s % 3600) / 60)} 分鐘`
  return `${Math.floor(s / 86400)} 天 ${Math.floor((s % 86400) / 3600)} 小時`
}

const APP_WAIT = 120 // seconds to wait for the restarted app before saying it didn't come back

// 服務: the state is polled every 3 s while the page is open; restarting the app waits for the server to
// answer with a new process id (the old one is gone for a few seconds in between)
function Service() {
  const [system, setSystem] = useState(null)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState('') // 'bot' | 'app' while a request is being sent
  const [appRestart, setAppRestart] = useState(null) // {pid, started, gone, done, failed}
  const [, tick] = useState(0)
  const restart = useRef(null)
  restart.current = appRestart

  useEffect(() => {
    let alive = true
    async function poll() {
      try {
        const s = await api.system()
        if (!alive) return
        setSystem(s)
        const r = restart.current
        if (r && !r.done && s.pid !== r.pid) setAppRestart({ ...r, done: true })
      } catch {
        // the app is between its old and new copy while restarting
        if (alive && restart.current && !restart.current.done) setAppRestart((r) => r && { ...r, gone: true })
      }
      const r = restart.current
      if (r && !r.done && Date.now() / 1000 - r.started > APP_WAIT) setAppRestart({ ...r, failed: true, done: true })
      tick((n) => n + 1)
    }
    poll()
    const timer = setInterval(poll, restart.current && !restart.current.done ? 2000 : 3000)
    return () => {
      alive = false
      clearInterval(timer)
    }
  }, [appRestart?.done])

  async function restartBot() {
    if (!window.confirm('重新啟動 Telegram Bot？\n正在下載的項目會中斷（「/chats」整個頻道的下載之後會接著下載），還在詢問資料夾的項目要重新傳一次。')) return
    setBusy('bot')
    setError('')
    try {
      await api.restartBot()
      setSystem((s) => s && { ...s, bot: { ...s.bot, state: 'restarting' } })
    } catch (e) {
      setError(e.message)
    } finally {
      setBusy('')
    }
  }

  async function restartApp() {
    if (!window.confirm('重新啟動整個 Windows 程式？\n會關閉程式（Bot 和網頁影片庫）再重新開啟，大約 10–30 秒，這個頁面會自動恢復。正在下載的項目會中斷。')) return
    setBusy('app')
    setError('')
    try {
      const r = await api.restartApp()
      setAppRestart({ pid: r.pid ?? system?.pid, started: Date.now() / 1000, gone: false, done: false })
    } catch (e) {
      setError(e.message)
    } finally {
      setBusy('')
    }
  }

  const bot = system?.bot
  const state = BOT_STATES[bot?.state] || BOT_STATES.unknown
  const waiting = appRestart && !appRestart.done
  return (
    <section className="mb-8 space-y-3">
      <div>
        <h2 className="font-semibold">服務</h2>
        <p className="text-xs text-neutral-400">電腦上的 Windows 程式。Bot 沒有回應時可以在這裡重新啟動。</p>
      </div>
      <div className="space-y-3 rounded-lg bg-neutral-900 px-3 py-3 ring-1 ring-white/10">
        {!system ? (
          <p className="text-sm text-neutral-400">{waiting ? '' : '讀取中…'}</p>
        ) : bot ? (
          <div className="text-sm">
            <p className="flex items-center gap-2">
              <span className={`h-2.5 w-2.5 shrink-0 rounded-full ${state.dot}`} />
              <span>Telegram Bot</span>
              <span className={`font-medium ${state.text}`}>{state.label}</span>
              {bot.since && bot.state !== 'restarting' && (
                <span className="text-xs text-neutral-500">
                  {bot.state === 'running' ? `已執行 ${since(bot.since)}` : `${since(bot.since)}前停止`}
                </span>
              )}
            </p>
            {bot.error && bot.state !== 'running' && <p className="mt-1 break-words pl-[18px] text-xs text-red-400">原因：{bot.error}</p>}
          </div>
        ) : (
          <p className="text-sm text-neutral-400">影片庫是用命令列模式啟動的，無法從網頁控制 Bot 和程式。</p>
        )}

        {waiting && (
          <p className="flex items-center gap-2 text-sm text-amber-300" aria-live="polite">
            <span className="h-4 w-4 animate-spin rounded-full border-2 border-amber-300/30 border-t-amber-300" />
            {appRestart.gone ? '程式重新開啟中…' : '正在關閉程式…'}（{Math.round(Date.now() / 1000 - appRestart.started)} 秒）
          </p>
        )}
        {appRestart?.done && (
          <p className={`text-sm ${appRestart.failed ? 'text-red-400' : 'text-emerald-400'}`} aria-live="polite">
            {appRestart.failed ? `${APP_WAIT} 秒內沒有恢復，請到電腦上檢查程式是否有開啟。` : '程式已重新啟動。'}
          </p>
        )}
        {error && <p className="text-sm text-red-400">{error}</p>}

        {(system?.restart_bot || system?.restart_app) && (
          <div className="flex flex-wrap gap-2">
            {system.restart_bot && (
              <button
                onClick={restartBot}
                disabled={!!busy || waiting || bot?.state === 'restarting'}
                className="rounded-lg bg-accent px-3 py-1.5 text-sm font-medium text-white hover:bg-accent-hover disabled:opacity-40"
              >
                {busy === 'bot' ? '送出中…' : '🔄 重新啟動 Bot'}
              </button>
            )}
            {system.restart_app && (
              <button
                onClick={restartApp}
                disabled={!!busy || waiting}
                className="rounded-lg bg-neutral-800 px-3 py-1.5 text-sm hover:bg-neutral-700 disabled:opacity-40"
              >
                {busy === 'app' ? '送出中…' : '⟳ 重新啟動整個程式'}
              </button>
            )}
          </div>
        )}
        {(system?.restart_bot || system?.restart_app) && (
          <p className="text-xs text-neutral-500">
            Bot 不回應時先試「重新啟動 Bot」；還是不行，或網頁影片庫也怪怪的，再「重新啟動整個程式」（關閉 Windows 程式再開啟）。
          </p>
        )}
      </div>
    </section>
  )
}

function Option({ name, checked, onChange, title, detail }) {
  return (
    <label
      className={`flex cursor-pointer items-start gap-3 rounded-lg px-3 py-2.5 ring-1 transition ${
        checked ? 'bg-accent/15 ring-accent/70' : 'bg-neutral-900 ring-white/10 hover:ring-white/25'
      }`}
    >
      <input type="radio" name={name} checked={checked} onChange={onChange} className="mt-1 accent-[var(--color-accent)]" />
      <span className="min-w-0">
        <span className="block text-sm font-medium">{title}</span>
        {detail && <span className="block text-xs text-neutral-400">{detail}</span>}
      </span>
    </label>
  )
}

export default function Settings({ onLogout }) {
  const [quality, setQuality] = useState(defaultQuality)
  const [fill, setFill] = useState(fillScreen)
  const [saved, setSaved] = useState(false)

  function done() {
    setSaved(true)
    setTimeout(() => setSaved(false), 1500)
  }

  function pickQuality(q) {
    setQuality(q)
    setDefaultQuality(q)
    done()
  }

  function pickFill(value) {
    setFill(value)
    setFillScreen(value)
    done()
  }

  return (
    <div className="mx-auto max-w-2xl px-4 pb-16">
      <header className="sticky top-0 z-10 -mx-4 mb-4 flex items-center gap-3 bg-neutral-950/90 px-4 py-3 backdrop-blur">
        <h1 className="text-lg font-semibold">設定</h1>
        <span className={`ml-auto text-sm text-emerald-400 transition-opacity ${saved ? 'opacity-100' : 'opacity-0'}`} aria-live="polite">
          已儲存
        </span>
        <AppMenu onLogout={onLogout} />
      </header>

      <Service />

      <p className="mb-6 rounded-lg bg-neutral-900 px-3 py-2 text-xs text-neutral-400 ring-1 ring-white/10">
        以下的設定只存在這個瀏覽器，手機和電腦可以各自設定（例如手機用 720p 低省流量，電腦用原始）。
      </p>

      <section className="mb-8 space-y-3">
        <div>
          <h2 className="font-semibold">預設播放畫質</h2>
          <p className="text-xs text-neutral-400">
            打開影片時用的畫質。播放器右下的畫質選單可以臨時切換，只套用在那部影片。
            影片解析度比選的畫質低時，用它能用的最高畫質。
          </p>
        </div>
        <div className="grid gap-2 sm:grid-cols-2">
          <div className="sm:col-span-2">
            <Option
              name="quality"
              checked={quality === ORIGINAL}
              onChange={() => pickQuality(ORIGINAL)}
              title="原始"
              detail="直接播放原始檔，畫質最好、跳轉最快，流量也最大；瀏覽器無法播放的格式會用最高的轉檔畫質"
            />
          </div>
          {LEVELS.map((l) => (
            <Option
              key={l.key}
              name="quality"
              checked={quality === l.key}
              onChange={() => pickQuality(l.key)}
              title={`${l.label}（即時轉檔）`}
              detail={`最高 ${kbpsText(l.kbps)} · 每小時約 ${perHourText(l.kbps)}`}
            />
          ))}
        </div>
      </section>

      <section className="space-y-3">
        <div>
          <h2 className="font-semibold">轉檔播放器全螢幕</h2>
          <p className="text-xs text-neutral-400">全螢幕時也可以用「填滿 / 完整」按鈕切換，切換後會記住。</p>
        </div>
        <div className="grid gap-2 sm:grid-cols-2">
          <Option name="fill" checked={fill} onChange={() => pickFill(true)} title="填滿"
            detail="畫面填滿螢幕（含瀏海區域），沒有黑邊，邊緣可能被裁掉一點" />
          <Option name="fill" checked={!fill} onChange={() => pickFill(false)} title="完整"
            detail="顯示完整畫面，螢幕比例不同時兩側或上下會有黑邊" />
        </div>
      </section>
    </div>
  )
}
