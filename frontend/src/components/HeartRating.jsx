import { useId, useState } from 'react'

const HEART = 'M12 21s-7.5-4.6-9.6-9.3C.9 8.3 2.9 4.5 6.6 4.1c2.2-.2 4 .9 5.4 2.8 1.4-1.9 3.2-3 5.4-2.8 3.7.4 5.7 4.2 4.2 7.6C19.5 16.4 12 21 12 21Z'

// One heart filled 0 / 0.5 / 1 (half = the left half).
function Heart({ fill, className }) {
  const clip = useId()
  return (
    <svg viewBox="0 0 24 24" className={className} aria-hidden="true">
      <defs>
        <clipPath id={clip}>
          <rect x="0" y="0" width={24 * fill} height="24" />
        </clipPath>
      </defs>
      <path d={HEART} fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinejoin="round" className="text-neutral-500" />
      {fill > 0 && <path d={HEART} clipPath={`url(#${clip})`} className="fill-pink-500" />}
    </svg>
  )
}

const fillOf = (value, i) => Math.max(0, Math.min(1, value - i))

// 評分: five hearts in half steps. The left half of a heart gives x.5, the right half a whole heart;
// picking the current value again clears it. Mouse hover previews the value.
export default function HeartRating({ value = 0, onChange, disabled = false, size = 'h-8 w-8' }) {
  const [hover, setHover] = useState(null)
  const shown = hover ?? value
  return (
    <div className="flex items-center gap-3">
      <div className="flex" role="radiogroup" aria-label="評分" onPointerLeave={() => setHover(null)}>
        {[0, 1, 2, 3, 4].map((i) => (
          <span key={i} className="relative">
            <Heart fill={fillOf(shown, i)} className={`${size} transition-transform ${hover !== null && shown > i ? 'scale-110' : ''}`} />
            {[0.5, 1].map((part) => {
              const v = i + part
              return (
                <button
                  key={part}
                  type="button"
                  disabled={disabled}
                  role="radio"
                  aria-checked={value === v}
                  aria-label={`${v} 顆愛心`}
                  title={value === v ? '再按一次清除評分' : `${v} 顆愛心`}
                  onPointerEnter={(e) => e.pointerType === 'mouse' && setHover(v)}
                  onClick={() => {
                    setHover(null)
                    onChange(value === v ? 0 : v)
                  }}
                  className={`absolute inset-y-0 w-1/2 disabled:cursor-default ${part === 0.5 ? 'left-0' : 'right-0'}`}
                />
              )
            })}
          </span>
        ))}
      </div>
      <span className="min-w-12 text-sm tabular-nums text-neutral-300">{shown ? `${shown} / 5` : '未評分'}</span>
    </div>
  )
}

// Small read-only rating (cards / list rows): one heart + the number.
export function RatingBadge({ value, className = '' }) {
  if (!value) return null
  return (
    <span className={`inline-flex items-center gap-0.5 tabular-nums ${className}`} title={`評分 ${value} / 5`}>
      <svg viewBox="0 0 24 24" className="h-3 w-3 fill-pink-500" aria-hidden="true">
        <path d={HEART} />
      </svg>
      {value}
    </span>
  )
}
