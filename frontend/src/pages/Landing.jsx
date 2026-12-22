// The introduction page: what the app does, how it works and why it is safe, then into the app.
import { useEffect, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { ThemeToggle } from '../components/fx.jsx'
import { Icon, Mark } from '../components/icons.jsx'
import { DotField, useInteractiveSurface } from '../components/motion.jsx'

// Sections fade up as they scroll into view.
function useReveal() {
  const root = useRef(null)
  useEffect(() => {
    const items = root.current?.querySelectorAll('.reveal-up') || []
    if (!('IntersectionObserver' in window)) { items.forEach((el) => el.classList.add('in')); return undefined }
    const io = new IntersectionObserver((entries) => entries.forEach((e) => {
      if (e.isIntersecting) { e.target.classList.add('in'); io.unobserve(e.target) }
    }), { threshold: 0.12, rootMargin: '0px 0px -40px 0px' })
    items.forEach((el) => io.observe(el))
    return () => io.disconnect()
  }, [])
  return root
}

// A small, looping picture of the product: a request is typed, the steps tick off, the checks pass.
const DEMO_PROMPT = 'A tiny tool that splits a restaurant bill and the tip between friends, with tests'
const DEMO_STEPS = ['Understanding your idea', 'Designing the app', 'Writing the code and tests', 'Checking the result']
function ProductDemo() {
  const [t, setT] = useState(0) // ticks of 100 ms
  useEffect(() => {
    if (window.matchMedia?.('(prefers-reduced-motion: reduce)').matches) { setT(200); return undefined }
    const id = setInterval(() => setT((x) => (x >= 230 ? 0 : x + 1)), 100)
    return () => clearInterval(id)
  }, [])
  const typed = DEMO_PROMPT.slice(0, Math.min(DEMO_PROMPT.length, Math.floor(t * 1.6)))
  const stepAt = (i) => 60 + i * 28
  const done = t >= stepAt(DEMO_STEPS.length)
  const pct = Math.max(0, Math.min(100, Math.round(((t - 55) / (stepAt(DEMO_STEPS.length) - 55)) * 100)))
  return (
    <div className="demo" aria-label="A preview of the app building something" role="img">
      <div className="demo-bar"><span /><span /><span /><em>Build an app</em></div>
      <div className="demo-body">
        <div className="demo-prompt">{typed}<span className={`demo-caret ${typed.length === DEMO_PROMPT.length ? 'off' : ''}`} /></div>
        <div className={`demo-progress ${t > 52 ? 'show' : ''}`}>
          <div className="demo-head"><strong>{done ? 'Your app is ready' : 'Building your app'}</strong><span>{pct}%</span></div>
          <div className="demo-track"><div style={{ width: `${pct}%` }} /></div>
          <ul>
            {DEMO_STEPS.map((s, i) => {
              const state = t >= stepAt(i + 1) ? 'done' : t >= stepAt(i) ? 'now' : ''
              return <li key={s} className={state}><span className="demo-dot">{state === 'done' && <Icon name="check" size={10} strokeWidth={3.2} />}</span>{s}</li>
            })}
          </ul>
        </div>
        <div className={`demo-result ${t > stepAt(DEMO_STEPS.length) + 8 ? 'show' : ''}`}>
          <span className="demo-ring"><Icon name="check" size={14} strokeWidth={3} /></span>
          <div><strong>All 12 checks passed</strong><span>Tip Splitter · 4 files · Python</span></div>
        </div>
      </div>
    </div>
  )
}

const FEATURES = [
  ['blocks', 'Build from a sentence', 'Say what you need. The AI plans the app, writes the code and its tests, and checks the result.'],
  ['branch', 'Improve GitHub projects', 'Paste a link. The AI reads the code, explains it in plain words, and helps you change it.'],
  ['edit', 'See every change first', 'Each change is shown line by line before anything is touched. Apply it, or throw it away.'],
  ['play', 'Tests in a safe area', 'The project’s own checks run on a separate copy, inside an isolated container when Docker is available.'],
  ['wrench', 'Fix it with AI', 'When a check fails, the AI finds the cause and proposes a fix you can review and re-check.'],
  ['history', 'Undo anything', 'Every applied change is recorded. Step back to how it was with one click.'],
]

export default function Landing() {
  const root = useReveal()
  useInteractiveSurface()
  return (
    <div className="landing" ref={root}>
      <header className="l-nav">
        <Link to="/" className="brand"><Mark size={26} /><span>AI App Builder</span></Link>
        <nav aria-label="Sections">
          <a href="#how">How it works</a>
          <a href="#features">Features</a>
          <a href="#privacy">Privacy</a>
        </nav>
        <div className="row nowrap">
          <ThemeToggle />
          <Link className="button accent" to="/app">Open the app <Icon name="arrow" size={14} /></Link>
        </div>
      </header>

      <section className="l-hero">
        <DotField className="hero-field" spacing={26} />
        <div className="l-hero-copy">
          <span className="eyebrow"><span className="eyebrow-dot" />Runs on your computer · free AI only</span>
          <h1 className="l-title">Describe it.<br /><em>Get working,</em><br />tested software.</h1>
          <p className="l-lead">Tell the builder what you need in plain words. It designs the app, writes the code and the tests, and checks that everything works. Then keep improving it, one reviewed change at a time.</p>
          <div className="row">
            <Link className="button accent big" to="/app">Start building <Icon name="arrow" size={15} /></Link>
            <a className="button big ghost-link" href="#how">See how it works</a>
          </div>
          <ul className="l-assure">
            <li><Icon name="check" size={13} />No account needed on this computer</li>
            <li><Icon name="check" size={13} />Never uses a paid service</li>
            <li><Icon name="check" size={13} />Nothing is published</li>
          </ul>
        </div>
        <div className="l-hero-visual"><ProductDemo /></div>
      </section>

      <section className="l-facts reveal-up">
        <div><strong>About a minute</strong><span>from an idea to tested code</span></div>
        <div><strong>Every change</strong><span>shown to you before it lands</span></div>
        <div><strong>Zero cost</strong><span>free AI services, or AI on this computer</span></div>
      </section>

      <section id="how" className="l-section">
        <div className="l-head reveal-up">
          <span className="l-kicker">How it works</span>
          <h2 className="l-h2">Three steps. <em>No code required.</em></h2>
        </div>
        <div className="l-steps">
          {[['01', 'Describe', 'Write what the app should do, the way you would explain it to a colleague. Pick an example if you like.'],
            ['02', 'Review', 'Read a plain summary of what was built, browse the files, and run its checks with one click.'],
            ['03', 'Improve', 'Ask for changes in plain words. See each one before it is applied, and undo it whenever you want.']].map(([n, t, d], i) => (
            <div key={n} className="l-step reveal-up" style={{ '--d': `${i * 90}ms` }}>
              <span className="l-num">{n}</span>
              <h3>{t}</h3>
              <p>{d}</p>
            </div>
          ))}
        </div>
      </section>

      <section id="features" className="l-section">
        <div className="l-head reveal-up">
          <span className="l-kicker">Features</span>
          <h2 className="l-h2">Everything from first idea <em>to the finished app.</em></h2>
        </div>
        <div className="l-grid">
          {FEATURES.map(([icon, t, d], i) => (
            <article key={t} className={`l-card reveal-up ${i === 0 ? 'wide' : ''} ${i === 2 ? 'tall' : ''} ${i === 5 ? 'span2' : ''}`} style={{ '--d': `${(i % 3) * 80}ms` }}>
              <span className="l-icon"><Icon name={icon} size={18} /></span>
              <h3>{t}</h3>
              <p>{d}</p>
              {i === 2 && (
                <div className="mini-diff" aria-hidden="true">
                  <div className="h">@@ split.py</div>
                  <div className="del">-   share = total / people</div>
                  <div className="add">+   share = round(total * (1 + tip) / people, 2)</div>
                  <div>    return share</div>
                </div>
              )}
              {i === 0 && (
                <div className="mini-chips" aria-hidden="true"><span>to-do list</span><span>book API</span><span>expense totals</span><span>quiz game</span></div>
              )}
            </article>
          ))}
        </div>
      </section>

      <section id="privacy" className="l-privacy reveal-up">
        <div>
          <span className="l-kicker light">Privacy and safety</span>
          <h2 className="l-h2">Your code stays <em>yours.</em></h2>
          <p>The builder runs on this computer. It never publishes anything, never pushes to GitHub, and never switches to a paid AI service.</p>
        </div>
        <ul>
          <li><Icon name="lock" size={16} /><span><strong>Private projects stay private.</strong> Their code only goes to an online AI if you allow it.</span></li>
          <li><Icon name="shield" size={16} /><span><strong>On-device AI when you want it.</strong> Keep every request on this machine.</span></li>
          <li><Icon name="play" size={16} /><span><strong>Checks run apart from your files.</strong> Project code runs on a separate copy, in an isolated container when Docker is available, and asks first otherwise.</span></li>
          <li><Icon name="history" size={16} /><span><strong>Nothing is final.</strong> Every change is reviewed first and can be undone.</span></li>
        </ul>
      </section>

      <section className="l-cta reveal-up">
        <Mark size={44} />
        <h2 className="l-h2">Ready when <em>you are.</em></h2>
        <p>Describe your first app. It takes about a minute.</p>
        <Link className="button accent big" to="/app">Open the app <Icon name="arrow" size={15} /></Link>
      </section>

      <footer className="l-foot">
        <span className="brand"><Mark size={20} /><span>AI App Builder</span></span>
        <span>Runs on this computer · free AI services only · nothing is ever pushed or published</span>
      </footer>
    </div>
  )
}
