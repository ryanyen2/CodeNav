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
| The page | `src/web/editor/app.ts`, one bundle | Outline, bar, document, comment margin, overview ruler. Driven by the host's messages. |
| The VS Code host | `src/host/provider.ts`, a custom editor on `.codoc/tree.codoc` | Posts `projection.json` and `status.json` when they change. Appends the page's submissions to `inbox/ide.jsonl` and posts back the acks from `inbox/ide.ack.jsonl`. Answers a `history` request with `history.json`. Sets the language with `codoc lang <tag>`. Opens the code a citation names beside the tree, with the symbol's lines selected, and answers a `peek` with those lines (`host/symbol.ts`, `symbolRange`; a path outside the repository is refused). Runs `codoc realize` in a terminal. Adds `terminal: true` to the status. |
| The hub host | `src/web/hub.ts` in the browser, `codoc serve` on the server | The same messages over `POST /api/message` and the SSE stream at `/api/events`. Submissions go to `inbox/hub-<login>.jsonl`. `realize` and `open-cite` are refused; the status carries `terminal: false`, so the page sends no `peek` and shows no code preview. |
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
  in a code block Tab indents. A table (`table.ts`) is drawn as a table while the caret is
  elsewhere and shows its `| a | b |` lines when the caret enters it (a click on a cell puts
  the caret in that cell's words); lines that are not a table yet stay as lines. Changes are
  painted in the drawn cells as on the lines (each character under the paints that cover its
  offset; a removal before the first character at or after its place, in the next row's
  first cell when a whole row went), so a teammate's edit never swaps the table for its
  lines and the page below does not move. The lines are always what is edited.
- Every other projected kind except `comment` is a `kindBlock`: the kind's name, a text
  area per Text field its layout names, and every other field read-only.
- A comment block is not in the document. It is a card in the margin (section 7).
- The person sets `bold`, `code`, `link` and `cite`, and the recorder sends them. The
  projection sets `comment`; the recorder never sends it. Every mark except `bold` is
  non-inclusive, so typing at its end is outside it.
- A citation is a mark over ordinary text, so its label is editable and attributed. The
  words read as prose with a faint dotted underline, so the link shows without a hover;
  the block's source chip (section 7) names the code.
- Attribution and plan membership are not in the document. They are read from the
  projection's runs and claims and drawn as decorations.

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

**Sources** (`sources.ts`). Every block that cites code ends with a chip, a widget that is
not part of the words: a heading's sources are the symbols its feature binds (a theme's, the
symbols bound under it), a paragraph's or list item's are the symbols its `cite` marks name,
and those an open plan proposes to cite (a `marked` claim's `symbol`), so a proposal shows its
code before the verdict. The chip names the first source at the level its section does not
already say, since a theme gathers folders, a feature is about a file and a statement about a
function in it: a theme's folder (or its file, when all its code is one), a heading's file
(`ledger.py +1`), and a statement's function (`Ledger.balances`), with its file
(`cli.py › main`) only when the section's code spans several files or the function is in
another one. `+n` counts the other sources at that level.

Resting on a chip, or pressing it, opens a magnifier over the code: the whole file (a long
file is cut to 3000 lines around the symbol), coloured as code from the VS Code theme
(`highlight.ts`), scrolled to the cited lines, which stay bright while the rest is dimmed. A
chip whose code is in several files has a tab per file in the card's foot, beside the file's
path. The card has a fixed size and is placed once, under the chip or over it when the view
has no room below, so nothing under the pointer moves while code arrives or a tab is chosen.
The block's cited words are lit while it is open, a decoration and never a class on the page's
own DOM, which ProseMirror would undo. A click on a cited line opens that symbol; anywhere
else in the code, the first cited symbol (the file when nothing in it is cited). Code opens as a tab in one editor group beside the tree, the group
it opened in last (`provider.ts`, `codeGroup`). The cited words themselves open no card: they
carry a faint dotted underline, and ⌘-click opens their code. On the hub, which reads no
code, the card says the code shows in VS Code.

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

The one exception to "from the projection" is the viewer's own typing. A character the
viewer typed that no projection shows yet (a provisional ref, or an op past the
projection's `frontier` that is not in the block's runs) is drawn as `ink-unsent` from the
keystroke, which is what the next projection will say; an underline that arrived with the
projection would appear under every word half a second after it was typed. It is not drawn
for a suggester, whose words become a plan, nor in a group's own words (a heading with a
child heading and no bindings, and its body), which are structure, not a request.

One form per meaning, so colour is never the only cue:

| paint | from | drawn as |
|---|---|---|
| `ink-unsent`, `ink-sent` | `human` claims by the viewer (`ink`). | Underline in blue: 2px unsent, 1px and lighter once handed off. |
| `peer-unsent`, `peer-sent` | `human` claims by anyone else: a teammate's words their own ⌘S sends. | The same underlines in orange. |
| `cut-you`, `cut-peer` | `human` claims with no width (`removals`): words a person removed, at their place. A removed block's claim (path `""`) is not drawn. | A small wedge over the gap, with no width in the line, blue or orange. The words are in it: the hover card shows them struck, and ⋯ › Show removed words sets them in place. |
| `plan-open` | `open` claims: an open plan's words. An accepted plan's words are ordinary text. | A violet wash. The plan under review (section 8) a little stronger. |
| `plan-cut` | `removed` plan claims: the characters accepting the plan kills. | Muted, struck violet. |
| `plan-mark`, `plan-unmark` | `marked`, `unmarked` claims, except on words the same plan wrote. | A dotted violet underline. |
| `code-added`, `code-removed` | `code` claims (`ground`), where no ink overlaps. | A green wash; a red wedge where the code dropped words. |
| `author-you`, `author-peer`, `author-agent` | In History mode, each field's runs, adjacent runs by one actor merged. The loop's runs, most of a tree, are left plain. | A 1px underline, blue or orange; a dotted violet one for an agent. |
| Heading clock | `phases`: `queued`, `planned` or `realizing`, a build about to rewrite the feature. | The outline's clock, muted, in the gutter beside the heading. Every other phase shows in the words, the outline and the ruler. |

Who did what is a hover card, not a label on the page: each paint carries its words
(`you · not handed off yet`, `maya removed this · handed off`, `Claude proposes this ·
<note>`) as `data-tip` and `aria-description`. The card opens after the pointer rests
250 ms, or the caret rests 400 ms inside a change that is not the viewer's own, never
within 800 ms of a key that writes or removes. Actors are named by `who`: `you` for the
viewer, a login or the part of an email before the `@`, `Claude` for
`agent:claude-code`, `codoc` for the loop.

Nothing loops or pulses. Menus, the selection bubble and the cards fade in over 120 ms;
an underline's colour eases over 400 ms when a hand-off turns it from unsent to sent.
Text never moves because of someone else's edit: an adopted block replaces its node in
place and the page's scroll anchoring keeps the words in view where they were; a removal
takes no width.

**The overview ruler** (`ruler.ts`). A strip on the page's right edge with a tick at each
block that holds something: the viewer's words, a teammate's, a plan, the code's change,
an open comment. A click scrolls to the block. It is laid out after an adoption, on
resize, and 400 ms after the last change to the page.

**Comments** (`comments.ts`). Threads are grouped by `thread`, and a thread is open or
resolved as its first message says, as the directive reads it
([kinds.md](kinds.md#6-comments)). An open thread is drawn beside the line its words are
on, as who wrote each message and what they said, with no box: the first message at rest,
every message, the reply field and the actions when it is hovered, focused or opened by
clicking its words. A page with no room beside the text shows one thread at a time, under
its words, when they are clicked. New thread: select words, then Comment in the bubble over
them (⌥⌘M), write, Enter. "Also update the prose" sets `scope: both`. A thread offers
Reply; Resolve, to a viewer who decides or wrote the first message; and, to a viewer who
decides, Hand off, which hands off the anchor's feature and, where the host has a
terminal, asks it to run `codoc realize`. The open thread reaches the agent through the
comment kind, so the hand-off carries no `asked`; no hand-off from the page does.

**History** (`timeline.ts`). The History toggle turns on author paints and opens a band
under the bar, outside the page's scroll, over the window in `history.json`. A position
shows every block as it read after that op (`textAt`), in the order, kinds and levels it had
then (`shapeAt`), with that op's change marked by a word diff, on the page tinted as a field
is, since it is read-only. The band's caption says who did what where (`Maya wrote in
Ledger model`) and when, and how many changes ago. Below it the track runs from the oldest
change's time to a Now button: each run of one writer's changes less than two minutes apart
is a segment, the changes past the handle (the ones the page is not showing) are darker, and
a new day is a taller tick named by its weekday. The handle is a rigid bar that stops on
each change. Every part of the band has a fixed width, so nothing in it moves while the
handle is dragged (a caption that grew used to squeeze the track under the pointer). While
dragging, the first block in view keeps its place; on letting go, or a key, the change is
brought a third of the way down the page when it is out of view. ← and → step a change,
⇧← and ⇧→ a run, Escape or End go to now. The handle holds an op id: at now it stays at now
as the window grows; on a past op it finds that op again, and returns to now when the op
has left the window. It never writes to the live editor.

**Type, colour and space** (`app.css`, its `:root`). Everything but code is set in
Atkinson Hyperlegible, which the extension carries (`src/web/editor/fonts/`, built to
`dist/webview/fonts/`, so the webview and the hub load the same files). It has two weights,
400 and 700, and nothing asks for another. Prose is 18px with a 1.6 line (L = 28.8px), in a
column 30 prose ems wide, about 70 characters of this face. Headings are 700: 1.75em
(tracked -0.02em), 1.375em (-0.015em), 1.125em, then 1em; above each, 2L, 1.5L or 1L by
rank, and below it a fraction of L. A paragraph has 0.6L after it, a list item 0.25L, and a
list level indents 1.25em. Code is the editor's own monospace face at 0.84em, with no box.
The page's root font is the UI's 13px, so no size on the page is in `rem`. The colours are
Substack's, light or dark as the VS Code theme is (on the hub, as the system is), never the
theme's own: a white page (#ffffff, or #161718), the outline on the same ground,
text #363737 (or #eeeeee), and secondary text #6b6b6b (or #8e8f8f), darker than
Substack's #777 so a 13px label keeps 4.5:1 on every fill; a control's own mark (a fold
arrow, a rung, a drag handle) keeps 3:1. A high-contrast theme keeps its own colours
and borders. The bar is 44px, the outline 248px, a comment or plan card 240px wide and 48px
right of the column. A control is plain at rest, 4px round: a hairline frames it under the
pointer, and it is filled when pressed or on. Icons are Lucide's (`icons.ts`, ISC), line
drawings in their text's colour, 1.5px at every size; the bar's are icon-only with a
tooltip, except the two that count: proposals (the violet pull request and how many wait)
and Hand off (a send arrow, the label, the blue dot of your words and how many features
hold them); these two are in the text colour at rest, the rest muted. Fields are a faint fill that takes
a hairline ring when focused. In the palette only the selected row is filled, and the
pointer moves it. A high-contrast theme has no fills, so hover, press and the selected row
are outlined instead. A hover card does not repeat the card of the plan under review.

Two places differ from the design review's first spec, and the designer, shown both, kept them. Proposals are violet, not grey
ghost text, because grey is already the colour of secondary text, bullets and labels,
and a proposal must not read as one of them; the wash, not the hue, is what tells it apart
from a person's underlined words. Headings and the UI share the prose face: the page reads as one document, as a reading
app sets it, and weight and size keep a fourth-level heading apart from a paragraph. The green of the code's words and the amber of a
comment stay about 7.5 ΔE apart under a deuteranopia simulation, as far as for other readers.

## 8. The bar, the outline and keys

The bar holds only what can be done now, in a fixed order, so nothing slides as state
changes.

| control | does |
|---|---|
| Outline (⌘\\) | Shows or hides the outline. Until the person does, it follows the editor's width: shown from 880px, hidden below; below that it opens over the page. While it is hidden, the ladder on the left edge marks each top heading (and each second-level one when there are 40 or fewer) at its height in the document; pointing names it, a click goes there. |
| The trail | The headings over the top of the view, followed as the reader scrolls. A click on it is go to a feature: the outline's filter when it has one, else the palette. |
| Status | Empty, a notice for six seconds, or `Building` (with `n of m` when the agent reports it) while the realizing lease is held. |
| Proposals (n) | The plans offered for a verdict, beside the outline's pull-request mark; a click (or ⌥] and ⌥[) puts the next one under review. |
| Hand off · n, ⌘S | `feature.handoff` per `edited` feature whose `editors` include the viewer, with no `covers`. |
| Build now | Asks the host to run `codoc realize`. Shown when a feature is `queued` or `planned` and the host has a terminal (`status.terminal`, false on the hub). |
| History | Toggles section 7's History. |
| ⋯ | Accept all (n), Reject all (n): `plan.accept` or `plan.reject` per open plan, in one batch, Accept also sending `feature.handoff` for each feature in the plans' `hands_off`. Show removed words. Find. Language, which sets `doc_language`; the page's `lang` follows it. |

**Reviewing a plan.** Putting the caret in a plan's words, or the proposals control, puts that plan under
review: its words read stronger, and a card beside them names who proposed it and their
note, steps to the previous and next plan in page order, and offers Accept (Accept and hand
off when the plan lists features in `hands_off`) and Reject for that plan alone. When there
is no room beside the text, the card (like a comment thread) opens over the page under the
words, or above them when it would open below the bottom of the view (`popAbove`); it
keeps that side while it is open, so a scroll, a keystroke or a teammate's edit never flips
it. A comment's card answers to all of its words, however many spans a mark cuts them into. A verdict moves the review to the next plan
only when that plan is in view, and never scrolls; Escape ends the review, from the
document too (ProseMirror marks every Escape handled, so the editor tells the page through
`onEscape` when none of its menus took it).

**The outline.** One row per heading, drawn from the page's own document on every change
to it (`EditorHandle.outline`), so a rename or a move shows with the keystroke rather than
after the round trip. A row is indented by its depth in the tree (the number of headings it
is under, by the parent rule in [model.md](model.md#features)), so an H3 right under an H1
is one step in, at most three. The outline is a table of contents on the page's own ground:
plain rows beside a hairline rail, the reader's row in the text colour with the rail's one
mark beside it, which moves (120ms) as the reader does. While neither the pointer nor the
focus is on the outline, rows outside the reader's branch (the row, what it is under, its
own rows) recede to 60%, below the 4.5:1 of a label at rest, as a background does; under
the pointer, or with focus, the whole outline comes back. A row ends with one
mark, the most pressing, its shape saying what and its colour whose: a dot for words not
handed off (blue the viewer's, orange a teammate's, whose on hover), Lucide's pull request
in violet for a plan waiting, a clock while the agent has the feature (handed off, planned,
being built). The code changing under the words has no mark here; its green is on the
page. A folded group carries the most pressing mark among its rows, its hover text
starting `Inside:`. Beside a heading the agent has, the same clock sits in the gutter. Its
phase is the projection's,
except that a feature holding words of the viewer's that no adopted projection shows yet
(an unacked `text.insert`, `text.delete` or `block.add` with content, one applied after the
projection's `frontier`, or an open composition) is `edited` at once, which is what the
projection will say. A move, a split or a change of kind is layout and does not count. A
suggester's words become a plan, so their rows wait for the projection. A click brings the
heading to the top of the view. Groups fold; a folded group shows its chevron, an open one
only under the pointer; Alt-click folds every group at that depth. An outline of more than
40 headings opens folded to its top level, and a folded group opens by itself around the
reading position, closing again when the reader moves on, unless the person closed it;
pending work does not open it, since thirty proposals would open everything, and the
group's mark shows it instead. Such an outline has a filter, a search icon on a hairline
(`/` focuses it): it keeps the matching rows and the headings they are under.

| key | does |
|---|---|
| ⌘⇧O (on the hub also ⌘K with nothing selected) | Go to a feature or run a command (`palette.ts`): one field over every action the bar and ⋯ hold and every feature by title; type to narrow, Enter to run. |
| ⌘F, ⌘⌥F or ⌘H | Find; Find and Replace (`find.ts`). Matches stay inside a block; a replacement is ordinary typing. |
| `/` | In the document, the block menu (section 4); anywhere else, the outline's filter when it has one. |
| Mod-B, Mod-E, Mod-K | Bold, code, link (section 4). |
| `@` | The citation picker: up to 8 bound symbols from the projection's bindings, filtered by the typed query. A pick replaces `@query` with the symbol's name under a `cite` and a `code` mark. |
| ⌘-click on a citation | Opens the code as a tab in the code group beside the tree (the symbol is read off the words' element, so the click never selects the block); on the hub, says the code opens in VS Code. A plain click puts the caret in the words. |

On Windows and Linux, ⌘ is Ctrl, in the keys and in the labels that name them.

VS Code acts on every key pressed in a webview as well as passing it to the page, so a key
the page takes that VS Code also binds would do both (⌘\\ would split the editor, ⌘K start a
chord, ⌘B hide the side bar). The extension binds those keys itself while the tree is the
active editor: ⌘F and ⌘⌥F send `find`, ⌘\\ sends `outline`, ⌘⇧O sends `go-to`, and ⌘K and
⌘B run `codoc.pageKey`, which does nothing, so only the page acts on them. On the hub the
page takes these keys directly.

A viewer whose role is `suggest` (from `status.json`) is not offered Accept, Reject, Hand
off or Build now. Their typing becomes a plan in the drain.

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
  decorations.ts, drag.ts, find.ts, menus.ts, sources.ts, comments.ts, timeline.ts, undo.ts,
  ruler.ts (the ruler and the ladder), table.ts, palette.ts, editor.ts (mountEditor), app.ts (the page)
```

## Not built

- Editing plugin kind blocks (image, url, pdf, screenshot) in place. An agent writes them
  through `codoc_write_block`.
- A context menu; Delete feature is in the `/` menu only.
- Pasting HTML lists beyond a basic `li` rule.
- A viewer-local read cursor that clears `ground` once seen.
