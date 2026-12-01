# Changelog

## 0.3.0

- Every statement in a description cites the code it describes. A chip at the
  end of each block names that code at the level its section does not already
  say, and resting on it opens the cited file with the cited lines lit.
- The loop can leave a note in the margin about a detail the prose leaves to
  the code. A note asks for no build.
- The editor reads like a page: one readable typeface, quiet toolbar buttons,
  and an outline that works as a table of contents. Teammates' words are
  orange, yours blue and proposals violet, reviewed one at a time. Removed
  words leave a small wedge where they were.
- Tab and Shift-Tab move a heading in or out one level, and a drop lands only
  at a feature boundary. A heading that only groups other features is
  structure: it is never handed off.
- Every model pass uses the newest small model, and the bootstrap's per-file
  calls run eight at a time.
- Publishing after an edit re-derives only the features the edit changed.
- The extension runs on the op-log document model. The editor records each edit
  as an op on character identities, sends it to the daemon, and draws the page
  from the projection the daemon publishes.
- Descriptions can hold bullet and numbered lists, tables, code blocks and
  diagrams, and inline code.
- A tree made by an earlier version is not imported. `codoc init` builds a new
  one from the code.
