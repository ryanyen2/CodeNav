# The editor

The editor is a ProseMirror page that shows the daemon's projection and records each
gesture as ops. It holds no model of the document: the page is drawn from
`projection.json`, and every change leaves as a submission to the daemon's inbox. This
file describes `vscode-codoc/src` as it is. The projection and the ops are defined in
[model.md](model.md); the inbox, acks and the holding rule in
[concurrency.md](concurrency.md#13-the-editors-side).

## 1. Processes

| part | where | does |
|---|---|---|
| The page | `src/web/editor/app.ts`, one bundle | Tree pane, toolbar, document, comment margin, status line. Driven by the host's messages. |
| The VS Code host | `src/host/provider.ts`, a custom editor on `.codoc/tree.codoc` | Posts `projection.json` and `status.json` when they change. Appends the page's submissions to `inbox/ide.jsonl` and posts back the acks from `inbox/ide.ack.jsonl`. Answers a `history` request with `history.json`. Sets the language with `codoc lang <tag>`. Opens the code a citation names. Runs `codoc realize` in a terminal. Adds `terminal: true` to the status. |
| The hub host | `src/web/hub.ts` in the browser, `codoc serve` on the server | The same messages over `POST /api/message` and the SSE stream at `/api/events`. Submissions go to `inbox/hub-<login>.jsonl`. `realize` and `open-cite` are refused; the status carries `terminal: false`. |
| The extension | `src/extension.ts`, `src/host/` | Registers the editor and the commands, keeps a daemon running for the repository, shows its status, runs setup. |

The messages between page and host are in `src/wire.ts`. `tree.codoc` is only the file VS
Code opens; the page never reads it.

## 2. Document model

```
doc      := (heading | paragraph | bullet | numbered | source | kindBlock)+
heading  := text*              attrs: bid, head, level
paragraph:= text*              attrs: bid, head
bullet   := text*              attrs: bid, head, level        a list item; level is the indent depth
numbered := text*              attrs: bid, head, level        its number is drawn, not stored
source   := text*              attrs: bid, head, kind (table | diagram | code), lang, derived
                               raw text, newlines allowed, no marks
kindBlock:= atom               attrs: bid, head, kind, fields; a card (card.ts)
marks    := bold | code | link{href} | cite{symbol} | comment{block}
```

- `bid` is the block id. `head` is the store position of the last op that touched the
  block, from the projection. Adoption compares it.
- A heading, a paragraph and a list item are one line. There is no hard break: Enter and
  Shift-Enter both start a new block, and the applier refuses a newline there.
- A numbered item's number is computed when drawn: consecutive numbered items at the same
  level count 1, 2, 3; a deeper item between them does not restart the count.
- A `source` node edits the store's `source` field. Enter inside it types a newline, and
  in a code block Tab indents.
- Every other projected kind except `comment` is a `kindBlock`: the kind's name, a text
  area per Text field its layout names, and every other field read-only.
- A comment block is not in the document. It is a card in the margin (section 7).
- The person sets `bold`, `code`, `link` and `cite`, and the recorder sends them. The
  projection sets `comment`; the recorder never sends it. Every mark except `bold` is
  non-inclusive, so typing at its end is outside it.
- A citation is a mark over ordinary text, so its label is editable and attributed.
- Attribution and plan membership are not in the document. They are read from the
  projection's runs and drawn as decorations.

## 3. The shadow

For each heading and paragraph the page keeps a shadow (`src/web/calc/shadow.ts`): the
block's live characters in order, each with its `CharRef`, built from the projection's
unmerged runs. It turns a ProseMirror position into a character identity.

- Offsets in the shadow are Unicode scalars. ProseMirror counts UTF-16 units;
  `scalarOffset` and `unitOffset` convert.
- The shadow advances with the page's own ops before they are acked. A character the page
  inserted is named `["$cid", cid, k]` until its ack arrives; `resolve(cid, op)` then
  rewrites it to `[op, k]`.
- The shadow holds live characters only. The page anchors only on characters it can see,
  or `START`.

## 4. Recording

`src/web/editor/outbox.ts` turns every transaction the page applied into ops.

| source | ops |
|---|---|
| A transaction tagged `RECORDED` by a gesture (`commands.ts`) | The gesture's own ops. |
| A `ReplaceStep` inside one textblock (`calc/recorder.ts`) | `text.delete` of the identities under its range, then `text.insert` after the identity before it; each mark in the inserted slice becomes `text.mark` over the minted range. |
| `AddMarkStep`, `RemoveMarkStep` | `text.mark` on or off over the identities. |
| A step the recorder cannot name | The fallback, `reconcile`: the touched block is compared with its shadow and the difference sent as `text.delete` and `text.insert` by the person, with a `text.mark` per mark the page shows on the inserted text. |

The gestures (`commands.ts`, bound in `keymap.ts`):

| key or command | ops |
|---|---|
| Enter, Shift-Enter in a heading, paragraph or item | `block.split` at the caret. A heading's tail becomes a paragraph; an item's tail is an item at the same level. |
| Enter in an empty list item | `block.set(kind = paragraph)`. |
| Enter in a source block | `text.insert` of a newline on `source`. |
| Mod-Enter | `block.add` of a paragraph after the block. The way out of a code block at the end of the page. |
| `#`..`######` and a space at a block's start | `text.delete` of the hashes, `block.set(kind = heading, level)`. |
| `- `, `* `, `1. ` at a paragraph's start | `text.delete` of the marker, `block.set(kind = bullet or numbered, level = 1)`. |
| ```` ``` ````, ```` ```lang ```` or ```` ```mermaid ```` as a paragraph's whole text, or one row `\| a \| b \|` as its whole text, then Enter | `block.delete` of the paragraph, `block.add` of a code block (with `lang`), a diagram or a table (with that row). A row becomes a table only when the viewer wrote every character of it: unacked, applied for this page, or in a projected run with the viewer's actor (`status.actor`). Another actor's row, and prose such as `\|x\| is the absolute value`, split as usual. |
| `/` menu | Heading 1-3, Paragraph, Bullet list, Numbered list, Table, Code block, Diagram: `text.delete` of the typed `/query` and `block.set(kind)` or a new block. In a heading, also Delete feature. |
| Backspace at a list item's start | Above level 1, `block.set(level - 1)`; at level 1, `block.set(kind = paragraph)`. |
| Backspace at a heading's start | `block.set(kind = paragraph)` when the heading owns no bound code, has no child heading, is not in the projection's `in_flight` (queued, or the subject of a plan offered for a verdict), and whose phase is `edited`, `synced` or not yet projected, so a stray `# ` is undone in one key; its body joins the feature above. Any other heading (one with code, a theme with children, a feature queued or proposed) is left alone, with the notice "Delete feature from the / menu". |
| Backspace at a paragraph's start, Delete at its end, next to a paragraph or item | `block.merge`. When the other block is empty, `block.delete` of it instead, so the block with words keeps its id and kind. |
| Backspace or Delete in an empty paragraph next to a heading, source or plugin block | `block.delete` of the paragraph. |
| Typing, Backspace, Delete, Enter or cut over a selection across blocks | `text.delete` at each end, one `block.delete` naming every block wholly inside (so the applier reads each block's feature before any dies), `block.merge` of the two ends when both are heading or prose. Refused with a notice when it crosses a heading that is not wholly selected, or would remove every block or every feature. |
| What is deleted at the ends of a selection | Backspace, Delete or cut: an end block wholly selected is deleted too, when a block outside the selection remains. Typing, paste, Enter or an IME composition (text follows): a prose end is emptied and kept, a wholly selected source end is deleted, and the text lands in the first kept prose end (the last when the first end is a heading); with none kept, in a new paragraph where the selection was. A heading is never where text lands. |
| Tab, Shift-Tab on a list item | `block.set(level ± 1)`. |
| Tab on a heading | It becomes the last child of its previous sibling (the nearest heading before it with the same parent), one level below that sibling: `block.move` after the block before it, with the `level_delta` that takes. With no previous sibling, nothing. |
| Shift-Tab on a heading | It becomes its parent's next sibling, at the parent's level: `block.move` after the last block of the parent's range, so the siblings after it stay with the parent. A heading with no parent stays. |
| Tab, Shift-Tab in a code block | `text.insert` of the block's indent unit (its smallest leading run of spaces, else four) at the start of each line the selection touches, or `text.delete` of up to one unit there. |
| Tab in a paragraph, a table or a diagram | Nothing; focus stays in the editor. |
| Mod-B, Mod-E | `text.mark` bold or code, on or off, one per block the selection covers. |
| Mod-K | An inline field for the URL. Enter sends `text.mark` link; an empty field turns the link off. An address with no scheme gets `https://`. |
| Paste (`paste.ts`) | The selection is deleted first. Plain text with structure (a block that is not a paragraph, or an inline mark) is read as Markdown (`calc/markdown.ts`): the first heading or prose piece joins the caret's block, every further piece is `block.add`, `text.insert`, `text.mark`. Other text splits into one block per line. The first piece's words take the marks an insert at the caret takes in the store (a bold the caret ends, a mark it is inside), then their own. When further pieces follow, the words after the caret go after the last one: `block.split` at the caret (at the block's start, the pieces go before the block). A last piece of those words' kind and level is a `text.insert` at their start; any other last piece is a block of its own before them. Ids in pasted Markdown are ignored; a pasted `codoc:<kind>` fence becomes a block of that kind (a card unless it is a table, a diagram or a code block), and one whose body is not a JSON object becomes a code block. |
| Composition (an IME) | Nothing while composing; when it ends, the fallback: one `text.insert` of the composed text, and a `text.mark` per mark the page shows on it (bold after Mod-B). |
| Drop a drag handle (`drag.ts`, `dropBlock`) | `block.move`. A block that is not a heading goes just before the block it is dropped on (its upper half) or just after it (its lower half). A heading moves with its range, and only to a feature boundary, so a feature's heading is never parted from its body. On the upper half of a heading's line it becomes that heading's previous sibling, at its level. Anywhere else in a feature (the lower half of its heading's line, or any block of its body) it goes right after the feature's body: as its first child, at the level of the child it now precedes, when the feature has child features, and as its next sibling, at the feature's level, when it has none. On a block before the first heading it goes before that heading, at its level. The drop line is drawn under the block it will follow (`dropTarget`), so it can sit below the block under the pointer. It has no indentation, so this rule, not the pointer's x, decides the depth. A drop where the block already stands, or into its own range, sends nothing. |
| A move of a heading (Tab, Shift-Tab, a drop) | Every heading in the range shifts by the move's `level_delta`. One that would take any of them past level 6 is refused with a notice; the applier would clamp it, and the feature would silently become its parent's sibling. |
| Delete feature in the `/` menu | `block.delete` of the heading, `block.set(level)` per descendant heading, one level up. Refused when it would empty the document. |

Two plugins in `guards.ts` keep the page and the shadows in step:

- `structureGuard` refuses a transaction that adds, drops, duplicates or un-ids a
  top-level block unless it is tagged `RECORDED`. The page applies a transaction first and
  records what it took, so a refused gesture leaves no ops.
- `nfcGuard` composes text that a transaction inserted in decomposed form.

**Batches.** Ops wait 350 ms after the last one and leave together as one batch. A verdict,
a hand-off, an undo and an adoption flush the queue first. The batch is the undo unit.

**Undo** (`editor/undo.ts`). ProseMirror's history is not installed. ⌘Z asks the host for
`history.json` and submits the recorded inverses of the newest batch this page sent that is
not undone, newest op first, as batch `u-<batch>`; ⇧⌘Z and ⌘Y undo that batch
(`u-u-<batch>`) (`calc/window.ts`, `nextUndo`). It waits while any submission is unacked. A
batch is this page's when the page submitted it, not when its actor is the viewer's: a
teammate's batch merged through git and the person's own `codoc accept` in a terminal are
never offered. Within such a batch only the viewer's own ops are undone, so another actor's
op naming the batch is never sent back as the viewer's (the drain also gives such an op a
fresh batch, docs/concurrency.md section 4). The page keeps its batch ids in the webview's state (`setState`; on the hub, the tab's
`sessionStorage`), so a reload still undoes them; an editor opened fresh has nothing to undo.

**The viewer.** `status.actor` is the person the page writes as: `human:<git config
user.email>` on this machine (`human:local` without one), or `human:gh:<login>` on the hub
(docs/concurrency.md, section 5). Only the viewer's own words are inked.

## 5. Submitting and acks

A submission is `{cid, batch, kind, target, payload}`. The `cid` of a `text.insert` is the
one its provisional refs were minted under. The page holds every block an op names (its
`bid`, `into`, `fid` and `new`), every block a gesture added or removed, and every block of
the range a move moved, until the ack for that `cid` arrives.

An ack `{cid, op, conflict}` releases the hold. An applied op resolves the shadow's
provisional refs and becomes the block's last applied op. A conflicted op is dropped and
the conflict is reported at once. The block keeps its other unacked words, and the page
re-adopts it from the projection in hand once none of its ops is in flight.

## 6. Adopting a projection

`adopt` in `adoption.ts`, with the plan from `calc/adopt.ts`:

1. A projection from another `store` (the daemon rebuilt it: a commit, a checkout, a
   fold) forgets every last-applied op and re-reads every block that has no op in flight.
   Queued and unacked ops stay, and the new store answers them. Within one `store`, a
   projection whose `head` is lower than the one shown is dropped.
2. Queued ops are flushed.
3. A block is held while one of its ops is unacked, or while its last applied op is
   outside the projection's `frontier` (`Outbox.held`). Held blocks keep their node and
   their shadow. A held block the page put where it is keeps that place too: one the page
   added or split off that the projection does not list, and every block of a range the
   page moved (`Outbox.placed`). It goes after the nearest block before it on the page
   that stays, which is what the op that put it there names, so a projection that
   predates a drag does not put the subtree back. Any other held block stands where the
   projection puts it, since the page knows nothing newer about its place.
4. Every other block whose `head` changed is replaced by the projection's; blocks the
   projection added, dropped or re-ordered are inserted, removed or moved. The order of
   the blocks the page placed is not compared.
5. When every step is a replacement, the changed blocks are replaced in place. Otherwise
   the document is rebuilt in the projection's order, keeping held nodes and placed
   blocks' places.
6. Each end of the selection goes back after the character it sat after, found by
   identity. When either character is gone, the caret goes where the head was, or to its
   old offset.

After every ack the projection in hand is adopted again, so a block released by the ack is
read when the projection already contains its op.

## 7. Drawing

Everything drawn is a decoration from the projection (`calc/claims.ts`,
`editor/decorations.ts`). Every paint on the prose is one of its feature's `claims`
(model.md, Derived views), so a block shows what the last projection said of it: a block
moved to another feature takes that feature's paints when the projection that answers the
move arrives. `Paints` keeps the paints per block and redraws only the blocks whose paints
can have changed. A claim names characters by their place in the projection's text, and a
block with words the daemon has not answered reads differently on the page, so each paint
is moved onto the characters it names, found by identity in the shadow: it splits where
the page has new words inside it and is dropped when its words are gone. Between
projections the decorations move with the person's typing.

| paint | from | drawn as |
|---|---|---|
| `ink-unsent`, `ink-sent` | `human` claims by the viewer (`ink`). Another person's words are not inked. | Blue. |
| `plan-open` | `open` claims: an open plan's words. An accepted plan's words are ordinary text; History shows who proposed them. | Gray. |
| `plan-cut` | `removed` plan claims: the characters accepting the plan kills. | Struck gray. |
| `plan-mark`, `plan-unmark` | `marked`, `unmarked` claims. | A dashed gray underline. |
| `code-added`, `code-removed` | `code` claims (`ground`), where no ink overlaps. Removed words are a widget at their place. | Green, red. |
| `author-*` | In History mode, each field's runs, adjacent runs by one actor merged. | One colour per actor kind. |
| Phase marker | `phases`, at each heading that is not `synced`. | A glyph with an `aria-label`. An `edited` feature whose `editors` do not include the viewer is a ring titled with who edited it. The tree row's glyph is the same, except that the row shows the viewer's own unanswered words as `edited` before the projection does (section 8). |

Each painted run carries its meaning as `title` and `aria-description`. One palette on
every surface: blue is the person, gray a plan, green and red the code.

**Comments** (`comments.ts`). Threads are grouped by `thread` and drawn as cards in the
margin beside their anchor block, while open: a thread is open or resolved as its first
message says, as the directive reads it ([kinds.md](kinds.md#6-comments)). New thread: select words, press Comment, write.
A card offers Reply; Resolve, to a viewer who decides or wrote the first message; and, to a
viewer who decides, Build it, which hands off the anchor's feature and, where the host has a
terminal, asks it to run `codoc realize`. The open thread reaches the agent through the
comment kind, so the hand-off carries no `asked`; no hand-off from the page does.

**History** (`timeline.ts`). The History toggle turns on author paints and opens a scrubber
over the window in `history.json`. A position shows every block as it read after that op
(`textAt`), in the order and with the blocks it had then (`shapeAt`), with that op's
change marked by a word diff. The scrubber holds an op id: at now it stays at now as the
window grows; on a past op it finds that op again, and returns to now when the op has left
the window. It never writes to the live editor.

## 8. Toolbar and keys

| control | does |
|---|---|
| Tree pane | One row per heading, drawn from the page's own document on every change to it (`EditorHandle.outline`), so a rename or a move shows with the keystroke rather than after the round trip. A row is indented by its depth in the tree (the number of headings it is under, by the parent rule in [model.md](model.md#features)), so an H3 right under an H1 is one step in. Its glyph is the projection's phase, except that a feature holding words of the viewer's that no adopted projection shows yet (an unacked `text.insert`, `text.delete` or `block.add` with content, one applied after the projection's `frontier`, or an open composition) is `edited` at once, which is what the projection will say. A move, a split or a change of kind is layout and does not count. A suggester's words become a plan, so their rows wait for the projection. A click scrolls to the heading. |
| History | Toggles section 7's History. |
| Language | Sets `doc_language`. The page's `lang` follows it. |
| Comment | Starts a thread on the selected words. |
| Accept all (n), Reject all (n) | `plan.accept` or `plan.reject` per open plan, in one batch. Accept also sends `feature.handoff` for each feature in the plans' `hands_off`. |
| Hand off (n), ⌘S | `feature.handoff` per `edited` feature whose `editors` include the viewer, with no `covers`. |
| Build now | Asks the host to run `codoc realize`. Shown when a feature is `queued` or `planned` and the host has a terminal (`status.terminal`, false on the hub). |
| ⌘F, ⌘⌥F or ⌘H | Find; Find and Replace (`find.ts`). Matches stay inside a block; a replacement is ordinary typing. |
| `/` | The block menu (section 4). |
| Mod-B, Mod-E, Mod-K | Bold, code, link (section 4). |
| `@` | The citation picker: up to 8 bound symbols from the projection's bindings, filtered by the typed query. A pick replaces `@query` with the symbol's name under a `cite` mark. |
| Click on a citation | Opens the code; on the hub, says the code opens in the editor. |

On Windows and Linux, ⌘ is Ctrl, in the keys and in the labels that name them.

A viewer whose role is `suggest` (from `status.json`) is not offered Accept, Reject, Hand
off, Build now or Build it. Their typing becomes a plan in the drain.

## 9. Modules

```
src/wire.ts                 page <-> host messages
src/extension.ts            activation, commands, daemon reconcile
src/host/                   provider.ts (relay), workspace.ts, daemon-manager.ts, pidfile.ts,
                            serve-manager.ts, setup/ (provisioning the Python core)
src/web/hub.ts              the browser's host connection on the hub
src/web/calc/               pure, no DOM
  projection.ts             projection.json types, op bodies
  ids.ts                    block, batch and client ids
  shadow.ts                 section 3
  recorder.ts               steps -> op bodies; reconcile
  adopt.ts                  projection block -> node; the adoption plan
  claims.ts                 paints from runs, plans, claims, phases
  window.ts                 history.json; nextUndo, textAt, shapeAt, wordDiff
  markdown.ts               Markdown for paste and copy; the same cases as
                            codoc/calculus/block_md.py and inline_md.py, except that a
                            paste keeps each line of prose a paragraph
src/web/editor/             ProseMirror (TipTap schema)
  schema.ts, keymap.ts, commands.ts, paste.ts, guards.ts, outbox.ts, adoption.ts,
  decorations.ts, drag.ts, find.ts, menus.ts, comments.ts, timeline.ts, undo.ts,
  editor.ts (mountEditor), app.ts (the page)
```

## Not built

- Editing plugin kind blocks (image, url, pdf, screenshot) in place. An agent writes them
  through `codoc_write_block`.
- A context menu; Delete feature is in the `/` menu only.
- Pasting HTML lists beyond a basic `li` rule.
- A viewer-local read cursor that clears `ground` once seen.
