// Interactive visuals: a dot field that reacts to the cursor, a cursor spotlight on cards, click ripples,
// sliding indicators for tabs and filters, a burst when every check passes, and the resizable sidebar.
// All of it is local (no libraries, no requests) and switches off when the system asks for reduced motion.
import { useEffect, useLayoutEffect, useRef, useState } from 'react'

export const reducedMotion = () => typeof window !== 'undefined' && window.matchMedia?.('(prefers-reduced-motion: reduce)').matches

const cssColor = (name, fallback) => {
  const v = getComputedStyle(document.documentElement).getPropertyValue(name).trim()
  return v || fallback
}
const hexToRgb = (hex) => {
  const m = /^#?([0-9a-f]{6})$/i.exec(hex)
  if (!m) return [160, 190, 218]
  const n = parseInt(m[1], 16)
  return [(n >> 16) & 255, (n >> 8) & 255, n & 255]
}

// ---- a field of dots: they swell and warm up near the cursor, and a slow wave runs through them ------------
export function DotField({ className = '', spacing = 24 }) {
  const ref = useRef(null)
  useEffect(() => {
    const canvas = ref.current
    if (!canvas || typeof ResizeObserver === 'undefined' || typeof IntersectionObserver === 'undefined'
      || /jsdom/i.test(navigator.userAgent)) return undefined
    const ctx = canvas.getContext('2d')
    if (!ctx) return undefined
    const still = reducedMotion()
    let w = 0; let h = 0; let dpr = 1; let frame = 0; let visible = true
    const mouse = { x: -9999, y: -9999, tx: -9999, ty: -9999 }
    let cool = hexToRgb(cssColor('--field-dot', '#a0beda'))
    let hot = hexToRgb(cssColor('--accent', '#f27652'))
    const resize = () => {
      const r = canvas.getBoundingClientRect()
      dpr = Math.min(window.devicePixelRatio || 1, 2)
      w = r.width; h = r.height
      canvas.width = Math.max(1, Math.round(w * dpr)); canvas.height = Math.max(1, Math.round(h * dpr))
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0)
      if (still) draw(0)
    }
    const draw = (t) => {
      ctx.clearRect(0, 0, w, h)
      mouse.x += (mouse.tx - mouse.x) * 0.16; mouse.y += (mouse.ty - mouse.y) * 0.16
      const reach = 150
      for (let y = spacing / 2; y < h; y += spacing) {
        for (let x = spacing / 2; x < w; x += spacing) {
          const dx = x - mouse.x; const dy = y - mouse.y
          const d = Math.sqrt(dx * dx + dy * dy)
          const near = Math.max(0, 1 - d / reach)                       // 1 under the cursor, 0 far away
          const wave = still ? 0 : (Math.sin(x * 0.018 + y * 0.011 - t * 0.0011) + 1) / 2
          const fade = Math.min(1, y / (h * 0.25)) * Math.min(1, (h - y) / (h * 0.45)) // soft top and bottom edges
          const push = near * near * 7                                  // dots lean away from the cursor
          const px = d > 0 ? x + (dx / d) * push : x
          const py = d > 0 ? y + (dy / d) * push : y
          const r = 0.9 + wave * 0.5 + near * near * 2.4
          const c = near > 0.02 ? cool.map((v, i) => Math.round(v + (hot[i] - v) * near)) : cool
          ctx.fillStyle = `rgba(${c[0]},${c[1]},${c[2]},${(0.16 + wave * 0.14 + near * 0.7) * fade})`
          ctx.beginPath(); ctx.arc(px, py, r, 0, Math.PI * 2); ctx.fill()
        }
      }
    }
    const loop = (t) => { if (visible) draw(t); frame = requestAnimationFrame(loop) }
    const move = (e) => { const r = canvas.getBoundingClientRect(); mouse.tx = e.clientX - r.left; mouse.ty = e.clientY - r.top }
    const leave = () => { mouse.tx = -9999; mouse.ty = -9999 }
    const retheme = () => { cool = hexToRgb(cssColor('--field-dot', '#a0beda')); hot = hexToRgb(cssColor('--accent', '#f27652')); if (still) draw(0) }
    const io = new IntersectionObserver(([entry]) => { visible = entry.isIntersecting })
    io.observe(canvas)
    const themeWatch = new MutationObserver(retheme)
    themeWatch.observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme'] })
    const ro = new ResizeObserver(resize)
    ro.observe(canvas)
    resize()
    if (!still) { window.addEventListener('pointermove', move, { passive: true }); document.addEventListener('pointerleave', leave); frame = requestAnimationFrame(loop) }
    return () => {
      cancelAnimationFrame(frame); io.disconnect(); ro.disconnect(); themeWatch.disconnect()
      window.removeEventListener('pointermove', move); document.removeEventListener('pointerleave', leave)
    }
  }, [spacing])
  return <canvas ref={ref} className={`dot-field ${className}`} aria-hidden="true" />
}

// ---- cursor spotlight on cards + click ripples on buttons (one pair of listeners for the whole page) -------------
const SPOT = '.card, .panel, .list-row, .l-card, .composer, .side-nav a, .palette li, .l-step'
export function useInteractiveSurface() {
  useEffect(() => {
    if (reducedMotion()) return undefined
    let last = null
    const move = (e) => {
      const el = e.target.closest?.(SPOT)
      if (!el) return
      const r = el.getBoundingClientRect()
      el.style.setProperty('--mx', `${e.clientX - r.left}px`)
      el.style.setProperty('--my', `${e.clientY - r.top}px`)
      if (last !== el) { last?.classList.remove('lit'); el.classList.add('lit'); last = el }
    }
    const out = (e) => { if (last && !last.contains(e.relatedTarget)) { last.classList.remove('lit'); last = null } }
    const down = (e) => {
      const b = e.target.closest?.('button, .button')
      if (!b || b.disabled) return
      const r = b.getBoundingClientRect()
      const s = document.createElement('span')
      const size = Math.max(r.width, r.height) * 2
      s.className = 'ripple'
      s.style.cssText = `width:${size}px;height:${size}px;left:${e.clientX - r.left - size / 2}px;top:${e.clientY - r.top - size / 2}px`
      b.appendChild(s)
      setTimeout(() => s.remove(), 650)
    }
    document.addEventListener('pointermove', move, { passive: true })
    document.addEventListener('pointerout', out)
    document.addEventListener('pointerdown', down)
    return () => {
      document.removeEventListener('pointermove', move); document.removeEventListener('pointerout', out)
      document.removeEventListener('pointerdown', down)
    }
  }, [])
}

// ---- a pill that slides to the active item of a tab bar or segmented control --------------------------------------
export function SlidingIndicator({ activeSelector, watch, className = 'slider' }) {
  // Measures from its own element's parent: the parent's ref is not attached yet when this effect first runs.
  const self = useRef(null)
  const [box, setBox] = useState(null)
  useLayoutEffect(() => {
    const el = self.current?.parentElement
    if (!el) return undefined
    const place = () => {
      const active = el.querySelector(activeSelector)
      setBox(active ? { left: active.offsetLeft, width: active.offsetWidth, top: active.offsetTop, height: active.offsetHeight } : null)
    }
    place()
    if (typeof ResizeObserver === 'undefined') return undefined
    const ro = new ResizeObserver(place)
    ro.observe(el)
    return () => ro.disconnect()
  }, [activeSelector, watch])
  return <span ref={self} className={className} aria-hidden="true" hidden={!box}
    style={box ? { transform: `translateX(${box.left}px)`, width: box.width, top: box.top, height: box.height } : undefined} />
}

// ---- a small burst of confetti-like pieces, for "all checks passed" ---------------------------------------------------
export function Burst({ pieces = 22 }) {
  const [items] = useState(() => Array.from({ length: pieces }, (_, i) => {
    const angle = (i / pieces) * Math.PI * 2 + Math.random() * 0.4
    const dist = 46 + Math.random() * 46
    return { x: Math.cos(angle) * dist, y: Math.sin(angle) * dist, r: Math.round(Math.random() * 360), c: i % 3, d: Math.random() * 120 }
  }))
  if (reducedMotion()) return null
  return (
    <span className="burst" aria-hidden="true">
      {items.map((p, i) => (
        <i key={i} className={`c${p.c}`} style={{ '--x': `${p.x}px`, '--y': `${p.y}px`, '--r': `${p.r}deg`, animationDelay: `${p.d}ms` }} />
      ))}
    </span>
  )
}

// ---- resizable sidebar: drag its edge, double-click to reset; the width is remembered ------------------------------
const SIDE_KEY = 'aiab_sidebar_width'
export const SIDE_MIN = 200
export const SIDE_MAX = 420
export const SIDE_DEFAULT = 248
const clampWidth = (w) => Math.min(SIDE_MAX, Math.max(SIDE_MIN, Math.round(w)))
export function initialSidebarWidth() {
  try { const v = Number(localStorage.getItem(SIDE_KEY)); if (v) return clampWidth(v) } catch { /* storage blocked */ }
  return SIDE_DEFAULT
}
export function applySidebarWidth(w) { document.documentElement.style.setProperty('--side-w', `${clampWidth(w)}px`) }

export function SidebarResizer() {
  const [dragging, setDragging] = useState(false)
  const width = useRef(initialSidebarWidth())
  const save = () => { try { localStorage.setItem(SIDE_KEY, String(width.current)) } catch { /* ignore */ } }
  const set = (w) => { width.current = clampWidth(w); applySidebarWidth(width.current) }
  const start = (e) => {
    e.preventDefault()
    setDragging(true)
    document.body.classList.add('resizing')
    const move = (ev) => set(ev.clientX)
    const up = () => {
      setDragging(false); document.body.classList.remove('resizing'); save()
      window.removeEventListener('pointermove', move); window.removeEventListener('pointerup', up)
    }
    window.addEventListener('pointermove', move)
    window.addEventListener('pointerup', up)
  }
  const key = (e) => {
    const step = e.shiftKey ? 40 : 12
    if (e.key === 'ArrowLeft') { e.preventDefault(); set(width.current - step); save() }
    else if (e.key === 'ArrowRight') { e.preventDefault(); set(width.current + step); save() }
    else if (e.key === 'Home') { e.preventDefault(); set(SIDE_DEFAULT); save() }
  }
  return (
    <div className={`side-resizer ${dragging ? 'on' : ''}`} role="separator" aria-orientation="vertical"
      aria-label="Resize the sidebar (drag, or use the arrow keys; double-click to reset)" tabIndex={0}
      aria-valuemin={SIDE_MIN} aria-valuemax={SIDE_MAX} aria-valuenow={width.current}
      title="Drag to resize · double-click to reset" onPointerDown={start} onKeyDown={key}
      onDoubleClick={() => { set(SIDE_DEFAULT); save() }} />
  )
}
