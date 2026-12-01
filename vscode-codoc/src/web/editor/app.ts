/**
 * app.ts: the editor page: an outline, a bar, the document, a margin of
 * comment threads and an overview ruler on the page's right edge.
 *
 * This is the entry of the page bundle, and it runs as soon as it loads. It
 * builds the shell, tells the host it is ready, and from then on is driven by
 * the host's messages (wire.ts). The first projection mounts the editor. Each
 * later one is adopted by the editor and redraws the outline, the bar, the
 * margin and the ruler. The outline is also redrawn from the editor's own
 * document on every change to it, so a rename or a move shows with the
 * keystroke; the projection gives each row its phase.
 *
 * The bar holds only what can be done now: step through the proposals and
 * decide each, hand off your edits, build, History, and a menu for the rest
 * (the language, deciding every proposal at once). Where you are in a long
 * document is the outline's highlighted row and the bar's trail.
 *
 * The page is the same in a VS Code webview and in a browser tab on the hub.
 * `acquireVsCodeApi` is VS Code's in the first and web/hub.ts's in the second.
 */
import './app.css';

import type { HostToPage, PageToHost, Peek } from '../../wire';
import { PHASE_LABEL, theirEdits, who } from '../calc/claims';
import { attr, newBatch, newBid, newCid } from '../calc/ids';
import type { OpBody, Phase, Projection, Submission } from '../calc/projection';
import { Margin, popAbove, popTop, threadsOf, type Thread } from './comments';
import { mountEditor, type EditorHandle, type OutlineRow } from './editor';
import { icon, type IconName } from './icons';
import { Palette, type Entry } from './palette';
import { Ladder, Ruler, ticksOf } from './ruler';
import { Timeline } from './timeline';
import { Undo } from './undo';

declare function acquireVsCodeApi(): { postMessage(m: unknown): void; getState?(): unknown; setState?(s: unknown): void };

const api = typeof acquireVsCodeApi === 'function' ? acquireVsCodeApi() : { postMessage: () => undefined };

const send = (m: PageToHost) => api.postMessage(m);

const root = document.getElementById('app')!;
let editor: EditorHandle | null = null;
let margin: Margin | null = null;
let timeline: Timeline | null = null;
/** Who the daemon says this viewer is (`status.actor`); only their words are inked as theirs. */
let actor = '';
const undo = new Undo(api);
let projection: Projection | null = null;
let status: Record<string, unknown> = {};
let history = false;
let selected: string | null = null;
let here: string | null = null;
let language = 'en';
let notice = '';
let noticeTimer: number | undefined;
/** The plan the review is on, by id. */
let current: string | null = null;
/** The side of its words the plan card opened on, kept while that plan is under review. */
let planAbove: boolean | null = null;
/** Groups folded in the outline, and the ones the person closed by hand,
 *  which stay closed even where something waits inside. */
const folded = new Set<string>();
const closedByHand = new Set<string>();
let foldedOnce = false;
/** A tree longer than this opens with only its top level showing. */
const LONG_TREE = 40;
let filter = '';
const MAC = navigator.platform.toUpperCase().includes('MAC');
/** A shortcut as this platform writes it: ⌘S on a Mac, Ctrl+S elsewhere. */
const shortcut = (key: string): string => (MAC ? `⌘${key}` : `Ctrl+${key}`);

const LANGUAGES: Array<[string, string]> = [['en', 'English'], ['zh-Hans', '中文（简体）'], ['zh-Hant', '中文（繁體）'], ['ja', '日本語'], ['ko', '한국어'],
    ['es', 'Español'], ['fr', 'Français'], ['de', 'Deutsch'], ['pt', 'Português']];

const el = <K extends keyof HTMLElementTagNameMap>(tag: K, cls = '', text = ''): HTMLElementTagNameMap[K] => {
    const e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text) e.textContent = text;
    return e;
};

const button = (label: string, title: string, run: () => void, cls = ''): HTMLButtonElement => {
    const b = el('button', `codoc-btn ${cls}`.trim(), label);
    if (title) b.title = title;
    b.addEventListener('click', run);
    return b;
};

/** A quiet control: an icon, a label, or both. Icon-only ones say what they
 *  do in their tooltip and to a screen reader. */
const tool = (name: IconName, label: string, title: string, run: () => void, cls = ''): HTMLButtonElement => {
    const b = button('', title, run, cls);
    b.innerHTML = icon(name);
    if (label) b.append(label);
    else { b.classList.add('codoc-icon'); b.setAttribute('aria-label', title); }
    return b;
};

// ── shell ────────────────────────────────────────────────────────────────────
const shell = el('div', 'codoc-shell');
const tree = el('nav', 'codoc-tree');
const filterBox = el('input', 'codoc-filter');
filterBox.placeholder = 'Filter';
filterBox.setAttribute('aria-label', 'Filter features (/)');
const filterField = el('label', 'codoc-filter-field');
filterField.innerHTML = icon('search', 14);
filterField.append(filterBox);
const rowsBox = el('div', 'codoc-rows');
/** Where the reader is, on the outline's rail: one mark that moves. */
const railMark = el('span', 'codoc-rail-mark');
rowsBox.append(railMark);
tree.append(filterField, rowsBox);
const main = el('div', 'codoc-main');
const toolbar = el('div', 'codoc-toolbar');
const page = el('div', 'codoc-page');
const statusBar = el('span', 'codoc-status');
statusBar.setAttribute('role', 'status');
main.append(toolbar, page);
shell.append(tree, main);
root.append(shell);
// The outline shows in a wide editor and hides in a narrow one, following
// the editor group as it is resized, until the person shows or hides it.
let outlineByHand = false;
/** Shown by "go to a feature" only: it goes again once a feature is picked. */
let outlineForGoTo = false;
const fitOutline = () => { if (!outlineByHand) shell.classList.toggle('is-bare', window.innerWidth < 880); };
fitOutline();
window.addEventListener('resize', fitOutline);
/** Put the outline back as it was before "go to a feature" opened it. */
function endGoTo(): void {
    if (!outlineForGoTo) return;
    outlineForGoTo = false;
    if (outlineByHand) shell.classList.add('is-bare'); else fitOutline();
    ruler.later(250);
    ladder.later(250);
}
/** Show or hide the outline by hand; from then on the width does not decide. */
function toggleOutline(show?: boolean): void {
    outlineByHand = true;
    outlineForGoTo = false;
    shell.classList.toggle('is-bare', show === undefined ? undefined : !show);
    ruler.later(250);
    ladder.later(250);
}
const ruler = new Ruler(main, page, bid => titleOf(bid));
const ladder = new Ladder(main, page, fid => reveal(fid));
const parentOf = (fid: string) => lastOutline.find(f => f.fid === fid)?.parent ?? null;
const palette = new Palette(main);
palette.after = () => editor?.view.dom.focus({ preventScroll: true });

// The drag handles show only while the pointer moves, never while typing.
document.addEventListener('mousemove', () => page.classList.add('is-pointing'), { passive: true });
document.addEventListener('keydown', () => page.classList.remove('is-pointing'), true);

/** Each row as last drawn, keyed by what it shows. */
const rows = new Map<string, { key: string; row: HTMLElement }>();
let lastOutline: OutlineRow[] = [];

/** The outline: one row per heading on the page, in the page's order, indented
 *  by its depth in the tree. A feature with words of the viewer's the
 *  projection does not show yet is `edited` now, which is what the projection
 *  will say; a suggester's words become a plan, so theirs wait for it. Its
 *  state is a dot at the row's end, and only when it is not in step. */
function renderTree(): void {
    if (!editor || !projection) return;
    const proj = projection;
    const feats = editor.outline();
    lastOutline = feats;
    ladder.set(feats);
    const parents = new Set(feats.map(f => f.parent).filter((p): p is string => !!p));
    const byId = new Map(feats.map(f => [f.fid, f]));
    const q = filter.trim().toLowerCase();
    // With a filter: the matches and the headings they are under.
    const shown = new Set<string>();
    if (q) {
        for (const f of feats) {
            if (!f.title.toLowerCase().includes(q)) continue;
            for (let p: OutlineRow | undefined = f; p && !shown.has(p.fid); p = p.parent ? byId.get(p.parent) : undefined) shown.add(p.fid);
        }
    }
    if (!foldedOnce) {
        foldedOnce = true;
        if (feats.length > LONG_TREE) for (const g of parents) folded.add(g);
    }
    // A folded group opens by itself around where the reader is, and closes
    // again when the reader moves on. Pending work does not open it (thirty
    // proposals would open everything): its mark shows on the group instead.
    const wanted = new Set<string>();
    const hereRow = here ? byId.get(here) : undefined;
    for (let p = hereRow?.parent ?? null; p; p = byId.get(p)?.parent ?? null) wanted.add(p);
    // The reader's branch: where they are, what it sits under, what sits under it.
    const branch = new Set<string>([...wanted, ...(here ? [here] : []), ...feats.filter(f => here && f.parent === here).map(f => f.fid)]);
    // One mark per row, the most pressing: a proposal, your edits, a teammate's, the agent's.
    const markOf = new Map<string, Mark>();
    for (const f of feats) {
        const now = f.writing && decides();
        const phase: Phase = now ? 'edited' : proj.phases[f.fid] ?? 'synced';
        const theirs = now ? '' : theirEdits(proj, f.fid, actor);
        markOf.set(f.fid, { phase, theirs, rank: phase === 'proposed' ? 4 : phase === 'edited' && !theirs ? 3 : theirs ? 2 : AGENT.has(phase) ? 1 : 0 });
    }
    const closed = (g: string) => !q && folded.has(g) && (!wanted.has(g) || closedByHand.has(g));
    const away = (f: OutlineRow): boolean => {
        if (q) return !shown.has(f.fid);
        for (let p = f.parent; p; p = byId.get(p)?.parent ?? null) if (closed(p)) return true;
        return false;
    };
    const want = new Set(feats.map(f => f.fid));
    for (const [fid, r] of rows) if (!want.has(fid)) { r.row.remove(); rows.delete(fid); }
    let at: Element | null = rowsBox.firstElementChild;
    for (const f of feats) {
        const group = parents.has(f.fid);
        // A folded group carries the most pressing mark inside it.
        let m = markOf.get(f.fid)!;
        if (group && closed(f.fid)) for (const d of feats) if (d.fid !== f.fid && under(d, f.fid, byId) && markOf.get(d.fid)!.rank > m.rank) m = markOf.get(d.fid)!;
        const { phase, theirs } = m;
        const key = `${f.depth}|${phase}|${f.title}|${selected === f.fid}|${here === f.fid}|${theirs}|${group}|${closed(f.fid)}|${away(f)}|${branch.has(f.fid)}`;
        let hit = rows.get(f.fid);
        if (!hit || hit.key !== key) {
            const row = el('div', `codoc-row${group ? ' is-group' : ''}${selected === f.fid ? ' is-selected' : ''}${here === f.fid ? ' is-here' : ''}${away(f) ? ' is-folded-away' : ''}${branch.has(f.fid) ? ' is-branch' : ''}`);
            row.dataset.fid = f.fid;
            row.style.setProperty('--codoc-depth', String(Math.min(f.depth, 3)));
            const fold = el('button', `codoc-fold${group ? '' : ' is-leaf'}${closed(f.fid) ? '' : ' is-open'}`);
            fold.innerHTML = icon('chevron-right', 12);
            fold.tabIndex = -1;
            fold.setAttribute('aria-label', closed(f.fid) ? 'Expand' : 'Collapse');
            const fid = f.fid;
            fold.addEventListener('click', ev => { ev.stopPropagation(); toggleFold(fid, ev.altKey); });
            // The mark's shape says the state, its colour whose: a dot for words
            // not handed off (blue yours, orange a teammate's), a pull request
            // for a proposal, a clock while the agent has it.
            const dot = el('span', `codoc-dot codoc-dot-${phase}${theirs ? ' is-theirs' : ''}`);
            dot.title = (m !== markOf.get(f.fid) ? 'Inside: ' : '') + (theirs || PHASE_LABEL[phase]);
            dot.setAttribute('role', 'img');
            dot.setAttribute('aria-label', dot.title);
            if (phase === 'proposed') dot.innerHTML = icon('git-pull-request', 12);
            else if (AGENT.has(phase) && !theirs) dot.innerHTML = icon('clock', 12);
            const title = el('span', 'codoc-row-title', f.title);
            title.title = f.title;
            row.append(fold, title, dot);
            row.addEventListener('click', () => reveal(fid));
            // Step the cursor off the row before removing it. `at` walks the
            // live children and usually points at the row being replaced;
            // `insertBefore` throws on a reference node that has been removed.
            if (at === hit?.row) at = at.nextElementSibling;
            hit?.row.remove();
            hit = { key, row };
            rows.set(f.fid, hit);
        }
        if (hit.row !== at) rowsBox.insertBefore(hit.row, at);
        else at = at.nextElementSibling;
    }
    filterField.hidden = feats.length <= LONG_TREE && !filter;
    tree.classList.toggle('has-here', !!here);
    placeRail();
}

/** States the agent holds a feature in: handed off, planned, being built. */
const AGENT = new Set<Phase>(['queued', 'planned', 'realizing']);
interface Mark { phase: Phase; theirs: string; rank: number }
const under = (f: OutlineRow, g: string, byId: Map<string, OutlineRow>): boolean => {
    for (let p = f.parent; p; p = byId.get(p)?.parent ?? null) if (p === g) return true;
    return false;
};

/** The rail's mark beside the reader's row, or beside the folded group it sits in. */
function placeRail(): void {
    let fid = here;
    while (fid && (!rows.get(fid) || rows.get(fid)!.row.classList.contains('is-folded-away'))) fid = parentOf(fid);
    const row = fid ? rows.get(fid)?.row : null;
    railMark.hidden = !row;
    if (!row) return;
    railMark.style.transform = `translateY(${row.offsetTop + 5}px)`;
    railMark.style.height = `${Math.max(0, row.offsetHeight - 10)}px`;
}

/** Fold or unfold a group; with Alt, every group at its depth. */
function toggleFold(fid: string, all: boolean): void {
    const open = rows.get(fid)?.row.querySelector('.codoc-fold')?.classList.contains('is-open') ?? !folded.has(fid);
    const depth = lastOutline.find(f => f.fid === fid)?.depth;
    const targets = all ? lastOutline.filter(f => f.depth === depth && lastOutline.some(c => c.parent === f.fid)).map(f => f.fid) : [fid];
    for (const t of targets) {
        if (open) { folded.add(t); closedByHand.add(t); } else { folded.delete(t); closedByHand.delete(t); }
    }
    renderTree();
}

filterBox.addEventListener('input', () => { filter = filterBox.value; renderTree(); });
filterBox.addEventListener('keydown', ev => {
    if (ev.key === 'Escape') {
        filterBox.value = ''; filter = ''; renderTree(); editor?.view.focus();
        endGoTo();
    }
    else if (ev.key === 'Enter') {
        const q = filter.trim().toLowerCase();
        const hit = lastOutline.find(f => f.title.toLowerCase().includes(q));
        if (hit) reveal(hit.fid);
    }
});

/** The heading text of a block's feature, for the ruler's titles. */
function titleOf(bid: string): string {
    const fid = featureOfBlock(bid) ?? bid;
    return lastOutline.find(f => f.fid === fid)?.title ?? '';
}

/** The plans in the order their words first appear on the page. */
function plansInOrder(proj: Projection): string[] {
    const open = new Set(proj.plans.filter(p => p.status === 'open').map(p => p.id));
    const order = new Map(proj.blocks.map((b, i) => [b.id, i]));
    const first = new Map<string, number>();
    for (const cs of Object.values(proj.claims)) {
        for (const c of cs) {
            if (c.channel !== 'plan' || !c.plan || !open.has(c.plan)) continue;
            const i = order.get(c.bid) ?? Infinity;
            if (i < (first.get(c.plan) ?? Infinity)) first.set(c.plan, i);
        }
    }
    return [...open].sort((a, b) => (first.get(a) ?? Infinity) - (first.get(b) ?? Infinity));
}

/** The plan under review: its words read a little stronger, and a card under
 *  them says who proposed it and why, with the verdicts. One plan at a time. */
const currentStyle = el('style');
document.head.append(currentStyle);
const planCard = el('div', 'codoc-pop codoc-plan-card');
planCard.hidden = true;
planCard.addEventListener('mousedown', ev => ev.preventDefault());
page.append(planCard);

/** The plan `d` steps after the one under review, in page order. */
function next(open: string[], d: number): string | null {
    if (!open.length) return null;
    const i = current ? open.indexOf(current) : -1;
    return open[(i < 0 ? (d > 0 ? 0 : open.length - 1) : i + d + open.length) % open.length];
}

/** A plan's painted words that are drawn: a table has them twice, in its
 *  cells and in its lines, and one of the two is always hidden. */
function shownPlanWords(pid: string): HTMLElement[] {
    const all = Array.from(editor?.view.dom.querySelectorAll(`[data-plan=${attr(pid)}]`) ?? []) as HTMLElement[];
    return all.filter(e => e.checkVisibility?.() !== false);
}

function review(pid: string | null, scroll = false): void {
    if (pid !== current) planAbove = null;
    current = pid;
    currentStyle.textContent = pid ? `.codoc-paint[data-plan=${attr(pid)}] { background-color: color-mix(in srgb, var(--plan) 22%, transparent); }` : '';
    if (scroll && pid) {
        const words = shownPlanWords(pid)[0];
        if (words) {
            const far = Math.abs(words.getBoundingClientRect().top - page.getBoundingClientRect().top - page.clientHeight / 2) > page.clientHeight * 1.5;
            words.scrollIntoView({ block: 'center', behavior: far || reduced() ? 'auto' : 'smooth' });
        }
    }
    drawPlanCard();
}

const reduced = () => window.matchMedia?.('(prefers-reduced-motion: reduce)').matches ?? false;

function drawPlanCard(): void {
    const proj = projection;
    const plan = proj?.plans.find(p => p.id === current);
    if (!proj || !plan || history) { planCard.hidden = true; return; }
    const open = plansInOrder(proj);
    const i = open.indexOf(plan.id);
    const head = el('div', 'codoc-plan-head');
    head.append(el('b', '', who(plan.actor, actor)), el('span', 'codoc-soft', plan.actor.startsWith('human:') ? ' suggests' : ' proposes'),
                el('span', 'codoc-spacer'));
    if (open.length > 1) head.append(button('‹', 'Previous proposal (⌥[)', () => review(next(open, -1), true)), el('span', 'codoc-count', `${i + 1} of ${open.length}`),
                                     button('›', 'Next proposal (⌥])', () => review(next(open, 1), true)));
    const parts: HTMLElement[] = [head];
    if (plan.note) {
        // A note is Markdown; its `code` is set as code and the backticks dropped.
        const note = el('div', 'codoc-plan-note');
        plan.note.split('`').forEach((t, k) => note.append(k % 2 ? el('span', 'codoc-note-code', t) : t));
        parts.push(note);
    }
    if (decides()) {
        const acts = el('div', 'codoc-plan-acts');
        const builds = !!plan.hands_off?.length;
        acts.append(button(builds ? 'Accept and hand off' : 'Accept', builds ? 'Take these words and ask the agent to build them' : 'Take these words',
                           () => decide(plan.id, true, open), 'codoc-btn-plan'),
                    button('Reject', 'Put the words back as they were', () => decide(plan.id, false, open)));
        parts.push(acts);
    }
    planCard.replaceChildren(...parts);
    planCard.hidden = false;
    placePlanCard();
}

/** Beside the plan's first words when the page has room for it, as a comment
 *  thread sits; otherwise under its last words, over the page. */
window.addEventListener('resize', () => placePlanCard());
function placePlanCard(): void {
    if (planCard.hidden || !current || !editor) return;
    // A plan that only sets a field, a kind or a level paints no words: it is
    // placed by the block it names, else at the top of the view.
    const words = shownPlanWords(current);
    const target = projection?.plans.find(p => p.id === current)?.target;
    const named = target ? editor.view.dom.querySelector(`[data-bid=${attr(target)}]`) as HTMLElement | null : null;
    const box = page.getBoundingClientRect(), col = editor.view.dom.getBoundingClientRect();
    const ox = box.left - page.scrollLeft, oy = box.top - page.scrollTop;
    const first = (words[0] ?? named)?.getBoundingClientRect();
    const last = words.length ? (words[words.length - 1].closest('[data-bid]') as HTMLElement | null ?? words[words.length - 1]) : named;
    const side = box.right - col.right >= 240 + 48 + 16;
    planCard.classList.toggle('is-side', side);
    if (side) {
        planAbove = null;
        // Beside the words, below any thread already hung there.
        let y = first ? first.top - oy - 4 : page.scrollTop + 16;
        const h = planCard.offsetHeight;
        for (const c of Array.from(page.querySelectorAll('.codoc-card:not([hidden])')) as HTMLElement[]) {
            const top = c.offsetTop, bottom = top + c.offsetHeight;
            if (top < y + h && y < bottom) y = bottom + 12;
        }
        planCard.style.left = `${col.right - ox + 48}px`;
        planCard.style.top = `${y}px`;
        return;
    }
    const r = last?.getBoundingClientRect();
    planCard.style.left = `${col.left - ox}px`;
    if (!r) { planCard.style.top = `${page.scrollTop + 16}px`; return; }
    const t = (first ?? r).top - oy, b = r.bottom - oy, h = planCard.offsetHeight;
    planAbove ??= popAbove(t, b, h, { top: box.top - oy, bottom: box.bottom - oy });
    planCard.style.top = `${popTop(t, b, h, planAbove)}px`;
}

let menu: HTMLElement | null = null;
function closeMenu(): void { menu?.remove(); menu = null; }
document.addEventListener('mousedown', ev => { if (menu && !menu.contains(ev.target as Node) && !(ev.target as HTMLElement).closest?.('.codoc-more')) closeMenu(); });

function renderToolbar(proj: Projection): void {
    const open = plansInOrder(proj);
    if (current && !open.includes(current)) review(null);
    const edited = mine(proj).length;
    const queued = Object.values(proj.phases).filter(p => p === 'queued' || p === 'planned').length;
    const parts: HTMLElement[] = [];
    parts.push(tool('panel-left', '', 'Show or hide the outline', () => toggleOutline()), crumb(), el('span', 'codoc-spacer'), statusBar);
    if (open.length) {
        // The outline's proposal mark and a count: how many wait, and a click opens the next.
        const plans = tool('git-pull-request', String(open.length), `${open.length === 1 ? 'A proposal waits' : `${open.length} proposals wait`} · open the next (⌥])`,
                           () => review(next(open, 1), true), 'codoc-btn-plan');
        plans.setAttribute('aria-label', `${open.length} proposal${open.length === 1 ? '' : 's'}; show the next`);
        parts.push(plans);
    }
    if (edited && decides()) {
        // The one action on your own words: their blue dot and how many features hold them.
        const h = tool('send', 'Hand off', `Send your edits to the agent (${shortcut('S')})`, handoffAll, 'codoc-btn-human');
        h.append(el('span', 'codoc-mine-dot'), el('span', 'codoc-count', String(edited)));
        h.setAttribute('aria-label', `Hand off ${edited} feature${edited === 1 ? '' : 's'}`);
        parts.push(h);
    }
    if (queued && decides() && terminal()) parts.push(tool('hammer', '', 'Build now', () => send({ kind: 'realize' })));
    const hist = tool('history', '', 'History: who wrote which words, and when', toggleHistory, history ? 'is-on' : '');
    hist.setAttribute('aria-pressed', String(history));
    parts.push(hist);
    const more = tool('ellipsis', '', 'More', () => { if (menu) closeMenu(); else openMenu(more); }, 'codoc-more');
    parts.push(more);
    toolbar.replaceChildren(...parts);
    // Deciding every proposal at once lives in the menu; it is built with the
    // bar so its buttons exist whether or not the menu is open.
    allButtons = open.length && decides() ? [
        button(`Accept all (${open.length})`, '', () => { closeMenu(); verdicts(open, true); }, 'codoc-menu-item'),
        button(`Reject all (${open.length})`, '', () => { closeMenu(); verdicts(open, false); }, 'codoc-menu-item'),
    ] : [];
    hiddenAll.replaceChildren(...allButtons);
}
let allButtons: HTMLButtonElement[] = [];
const hiddenAll = el('div');
hiddenAll.hidden = true;
document.body.append(hiddenAll);
/** Removed words are marks with no width; this shows them in place, struck. */
let showRemoved = false;

function openMenu(anchor: HTMLElement): void {
    closeMenu();
    const m = el('div', 'codoc-menu');
    m.append(...allButtons);
    m.append(button(showRemoved ? 'Hide removed words' : 'Show removed words', '', () => {
        showRemoved = !showRemoved;
        page.classList.toggle('is-showing-removed', showRemoved);
        closeMenu();
    }, 'codoc-menu-item'));
    m.append(button('Find', MAC ? '⌘F' : 'Ctrl+F', () => { closeMenu(); editor?.find(false); }, 'codoc-menu-item'));
    const lang = el('label', 'codoc-menu-item');
    lang.append(el('span', '', 'Language'));
    const pick = el('select', 'codoc-lang');
    for (const [tag, name] of LANGUAGES.some(([t]) => t === language) ? LANGUAGES : [...LANGUAGES, [language, language] as [string, string]]) {
        const o = el('option', '', name); o.value = tag; o.selected = tag === language; pick.append(o);
    }
    pick.addEventListener('change', () => { send({ kind: 'set-language', tag: pick.value }); closeMenu(); });
    lang.append(pick);
    m.append(lang);
    const r = anchor.getBoundingClientRect(), box = main.getBoundingClientRect();
    m.style.top = `${r.bottom - box.top + 4}px`;
    m.style.right = `${box.right - r.right}px`;
    main.append(m);
    menu = m;
}

/** Where the reader is: the trail of headings over the top of the view. A
 *  click on it is "go to a feature": the outline, its filter ready. */
function crumb(): HTMLElement {
    const c = el('span', 'codoc-crumb');
    c.title = 'Go to a feature';
    c.addEventListener('click', goTo);
    const trail: OutlineRow[] = [];
    const byId = new Map(lastOutline.map(f => [f.fid, f]));
    for (let f = here ? byId.get(here) : undefined; f; f = f.parent ? byId.get(f.parent) : undefined) trail.unshift(f);
    trail.forEach((f, i) => {
        if (i) c.append(' › ');
        c.append(i === trail.length - 1 ? el('b', '', f.title) : f.title);
    });
    return c;
}

function goTo(): void {
    // A short outline has no filter: the palette finds a feature by name.
    if (filterField.hidden) { openPalette(); return; }
    if (shell.classList.contains('is-bare')) {
        outlineForGoTo = true;
        shell.classList.remove('is-bare');
        ruler.later(250);
    }
    filterBox.focus({ preventScroll: true });
    filterBox.select();
}

/** The heading at the top of the view, as the reader scrolls. */
let spy = 0;
page.addEventListener('scroll', () => {
    main.classList.toggle('is-scrolled', page.scrollTop > 4);
    hideTip();
    if (!spy) spy = requestAnimationFrame(() => { spy = 0; spyNow(); });
}, { passive: true });

/** Which heading is over the top of the view: the trail, the outline's row, the ladder's rung. */
function spyNow(): void {
    const top = page.getBoundingClientRect().top + 72;
    // The headings of whichever page shows: the live one, or a past moment in History.
    const shown = timeline && !timeline.past.hidden ? timeline.past : editor?.view.dom;
    const heads = Array.from(shown?.querySelectorAll('.codoc-heading') ?? []) as HTMLElement[];
    // Above the first heading the reader is in the first section.
    let at: string | null = heads[0]?.dataset.bid ?? null;
    for (const h of heads) {
        if (h.getBoundingClientRect().top > top) break;
        at = h.dataset.bid ?? null;
    }
    if (at === here) return;
    here = at;
    ladder.mark(here, parentOf);
    renderTree();
    const row = here ? rows.get(here)?.row : null;
    if (row && !tree.matches(':hover')) row.scrollIntoView({ block: 'nearest' });
    toolbar.querySelector('.codoc-crumb')?.replaceWith(crumb());
}

/** Whether this viewer may answer a plan or ask for a build. A hub contributor
 *  with the `suggest` role cannot: the daemon wraps their typing in a plan of
 *  their own and refuses a verdict or a hand-off from them, so the page does
 *  not offer either. */
function decides(): boolean {
    return (typeof status.role === 'string' ? status.role : 'owner') !== 'suggest';
}

/** Whether the host can run `codoc realize` and open code: VS Code can, the hub
 *  cannot. A host that does not say is taken to be VS Code. */
function terminal(): boolean {
    return status.terminal !== false;
}

/** The quiet line in the bar: a notice while one stands, otherwise what the
 *  agent is doing, otherwise nothing. */
function renderStatus(): void {
    // The lease's detail is for the terminal; the page says only that a build
    // runs, and how far along it is when the agent reports it ("2 of 3").
    const progress = /(\d+)\s*(?:of|\/)\s*(\d+)/.exec(String(status.detail ?? ''));
    const building = status.state === 'realizing' ? `Building${progress ? ` · ${progress[1]} of ${progress[2]}` : ''}` : '';
    statusBar.textContent = notice || building;
    statusBar.classList.toggle('is-notice', !!notice);
}

function paint(what: string, draw: () => void): void {
    try {
        draw();
    } catch (e) {
        console.error(`codoc: ${what} could not be drawn`, e);
        notify(`${what} could not be drawn; the page may be behind`);
    }
}

function notify(text: string): void {
    notice = text;
    renderStatus();
    if (noticeTimer) window.clearTimeout(noticeTimer);
    noticeTimer = window.setTimeout(() => { notice = ''; renderStatus(); }, 6000);
}

function toggleHistory(): void {
    history = !history;
    main.classList.toggle('is-history', history);
    editor?.setHistory(history);
    timeline?.toggle(history);
    if (history) send({ kind: 'history' });
    renderToolbar(projection!);
    drawPlanCard();
}

// ── actions ──────────────────────────────────────────────────────────────────
function submit(subs: Submission[]): void {
    undo.track(subs);
    send({ kind: 'submit', subs });
}

/** Send `ops` as one new batch, after the editor's queued ops: an anchor may
 *  name `$cid` refs of ops still waiting out the settle, and the daemon
 *  resolves those only in submission order. */
function submitOps(ops: OpBody[]): void {
    editor?.flush();
    const batch = newBatch();
    submit(ops.map(op => ({ cid: newCid(), batch, ...op })));
}

/** A hand-off of `fid`. No `covers`: the applier fills it with its own
 *  frontier, which includes the ops flushed before it. No `asked` either: that
 *  is for words the person types to go with a hand-off, and the page has none. */
const handoff = (fid: string): OpBody => ({ kind: 'feature.handoff', target: { fid }, payload: {} });

/** Accept or reject plans, in one batch. Accepting also hands off each feature
 *  the plan lists in `hands_off`, so what was accepted gets built. */
function verdicts(pids: string[], accept: boolean): void {
    const ops: OpBody[] = pids.map(pid => ({ kind: accept ? 'plan.accept' : 'plan.reject', target: { pid }, payload: {} }));
    if (accept) {
        const fids = new Set<string>();
        for (const p of projection?.plans ?? []) if (pids.includes(p.id)) for (const fid of p.hands_off ?? []) fids.add(fid);
        for (const fid of fids) ops.push(handoff(fid));
    }
    submitOps(ops);
}

/** Decide the plan under review. The view stays where the person is reading:
 *  the card moves on to the next plan when that plan is already in view, and
 *  otherwise the review ends; the proposals control or ⌥] goes on to it. */
function decide(pid: string, accept: boolean, open: string[]): void {
    const rest = open.filter(p => p !== pid);
    const after = rest[Math.min(Math.max(open.indexOf(pid), 0), rest.length - 1)] ?? null;
    verdicts([pid], accept);
    review(after && inView(after) ? after : null);
}

/** Whether any of a plan's words are on screen now. */
function inView(pid: string): boolean {
    const box = page.getBoundingClientRect();
    return Array.from(editor?.view.dom.querySelectorAll(`[data-plan=${attr(pid)}]`) ?? []).some(e => {
        const r = (e as HTMLElement).getBoundingClientRect();
        return r.bottom > box.top && r.top < box.bottom;
    });
}

/** Build it: hand the thread's feature off, and run the build where there is a
 *  terminal. The thread itself is the request: an open comment reaches the
 *  agent's directive through the comment kind. */
function buildThread(t: Thread): void {
    const fid = featureOfBlock(t.anchor);
    if (!fid) return;
    submitOps([handoff(fid)]);
    if (terminal()) send({ kind: 'realize' });
}

function featureOfBlock(bid: string): string | null {
    if (!projection) return null;
    let fid: string | null = null;
    for (const b of projection.blocks) {
        if (b.kind === 'heading') fid = b.id;
        if (b.id === bid) return fid;
    }
    return null;
}

/** The `edited` features with this viewer's own edits: what ⌘S hands off. A
 *  teammate's unsent edits go out with their own ⌘S. */
function mine(proj: Projection): string[] {
    return Object.keys(proj.phases).filter(fid => proj.phases[fid] === 'edited' && !theirEdits(proj, fid, actor));
}

function handoffAll(): void {
    if (!projection) return;
    submitOps(mine(projection).map(fid => handoff(fid)));
}

function select(fid: string): void {
    selected = fid;
    rowsBox.querySelectorAll('.codoc-row').forEach(r => r.classList.toggle('is-selected', (r as HTMLElement).dataset.fid === fid));
}

/** An outline row was clicked: bring its heading to the top of the view. */
function reveal(fid: string): void {
    select(fid);
    // In History a past moment may show instead of the live page: its heading.
    const shown = timeline && !timeline.past.hidden ? timeline.past : editor?.view.dom;
    const dom = shown?.querySelector(`[data-bid=${attr(fid)}]`) as HTMLElement | null | undefined;
    if (!dom) return;
    page.scrollTo({ top: dom.getBoundingClientRect().top - page.getBoundingClientRect().top + page.scrollTop - 24 });
    if (outlineForGoTo) endGoTo();
    else if (window.matchMedia?.('(max-width: 879px)').matches) shell.classList.add('is-bare');
}

/** Undo or redo: ask for the history window; `Undo.onHistory` answers when it arrives. */
function askUndo(redo: boolean): void {
    editor?.flush();
    undo.ask(redo);
    send({ kind: 'history' });
}

/** Start a thread on the selected words. */
function comment(): void {
    const a = editor?.selectionAnchor();
    if (!a) { notify('Select the words to comment on'); return; }
    bubble.hidden = true;
    margin?.compose(a.bid, a.text, a.start, a.end);
}

document.addEventListener('keydown', ev => {
    const mod = MAC ? ev.metaKey : ev.ctrlKey;
    const k = ev.key.toLowerCase();
    if (mod && k === 's') { ev.preventDefault(); handoffAll(); }
    else if (mod && k === 'z') { ev.preventDefault(); askUndo(ev.shiftKey); }
    else if (mod && k === 'y') { ev.preventDefault(); askUndo(true); }
    // `/` outside anything typed into goes to the outline's filter, as on a docs site.
    else if (ev.key === '/' && !mod && !filterField.hidden && !(ev.target as HTMLElement).closest?.('input, textarea, select, [contenteditable="true"]')) {
        ev.preventDefault(); goTo();
    }
    else if (mod && k === 'f') { ev.preventDefault(); editor?.find(ev.altKey); }
    else if (mod && k === 'h') { ev.preventDefault(); editor?.find(true); }
    // VS Code acts on every key pressed in its webview, so there these two
    // arrive as messages from codoc's own keybindings (⌘\, ⌘⇧O) instead.
    else if (mod && k === '\\' && !terminal()) { ev.preventDefault(); toggleOutline(); }
    else if (mod && k === 'k' && !terminal() && !ev.defaultPrevented && !ev.shiftKey && !ev.altKey) { ev.preventDefault(); openPalette(); }
    else if (mod && ev.shiftKey && k === 'o' && !terminal()) { ev.preventDefault(); openPalette(); }
    else if (mod && ev.altKey && (k === 'm' || ev.code === 'KeyM')) { ev.preventDefault(); comment(); }
    else if (ev.altKey && !mod && (ev.code === 'BracketRight' || ev.code === 'BracketLeft') && projection) {
        ev.preventDefault();
        review(next(plansInOrder(projection), ev.code === 'BracketRight' ? 1 : -1), true);
    }
    else if (ev.key === 'Escape' && !ev.defaultPrevented) { closeMenu(); if (current) review(null); }
});

/** Everything the palette offers: what can be done now, then every feature. */
function paletteEntries(): Entry[] {
    const proj = projection;
    if (!proj) return [];
    const out: Entry[] = [];
    const open = plansInOrder(proj);
    const mineNow = mine(proj).length;
    if (mineNow && decides()) out.push({ label: `Hand off your edits (${mineNow})`, detail: shortcut('S'), run: handoffAll });
    if (open.length) out.push({ label: 'Next proposal', detail: '⌥]', run: () => review(next(open, 1), true) });
    if (open.length && decides()) {
        out.push({ label: `Accept all proposals (${open.length})`, run: () => verdicts(open, true) });
        out.push({ label: `Reject all proposals (${open.length})`, run: () => verdicts(open, false) });
    }
    if (decides() && terminal() && Object.values(proj.phases).some(p => p === 'queued' || p === 'planned')) {
        out.push({ label: 'Build now', run: () => send({ kind: 'realize' }) });
    }
    out.push({ label: history ? 'Close History' : 'History', run: toggleHistory });
    out.push({ label: showRemoved ? 'Hide removed words' : 'Show removed words', run: () => { showRemoved = !showRemoved; page.classList.toggle('is-showing-removed', showRemoved); } });
    out.push({ label: 'Comment on the selected words', detail: MAC ? '⌥⌘M' : 'Ctrl+Alt+M', run: comment });
    out.push({ label: 'Find', detail: shortcut('F'), run: () => editor?.find(false) });
    out.push({ label: shell.classList.contains('is-bare') ? 'Show the outline' : 'Hide the outline', detail: shortcut('\\'), run: () => toggleOutline() });
    const byId = new Map(lastOutline.map(f => [f.fid, f]));
    for (const f of lastOutline) {
        const parent = f.parent ? byId.get(f.parent)?.title : '';
        out.push({ label: f.title, detail: parent || undefined, run: () => reveal(f.fid) });
    }
    return out;
}

function openPalette(): void {
    closeMenu();
    palette.show(paletteEntries);
}

// The selection's own bar: Comment, over the words.
const bubble = el('div', 'codoc-pop codoc-bubble');
bubble.hidden = true;
bubble.append(button('Comment', `Comment on these words (${MAC ? '⌥⌘M' : 'Ctrl+Alt+M'})`, comment));
bubble.addEventListener('mousedown', ev => ev.preventDefault());
page.append(bubble);
function placeBubble(): void {
    // Only a selection in the document: not one left behind while the person types in a card.
    const inDoc = !!editor && editor.view.dom.contains(document.activeElement);
    const a = editor && inDoc && !history ? editor.selectionAnchor() : null;
    const sel = window.getSelection();
    if (!a || !sel || sel.rangeCount === 0) { bubble.hidden = true; return; }
    const r = sel.getRangeAt(0).getBoundingClientRect();
    const box = page.getBoundingClientRect();
    bubble.style.left = `${r.left - box.left + page.scrollLeft}px`;
    bubble.style.top = `${r.top - box.top + page.scrollTop - 42}px`;
    bubble.hidden = false;
}
page.addEventListener('mouseup', () => setTimeout(placeBubble, 0));
document.addEventListener('keyup', ev => { if (ev.shiftKey || ev.key === 'Shift') placeBubble(); else bubble.hidden = true; });
page.addEventListener('mousedown', ev => { if (!bubble.contains(ev.target as Node)) bubble.hidden = true; endGoTo(); });

/** Who did it: a small card over a painted run, a removal or a heading's
 *  ring, after the pointer rests on it. Never while typing. */
const tip = el('div', 'codoc-pop codoc-tip');
tip.hidden = true;
tip.setAttribute('role', 'tooltip');
page.append(tip);
let tipTimer: number | undefined;
let typedAt = 0;
// Typing (a key that writes or removes) holds the card back; moving the caret does not.
document.addEventListener('keydown', ev => {
    if (ev.key.length === 1 || ev.key === 'Backspace' || ev.key === 'Delete' || ev.key === 'Enter') typedAt = Date.now();
    hideTip();
}, true);
function hideTip(): void { window.clearTimeout(tipTimer); tip.hidden = true; }
main.addEventListener('mouseover', ev => {
    const t = (ev.target as HTMLElement).closest?.('[data-tip]') as HTMLElement | null;
    window.clearTimeout(tipTimer);
    if (!t || t.closest('.codoc-pop')) { tip.hidden = true; return; }
    tipTimer = window.setTimeout(() => {
        if (Date.now() - typedAt < 800) return;
        showTip(t);
    }, 250);
});
main.addEventListener('mouseout', ev => { if (!(ev.relatedTarget as HTMLElement | null)?.closest?.('[data-tip]')) hideTip(); });

function showTip(t: HTMLElement): void {
    // The plan under review already has its card open, saying the same.
    if (current && t.dataset.plan === current) { hideTip(); return; }
    const gone = t.querySelector('.codoc-gone')?.textContent ?? '';
    tip.replaceChildren(el('div', '', t.dataset.tip ?? ''));
    if (gone && !showRemoved) tip.append(el('del', 'codoc-tip-gone', gone.trim()));
    const box = page.getBoundingClientRect(), r = t.getClientRects()[0] ?? t.getBoundingClientRect();
    tip.style.left = `${Math.max(r.left - box.left + page.scrollLeft, 8)}px`;
    tip.style.top = `${r.bottom - box.top + page.scrollTop + 4}px`;
    tip.hidden = false;
}

// The same card for the keyboard: the caret resting inside someone else's
// change (a teammate's words, a proposal, what the code wrote) says whose it is.
let restTimer: number | undefined;
document.addEventListener('selectionchange', () => {
    window.clearTimeout(restTimer);
    restTimer = window.setTimeout(() => {
        const sel = window.getSelection();
        if (!editor || !sel?.isCollapsed || !sel.anchorNode || !editor.view.dom.contains(sel.anchorNode)) return;
        if (Date.now() - typedAt < 800) return;
        const at = (sel.anchorNode.nodeType === 3 ? sel.anchorNode.parentElement : sel.anchorNode as HTMLElement)?.closest('[data-tip]') as HTMLElement | null;
        if (at && !at.matches('.codoc-ink-unsent, .codoc-ink-sent')) showTip(at);
    }, 400);
});

/** The ruler's ticks, the margin's threads: both read the projection and the open threads. */
function renderSide(proj: Projection): void {
    margin?.update(proj);
    // A note asks for nothing, so it is no tick on the ruler.
    const notes = threadsOf(proj).filter(t => t.status === 'open' && t.scope !== 'note').map(t => t.anchor);
    ruler.set(ticksOf(proj, actor, notes));
}

/** A citation's code, read by the host; the hub cannot read code, and answers nothing. */
const peeks = new Map<string, (p: Peek | null) => void>();
function peek(symbol: string): Promise<Peek | null> {
    if (!terminal()) return Promise.resolve(null);
    peeks.get(symbol)?.(null);
    return new Promise(resolve => {
        peeks.set(symbol, resolve);
        send({ kind: 'peek', symbol });
        window.setTimeout(() => { if (peeks.get(symbol) === resolve) { peeks.delete(symbol); resolve(null); } }, 3000);
    });
}

// ── messages ─────────────────────────────────────────────────────────────────
window.addEventListener('message', (ev: MessageEvent<HostToPage>) => {
    // On the hub this is an ordinary browser tab, and an opener can post into
    // it: a crafted `history` while an undo is pending would make the page
    // submit the sender's ops under the viewer's own session. The page's own
    // messages come from this window (the hub shim relays them with
    // `window.postMessage`) or, in a VS Code webview, from the frame that hosts it.
    if (ev.origin && ev.origin !== window.location.origin && ev.source !== window.parent) return;
    const m = ev.data;
    switch (m.kind) {
        case 'peek': {
            const answer = peeks.get(m.symbol);
            peeks.delete(m.symbol);
            answer?.(m.peek);
            return;
        }
        case 'projection': {
            const proj = m.proj;
            if (!proj) return;
            projection = proj;
            if (!editor) {
                editor = mountEditor(page, proj, {
                    submit,
                    onFeature: fid => { if (fid && fid !== selected) select(fid); },
                    onPlan: pid => { if (pid !== current) review(pid); },
                    onEscape: () => { closeMenu(); if (current) review(null); },
                    openCite: symbol => { if (terminal()) send({ kind: 'open-cite', symbol }); else notify('The code opens in VS Code, not on the hub'); },
                    peek,
                    onConflict: (bid, conflict) => notify(bid ? `An edit could not apply (${conflict}); the block was reloaded` : conflict),
                    actor: () => actor,
                    decides,
                    onChange: () => { paint('the outline', renderTree); margin?.layout(); ruler.later(); ladder.later(); placePlanCard(); hideTip(); },
                });
                timeline = new Timeline(page, () => editor?.view.dom ?? null, () => actor, bid => titleOf(bid));
                margin = new Margin(page, () => editor?.view ?? null, {
                    submit: submitOps,
                    build: buildThread,
                    newBid,
                    featureOf: featureOfBlock,
                    me: () => ({ actor, decides: decides() }),
                });
                requestAnimationFrame(() => paint('the trail', spyNow));
                // The face loads after the first layout; what was placed by the
                // fallback's line breaks (threads, the ruler) is placed again.
                void document.fonts?.ready.then(() => window.dispatchEvent(new Event('resize')));
            } else {
                paint('the document', () => editor!.adopt(proj));
            }
            // Each pane is its own view of the one projection and is drawn
            // under `paint`, so a throw in one does not stop the others from
            // following the store.
            paint('the outline', renderTree);
            paint('the bar', () => { renderToolbar(proj); renderStatus(); });
            paint('the margin', () => { renderSide(proj); drawPlanCard(); });
            if (history || undo.waiting) send({ kind: 'history' });
            return;
        }
        case 'history':
            if (m.history) {
                if (projection) timeline?.setWindow(m.history, projection);
                const r = undo.onHistory(m.history, actor);
                if (typeof r === 'string') notify(r);
                else if (r) submit(r);
            }
            return;
        case 'acks':
            if (m.acks) {
                const refused = undo.onAcks(m.acks);
                if (refused) notify(refused);
                editor?.ack(m.acks);
                paint('the outline', renderTree);
            }
            if (undo.waiting) send({ kind: 'history' });
            return;
        case 'status':
            status = m.status ?? {};
            if (typeof status.doc_language === 'string') {
                language = status.doc_language;
                document.documentElement.lang = language;
            }
            if (typeof status.actor === 'string' && status.actor !== actor) {
                actor = status.actor;
                editor?.repaint();
                renderTree();
                if (projection) renderSide(projection);
            }
            if (projection) renderToolbar(projection);
            renderStatus();
            return;
        case 'notice':
            if (m.text) notify(m.text);
            return;
        case 'find':
            editor?.find(!!m.replace);
            return;
        case 'outline':
            toggleOutline();
            return;
        case 'go-to':
            openPalette();
            return;
    }
});

send({ kind: 'ready' });
