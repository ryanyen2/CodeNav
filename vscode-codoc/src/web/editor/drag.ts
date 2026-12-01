// Drag handles: a CSS `::before` on each block, not a widget (one widget per block costs
// O(N²) per view update). A drop records one `block.move` through `dropBlock`.
import { Plugin } from '@tiptap/pm/state';
import type { EditorView } from '@tiptap/pm/view';

import { START } from '../calc/projection';
import { dropBlock, dropTarget, type Env } from './commands';

const MIME = 'application/x-codoc-bid';

/** The handle is the only part of a block drawn left of its box, so a press there is on it. */
function onHandle(el: HTMLElement, ev: MouseEvent): boolean {
    return ev.clientX < el.getBoundingClientRect().left;
}

export function dragPlugin(env: Pick<Env, 'refuse'>): Plugin {
    let over: HTMLElement | null = null;
    let armed: HTMLElement | null = null;
    const clear = () => { over?.classList.remove('is-drop-above', 'is-drop-below'); over = null; };
    // A draggable contenteditable block cannot be selected in, so it is armed only while pressed on its handle.
    const disarm = () => { if (armed) { armed.draggable = false; armed = null; } };
    return new Plugin({
        props: {
            handleDOMEvents: {
                mousedown(_view: EditorView, ev: MouseEvent) {
                    disarm();
                    const el = (ev.target as HTMLElement | null)?.closest?.('[data-bid]') as HTMLElement | null;
                    if (!el || !onHandle(el, ev)) return false;
                    armed = el;
                    el.draggable = true;
                    return false;      // let the browser start the drag itself
                },
                mouseup() { disarm(); return false; },
                dragstart(_view: EditorView, ev: DragEvent) {
                    const el = (ev.target as HTMLElement | null)?.closest?.('[data-bid]') as HTMLElement | null;
                    if (!el || el !== armed || !el.dataset.bid) return false;
                    ev.dataTransfer?.setData(MIME, el.dataset.bid);
                    if (ev.dataTransfer) ev.dataTransfer.effectAllowed = 'move';
                    // ProseMirror's own dragstart would clear the block id and drag the selection instead.
                    return true;
                },
                dragend() { clear(); disarm(); return false; },
                dragover(view: EditorView, ev: DragEvent) {
                    if (!ev.dataTransfer?.types.includes(MIME)) return false;
                    ev.preventDefault();
                    const t = targetBlock(view, ev);
                    clear();
                    const d = t && armed?.dataset.bid ? dropTarget(view.state.doc, armed.dataset.bid, t.bid, t.below) : null;
                    const line = d && (d.after === START ? blockDom(view, 0) : blockDom(view, d.after));
                    if (d && line) { over = line; over.classList.add(d.after === START ? 'is-drop-above' : 'is-drop-below'); }
                    return true;
                },
                dragleave() { clear(); return false; },
                drop(view: EditorView, ev: DragEvent) {
                    const bid = ev.dataTransfer?.getData(MIME);
                    clear();
                    disarm();
                    if (!bid) return false;
                    ev.preventDefault();
                    const t = targetBlock(view, ev);
                    const g = t && dropBlock(view.state, bid, t.bid, t.below, env);
                    if (g) view.dispatch(g.tr);
                    return true;
                },
            },
        },
    });
}

/** The DOM of a top-level block, by id or by index. */
function blockDom(view: EditorView, which: string | number): HTMLElement | null {
    let at = -1;
    view.state.doc.forEach((n, pos, i) => { if (at < 0 && (which === i || which === n.attrs.bid)) at = pos; });
    return at < 0 ? null : view.nodeDOM(at) as HTMLElement | null;
}

function targetBlock(view: EditorView, ev: DragEvent): { bid: string; below: boolean } | null {
    const el = (ev.target as HTMLElement | null)?.closest?.('[data-bid]') as HTMLElement | null;
    if (!el || !view.dom.contains(el)) return null;
    const r = el.getBoundingClientRect();
    return { bid: el.dataset.bid!, below: ev.clientY > r.top + r.height / 2 };
}
