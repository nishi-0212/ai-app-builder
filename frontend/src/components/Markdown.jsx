import { useEffect, useState } from 'react'
import { api } from '../api.js'

// A small Markdown reader for README files. It builds React elements only (never raw HTML), so a README
// written by the AI or found in a repository cannot run anything on this site.

const SAFE_LINK = /^(https?:|mailto:|#)/i

function inline(text, keyBase = 'i') {
  const out = []
  const re = /(`[^`]+`)|(\*\*[^*]+\*\*|__[^_]+__)|(\[([^\]]+)\]\(([^)\s]+)\))|(\*[^*\s][^*]*\*|_[^_\s][^_]*_)/g
  let last = 0
  let m
  let n = 0
  while ((m = re.exec(text))) {
    if (m.index > last) out.push(text.slice(last, m.index))
    const key = `${keyBase}-${n++}`
    if (m[1]) out.push(<code key={key}>{m[1].slice(1, -1)}</code>)
    else if (m[2]) out.push(<strong key={key}>{inline(m[2].slice(2, -2), key)}</strong>)
    else if (m[3]) {
      out.push(SAFE_LINK.test(m[5])
        ? <a key={key} href={m[5]} target="_blank" rel="noopener noreferrer nofollow">{inline(m[4], key)}</a>
        : <span key={key}>{inline(m[4], key)}</span>)
    } else if (m[6]) out.push(<em key={key}>{inline(m[6].slice(1, -1), key)}</em>)
    last = m.index + m[0].length
  }
  if (last < text.length) out.push(text.slice(last))
  return out
}

export function Markdown({ text }) {
  const lines = String(text ?? '').replace(/\r\n?/g, '\n').split('\n')
  const blocks = []
  let i = 0
  while (i < lines.length) {
    const line = lines[i]
    const key = `b${i}`
    if (/^\s*(```|~~~)/.test(line)) {
      const fence = line.trim().slice(0, 3)
      const body = []
      i++
      while (i < lines.length && !lines[i].trim().startsWith(fence)) body.push(lines[i++])
      i++
      blocks.push(<pre key={key} className="md-code"><code>{body.join('\n')}</code></pre>)
      continue
    }
    const h = line.match(/^(#{1,6})\s+(.*?)\s*#*\s*$/)
    if (h) {
      const level = Math.min(h[1].length + 1, 4) // the card already has its own heading
      const Tag = `h${level}`
      blocks.push(<Tag key={key}>{inline(h[2], key)}</Tag>)
      i++
      continue
    }
    if (/^\s*([-*+]|\d+[.)])\s+/.test(line)) {
      const ordered = /^\s*\d+[.)]\s+/.test(line)
      const start = ordered ? parseInt(line.trim(), 10) : undefined
      const isItem = (l) => /^\s*([-*+]|\d+[.)])\s+/.test(l) && /^\s*\d/.test(l) === ordered
      const items = [] // { text, code: [] }: an item can hold code blocks indented under it
      while (i < lines.length && isItem(lines[i])) {
        const item = { text: lines[i].replace(/^\s*([-*+]|\d+[.)])\s+/, ''), code: [] }
        i++
        for (;;) {
          if (i < lines.length && /^\s+(```|~~~)/.test(lines[i])) { // code under the item
            const fence = lines[i].trim().slice(0, 3)
            const body = []
            i++
            while (i < lines.length && !lines[i].trim().startsWith(fence)) body.push(lines[i++].replace(/^\s{1,4}/, ''))
            i++
            item.code.push(body.join('\n'))
          } else if (i < lines.length && /^\s{2,}\S/.test(lines[i]) && !/^\s*([-*+]|\d+[.)])\s+/.test(lines[i])) {
            item.text += ' ' + lines[i++].trim()
          } else if (i + 1 < lines.length && !lines[i].trim() && (/^\s{2,}\S/.test(lines[i + 1]) || isItem(lines[i + 1]))) {
            i++ // a blank line inside the list
          } else break
        }
        item.text = item.text.replace(/^\[( |x|X)\]\s+/, (_, x) => (x.trim() ? '✓ ' : ''))
        items.push(item)
      }
      const List = ordered ? 'ol' : 'ul'
      blocks.push(
        <List key={key} start={start && start !== 1 ? start : undefined}>{items.map((it, j) => (
          <li key={j}>{inline(it.text, `${key}-${j}`)}
            {it.code.map((c, k) => <pre key={k} className="md-code"><code>{c}</code></pre>)}</li>))}
        </List>)
      continue
    }
    if (/^\s*>/.test(line)) {
      const body = []
      while (i < lines.length && /^\s*>/.test(lines[i])) body.push(lines[i++].replace(/^\s*>\s?/, ''))
      blocks.push(<blockquote key={key}>{inline(body.join(' '), key)}</blockquote>)
      continue
    }
    if (/^\s*([-*_])(\s*\1){2,}\s*$/.test(line)) { blocks.push(<hr key={key} />); i++; continue }
    if (/^\s*\|.*\|\s*$/.test(line)) {
      const rows = []
      while (i < lines.length && /^\s*\|.*\|\s*$/.test(lines[i])) rows.push(lines[i++])
      const cells = (r) => r.trim().replace(/^\||\|$/g, '').split('|').map((c) => c.trim())
      const body = rows.filter((r) => !/^\s*\|[\s:|-]+\|\s*$/.test(r)).map(cells)
      blocks.push(
        <div key={key} className="md-table"><table><tbody>{body.map((r, j) => (
          <tr key={j}>{r.map((c, k) => (j === 0 && rows.length > 1 ? <th key={k}>{inline(c, `${key}-${j}-${k}`)}</th> : <td key={k}>{inline(c, `${key}-${j}-${k}`)}</td>))}</tr>))}
        </tbody></table></div>)
      continue
    }
    if (!line.trim()) { i++; continue }
    const para = []
    while (i < lines.length && lines[i].trim() && !/^(#{1,6}\s|\s*([-*+]|\d+[.)])\s+|\s*(```|~~~)|\s*>|\s*\|)/.test(lines[i])) para.push(lines[i++].trim())
    if (!para.length) { para.push(line.trim()); i++ }
    blocks.push(<p key={key}>{inline(para.join(' '), key)}</p>)
  }
  return <div className="markdown">{blocks}</div>
}

const README_NAMES = ['README.md', 'readme.md', 'Readme.md', 'README.markdown', 'README.txt', 'README']

// The project's README, shown on Overview so people know how to use what was built.
export function ReadmeCard({ projectId, refreshKey, title = 'Guide' }) {
  const [readme, setReadme] = useState(undefined) // undefined: loading; null: there is none
  useEffect(() => {
    let alive = true
    ;(async () => {
      for (const name of README_NAMES) { // asking for each name is cheaper than listing a large repository
        try {
          const file = await api(`/api/projects/${projectId}/files/content?path=${encodeURIComponent(name)}`)
          if (alive) setReadme({ name, content: file.content || '' })
          return
        } catch { /* not this name */ }
      }
      if (alive) setReadme(null)
    })()
    return () => { alive = false }
  }, [projectId, refreshKey])
  if (!readme || !readme.content.trim()) return null
  const text = readme.content.replace(/^\s*#\s+.*\n/, '') // the card shows its own title instead of the README's
  return (
    <div className="card readme">
      <div className="row between"><h2>{title}</h2><span className="muted small">From {readme.name}</span></div>
      {readme.name.endsWith('.txt') || readme.name === 'README' ? <pre className="md-code plain">{text}</pre> : <Markdown text={text} />}
    </div>
  )
}
