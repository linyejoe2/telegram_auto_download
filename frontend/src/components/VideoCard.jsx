import { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { RatingBadge } from './HeartRating.jsx'
import { createPortal } from 'react-dom'
import { Link } from 'react-router-dom'
import { dimensions, fmtBitrate, fmtDuration, fmtSize, MEDIA, releaseVideo, resolutionLabel, setDragItems } from '../api.js'

// hover preview: resting the mouse on a video for HOVER_DELAY plays its preview clip (a few short pieces
// from across the video, made by the server on the first request and kept; library/media.py make_preview)
const HOVER_DELAY = 1000

export function useHoverPreview(video) {
  const [on, setOn] = useState(false)
  const timer = useRef(null)
  const usable = video.kind !== 'photo' && video.ready && !video.error && !video.damage
  const stop = () => {
    clearTimeout(timer.current)
    setOn(false)
  }
  useEffect(() => () => clearTimeout(timer.current), [])
  useEffect(stop, [video.id])
  return {
    on: on && usable,
    handlers: usable
      ? {
          // mouse only, and not while a button is held (drag-select / dragging over the cards)
          onPointerEnter: (e) => {
            if (e.pointerType !== 'mouse' || e.buttons) return
            clearTimeout(timer.current)
            timer.current = setTimeout(() => setOn(true), HOVER_DELAY)
          },
          onPointerLeave: stop,
          onDragStartCapture: stop,
        }
      : {},
  }
}

// The whole clip at the cover's width (or height, for a picture wider than the cover), centred on the
// cover and kept inside the window. The clip's own size counts, not the recorded one (rotated phone
// videos are recorded landscape). null when the cover already shows the whole picture.
function fullBox(cover, clipW, clipH) {
  if (!clipW || !clipH || !cover.width || !cover.height) return null
  const aspect = clipW / clipH
  const boxAspect = cover.width / cover.height
  if (Math.abs(aspect / boxAspect - 1) < 0.03) return null
  let w = aspect < boxAspect ? cover.width : cover.height * aspect
  let h = w / aspect
  const margin = 8
  const fit = Math.min(1, (window.innerWidth - 2 * margin) / w, (window.innerHeight - 2 * margin) / h)
  w *= fit
  h *= fit
  const clamp = (v, size, room) => Math.max(margin, Math.min(v, room - size - margin))
  return {
    left: clamp(cover.left + (cover.width - w) / 2, w, window.innerWidth),
    top: clamp(cover.top + (cover.height - h) / 2, h, window.innerHeight),
    width: w,
    height: h,
  }
}

// contain: the whole picture inside the cover (分類器 canvas); expand: the cover stays cropped, but
// while the clip plays it grows past the cover's top and bottom (portrait) or sides to show the whole
// picture (library card / list view; back to the cover when the mouse leaves, which unmounts this);
// otherwise it fills the cover like the screenshot
export function PreviewVideo({ id, contain = false, expand = false }) {
  const ref = useRef(null)
  const anchor = useRef(null)
  const [playing, setPlaying] = useState(false)
  const [failed, setFailed] = useState(false)
  const [clip, setClip] = useState(null) // [width, height] of the clip once its metadata is in
  const [box, setBox] = useState(null)
  // a callback ref: with expand the <video> appears one render later (in the portal)
  const attach = (el) => {
    if (el) el.muted = true // set before it loads so autoplay is allowed
    ref.current = el || ref.current
  }
  useEffect(() => () => releaseVideo(ref.current), [])
  // expand: the video sits in a fixed layer on <body> (the card clips its content); follow the cover
  // while the page scrolls or resizes
  useLayoutEffect(() => {
    if (!expand) return
    const place = () => {
      const rect = anchor.current?.getBoundingClientRect()
      if (!rect) return
      const cover = { left: rect.left, top: rect.top, width: rect.width, height: rect.height }
      setBox({ cover, full: clip ? fullBox(cover, clip[0], clip[1]) : null })
    }
    place()
    window.addEventListener('scroll', place, true)
    window.addEventListener('resize', place)
    return () => {
      window.removeEventListener('scroll', place, true)
      window.removeEventListener('resize', place)
    }
  }, [expand, clip])
  if (failed) return null
  const spinner = !playing && (
    <span aria-hidden className="pointer-events-none absolute bottom-1.5 right-1.5 h-4 w-4 animate-spin rounded-full border-2 border-white/30 border-t-white" />
  )
  const video = (className, style) => (
    <video
      ref={attach}
      src={`${MEDIA}/${id}/preview.mp4`}
      muted
      autoPlay
      loop
      playsInline
      disablePictureInPicture
      onLoadedMetadata={(e) => setClip([e.currentTarget.videoWidth, e.currentTarget.videoHeight])}
      onLoadedData={(e) => e.currentTarget.play().catch(() => {})}
      onPlaying={() => setPlaying(true)}
      onError={() => setFailed(true)}
      style={style}
      className={`pointer-events-none bg-black transition-opacity duration-300 ${playing ? 'opacity-100' : 'opacity-0'} ${className}`}
    />
  )
  if (expand) {
    const full = box?.full
    const rect = full || box?.cover
    return (
      <>
        <span ref={anchor} aria-hidden className="pointer-events-none absolute inset-0" />
        {rect &&
          createPortal(
            video(`fixed z-20 ${full ? 'rounded-lg object-contain shadow-2xl shadow-black/70 ring-1 ring-white/15' : 'object-cover'}`, {
              left: rect.left,
              top: rect.top,
              width: rect.width,
              height: rect.height,
            }),
            document.body,
          )}
        {spinner}
      </>
    )
  }
  return (
    <>
      {video(`absolute inset-0 h-full w-full ${contain ? 'object-contain' : 'object-cover'}`)}
      {spinner}
    </>
  )
}

// shared by the card and list views: drag to a folder to move (all selected items when this one is
// selected), right-click for rename / delete; in select mode a click toggles the item, Ctrl/⌘/Shift-click
// always selects (Shift = range, see Library.jsx select())
function itemProps(video, { onMenu, selecting, onSelect, dragIds }) {
  return {
    'data-id': video.id, // found by drag-select (Library.jsx)
    draggable: true,
    // Shift+click must not select page text
    onMouseDown: (e) => onSelect && e.shiftKey && e.preventDefault(),
    onDragStart: (e) => setDragItems(e, { videos: dragIds?.length ? dragIds : [video.id], folders: [] }),
    onContextMenu: (e) => {
      e.preventDefault()
      onMenu(e.clientX, e.clientY, video)
    },
    onClick: (e) => {
      if (onSelect && (selecting || e.ctrlKey || e.metaKey || e.shiftKey)) {
        e.preventDefault()
        onSelect(video, e)
      }
    },
  }
}

// a file that opens but whose picture can't be read past some point (cut off download, PikPak preview):
// library/media.py damage_of(), the text says where
export function DamageBadge({ video, className = '' }) {
  return (
    <span
      title={video.damage}
      className={`pointer-events-auto rounded-md bg-red-600/85 px-1.5 text-[11px] font-medium leading-5 text-white backdrop-blur-sm ${className}`}
    >
      ⚠ 檔案不完整
    </span>
  )
}

function placeholder(video) {
  if (video.error) return '⚠ 檔案不完整或無法讀取'
  if (video.ready) return video.kind === 'photo' ? '沒有縮圖' : '沒有截圖'
  return video.kind === 'photo' ? '產生縮圖中…' : '產生截圖中…'
}

function Check({ on, className = '' }) {
  return (
    <span
      aria-hidden
      className={`flex h-6 w-6 shrink-0 items-center justify-center rounded-full text-sm font-bold ring-2 ${
        on ? 'bg-accent text-white ring-accent' : 'bg-black/50 text-transparent ring-white/70'
      } ${className}`}
    >
      ✓
    </span>
  )
}

// Shape of an item's cover as shown on screen (width / height): the recorded size, turned when the
// orientation says the picture is shown the other way (phone videos stored landscape with a rotation tag);
// 16:9 while there is no info yet. Kept between 1:2 and 2:1 so one very tall or wide picture can't
// take over the column (beyond that the cover is cropped a little).
export const ASPECT_MIN = 0.5
export const ASPECT_MAX = 2
const clampAspect = (a) => Math.min(ASPECT_MAX, Math.max(ASPECT_MIN, a))

export function coverAspect(video) {
  let w = video.width
  let h = video.height
  if (!w || !h) return 16 / 9
  if ((video.orientation === 'portrait' && w > h) || (video.orientation === 'landscape' && h > w)) [w, h] = [h, w]
  return clampAspect(w / h)
}

// Masonry card: the cover keeps its own shape (portrait videos are not cropped) and the information
// sits on a translucent gradient over the bottom of the picture
export default function VideoCard({ video, search, onMenu, selecting, selected, onSelect, dragIds }) {
  const photo = video.kind === 'photo'
  const [natural, setNatural] = useState(null) // the loaded cover's own shape
  const recorded = coverAspect(video)
  // a cover whose shape differs from the recorded size (a rotated video probed before 3.16.1) wins
  const aspect = natural && Math.abs(natural / recorded - 1) > 0.08 ? natural : recorded
  const length = photo ? dimensions(video.width, video.height) : video.duration != null && fmtDuration(video.duration)
  const preview = useHoverPreview(video)
  return (
    <Link
      to={`/v/${video.id}`}
      state={{ back: search }}
      aria-selected={selecting ? !!selected : undefined}
      {...itemProps(video, { onMenu, selecting, onSelect, dragIds })}
      {...preview.handlers}
      className={`group relative block overflow-hidden rounded-xl bg-neutral-900 ring-1 transition ${
        selected ? 'ring-2 ring-accent' : 'ring-white/5 hover:ring-accent/60'
      }`}
      style={{ aspectRatio: aspect }}
    >
      {video.cover ? (
        <img
          src={video.cover}
          alt=""
          loading="lazy"
          draggable={false}
          onLoad={(e) => {
            const { naturalWidth: w, naturalHeight: h } = e.currentTarget
            if (w && h) setNatural(clampAspect(w / h))
          }}
          className={`absolute inset-0 h-full w-full object-cover transition duration-300 group-hover:scale-[1.03] ${selected ? 'opacity-80' : ''}`}
        />
      ) : (
        <div className="absolute inset-0 flex items-start justify-center bg-neutral-800 px-3 pt-[22%] text-center text-xs text-neutral-500" title={video.error || undefined}>
          {placeholder(video)}
        </div>
      )}
      {preview.on && <PreviewVideo id={video.id} expand />}
      {video.damage && (
        <DamageBadge video={video} className={`absolute top-1.5 sm:top-2 ${selecting ? 'left-10' : 'left-1.5 sm:left-2'}`} />
      )}
      {(length || video.versions > 1 || video.rating > 0) && (
        <div className="pointer-events-none absolute right-1.5 top-1.5 flex gap-1 text-[11px] font-medium leading-5 text-white sm:right-2 sm:top-2">
          {video.rating > 0 && <RatingBadge value={video.rating} className="rounded-md bg-black/55 px-1.5 backdrop-blur-sm" />}
          {video.versions > 1 && <span className="rounded-md bg-black/55 px-1.5 backdrop-blur-sm">{video.versions} 個版本</span>}
          {length && <span className="rounded-md bg-black/55 px-1.5 tabular-nums backdrop-blur-sm">{length}</span>}
        </div>
      )}
      <div className="pointer-events-none absolute inset-x-0 bottom-0 bg-gradient-to-t from-black/85 via-black/50 to-transparent px-2.5 pb-2 pt-6 text-white sm:px-3 sm:pb-2.5 sm:pt-8">
        <h3 className="line-clamp-2 text-[13px] font-medium leading-snug drop-shadow sm:text-sm" title={video.title}>{video.title}</h3>
        {(video.series || video.actors.length > 0) && (
          <p className="mt-0.5 truncate text-[11px] text-white/75 sm:text-xs">
            {video.series && <span className="text-[#ff9a9d]">{video.series}</span>}
            {video.series && video.actors.length > 0 && ' · '}
            {video.actors.join('、')}
          </p>
        )}
      </div>
      {selecting && <Check on={selected} className="absolute left-2 top-2" />}
    </Link>
  )
}

// Masonry: each item goes to the column that is shortest so far (heights known from the cover shapes,
// so the layout is ready on the first render and scroll restore works), which keeps the reading order
// left to right, top to bottom. Columns follow the old grid: 2, sm 3, xl 4, 2xl 6.
const COLUMN_QUERIES = [
  ['(min-width: 1536px)', 6],
  ['(min-width: 1280px)', 4],
  ['(min-width: 640px)', 3],
]

function columnCount() {
  for (const [query, n] of COLUMN_QUERIES) if (window.matchMedia(query).matches) return n
  return 2
}

function useColumnCount() {
  const [n, setN] = useState(columnCount)
  useEffect(() => {
    const lists = COLUMN_QUERIES.map(([q]) => window.matchMedia(q))
    const update = () => setN(columnCount())
    lists.forEach((l) => l.addEventListener('change', update))
    return () => lists.forEach((l) => l.removeEventListener('change', update))
  }, [])
  return n
}

export function Masonry({ items, render, className = '' }) {
  const n = useColumnCount()
  const columns = useMemo(() => {
    const cols = Array.from({ length: n }, () => [])
    const heights = new Array(n).fill(0)
    for (const item of items) {
      let c = 0
      for (let i = 1; i < n; i++) if (heights[i] < heights[c] - 1e-6) c = i
      cols[c].push(item)
      heights[c] += 1 / coverAspect(item) + 0.05 // + the gap, roughly, in column widths
    }
    return cols
  }, [items, n])
  return (
    <div className={`flex items-start gap-2 sm:gap-3 lg:gap-4 ${className}`}>
      {columns.map((col, i) => (
        <div key={i} className="flex min-w-0 flex-1 flex-col gap-2 sm:gap-3 lg:gap-4">
          {col.map(render)}
        </div>
      ))}
    </div>
  )
}

export function VideoRow({ video, search, onMenu, selecting, selected, onSelect, dragIds }) {
  const photo = video.kind === 'photo'
  const quality = photo ? dimensions(video.width, video.height) : resolutionLabel(video.width, video.height)
  const preview = useHoverPreview(video)
  return (
    <Link
      to={`/v/${video.id}`}
      state={{ back: search }}
      aria-selected={selecting ? !!selected : undefined}
      {...itemProps(video, { onMenu, selecting, onSelect, dragIds })}
      {...preview.handlers}
      className={`grid grid-cols-[96px_minmax(0,1fr)] items-center gap-3 rounded-lg px-2 py-1.5 md:grid-cols-[96px_minmax(0,2fr)_minmax(0,1fr)_minmax(0,1fr)_88px_64px_80px] ${
        selected ? 'bg-accent/20 ring-1 ring-accent/60' : 'hover:bg-white/5'
      }`}
    >
      <div className="relative aspect-video overflow-hidden rounded bg-neutral-800">
        {video.cover && <img src={video.cover} alt="" loading="lazy" draggable={false} className="h-full w-full object-cover" />}
        {preview.on && <PreviewVideo id={video.id} expand />}
        {selecting && <Check on={selected} className="absolute left-1 top-1 h-5 w-5 text-xs" />}
      </div>
      <div className="min-w-0">
        <p className="truncate text-sm font-medium" title={video.title}>
          {photo && <span className="mr-1" aria-label="圖片">🖼</span>}
          {video.title}
          {video.versions > 1 && <span className="ml-2 rounded bg-accent/30 px-1.5 py-0.5 text-[11px] font-normal">{video.versions} 個版本</span>}
          {video.damage && <DamageBadge video={video} className="ml-2 align-[1px]" />}
          <RatingBadge value={video.rating} className="ml-2 text-xs font-normal text-neutral-300" />
        </p>
        <p className="truncate text-xs text-neutral-500" title={`${video.folder}/${video.file}`}>
          {video.folder ? `${video.folder}/` : ''}{video.file}
        </p>
        <p className="truncate text-xs text-neutral-400 md:hidden">
          {[!photo && fmtDuration(video.duration), quality, !photo && video.bit_rate && fmtBitrate(video.bit_rate), video.actors.join('、')]
            .filter(Boolean)
            .join(' · ')}
        </p>
      </div>
      <p className="hidden truncate text-sm text-neutral-300 md:block">{video.actors.join('、') || '-'}</p>
      <p className="hidden truncate text-sm text-accent md:block">{video.series || '-'}</p>
      <div className="hidden leading-tight tabular-nums md:block" title={video.width ? `${video.width} × ${video.height}` : undefined}>
        <p className="text-sm text-neutral-300">{quality || '-'}</p>
        {!photo && video.bit_rate ? <p className="text-xs text-neutral-500">{fmtBitrate(video.bit_rate)}</p> : null}
      </div>
      <p className="hidden text-sm tabular-nums text-neutral-400 md:block">{photo ? '' : fmtDuration(video.duration)}</p>
      <p className="hidden text-right text-sm tabular-nums text-neutral-400 md:block">{fmtSize(video.size)}</p>
    </Link>
  )
}
