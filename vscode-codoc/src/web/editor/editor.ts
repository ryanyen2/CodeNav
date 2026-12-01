// `mountEditor`: one ProseMirror view over a projection, wired to the outbox, adoption, paints,
// menus and sources; returns the handle app.ts drives.
import { EditorState, Plugin, type Transaction } from '@tiptap/pm/state';
import { ReplaceStep } from '@tiptap/pm/transform';
import { EditorView } from '@tiptap/pm/view';

import { docFrom } from '../calc/adopt';
import { newBid, newCid } from '../calc/ids';
import { isOneLine, isProvisional, kindOf, pathOf, textField, type Ack, type CharRef, type Projection, type Submission } from '../calc/projection';
import { scalarOffset } from '../calc/recorder';
import { adopter, type Adopt } from './adoption';
import { RECORDED, REPLACED, deleteSelection, heads, selectedBlocks, type Env } from './commands';
import { Paints, REPAINT, listNumbers, type Shown } from './decorations';
import { dragPlugin } from './drag';
import { FindWidget, findPlugin } from './find';
import { nfcGuard, sameStructure, structureGuard } from './guards';
import { gestureKeys } from './keymap';
import { LinkInput, Menus } from './menus';
import { Outbox } from './outbox';
import { clipboardPieces, pasteBlocks } from './paste';
import { cardView, type CardFields } from './card';
import { tableEditing, tableView } from './table';
import { cardFence, codocSchema } from './schema';
import { SourceCard, sourcesPlugins } from './sources';
import type { Peek } from '../../wire';

interface EditorHost {
    submit(subs: Submission[]): void;
    onFeature?(fid: string | null): void;
    onPlan?(pid: string | null): void;
    openCite?(symbol: string): void;
    /** The code a citation names; null when the host cannot read code. */
    peek?(symbol: string): Promise<Peek | null>;
    /** A gesture was refused (`bid` empty), or an op was and its block was reloaded. */
    onConflict?(bid: string, conflict: string): void;
    /** `status.actor`; call `repaint` when it changes. */
    actor?(): string;
    /** False for a suggester, whose words become a plan. */
    decides?(): boolean;
    /** Escape in the document that no menu took. */
    onEscape?(): void;
    onChange?(): void;
}

export interface OutlineRow {
    fid: string;
    title: string;
    /** How many headings it is under. */
    depth: number;
    parent: string | null;
    /** Its body holds viewer words no adopted projection shows yet. */
    writing: boolean;
}

export interface EditorHandle {
    view: EditorView;
    adopt: Adopt;
    ack(acks: Ack[]): void;
    flush(): void;
    setHistory(on: boolean): void;
    repaint(): void;
    find(replace: boolean): void;
    /** The selection as a comment anchor. */
    selectionAnchor(): { bid: string; text: string; start: CharRef; end: CharRef } | null;
    /** The features, read from the page's own doc so a rename shows before any projection. */
    outline(): OutlineRow[];
}

export function mountEditor(container: HTMLElement, proj: Projection, host: EditorHost): EditorHandle {
    const schema = codocSchema();
    const { doc, shadows } = docFrom(schema, proj);
    const viewer = () => host.actor?.() ?? '';
    const shown: Shown = {
        projection: proj, history: false, viewer,
        // Not ink for a suggester, or in a group's words (a heading with children and no code).
        inks: (bid, doc) => {
            if (host.decides && !host.decides()) return false;
            const hs = heads(doc);
            let at = -1;
            doc.forEach((n, _p, i) => { if (n.attrs.bid === bid) at = i; });
            const h = [...hs].reverse().find(x => x.index <= at);
            if (!h) return true;
            const fid = doc.child(h.index).attrs.bid as string;
            return !(hs.some(x => x.parent === h.index) && !(shown.projection.bindings.by_feature[fid]?.length));
        },
    };
    const cards: CardFields = new Map();
    const env: Env = {
        shadows, nextBid: newBid, nextCid: newCid, refuse: why => host.onConflict?.('', why), projection: () => shown.projection, cards,
        // Unacked, applied for this page, or in a projected run by the viewer.
        mine: bid => {
            const b = shown.projection.blocks.find(x => x.id === bid);
            const ops = new Set((b ? textField(b, pathOf(b.kind))?.runs ?? [] : []).filter(x => x.actor === viewer()).map(x => x.op));
            return r => isProvisional(r) || outbox.applied.has(r[0]) || ops.has(r[0]);
        },
    };
    const paints = new Paints(shown, shadows);
    const outbox = new Outbox(shadows, subs => host.submit(subs), cards);
    const settle = () => { if (!view.composing) outbox.settle(view.state.doc); };

    let menus: Menus | null = null;
    let link: LinkInput | null = null;
    const state = EditorState.create({
        schema,
        doc,
        plugins: [
            new Plugin({ props: {
                handleKeyDown: (_v, ev) => {
                    settle();
                    if (menus?.handleKeyDown(ev)) return true;
                    // ProseMirror marks every Escape handled, so the page is told here.
                    if (ev.key === 'Escape') host.onEscape?.();
                    return false;
                },
                handleDOMEvents: { compositionend: () => { window.setTimeout(settle, 50); return false; } },
            } }),
            structureGuard(),
            nfcGuard(),
            ...gestureKeys(env, () => link?.show() ?? false),
            paints.plugin,
            listNumbers(),
            findPlugin(),
            tableEditing(),
            dragPlugin(env),
            ...sourcesPlugins(() => shown.projection),
        ],
    });

    /** Whether `tr` types over or cuts a selection spanning blocks. */
    const replacesAcross = (st: EditorState, tr: Transaction): boolean =>
        !tr.getMeta(RECORDED) && tr.docChanged && tr.getMeta('uiEvent') !== 'drop' && !st.selection.empty
        && tr.steps.length === 1 && tr.steps[0] instanceof ReplaceStep
        && selectedBlocks(st).length > 1 && !sameStructure(st.doc, tr.doc);

    const view = new EditorView(container, {
        state,
        nodeViews: {
            kindBlock: (node, v) => cardView(node, v, cards, newCid),
            source: (node, v, getPos, decos) => (node.attrs.kind === 'table' ? tableView(node, v, getPos, decos) : (null as unknown as ReturnType<typeof tableView>)),
        },
        dispatchTransaction(tr) {
            if (replacesAcross(view.state, tr)) {
                settle();
                const slice = (tr.steps[0] as ReplaceStep).slice;
                const typed = slice.content.textBetween(0, slice.content.size, ' ');
                // An IME composition's first change only removes the selection.
                const g = deleteSelection(view.state, env, !!typed || view.composing);
                if (!g) return;
                view.dispatch(g.tr);
                if (typed) view.dispatch(view.state.tr.insertText(typed));
                return;
            }
            // Record what applied, not what was asked: a refused transaction leaves no ops.
            const was = view.state.doc;
            const { state: next, transactions } = view.state.applyTransaction(tr);
            for (const applied of transactions) outbox.record(applied, view.composing);
            view.updateState(next);
            // The paints were drawn before the outbox put a structural change into the shadows.
            if (next.doc !== was && !tr.getMeta(REPLACED) && !sameStructure(was, next.doc)) { paints.mark(); view.dispatch(view.state.tr.setMeta(REPAINT, true)); }
            settle();
            if (tr.selectionSet || tr.docChanged) { host.onFeature?.(featureAt(next.selection.from)); menus?.update(); }
            // Only the person moving the caret changes the plan under review, not an adoption.
            if (tr.selectionSet && !tr.docChanged && host.onPlan) host.onPlan(planAt(next.selection.from));
            if (next.doc !== was) host.onChange?.();
        },
        // A copied card is its `codoc:` fence, as the export writes it.
        clipboardTextSerializer: slice => slice.content.textBetween(0, slice.content.size, '\n\n',
                                                                    n => (n.type.name === 'kindBlock' ? cardFence(n) : '')),
        handlePaste(_v, event, slice) {
            settle();
            const plain = (event.clipboardData?.getData('text/plain') ?? '').replace(/\r\n?/g, '\n');
            const { $from, $to } = view.state.selection;
            if ($from.parent.type.spec.code && $from.sameParent($to)) {
                // A source block takes the text as is: typing the recorder reads.
                const text = plain || slice.content.textBetween(0, slice.content.size, '\n');
                if (text) view.dispatch(view.state.tr.insertText(text));
                return true;
            }
            const pieces = clipboardPieces(slice, plain, event.clipboardData?.getData('text/html') ?? '');
            if (!pieces) return false;
            const g = pasteBlocks(view.state, env, pieces);
            if (g) view.dispatch(g.tr);
            return true;
        },
        // ⌘-click on a citation opens the code. The symbol is read off the DOM: `node` here is
        // the block, which has no marks, and an untaken ⌘-click selects the whole block.
        handleClickOn(_v, _pos, _node, _np, event) {
            const cite = (event.target as HTMLElement | null)?.closest?.('[data-cite]') as HTMLElement | null;
            if (cite?.dataset.symbol && host.openCite && (event.metaKey || event.ctrlKey)) {
                host.openCite(cite.dataset.symbol);
                return true;
            }
            return false;
        },
    });

    menus = new Menus(view, env, () => shown.projection, container);
    link = new LinkInput(view, container);
    const finder = new FindWidget(view, container);
    new SourceCard(view, container, { projection: () => shown.projection, open: host.openCite, peek: host.peek });
    const adopt = adopter(view, shadows, outbox, paints, shown);
    const repaint = () => { paints.mark(); view.dispatch(view.state.tr.setMeta(REPAINT, true)); };

    /** The open plan whose paint is after, else before, a position, so either edge finds it. */
    function planAt(pos: number): string | null {
        for (const side of [1, -1]) {
            try {
                const { node } = view.domAtPos(pos, side);
                const e = (node.nodeType === 3 ? node.parentElement : node as HTMLElement)?.closest?.('[data-plan]') as HTMLElement | null;
                if (e?.dataset.plan) return e.dataset.plan;
            } catch { /* a position the view has not drawn */ }
        }
        return null;
    }

    function featureAt(pos: number): string | null {
        const $p = view.state.doc.resolve(Math.min(pos, view.state.doc.content.size));
        if ($p.depth < 1) return null;
        for (let i = $p.index(0); i >= 0; i--) {
            const n = view.state.doc.child(i);
            if (n.type.name === 'heading') return n.attrs.bid as string;
        }
        return null;
    }

    return {
        view,
        adopt,
        ack(acks) {
            const refused = outbox.ack(acks);
            for (const [bid, conflict] of refused) host.onConflict?.(bid, conflict);
            // Always: a released block is re-read when the projection already has its op.
            adopt(shown.projection);
        },
        flush: () => { settle(); outbox.flush(); },
        setHistory(on) {
            shown.history = on;
            repaint();
        },
        repaint,
        find: replace => finder.open(replace),
        selectionAnchor() {
            const { from, to, empty } = view.state.selection;
            const $f = view.state.doc.resolve(from), $t = view.state.doc.resolve(to);
            // A source block holds no marks, so no comment anchors there.
            if (empty || $f.depth !== 1 || $t.depth !== 1 || $f.parent !== $t.parent || !isOneLine(kindOf($f.parent))) return null;
            const bid = $f.parent.attrs.bid as string;
            const sh = shadows.get(bid);
            if (!sh) return null;
            const a = scalarOffset($f.parent, $f.parentOffset), b = scalarOffset($t.parent, $t.parentOffset);
            if (b <= a) return null;
            return { bid, text: sh.chars.slice(a, b).join(''), start: sh.ref(a), end: sh.ref(b - 1) };
        },
        outline() {
            const doc = view.state.doc;
            const rows: OutlineRow[] = heads(doc).map(h => {
                const n = doc.child(h.index);
                return { fid: n.attrs.bid as string, title: n.textContent.trim() || 'Untitled', depth: h.depth,
                         parent: h.parent < 0 ? null : doc.child(h.parent).attrs.bid as string, writing: false };
            });
            const writing = outbox.writing(shown.projection.frontier);
            if (writing.size) {
                let r = -1;
                // A group's own words are not a request.
                doc.forEach(n => { if (n.type.name === 'heading') r++; if (r >= 0 && writing.has(n.attrs.bid) && shown.inks!(n.attrs.bid as string, doc)) rows[r].writing = true; });
            }
            return rows;
        },
    };
}
