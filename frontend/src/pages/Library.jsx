import { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { useNavigate, useSearchParams } from 'react-router-dom'
import { api, baseName, KINDS, parentOf, qualityKey, readSession, rememberKind, saveList, storedKind, writeSession } from '../api.js'
import VideoCard, { Masonry, VideoRow } from '../components/VideoCard.jsx'
import FolderTree from '../components/FolderTree.jsx'
import AppMenu from '../components/AppMenu.jsx'
import { BulkEditDialog, ContextMenu, DeepCompareDialog, MergeDialog, PromptDialog } from '../components/Dialogs.jsx'

// 畫面方向 filter (?shape=): the server's `orientation` (rotation of phone videos applied);
// square items show under both, items whose info isn't ready yet under neither
const SHAPES = {
  '': { label: '全部', title: '直式和橫式都顯示' },
  landscape: { label: '橫式', title: '只顯示橫式（寬大於高）', icon: 'h-2.5 w-3.5' },
  portrait: { label: '直式', title: '只顯示直式（高大於寬）', icon: 'h-3.5 w-2.5' },
}

// 評分 filter (?rating=): at least n hearts, or only rated / unrated items
const RATINGS = {
  '': '全部',
  5: '♥ 5',
  4.5: '♥ 4.5 以上',
  4: '♥ 4 以上',
  3.5: '♥ 3.5 以上',
  3: '♥ 3 以上',
  2: '♥ 2 以上',
  1: '♥ 1 以上',
  rated: '已評分',
  none: '未評分',
}

function ratingMatches(filter, rating) {
  if (!filter) return true
  if (filter === 'rated') return rating > 0
  if (filter === 'none') return !rating
  return rating >= Number(filter)
}

const SORTS = {
  added:{ label: '最新加入', fn: (a, b) => (b.added || 0) - (a.added || 0) },
  title: { label: '標題', fn: (a, b) => a.title.localeCompare(b.title, 'zh-Hant') },
  duration: { label: '片長', fn: (a, b) => (b.duration || 0) - (a.duration || 0) },
  size: { label: '檔案大小', fn: (a, b) => (b.size || 0) - (a.size || 0) },
  // most hearts first, unrated last; the same rating newest first
  rating: { label: '評分', fn: (a, b) => (b.rating || 0) - (a.rating || 0) || (b.added || 0) - (a.added || 0) },
  // resolution (short side, so portrait videos count the same) first, then bit rate
  quality: {
    label: '畫質',
    fn: (a, b) =>
      Math.min(b.width || 0, b.height || 0) - Math.min(a.width || 0, a.height || 0) || (b.bit_rate || 0) - (a.bit_rate || 0),
  },
  // by 系列 name, items without one last; within a series by title
  series: {
    label: '系列',
    fn: (a, b) =>
      !a.series - !b.series || (a.series || '').localeCompare(b.series || '', 'zh-Hant') || a.title.localeCompare(b.title, 'zh-Hant'),
  },
  // random, but fixed by the seed in the URL (?seed=): a reload / the background refresh keeps the order and
  // the scroll position, new items land in random places; 🎲 picks a new seed. Sorted in `shown`.
  random: { label: '隨機', fn: null },
}

// FNV-1a of seed + id: each item's place in the random order
function randomKey(seed, id) {
  let h = 2166136261
  const s = `${seed}:${id}`
  for (let i = 0; i < s.length; i++) {
    h ^= s.charCodeAt(i)
    h = Math.imul(h, 16777619)
  }
  return h >>> 0
}

const newSeed = () => Math.random().toString(36).slice(2, 8)

function readView() {
  try {
    return localStorage.getItem('tad.view') === 'list' ? 'list' : 'grid'
  } catch {
    return 'grid'
  }
}

function Select({ value, onChange, children, label, className = '' }) {
  return (
    <label className={`flex items-center gap-2 text-sm max-sm:min-w-0 max-sm:flex-[1_1_40%] ${className}`}>
      <span className="shrink-0 text-neutral-400">{label}</span>
      <select
        value={value}
        onChange={(e) => onChange(e.target.value)}
        className="min-w-0 max-w-48 rounded-lg bg-neutral-800 px-2 py-1.5 outline-none ring-1 ring-white/10 focus:ring-accent max-sm:max-w-none max-sm:flex-1"
      >
        {children}
      </select>
    </label>
  )
}

// a path after `from` was renamed / moved to `to` (for keeping the selected folder)
function remap(path, from, to) {
  if (path === from) return to
  if (path.startsWith(from + '/')) return to + path.slice(from.length)
  return path
}

export default function Library({ guard, onLogout }) {
  const navigate = useNavigate()
  const [videos, setVideos] = useState(null)
  const [folders, setFolders] = useState([{ path: '', videos: 0 }])
  const [tags, setTags] = useState({ actors: [], series: [], labels: [] })
  const [processing, setProcessing] = useState(0)
  const [busy, setBusy] = useState(false)
  const [view, setView] = useState(readView)
  const [menu, setMenu] = useState(null) // { x, y, items }
  const [dialog, setDialog] = useState(null) // PromptDialog props
  const [toast, setToast] = useState(null)
  const [sidebar, setSidebar] = useState(false) // mobile drawer
  const [filtersOpen, setFiltersOpen] = useState(false) // phones: the filters fold away behind 「篩選」
  const [selecting, setSelecting] = useState(false) // multi-select mode
  const [selected, setSelected] = useState(() => new Set()) // ids
  const [bulk, setBulk] = useState(false) // BulkEditDialog open
  const [comparison, setComparison] = useState(null) // 嘗試合併: similarities of the selected videos (MergeDialog)
  const [merging, setMerging] = useState(false) // comparing
  const [deepIds, setDeepIds] = useState(null) // 加強比對 of exactly two videos (DeepCompareDialog)
  const anchor = useRef(null) // last clicked item, start of a Shift-click range
  const toastTimer = useRef(null)
  const [params, setParams] = useSearchParams() // filters live in the URL so "back" keeps them

  const q = params.get('q') || ''
  const actor = params.get('actor') || ''
  const series = params.get('series') || ''
  const label = params.get('label') || '' // 標籤
  const rating = RATINGS[params.get('rating')] ? params.get('rating') : '' // 評分
  const folder = params.get('folder') || ''
  const shape = SHAPES[params.get('shape')] ? params.get('shape') : '' // 直式 / 橫式 ('' = 全部)
  const broken = params.get('broken') === '1' // only files that can't be read (error) or are cut off (damage)
  const sort =SORTS[params.get('sort')] ? params.get('sort') : 'added'
  const seed = params.get('seed') || '' // 隨機: fixes the order
  const kind = KINDS[params.get('kind')] ? params.get('kind') : storedKind() // 影片 / 圖片 / 全部
  const apiKind = kind === 'all' ? '' : kind
  const K = KINDS[kind]

  function setParam(key, value) {
    const next = new URLSearchParams(params)
    if (value) next.set(key, value)
    else next.delete(key)
    setParams(next, { replace: true })
  }

  // 隨機 needs a seed in the URL (a new one each time it is picked or 🎲 is pressed); other sorts drop it
  function setSort(value, reshuffle = false) {
    const next = new URLSearchParams(params)
    if (value === 'added') next.delete('sort')
    else next.set('sort', value)
    if (value === 'random') {
      if (reshuffle || !next.get('seed')) next.set('seed', newSeed())
    } else next.delete('seed')
    setParams(next, { replace: true })
    if (reshuffle) window.scrollTo(0, 0)
  }

  // a link / bookmark with ?sort=random but no seed gets one
  useEffect(() => {
    if (sort === 'random' && !seed) setSort('random')
  }, [sort, seed])

  // link: optional { label, to } shown as a button in the toast
  function notify(text, error = false, link = null) {
    setToast({ text, error, link })
    clearTimeout(toastTimer.current)
    toastTimer.current = setTimeout(() => setToast(null), error ? 6000 : link ? 6000 : 3000)
  }

  async function load() {
    try {
      const [v, t, f] = await Promise.all([api.videos(apiKind), api.tags(), api.folders()])
      setVideos(v.videos)
      setProcessing(v.processing)
      setTags(t)
      setFolders(f.folders)
    } catch (e) {
      guard(e)
    }
  }

  useEffect(() => {
    load()
  }, [apiKind])

  function switchKind(k) {
    rememberKind(k)
    setVideos(null)
    setParam('kind', k)
  }

  // while screenshots / info are being generated, refresh so new covers appear
  useEffect(() => {
    if (!processing) return
    const timer = setTimeout(load, 4000)
    return () => clearTimeout(timer)
  }, [processing, videos])

  function switchView(v) {
    setView(v)
    try {
      localStorage.setItem('tad.view', v)
    } catch {}
  }

  async function act(fn, success) {
    try {
      const result = await fn()
      if (success) notify(success)
      await load()
      return result
    } catch (e) {
      try {
        guard(e)
      } catch (err) {
        notify(err.message, true)
      }
    }
  }

  async function rescan() {
    setBusy(true)
    await act(() => api.rescan())
    setBusy(false)
  }

  // ── folder / file actions ──

  function addFolder(parent) {
    setDialog({
      title: '新增資料夾',
      label: `位置：/${parent}`,
      confirmText: '建立',
      onSubmit: async (name) => {
        const { path } = await api.createFolder(parent, name)
        setDialog(null)
        notify(`已建立「${name}」`)
        await load()
        setParam('folder', path)
      },
    })
  }

  function renameFolder(path) {
    setDialog({
      title: '重新命名資料夾',
      initial: baseName(path),
      confirmText: '重新命名',
      onSubmit: async (name) => {
        const { path: renamed } = await api.renameFolder(path, name)
        setDialog(null)
        notify('已重新命名')
        await load()
        if (folder) setParam('folder', remap(folder, path, renamed))
      },
    })
  }

  function renameVideo(video) {
    setDialog({
      title: video.kind === 'photo' ? '重新命名圖片檔' : '重新命名影片檔',
      label: '副檔名不輸入會自動保留；資訊與截圖會一起改名',
      initial: video.file,
      confirmText: '重新命名',
      onSubmit: async (name) => {
        await api.renameVideo(video.id, name)
        setDialog(null)
        notify('已重新命名')
        await load()
      },
    })
  }

  function renameSeries(name) {
    setDialog({
      title: '修改系列名稱',
      label: `「${name}」的所有項目都會改成新名稱；改成已有的系列名稱會把兩個系列合併`,
      initial: name,
      confirmText: '修改',
      onSubmit: async (value) => {
        if (value === name) return setDialog(null)
        const result = await api.renameSeries(name, value)
        setDialog(null)
        notify(`已把 ${result.updated} 個項目的系列改為「${result.name}」`)
        await load()
        setParam('series', result.name)
      },
    })
  }

  async function deleteFolder(path) {
    if (!window.confirm(`確定要刪除空資料夾「${baseName(path)}」嗎？`)) return
    await act(() => api.deleteFolder(path), '已刪除資料夾')
    if (folder === path || folder.startsWith(path + '/')) setParam('folder', parentOf(path))
  }

  async function deleteVideo(video) {
    const what = video.kind === 'photo' ? '圖片' : '影片'
    if (!window.confirm(`確定要刪除「${video.file}」嗎？\n${what}檔與它的資訊、截圖都會刪除，無法復原。\n（下載紀錄會保留，之後可在「下載紀錄」重新下載）`)) return
    await act(() => api.remove(video.id), `已刪除${what}`)
  }

  async function dropItems(dest, items) {
    const folderMoves = (items.folders || []).filter((p) => p !== dest && parentOf(p) !== dest && !dest.startsWith(p + '/'))
    const videoMoves = (items.videos || []).filter((id) => videos?.find((v) => v.id === id)?.folder !== dest)
    if (!folderMoves.length && !videoMoves.length) return
    const result = await act(() => api.move(videoMoves, folderMoves, dest))
    if (!result) return
    if (result.failed.length) notify(result.failed.map((f) => `${f.name}：${f.error}`).join('\n'), true)
    else notify(`已移到 /${dest}`)
    for (const p of folderMoves) {
      if (folder === p || folder.startsWith(p + '/')) setParam('folder', remap(folder, p, dest ? `${dest}/${baseName(p)}` : baseName(p)))
    }
  }

  function folderMenu(x, y, path) {
    const info = folders.find((f) => f.path === path)
    const hasChildren = folders.some((f) => f.path && parentOf(f.path) === path)
    const items = [{ label: '📁 新增子資料夾', onClick: () => addFolder(path) }]
    if (path) {
      items.push(
        { label: '✏️ 重新命名', onClick: () => renameFolder(path) },
        '-',
        { label: '🗑 刪除（僅空資料夾）', danger: true, disabled: hasChildren || (info?.videos || 0) + (info?.photos || 0) > 0, onClick: () => deleteFolder(path) },
      )
    }
    setMenu({ x, y, items })
  }

  // ── multi-select ──

  // like Windows Explorer: click / Ctrl+click toggles the item and makes it the anchor; Shift+click selects
  // anchor..item (and only that); Ctrl+Shift+click adds anchor..item to the selection; the anchor stays
  function select(video, e = {}) {
    setSelecting(true)
    const ids = shown.map((v) => v.id)
    const a = anchor.current ? ids.indexOf(anchor.current) : -1
    const b = ids.indexOf(video.id)
    if (e.shiftKey && a >= 0 && b >= 0) {
      const range = ids.slice(Math.min(a, b), Math.max(a, b) + 1)
      setSelected((prev) => (e.ctrlKey || e.metaKey ? new Set([...prev, ...range]) : new Set(range)))
      return
    }
    setSelected((prev) => {
      const next = new Set(prev)
      if (next.has(video.id)) next.delete(video.id)
      else next.add(video.id)
      return next
    })
    anchor.current = video.id
  }

  function exitSelect() {
    setSelecting(false)
    setSelected(new Set())
    anchor.current = null
  }

  const selectAll = () => setSelected(new Set(shown.map((v) => v.id)))

  function describe(items) {
    const photos = items.filter((v) => v.kind === 'photo').length
    return [items.length - photos && `${items.length - photos} 部影片`, photos && `${photos} 張圖片`].filter(Boolean).join('、')
  }

  async function deleteSelected(items = picked) {
    if (!items.length) return
    const multi = items.filter((v) => v.versions > 1).length
    const lines = [
      `確定要刪除選取的 ${describe(items)} 嗎？`,
      '檔案與它們的資訊、截圖都會刪除，無法復原。',
      multi ? `其中 ${multi} 個有多個版本，只會刪除顯示的那個版本。` : '',
      '（下載紀錄會保留，之後可在「下載紀錄」重新下載）',
    ]
    if (!window.confirm(lines.filter(Boolean).join('\n'))) return
    setBusy(true)
    const result = await act(() => api.batchDelete(items.map((v) => v.id)))
    setBusy(false)
    if (!result) return
    if (result.failed.length) {
      const shownErrors = result.failed.slice(0, 5).map((f) => `${f.name}：${f.error}`)
      if (result.failed.length > 5) shownErrors.push(`…另外 ${result.failed.length - 5} 個`)
      notify(`已刪除 ${result.deleted} 個，${result.failed.length} 個失敗：\n${shownErrors.join('\n')}`, true)
    } else notify(`已刪除 ${result.deleted} 個項目`)
  }

  // 嘗試合併: compare the selected videos (nothing changes yet); MergeDialog picks the threshold and confirms
  async function mergeSelected() {
    const ids = picked.filter((v) => v.kind !== 'photo').map((v) => v.id)
    if (ids.length < 2 || merging) return
    setMerging(true)
    try {
      setComparison(await api.batchCompare(ids))
    } catch (e) {
      try {
        guard(e)
      } catch (err) {
        notify(err.message, true)
      }
    } finally {
      setMerging(false)
    }
  }

  // 加強比對: only for exactly two selected videos, slow, so only by hand
  function deepCompare() {
    const ids = picked.filter((v) => v.kind !== 'photo').map((v) => v.id)
    if (ids.length === 2) setDeepIds(ids)
  }

  // AI 辨識: queue 辨識主演 (faces) / 辨識系列 (same person + same outfit); progress and results on /recognition
  async function recognizeSelected(kind) {
    const ids = picked.map((v) => v.id)
    if (!ids.length) return
    try {
      const { job } = await api.recognize(kind, ids)
      notify(`已加入 AI 辨識佇列：${job.title}（${job.count} 個）`, false, { label: '查看進度', to: '/recognition' })
    } catch (e) {
      try {
        guard(e)
      } catch (err) {
        notify(err.message, true)
      }
    }
  }

  async function confirmMerge(groups) {
    const result = await api.batchMerge(groups) // errors stay in the dialog
    setComparison(null)
    setDeepIds(null)
    const versions = result.groups.reduce((n, g) => n + g.versions, 0)
    notify(`已合併成 ${result.groups.length} 部片（共 ${versions} 個版本）`)
    await load()
  }

  async function bulkUpdate(changes) {
    const result = await api.batchUpdate(picked.map((v) => v.id), changes)
    setBulk(false)
    notify(`已更新 ${result.updated} 個項目的資訊`)
    await load()
  }

  function videoMenu(x, y, video) {
    if (selected.has(video.id) && picked.length > 1) {
      setMenu({
        x,
        y,
        items: [
          { label: `🏷 編輯已選 ${picked.length} 個的主演 / 系列`, onClick: () => setBulk(true) },
          { label: '🔗 嘗試合併為同一部片', disabled: pickedVideos < 2 || merging, onClick: mergeSelected },
          { label: '🔬 加強比對（只限兩部影片）', disabled: pickedVideos !== 2, onClick: deepCompare },
          { label: '👤 AI 辨識主演', onClick: () => recognizeSelected('actor') },
          { label: '👗 AI 辨識系列', onClick: () => recognizeSelected('series') },
          { label: '✖ 取消選取', onClick: exitSelect },
          '-',
          { label: `🗑 刪除已選 ${picked.length} 個`, danger: true, onClick: () => deleteSelected() },
        ],
      })
      return
    }
    setMenu({
      x,
      y,
      items: [
        { label: selected.has(video.id) ? '☐ 取消選取' : '☑ 選取', onClick: () => select(video) },
        { label: video.kind === 'photo' ? '🖼 開啟' : '▶ 開啟', onClick: () => navigate(`/v/${video.id}`, { state: { back: params.toString() } }) },
        { label: '✏️ 重新命名', onClick: () => renameVideo(video) },
        { label: '📂 前往所在資料夾', onClick: () => setParam('folder', video.folder) },
        '-',
        { label: video.kind === 'photo' ? '🗑 刪除圖片' : '🗑 刪除影片', danger: true, onClick: () => deleteVideo(video) },
      ],
    })
  }

  const shown = useMemo(() => {
    if (!videos) return []
    const needle = q.trim().toLowerCase()
    const matching = videos
      .filter((v) => !actor || v.actors.includes(actor))
      .filter((v) => !series || v.series === series)
      .filter((v) => !label || (v.labels || []).includes(label))
      .filter((v) => ratingMatches(rating, v.rating || 0))
      .filter((v) => !folder || v.folder === folder || v.folder.startsWith(folder + '/'))
      .filter((v) => !shape || v.orientation === shape || v.orientation === 'square')
      .filter((v) => !broken || v.error || v.damage)
      .filter(
        (v) =>
          !needle ||
          [v.title, v.file, v.folder, v.series, v.description, ...v.actors, ...(v.labels || [])].some((s) => (s || '').toLowerCase().includes(needle)),
      )
    // versions of the same video show once: the best quality one that passes the filters
    const groupSize = {}
    for (const v of videos) if (v.group) groupSize[v.group] = (groupSize[v.group] || 0) + 1
    const best = {}
    const items = []
    for (const v of matching) {
      if (!v.group) items.push(v)
      else if (!best[v.group] || qualityKey(v) > qualityKey(best[v.group])) best[v.group] = v
    }
    for (const v of Object.values(best)) items.push({ ...v, versions: groupSize[v.group] })
    if (sort === 'random') {
      // the group id for a version, so switching the shown version doesn't move the video
      const key = new Map(items.map((v) => [v.id, randomKey(seed, v.group || v.id)]))
      return items.sort((a, b) => key.get(a.id) - key.get(b.id))
    }
    return items.sort(SORTS[sort]?.fn || SORTS.added.fn)
  }, [videos, q, actor, series, label, rating, folder, shape, broken, sort, seed])
  const brokenCount = useMemo(() => (videos || []).filter((v) => v.error || v.damage).length, [videos])

  // Scroll position per view (folder / filters / sort = the query string), kept for this tab: coming back
  // from a video or reloading puts the list where it was. Restored once, after the list has rendered;
  // nothing is saved before that (the short 載入中… page would scroll to 0 and overwrite it).
  const scrollKey = `tad.scroll:${params.toString()}`
  const restored = useRef(false)
  useEffect(() => {
    if (restored.current || videos === null) return
    restored.current = true
    const y = Number(readSession(scrollKey)) || 0
    if (y > 0) requestAnimationFrame(() => window.scrollTo(0, y))
  }, [videos])
  // layout effect: its cleanup runs before the next page replaces the list, so that page's scroll isn't saved
  useLayoutEffect(() => {
    let timer = null
    let last = null
    const save = () => {
      if (!restored.current) return
      last = window.scrollY
      clearTimeout(timer)
      timer = setTimeout(() => {
        writeSession(scrollKey, last)
        last = null
      }, 150)
    }
    window.addEventListener('scroll', save, { passive: true })
    return () => {
      window.removeEventListener('scroll', save)
      clearTimeout(timer)
      if (last !== null) writeSession(scrollKey, last) // the last scroll before leaving
    }
  }, [scrollKey])

  // the video page swipes through the videos in this order (same filters / sort, a group once)
  useEffect(() => {
    if (videos) saveList(params.toString(), shown.filter((v) => v.kind !== 'photo'))
  }, [shown])

  // only what is on screen can be selected: filtering / deleting drops the rest
  const picked = useMemo(() => shown.filter((v) => selected.has(v.id)), [shown, selected])
  const pickedIds = useMemo(() => picked.map((v) => v.id), [picked])
  const pickedVideos = picked.filter((v) => v.kind !== 'photo').length
  useEffect(() => {
    if (picked.length !== selected.size) setSelected(new Set(pickedIds))
  }, [picked])

  // select mode keys: Esc ends, Ctrl/⌘+A selects all, Delete deletes
  useEffect(() => {
    if (!selecting) return
    const onKey = (e) => {
      if (dialog || bulk || menu || /^(INPUT|TEXTAREA|SELECT)$/.test(e.target.tagName)) return
      if (e.key === 'Escape') exitSelect()
      else if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'a') {
        e.preventDefault()
        selectAll()
      } else if (e.key === 'Delete' && picked.length) deleteSelected()
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [selecting, shown, picked, dialog, bulk, menu])

  // ── drag-select (mouse only; on touch screens a drag scrolls): press on empty space and drag a box,
  // every item it touches is selected. No key: replaces the selection · Shift: adds · Ctrl/⌘: toggles.
  // A plain click on empty space clears the selection. Near the top / bottom edge the page scrolls.
  const marquee = useRef(null) // { x0, y0 (page), x, y (client), mode, base, active, rects, hitKey }
  const boxEl = useRef(null) // the box, drawn by changing its style (no re-render while dragging)

  function onPointerDown(e) {
    if (e.pointerType !== 'mouse' || e.button !== 0) return
    if (e.target.closest('header, a, button, input, select, textarea, label, [data-id]')) return
    e.preventDefault() // no text selection while dragging
    document.activeElement?.blur?.()
    marquee.current = {
      x0: e.clientX + window.scrollX,
      y0: e.clientY + window.scrollY,
      x: e.clientX,
      y: e.clientY,
      mode: e.ctrlKey || e.metaKey ? 'toggle' : e.shiftKey ? 'add' : 'replace',
      base: selected,
      active: false,
      hitKey: null,
    }
  }

  useEffect(() => {
    let raf = 0
    function update() {
      const m = marquee.current
      if (!m) return
      const px = m.x + window.scrollX
      const py = m.y + window.scrollY
      if (!m.active) {
        if (Math.hypot(px - m.x0, py - m.y0) < 6) return
        m.active = true
        // item positions in page coordinates, read once (they don't move while the page scrolls)
        m.rects = [...document.querySelectorAll('[data-select-root] [data-id]')].map((el) => {
          const r = el.getBoundingClientRect()
          return { id: el.dataset.id, l: r.left + window.scrollX, t: r.top + window.scrollY, r: r.right + window.scrollX, b: r.bottom + window.scrollY }
        })
        setSelecting(true)
        raf = requestAnimationFrame(tick)
      }
      const l = Math.min(m.x0, px)
      const r = Math.max(m.x0, px)
      const t = Math.min(m.y0, py)
      const b = Math.max(m.y0, py)
      const box = boxEl.current
      if (box) {
        Object.assign(box.style, { display: 'block', left: `${l - window.scrollX}px`, top: `${t - window.scrollY}px`, width: `${r - l}px`, height: `${b - t}px` })
      }
      const hits = m.rects.filter((x) => x.l < r && x.r > l && x.t < b && x.b > t).map((x) => x.id)
      const key = hits.join()
      if (key === m.hitKey) return
      m.hitKey = key
      const next = m.mode === 'replace' ? new Set() : new Set(m.base)
      for (const id of hits) {
        if (m.mode === 'toggle' && m.base.has(id)) next.delete(id)
        else next.add(id)
      }
      setSelected(next)
      if (hits.length) anchor.current = hits[0]
    }
    function tick() {
      const m = marquee.current
      if (!m) return
      const edge = 60
      const dy = m.y < edge ? -(edge - m.y) / 3 : m.y > window.innerHeight - edge ? (m.y - window.innerHeight + edge) / 3 : 0
      if (dy) window.scrollBy(0, dy)
      update() // also follows wheel scrolling
      raf = requestAnimationFrame(tick)
    }
    function onMove(e) {
      const m = marquee.current
      if (!m) return
      m.x = e.clientX
      m.y = e.clientY
      update()
    }
    function onUp() {
      const m = marquee.current
      if (!m) return
      marquee.current = null
      cancelAnimationFrame(raf)
      if (boxEl.current) boxEl.current.style.display = 'none'
      if (!m.active && m.mode === 'replace') setSelected((prev) => (prev.size ? new Set() : prev))
    }
    window.addEventListener('pointermove', onMove)
    window.addEventListener('pointerup', onUp)
    window.addEventListener('pointercancel', onUp)
    return () => {
      cancelAnimationFrame(raf)
      window.removeEventListener('pointermove', onMove)
      window.removeEventListener('pointerup', onUp)
      window.removeEventListener('pointercancel', onUp)
    }
  }, [])

  const itemProps = (v) => ({
    video: v,
    search: params.toString(),
    onMenu: videoMenu,
    selecting,
    selected: selected.has(v.id),
    onSelect: select,
    dragIds: selected.has(v.id) ? pickedIds : undefined,
  })

  const filtered = q || actor || series || label || rating || folder || shape || broken
  const filterCount = [actor, series, label, rating, shape, broken].filter(Boolean).length // 「篩選」 badge
  const fold = filtersOpen ? '' : 'max-sm:hidden' // phones: hidden until 「篩選」 is opened
  // folder counts of what is shown (影片 / 圖片 / both)
  const counted = useMemo(
    () => folders.map((f) => ({ ...f, videos: kind === 'photo' ? f.photos || 0 : kind === 'video' ? f.videos : f.videos + (f.photos || 0) })),
    [folders, kind],
  )
  const tree = (
    <FolderTree
      folders={counted}
      rootLabel={`全部${K.label === '全部' ? '' : K.label}`}
      selected={folder}
      onSelect={(p) => {
        setParam('folder', p)
        setSidebar(false)
      }}
      onDrop={dropItems}
      onMenu={folderMenu}
      onAdd={() => addFolder(folder)}
    />
  )

  return (
    <div className="flex min-h-screen">
      {/* folder tree: fixed column on desktop, drawer on mobile */}
      <aside className="sticky top-0 hidden h-screen w-64 shrink-0 overflow-y-auto border-r border-white/5 bg-neutral-950 px-2 py-3 lg:block">
        {tree}
      </aside>
      {sidebar && (
        <div className="fixed inset-0 z-40 bg-black/60 lg:hidden" onClick={() => setSidebar(false)}>
          <aside className="h-full w-72 overflow-y-auto bg-neutral-900 px-2 py-3" onClick={(e) => e.stopPropagation()}>
            {tree}
          </aside>
        </div>
      )}

      <main className={`min-w-0 flex-1 px-4 ${selecting ? 'pb-36 select-none' : 'pb-16'}`} onPointerDown={onPointerDown}>
        <header className="sticky top-0 z-10 -mx-4 mb-3 space-y-2 bg-neutral-950/90 px-4 py-2 backdrop-blur sm:mb-4 sm:space-y-3 sm:py-3">
          <div className="flex items-center gap-2 sm:gap-3">
            <button onClick={() => setSidebar(true)} className="rounded-lg bg-neutral-800 px-2.5 py-1.5 text-sm lg:hidden" aria-label="資料夾">
              📁
            </button>
            <h1 className="truncate text-lg font-semibold">{folder ? baseName(folder) : K.title}</h1>
            <span className="shrink-0 text-sm text-neutral-400">
              {videos ? `${shown.length}${filtered ? ` / ${videos.length}` : ''} ${K.unit}` : ''}
            </span>
            {processing > 0 && (
              <span className="hidden rounded-full bg-amber-500/15 px-2 py-0.5 text-xs text-amber-300 sm:inline">產生資訊/截圖中：{processing}</span>
            )}
            <div className="ml-auto flex shrink-0 gap-1.5 sm:gap-2">
              <div className="flex overflow-hidden rounded-lg ring-1 ring-white/10" role="group" aria-label="檢視方式">
                <button
                  onClick={() => switchView('grid')}
                  className={`px-2.5 py-1.5 text-sm ${view === 'grid' ? 'bg-white/15' : 'bg-neutral-800 hover:bg-neutral-700'}`}
                  title="卡片"
                  aria-label="卡片"
                >
                  <svg viewBox="0 0 24 24" className="h-4 w-4" aria-hidden="true">
                    <path d="M4 4h7v7H4zM13 4h7v7h-7zM4 13h7v7H4zM13 13h7v7h-7z" fill="currentColor" />
                  </svg>
                </button>
                <button
                  onClick={() => switchView('list')}
                  className={`px-2.5 py-1.5 text-sm ${view === 'list' ? 'bg-white/15' : 'bg-neutral-800 hover:bg-neutral-700'}`}
                  title="列表"
                  aria-label="列表"
                >
                  <svg viewBox="0 0 24 24" className="h-4 w-4" aria-hidden="true">
                    <path d="M4 5h4v4H4zM4 15h4v4H4z" fill="currentColor" />
                    <path d="M11 7h9M11 17h9" stroke="currentColor" strokeWidth="2" strokeLinecap="round" />
                  </svg>
                </button>
              </div>
              <button
                onClick={rescan}
                disabled={busy}
                className="rounded-lg bg-neutral-800 px-2.5 py-1.5 text-sm hover:bg-neutral-700 disabled:opacity-50 sm:px-3"
                title="重新掃描"
                aria-label="重新掃描"
              >
                <span className="sm:hidden">{busy ? '…' : '↻'}</span>
                <span className="max-sm:hidden">{busy ? '掃描中…' : '重新掃描'}</span>
              </button>
              <AppMenu onLogout={onLogout} />
            </div>
          </div>
          <div className="flex flex-wrap items-center gap-2 sm:gap-3">
            <div className={`flex overflow-hidden rounded-lg ring-1 ring-white/10 ${fold}`} role="group" aria-label="顯示類型">
              {['video', 'photo', 'all'].map((k) => (
                <button
                  key={k}
                  onClick={() => switchKind(k)}
                  aria-pressed={kind === k}
                  className={`px-3 py-1.5 text-sm ${kind === k ? 'bg-accent/80 text-white' : 'bg-neutral-800 hover:bg-neutral-700'}`}
                >
                  {KINDS[k].label}
                </button>
              ))}
            </div>
            <div className={`flex overflow-hidden rounded-lg ring-1 ring-white/10 ${fold}`} role="group" aria-label="畫面方向">
              {Object.entries(SHAPES).map(([k, s]) => (
                <button
                  key={k || 'any'}
                  onClick={() => setParam('shape', k)}
                  aria-pressed={shape === k}
                  title={s.title}
                  className={`flex items-center gap-1.5 px-3 py-1.5 text-sm ${shape === k ? 'bg-accent/80 text-white' : 'bg-neutral-800 hover:bg-neutral-700'}`}
                >
                  {s.icon && <span aria-hidden="true" className={`inline-block rounded-[2px] border-[1.5px] border-current ${s.icon}`} />}
                  {s.label}
                </button>
              ))}
            </div>
            <button
              onClick={() => (selecting ? exitSelect() : setSelecting(true))}
              aria-pressed={selecting}
              className={`rounded-lg px-3 py-1.5 text-sm max-sm:-order-1 max-sm:px-2.5 ${selecting ? 'bg-accent/80 text-white' : 'bg-neutral-800 hover:bg-neutral-700'}`}
              title="選取多個項目來一起刪除、編輯主演 / 系列或嘗試合併（也可以 Ctrl / Shift + 點選）"
              aria-label="選取"
            >
              ☑<span className="max-sm:hidden"> 選取</span>
            </button>
            <input
              value={q}
              onChange={(e) => setParam('q', e.target.value)}
              placeholder="搜尋標題、主演、系列、標籤、描述、資料夾…"
              className="min-w-0 flex-1 rounded-lg bg-neutral-800 px-3 py-1.5 text-sm outline-none ring-1 ring-white/10 focus:ring-accent max-sm:-order-3 sm:min-w-56"
            />
            <button
              onClick={() => setFiltersOpen((o) => !o)}
              aria-expanded={filtersOpen}
              className={`flex items-center gap-1 rounded-lg px-2.5 py-1.5 text-sm max-sm:-order-2 sm:hidden ${
                filtersOpen ? 'bg-white/15' : filterCount ? 'bg-accent/80 text-white' : 'bg-neutral-800'
              }`}
              title="篩選與排序"
            >
              <svg viewBox="0 0 24 24" className="h-4 w-4" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" aria-hidden="true">
                <path d="M4 6h16M7 12h10M10 18h4" />
              </svg>
              篩選{filterCount > 0 && <span className="rounded-full bg-white/25 px-1.5 text-xs">{filterCount}</span>}
            </button>
            {filtersOpen && <div className="hidden h-0 w-full max-sm:-order-1 max-sm:block" aria-hidden="true" />}
            <Select className={fold} label="主演" value={actor} onChange={(v) => setParam('actor', v)}>
              <option value="">全部</option>
              {tags.actors.map((a) => (
                <option key={a.name} value={a.name}>{`${a.name} (${a.count})`}</option>
              ))}
            </Select>
            <Select className={fold} label="系列" value={series} onChange={(v) => setParam('series', v)}>
              <option value="">全部</option>
              {tags.series.map((s) => (
                <option key={s.name} value={s.name}>{`${s.name} (${s.count})`}</option>
              ))}
            </Select>
            {series && (
              <button
                onClick={() => renameSeries(series)}
                className={`flex items-center gap-1 rounded-lg bg-neutral-800 px-2.5 py-1.5 text-sm hover:bg-neutral-700 ${fold}`}
                title={`修改系列名稱「${series}」`}
                aria-label="修改系列名稱"
              >
                <svg viewBox="0 0 24 24" className="h-4 w-4" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                  <path d="M12 20h9" />
                  <path d="M16.5 3.5a2.1 2.1 0 0 1 3 3L7 19l-4 1 1-4Z" />
                </svg>
                改名
              </button>
            )}
            <Select className={fold} label="標籤" value={label} onChange={(v) => setParam('label', v)}>
              <option value="">全部</option>
              {(tags.labels || []).map((t) => (
                <option key={t.name} value={t.name}>{`${t.name} (${t.count})`}</option>
              ))}
            </Select>
            <Select className={fold} label="評分" value={rating} onChange={(v) => setParam('rating', v)}>
              {Object.entries(RATINGS).map(([k, l]) => (
                <option key={k || 'any'} value={k}>{l}</option>
              ))}
            </Select>
            {(brokenCount > 0 || broken) && (
              <button
                onClick={() => setParam('broken', broken ? '' : '1')}
                aria-pressed={broken}
                className={`rounded-lg px-3 py-1.5 text-sm ${fold} ${broken ? 'bg-red-600/80 text-white' : 'bg-neutral-800 text-red-300 hover:bg-neutral-700'}`}
                title="只顯示不完整（後段讀不到畫面）或無法讀取的檔案，可以打開後按「⬇ 重新下載」"
              >
                ⚠ 不正常 ({brokenCount})
              </button>
            )}
            <Select className={fold} label="排序" value={sort} onChange={(v) => setSort(v)}>
              {Object.entries(SORTS).map(([k, s]) => (
                <option key={k} value={k}>{s.label}</option>
              ))}
            </Select>
            {sort === 'random' && (
              <button
                onClick={() => setSort('random', true)}
                className={`rounded-lg bg-neutral-800 px-2.5 py-1.5 text-sm hover:bg-neutral-700 ${fold}`}
                title="重新隨機排列"
                aria-label="重新隨機排列"
              >
                🎲
              </button>
            )}
            {filtered && (
              <button onClick={() => setParams(kind === storedKind() ? {} : { kind }, { replace: true })} className={`text-sm text-neutral-400 hover:text-white ${fold}`}>
                清除篩選
              </button>
            )}
          </div>
        </header>

        {videos === null ? (
          <p className="text-neutral-400">載入中…</p>
        ) : shown.length === 0 ? (
          <p className="py-16 text-center text-neutral-500">
            {videos.length ? `沒有符合的${kind === 'all' ? '項目' : K.label}` : `下載資料夾中還沒有${kind === 'all' ? '影片或圖片' : K.label}`}
          </p>
        ) : view === 'grid' ? (
          <div data-select-root>
            <Masonry items={shown} render={(v) => <VideoCard key={v.id} {...itemProps(v)} />} />
          </div>
        ) : (
          <div data-select-root>
            <div className="hidden grid-cols-[96px_minmax(0,2fr)_minmax(0,1fr)_minmax(0,1fr)_88px_64px_80px] gap-3 border-b border-white/5 px-2 pb-2 text-xs text-neutral-500 md:grid">
              <span />
              <span>標題 / 檔案</span>
              <span>主演</span>
              <button
                onClick={() => setSort(sort === 'series' ? 'added' : 'series')}
                className={`text-left hover:text-white ${sort === 'series' ? 'text-white' : ''}`}
                title="依系列排序"
              >
                系列{sort === 'series' ? ' ↓' : ''}
              </button>
              <button
                onClick={() => setSort(sort === 'quality' ? 'added' : 'quality')}
                className={`text-left hover:text-white ${sort === 'quality' ? 'text-white' : ''}`}
                title="依畫質排序（解析度，再比 bit rate）"
              >
                畫質 / bit rate{sort === 'quality' ? ' ↓' : ''}
              </button>
              <span>{kind === 'photo' ? '' : '片長'}</span>
              <span className="text-right">大小</span>
            </div>
            {shown.map((v) => (
              <VideoRow key={v.id} {...itemProps(v)} />
            ))}
          </div>
        )}
      </main>

      {selecting && (
        <div className="fixed inset-x-0 bottom-0 z-30 border-t border-white/10 bg-neutral-900/95 px-4 py-2.5 backdrop-blur lg:left-64">
          <div className="flex flex-wrap items-center gap-2 text-sm">
            <span className="font-medium tabular-nums">已選 {picked.length} 個</span>
            <button onClick={selectAll} disabled={!shown.length || picked.length === shown.length} className="rounded-lg bg-neutral-800 px-3 py-1.5 hover:bg-neutral-700 disabled:opacity-40">
              全選 ({shown.length})
            </button>
            {picked.length > 0 && (
              <button onClick={() => setSelected(new Set())} className="rounded-lg bg-neutral-800 px-3 py-1.5 hover:bg-neutral-700">
                清除選取
              </button>
            )}
            <div className="ml-auto flex flex-wrap justify-end gap-2">
              <button onClick={() => setBulk(true)} disabled={!picked.length} className="rounded-lg bg-neutral-800 px-3 py-1.5 hover:bg-neutral-700 disabled:opacity-40">
                🏷 編輯主演 / 系列
              </button>
              <button
                onClick={mergeSelected}
                disabled={pickedVideos < 2 || merging}
                className="rounded-lg bg-neutral-800 px-3 py-1.5 hover:bg-neutral-700 disabled:opacity-40"
                title="用截圖相似度比對選取的影片，相似的合併為同一部片的不同版本"
              >
                {merging ? '比對中…' : '🔗 嘗試合併'}
              </button>
              <button
                onClick={deepCompare}
                disabled={pickedVideos !== 2}
                className="rounded-lg bg-neutral-800 px-3 py-1.5 hover:bg-neutral-700 disabled:opacity-40"
                title="只限選兩部影片：先對齊時間（掐頭去尾）和畫面（縮放、裁切、黑邊）再比較，比較慢但更準"
              >
                🔬 加強比對
              </button>
              <button
                onClick={() => recognizeSelected('actor')}
                disabled={!picked.length}
                className="rounded-lg bg-neutral-800 px-3 py-1.5 hover:bg-neutral-700 disabled:opacity-40"
                title="用人臉辨識找出主演：跟已經標好主演的影片 / 圖片比對，結果在 ☰ → AI 辨識 確認後才會套用"
              >
                👤 辨識主演
              </button>
              <button
                onClick={() => recognizeSelected('series')}
                disabled={!picked.length}
                className="rounded-lg bg-neutral-800 px-3 py-1.5 hover:bg-neutral-700 disabled:opacity-40"
                title="同一個人穿同一套衣服歸為同一系列（用 Ollama 的視覺模型比對服裝），結果在 ☰ → AI 辨識 確認後才會套用"
              >
                👗 辨識系列
              </button>
              <button
                onClick={() => deleteSelected()}
                disabled={!picked.length || busy}
                className="rounded-lg bg-red-900/70 px-3 py-1.5 text-red-100 hover:bg-red-800 disabled:opacity-40"
              >
                🗑 刪除
              </button>
              <button onClick={exitSelect} className="rounded-lg bg-accent px-3 py-1.5 font-medium hover:bg-accent-hover">
                完成
              </button>
            </div>
          </div>
          <p className="mt-1 hidden text-xs text-neutral-500 md:block">
            點選切換 · 在空白處拖曳框選（Shift 加入、Ctrl 切換）· Shift + 點選選取範圍（Ctrl + Shift 加入）· Ctrl + A 全選 · Delete 刪除 · Esc 結束 · 拖曳已選的項目到左側資料夾可一起移動
          </p>
        </div>
      )}
      {bulk && picked.length > 0 && (
        <BulkEditDialog
          items={picked}
          actorSuggestions={tags.actors.map((a) => a.name)}
          seriesSuggestions={tags.series.map((s) => s.name)}
          onSubmit={bulkUpdate}
          onCancel={() => setBulk(false)}
        />
      )}
      {comparison && <MergeDialog data={comparison} onConfirm={confirmMerge} onCancel={() => setComparison(null)} />}
      {deepIds && <DeepCompareDialog ids={deepIds} onMerge={confirmMerge} onClose={() => setDeepIds(null)} />}
      <div ref={boxEl} aria-hidden className="pointer-events-none fixed z-40 hidden rounded-sm border border-accent bg-accent/15" />
      {menu && <ContextMenu {...menu} onClose={() => setMenu(null)} />}
      {dialog && <PromptDialog {...dialog} onCancel={() => setDialog(null)} />}
      {toast && (
        <div
          className={`fixed ${selecting ? 'bottom-28 md:bottom-24' : 'bottom-4'} left-1/2 z-50 max-w-[90vw] -translate-x-1/2 whitespace-pre-line rounded-lg px-4 py-2 text-sm shadow-xl ${
            toast.error ? 'bg-red-900 text-red-100' : 'bg-neutral-800 text-neutral-100'
          }`}
        >
          {toast.text}
          {toast.link && (
            <button onClick={() => navigate(toast.link.to)} className="ml-3 font-medium text-accent hover:underline">
              {toast.link.label} →
            </button>
          )}
        </div>
      )}
    </div>
  )
}
