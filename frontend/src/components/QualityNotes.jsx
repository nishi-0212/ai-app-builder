// The automatic quality check of a built app, in plain words. The check's own (technical) words show when you
// point at an item.

const PLAIN = [
  [/external URL/i, 'Loads code from the internet when it opens, so it needs a connection.'],
  [/Path alias/i, 'Uses a shortcut to another file that the check could not follow.'],
  [/Syntax check timed out/i, 'One file took too long to check, so it was skipped.'],
  [/no <html> element/i, 'The main page is missing its outer <html> tag. Browsers usually cope with this.'],
  [/Referenced .* does not exist/i, 'A page points to a file (a picture, style or script) that is not in the project.'],
  [/downloads or runs shell code/i, 'A setup script downloads things or runs commands on the computer.'],
  [/runs automatically on install/i, 'A script runs by itself while the libraries are being set up.'],
  [/hardcoded secret/i, 'A password or key seems to be written in the code. It should come from the settings instead.'],
  [/too large to validate/i, 'One file was too large to check.'],
  [/indirect dependency/i, 'Uses a library that is only there because another library brings it along. It should be listed itself.'],
  [/not declared in|needs the .* package/i, 'Uses a library that is missing from its list of libraries, so setting it up may fail.'],
  [/styles classes that no page or script uses/i, 'Has some styles that nothing on the pages uses. Harmless, just unused.'],
]

const AREA = {
  structure: 'Project layout', syntax: 'Code', names: 'Code', imports: 'Links between files',
  dependencies: 'Libraries', pages: 'Pages and buttons', security: 'Safety',
}

export function plainIssue(issue) {
  const found = PLAIN.find(([re]) => re.test(issue.message || ''))
  return found ? found[1] : issue.message
}

export function QualityNotes({ validation, max = 8 }) {
  const issues = validation?.issues || []
  if (issues.length === 0) return null
  const shown = issues.slice(0, max)
  return (
    <div className="quality-notes">
      <p className="muted small">{validation.status === 'failed'
        ? 'What the check found:'
        : `The check passed, but it noticed ${issues.length === 1 ? 'one thing' : `${issues.length} things`} worth knowing:`}</p>
      <ul className="quality-list">
        {shown.map((i, n) => (
          <li key={n} title={i.message}>
            <span className="muted small">{AREA[i.check] || 'Check'}{i.file ? ` · ${i.file}${i.line ? `, line ${i.line}` : ''}` : ''}: </span>
            {plainIssue(i)}
          </li>
        ))}
      </ul>
      {issues.length > max && <p className="muted small">…and {issues.length - max} more.</p>}
    </div>
  )
}
