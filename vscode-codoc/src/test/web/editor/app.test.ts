// @vitest-environment jsdom
import { beforeAll, describe, expect, it } from 'vitest';

import type { Submission, TextField } from '../../../web/calc/projection';
import type { HistoryWindow } from '../../../web/calc/window';
import { block, proj } from './harness';

// app.ts runs when it is imported and keeps its state in the module, so the
// page is loaded once and the tests below drive the same page in order.
describe('the page', () => {
    const posted: Array<Record<string, unknown>> = [];
    const post = (data: unknown, origin = window.location.origin) => window.dispatchEvent(new window.MessageEvent('message', { data, origin } as MessageEventInit));
    const sleep = (ms: number) => new Promise(r => setTimeout(r, ms));
    const statusLine = () => document.querySelector('.codoc-status')?.textContent ?? '';

    // The batches this page sent before a reload, as the webview's state kept them.
    // ⌘Z offers only these and the ones it sends from now on.
    let saved: unknown = { sent: ['b-page', 'b-old', 'b-verdict', 'e-old', 'e-mine', 'k-old', 'k-mine', 'j-old', 'j-split', 't-earlier'] };

    beforeAll(async () => {
        (globalThis as unknown as { acquireVsCodeApi: () => unknown }).acquireVsCodeApi = () => ({
            postMessage: (m: Record<string, unknown>) => posted.push(m), getState: () => saved, setState: (st: unknown) => { saved = st; } });
        const app = document.createElement('div');
        app.id = 'app';
        document.body.append(app);
        await import('../../../web/editor/app');
        post({ kind: 'projection', proj: proj([block('h', 'heading', 'Title'), block('p', 'paragraph', 'one two')]) });
        post({ kind: 'status', status: { state: 'synced', actor: 'human:local' } });
    });

    // On the hub the page is an ordinary tab, and an opener can post into it.
    it('ignores a message from another origin', () => {
        const before = statusLine();
        post({ kind: 'status', status: { state: 'PWNED', detail: 'PWNED', actor: 'human:gh:eve' } }, 'https://evil.example');
        expect(statusLine()).toBe(before);
    });

    it("offers only this page's batches: not a teammate's merged batch, not the person's own terminal", () => {
        const op = (pos: number, batch: string, actor: string): HistoryWindow['ops'][number] => ({ pos, id: `q:${pos}`, at: String(pos),
            actor, kind: 'text.insert', batch, batch_first: pos, plan: null, caused_by: null, blocks: {},
            inverse: [{ kind: 'text.delete', target: { bid: 'p', path: 'text' }, payload: {} }] });
        const w: HistoryWindow = { start: 0, head: 3, before: {}, ops: [
            op(0, 'b-page', 'human:local'), op(1, 'x-teammate', 'human:bob@x.org'), op(2, 'x-codoc-accept', 'human:local')] };
        posted.length = 0;
        document.dispatchEvent(new window.KeyboardEvent('keydown', { key: 'z', ctrlKey: true, bubbles: true, cancelable: true }));
        post({ kind: 'history', history: w });
        const subs = posted.filter(m => m.kind === 'submit').flatMap(m => (m as { subs: Submission[] }).subs);
        expect(subs.map(s => s.batch)).toEqual(['u-b-page']);
        expect((saved as { sent: string[] }).sent).toContain('u-b-page');      // a reload still knows it
        post({ kind: 'acks', acks: subs.map(s => ({ cid: s.cid, op: 'q:9', conflict: null })) });
    });

    it('says when an undo is refused, and the next undo moves past that batch', () => {
        const mine = (pos: number, batch: string, kind: string): HistoryWindow['ops'][number] => ({ pos, id: `s:${pos}`, at: String(pos),
            actor: 'human:local', kind, batch, batch_first: pos, plan: null, caused_by: null, blocks: {},
            inverse: [{ kind: 'plan.reopen', target: { pid: 'x' }, payload: {} }] });
        const w: HistoryWindow = { start: 0, head: 2, before: {}, ops: [mine(0, 'b-old', 'text.insert'), mine(1, 'b-verdict', 'plan.accept')] };
        const undoSubs = () => posted.filter(m => m.kind === 'submit').flatMap(m => (m as { subs: Submission[] }).subs);
        const cmdZ = () => document.dispatchEvent(new window.KeyboardEvent('keydown', { key: 'z', ctrlKey: true, bubbles: true, cancelable: true }));
        posted.length = 0;
        cmdZ();
        post({ kind: 'history', history: w });
        const first = undoSubs();
        expect(first.map(s => s.batch)).toEqual(['u-b-verdict']);
        post({ kind: 'acks', acks: first.map(s => ({ cid: s.cid, op: null, conflict: 'verdict_folded' })) });
        expect(statusLine()).toBe('Could not undo accepting the plan: it is in a snapshot now.');
        posted.length = 0;
        cmdZ();
        post({ kind: 'history', history: w });                          // the refused undo is not in the window
        expect(undoSubs().map(s => s.batch)).toEqual(['u-b-old']);
        post({ kind: 'acks', acks: undoSubs().map(s => ({ cid: s.cid, op: 's:9', conflict: null })) });
        // A snapshot refusal is final: someone else writing does not make it possible.
        posted.length = 0;
        cmdZ();
        post({ kind: 'history', history: { ...w, head: 3, ops: [...w.ops, { ...mine(2, 'b-theirs', 'text.insert'), actor: 'human:bob' }] } });
        expect(undoSubs().map(s => s.batch)).toEqual(['u-b-old']);
        post({ kind: 'acks', acks: undoSubs().map(s => ({ cid: s.cid, op: 's:10', conflict: null })) });
    });

    it('offers a refused undo again only once someone else changed a block it touches', () => {
        const op = (pos: number, batch: string, actor: string, bid: string): HistoryWindow['ops'][number] => ({ pos, id: `t:${pos}`,
            at: String(pos), actor, kind: 'text.insert', batch, batch_first: pos, plan: null, caused_by: null,
            blocks: { [bid]: { text: 'x' } }, inverse: [{ kind: 'text.delete', target: { bid, path: 'text' }, payload: {} }] });
        const undoSubs = () => posted.filter(m => m.kind === 'submit').flatMap(m => (m as { subs: Submission[] }).subs);
        const cmdZ = () => document.dispatchEvent(new window.KeyboardEvent('keydown', { key: 'z', ctrlKey: true, bubbles: true, cancelable: true }));
        const base = [op(0, 'e-old', 'human:local', 'q'), op(1, 'e-mine', 'human:local', 'p')];
        posted.length = 0;
        cmdZ();
        post({ kind: 'history', history: { start: 0, head: 2, before: {}, ops: base } });
        const first = undoSubs();
        expect(first.map(s => s.batch)).toEqual(['u-e-mine']);
        post({ kind: 'acks', acks: first.map(s => ({ cid: s.cid, op: null, conflict: 'dead_block' })) });
        // Bob writes in another block: nothing changed for this undo, so it is still skipped.
        posted.length = 0;
        cmdZ();
        post({ kind: 'history', history: { start: 0, head: 3, before: {}, ops: [...base, op(2, 'b1', 'human:bob', 'r')] } });
        expect(undoSubs().map(s => s.batch)).toEqual(['u-e-old']);
        post({ kind: 'acks', acks: undoSubs().map(s => ({ cid: s.cid, op: 't:9', conflict: null })) });
        // Bob brings back the block it touches: the undo may apply now, so it is offered again.
        posted.length = 0;
        cmdZ();
        post({ kind: 'history', history: { start: 0, head: 4, before: {}, ops: [...base, op(2, 'b1', 'human:bob', 'r'), op(3, 'b2', 'human:bob', 'p')] } });
        expect(undoSubs().map(s => s.batch)).toEqual(['u-e-mine']);
        post({ kind: 'acks', acks: undoSubs().map(s => ({ cid: s.cid, op: 't:10', conflict: null })) });
    });

    it('offers a refused undo of a kind change again once someone else changed the structure', () => {
        const op = (pos: number, batch: string, actor: string, kind: string, bid: string): HistoryWindow['ops'][number] => ({ pos, id: `k:${pos}`,
            at: String(pos), actor, kind, batch, batch_first: pos, plan: null, caused_by: null, blocks: {},
            inverse: [{ kind: kind === 'block.set' ? 'block.set' : 'block.delete', target: { bid }, payload: {} }] });
        const undoSubs = () => posted.filter(m => m.kind === 'submit').flatMap(m => (m as { subs: Submission[] }).subs);
        const cmdZ = () => document.dispatchEvent(new window.KeyboardEvent('keydown', { key: 'z', ctrlKey: true, bubbles: true, cancelable: true }));
        const base = [op(0, 'k-old', 'human:local', 'block.add', 'q'), op(1, 'k-mine', 'human:local', 'block.set', 'p')];
        posted.length = 0;
        cmdZ();
        post({ kind: 'history', history: { start: 0, head: 2, before: {}, ops: base } });
        post({ kind: 'acks', acks: undoSubs().map(s => ({ cid: s.cid, op: null, conflict: 'dead_block' })) });
        // An agent adds a block elsewhere: nothing changed for this undo, so ⌘Z moves past it.
        const agent = op(2, 'k-agent', 'agent:x', 'block.add', 'z');
        posted.length = 0;
        cmdZ();
        post({ kind: 'history', history: { start: 0, head: 3, before: {}, ops: [...base, agent] } });
        expect(undoSubs().map(s => s.batch)).toEqual(['u-k-old']);
        post({ kind: 'acks', acks: undoSubs().map(s => ({ cid: s.cid, op: 'k:8', conflict: null })) });
        // Bob restores the block (block.set's history entry names no blocks; its inverse does): the kind change may apply now.
        posted.length = 0;
        cmdZ();
        post({ kind: 'history', history: { start: 0, head: 4, before: {}, ops: [...base, agent, op(3, 'k-bob', 'human:bob', 'block.restore', 'p')] } });
        expect(undoSubs().map(s => s.batch)).toEqual(['u-k-mine']);
        post({ kind: 'acks', acks: undoSubs().map(s => ({ cid: s.cid, op: 'k:9', conflict: null })) });
    });

    it('offers a split undo refused not_adjacent again once someone removed a block', () => {
        const op = (pos: number, batch: string, actor: string, kind: string, bid: string): HistoryWindow['ops'][number] => ({ pos, id: `j:${pos}`,
            at: String(pos), actor, kind, batch, batch_first: pos, plan: null, caused_by: null, blocks: {},
            inverse: [{ kind: kind === 'block.split' ? 'block.merge' : 'block.restore', target: kind === 'block.split' ? { into: 'p', bid: 'n' } : { bid }, payload: {} }] });
        const undoSubs = () => posted.filter(m => m.kind === 'submit').flatMap(m => (m as { subs: Submission[] }).subs);
        const cmdZ = () => document.dispatchEvent(new window.KeyboardEvent('keydown', { key: 'z', ctrlKey: true, bubbles: true, cancelable: true }));
        const base = [op(0, 'j-old', 'human:local', 'block.add', 'q'), op(1, 'j-split', 'human:local', 'block.split', 'p')];
        posted.length = 0;
        cmdZ();
        post({ kind: 'history', history: { start: 0, head: 2, before: {}, ops: base } });
        expect(undoSubs().map(s => s.batch)).toEqual(['u-j-split']);
        post({ kind: 'acks', acks: undoSubs().map(s => ({ cid: s.cid, op: null, conflict: 'not_adjacent' })) });
        // Bob deletes y, the block between the halves; the delete names only y.
        posted.length = 0;
        cmdZ();
        post({ kind: 'history', history: { start: 0, head: 3, before: {}, ops: [...base, op(2, 'j-bob', 'human:bob', 'block.delete', 'y')] } });
        expect(undoSubs().map(s => s.batch)).toEqual(['u-j-split']);
        post({ kind: 'acks', acks: undoSubs().map(s => ({ cid: s.cid, op: 'j:9', conflict: null })) });
    });

    it('answers an undo even when the batch it sent never appears in the history window', async () => {
        posted.length = 0;
        const pm = document.querySelector('#app .ProseMirror') as HTMLElement;
        expect(pm).toBeTruthy();
        // A gesture: Enter, which is one recorded batch.
        pm.dispatchEvent(new window.KeyboardEvent('keydown', { key: 'Enter', keyCode: 13, bubbles: true, cancelable: true }));
        await sleep(450);                                                  // the settle timer flushes
        const submit = posted.find(m => m.kind === 'submit') as { subs: Submission[] } | undefined;
        expect(submit, 'the Enter gesture was submitted').toBeTruthy();
        const cids = submit!.subs.map(s => s.cid);
        // Undo: the page asks for the history window.
        document.dispatchEvent(new window.KeyboardEvent('keydown', { key: 'z', ctrlKey: true, bubbles: true, cancelable: true }));
        expect(posted.some(m => m.kind === 'history')).toBe(true);
        // The daemon refused the whole batch, so the window carries only an
        // earlier batch of this actor's, and the acks say so.
        post({ kind: 'acks', acks: cids.map(cid => ({ cid, op: null, conflict: 'authority' })) });
        const w: HistoryWindow = { start: 0, head: 1, before: {}, ops: [
            { pos: 0, id: 's:1', at: '1', actor: 'human:local', kind: 'text.insert', batch: 't-earlier', batch_first: 0, plan: null, caused_by: null,
              blocks: { p: { text: 'one two' } }, inverse: [{ kind: 'text.delete', target: { bid: 'p', path: 'text' }, payload: {} }] },
        ] };
        posted.length = 0;
        post({ kind: 'history', history: w });
        post({ kind: 'history', history: w });
        const undoSent = posted.some(m => m.kind === 'submit' && (m as { subs: Submission[] }).subs.some(s => s.batch.startsWith('u-')));
        expect(undoSent || /undo/i.test(statusLine()), 'either the undo went out or the person was told why not').toBe(true);
    });

    it('accepting a plan hands off the features it names, in the same batch', () => {
        post({ kind: 'projection', proj: proj([block('h', 'heading', 'Title'), block('p', 'paragraph', 'one two')], { head: 30,
            plans: [{ id: 'p-1', actor: 'agent:x', kind: 'edit', target: 'p', note: '', status: 'open', hands_off: ['h'] },
                    { id: 'p-2', actor: 'loop', kind: 'edit', target: 'p', note: '', status: 'open', hands_off: [] }] }) });
        posted.length = 0;
        const accept = Array.from(document.querySelectorAll('.codoc-btn')).find(b => b.textContent?.startsWith('Accept all')) as HTMLButtonElement;
        accept.click();
        const subs = posted.filter(m => m.kind === 'submit').flatMap(m => (m as { subs: Submission[] }).subs)
            .filter(s => s.kind === 'plan.accept' || s.kind === 'feature.handoff');
        expect(subs.map(s => [s.kind, s.target, s.payload])).toEqual([
            ['plan.accept', { pid: 'p-1' }, {}], ['plan.accept', { pid: 'p-2' }, {}],
            ['feature.handoff', { fid: 'h' }, {}]]);
        expect(new Set(subs.map(s => s.batch)).size).toBe(1);
    });

    // The daemon's lease is the one definition of realizing, and it reaches the
    // page as a phase. An older host also sent a `realizing` list; it changes nothing.
    // Beside a heading, only a build about to rewrite it is marked; every
    // other state is in the words, the outline and the ruler.
    it("draws each feature's phase as the projection says it", () => {
        post({ kind: 'projection', proj: proj([block('h', 'heading', 'Title'), block('p', 'paragraph', 'one two')],
            { head: 40, phases: { h: 'queued' } }), realizing: ['h'] });
        expect(Array.from(document.querySelectorAll('.codoc-marker'))
            .map(e => [...e.classList].find(c => c.startsWith('codoc-marker-')))).toEqual(['codoc-marker-queued']);
        expect(document.querySelector('.codoc-row[data-fid="h"] .codoc-dot')!.classList.contains('codoc-dot-queued')).toBe(true);
        expect(document.querySelector('.codoc-row[data-fid="h"] .codoc-dot svg')).not.toBeNull();          // the agent's clock
        expect(document.querySelector('.codoc-toolbar [aria-label="Build now"]')).not.toBeNull();
        post({ kind: 'projection', proj: proj([block('h', 'heading', 'Title'), block('p', 'paragraph', 'one two')],
            { head: 41, phases: { h: 'edited' } }) });
        expect(document.querySelectorAll('.codoc-marker').length).toBe(0);
    });

    it("⌘S hands off only the features with the viewer's own edits; a teammate's are drawn as theirs", () => {
        post({ kind: 'projection', proj: proj([block('h', 'heading', 'Title'), block('p', 'paragraph', 'one two'), block('g', 'heading', 'Other')],
            { head: 50, phases: { h: 'edited', g: 'edited' }, editors: { h: ['human:bob@x.org', 'human:local'], g: ['human:bob@x.org'] } }) });
        const handoff = document.querySelector('.codoc-toolbar .codoc-btn-human') as HTMLElement;
        expect([handoff.textContent, handoff.querySelector('.codoc-count')?.textContent]).toEqual(['Hand off1', '1']);
        const dot = (fid: string) => document.querySelector(`.codoc-row[data-fid="${fid}"] .codoc-dot`) as HTMLElement;
        expect(dot('h').classList.contains('is-theirs')).toBe(false);
        expect(dot('g').classList.contains('is-theirs')).toBe(true);
        expect(dot('g').title).toBe('bob’s edits, not handed off yet; your hand-off does not send them');
        expect(dot('g').textContent).toBe('');                             // an orange dot; whose, on hover
        // Go to a feature (⌘⇧O; in VS Code its keybinding sends the message):
        // every action and every feature, by name.
        post({ kind: 'go-to' });
        const pal = document.querySelector('.codoc-palette') as HTMLElement;
        expect(pal.hidden).toBe(false);
        const field = pal.querySelector('input') as HTMLInputElement;
        field.value = 'hand';
        field.dispatchEvent(new window.Event('input', { bubbles: true }));
        expect(Array.from(pal.querySelectorAll('.codoc-menu-item')).map(e => e.firstChild?.textContent)).toEqual(['Hand off your edits (1)']);
        field.value = 'oth';
        field.dispatchEvent(new window.Event('input', { bubbles: true }));
        expect(Array.from(pal.querySelectorAll('.codoc-menu-item')).map(e => e.firstChild?.textContent)).toEqual(['Other']);
        field.dispatchEvent(new window.KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true }));
        expect(pal.hidden).toBe(true);
        posted.length = 0;
        document.dispatchEvent(new window.KeyboardEvent('keydown', { key: 's', ctrlKey: true, bubbles: true, cancelable: true }));
        const subs = posted.filter(m => m.kind === 'submit').flatMap(m => (m as { subs: Submission[] }).subs);
        expect(subs.filter(s => s.kind === 'feature.handoff').map(s => s.target)).toEqual([{ fid: 'h' }]);
    });

    it('on a host with no terminal offers no Build now, and a thread’s Hand off is a plain hand-off', () => {
        post({ kind: 'status', status: { state: 'synced', actor: 'human:local', role: 'maintainer', terminal: false, doc_language: 'zh-Hans' } });
        expect(document.documentElement.lang).toBe('zh-Hans');
        const p = proj([block('h', 'heading', 'Title'), block('p', 'paragraph', 'one two'),
            { id: 'c1', kind: 'comment', level: 0, rank: 'z', head: 1, fields: { thread: 'c1', anchor: 'p', anchor_text: 'one',
              scope: 'code', status: 'open', body: { text: 'tighten this', spans: [],
              runs: [{ op: 'o', k0: 0, start: 0, end: 12, actor: 'human:local', at: '1', plan: null }] } } }],
            { head: 60, phases: { h: 'queued' } });
        (p.blocks[1].fields.text as TextField).spans.push({ kind: 'comment', attrs: { block: 'c1' }, start: 0, end: 3 });
        post({ kind: 'projection', proj: p });
        expect(document.querySelector('.codoc-toolbar [aria-label="Build now"]')).toBeNull();
        posted.length = 0;
        const build = Array.from(document.querySelectorAll('.codoc-card .codoc-btn')).find(b => b.textContent === 'Hand off') as HTMLButtonElement;
        build.click();
        expect(posted.map(m => m.kind)).toEqual(['submit']);
        expect((posted[0] as { subs: Submission[] }).subs.map(s => [s.kind, s.target, s.payload])).toEqual([['feature.handoff', { fid: 'h' }, {}]]);
    });

    const row = (fid: string) => document.querySelector(`.codoc-row[data-fid="${fid}"]`) as HTMLElement;

    it('marks a proposal with its icon, and a folded group with the most pressing mark inside it', () => {
        post({ kind: 'projection', proj: proj([block('g', 'heading', 'Group', 1), block('gp', 'paragraph', 'about'), block('c', 'heading', 'Child', 2),
                                               block('cp', 'paragraph', 'body'), block('d', 'heading', 'Other child', 2), block('dp', 'paragraph', 'more')],
            { head: 70, phases: { c: 'proposed', d: 'queued' } }) });
        expect(row('c').querySelector('.codoc-dot')!.classList.contains('codoc-dot-proposed')).toBe(true);
        expect(row('c').querySelector('.codoc-dot svg')).not.toBeNull();
        (row('g').querySelector('.codoc-fold') as HTMLElement).click();      // fold the group by hand
        expect(row('c').classList.contains('is-folded-away')).toBe(true);
        const g = row('g').querySelector('.codoc-dot') as HTMLElement;
        expect(g.classList.contains('codoc-dot-proposed')).toBe(true);       // the proposal outranks the agent's clock
        expect(g.title.startsWith('Inside: ')).toBe(true);
        (row('g').querySelector('.codoc-fold') as HTMLElement).click();
        expect(row('g').querySelector('.codoc-dot')!.classList.contains('codoc-dot-synced')).toBe(true);
    });

    it('indents each tree row by its depth in the tree, not by its level', () => {
        // B (H3) and C (H2) are both A's children: depth 1, whatever the gap.
        post({ kind: 'projection', proj: proj([block('a', 'heading', 'A'), block('b', 'heading', 'B', 3), block('c', 'heading', 'C', 2)], { head: 70 }) });
        expect(['a', 'b', 'c'].map(fid => row(fid).style.getPropertyValue('--codoc-depth'))).toEqual(['0', '1', '1']);
    });

    // A is a group (it has child headings and no code), so its words are
    // structure, not a request, and its row never reads edited; B is a feature.
    it("draws a rename in the tree from the page's own document, before any projection, as edited", async () => {
        expect(row('b').textContent).toBe('B');
        expect(row('b').querySelector('.codoc-dot')!.classList.contains('codoc-dot-synced')).toBe(true);
        post({ kind: 'find', replace: true });
        const inputs = document.querySelectorAll('.codoc-find .codoc-find-input') as NodeListOf<HTMLInputElement>;
        inputs[0].value = 'B';
        inputs[0].dispatchEvent(new window.Event('input', { bubbles: true }));
        inputs[1].value = 'Beta';
        (Array.from(document.querySelectorAll('.codoc-find .codoc-find-btn')).find(b => b.textContent === 'Replace') as HTMLButtonElement).click();
        expect(row('b').textContent).toBe('Beta');
        expect(row('b').querySelector('.codoc-dot')!.classList.contains('codoc-dot-edited')).toBe(true);
        expect(row('c').querySelector('.codoc-dot')!.classList.contains('codoc-dot-synced')).toBe(true);
        inputs[0].value = 'A';
        inputs[0].dispatchEvent(new window.Event('input', { bubbles: true }));
        inputs[1].value = 'Alpha';
        (Array.from(document.querySelectorAll('.codoc-find .codoc-find-btn')).find(b => b.textContent === 'Replace') as HTMLButtonElement).click();
        expect(row('a').textContent).toBe('Alpha');
        expect(row('a').querySelector('.codoc-dot')!.classList.contains('codoc-dot-synced')).toBe(true);
        posted.length = 0;
        await sleep(400);                                    // the outbox's settle, so no timer outlives the page
        expect(posted.map(m => m.kind)).toEqual(['submit']);
    });

    // A plan is reviewed one at a time, and the review survives everything
    // that is not the person: a projection that answers someone else's edit
    // puts the caret back, which must not close the card.
    it('keeps the plan under review through an adoption, and after a verdict leaves the view where it is', async () => {
        const plans = [{ id: 'pl1', actor: 'agent:claude-code', kind: 'edit', target: 'p', note: 'adds `x`', status: 'open', hands_off: ['h'] },
                       { id: 'pl2', actor: 'human:gh:theo', kind: 'edit', target: 'q', note: '', status: 'open' }];
        const claims = { h: [
            { bid: 'p', path: 'text', start: 4, end: 7, channel: 'plan' as const, stage: 'open' as const, actor: 'agent:claude-code', text: 'two', plan: 'pl1' },
            { bid: 'q', path: 'text', start: 0, end: 5, channel: 'plan' as const, stage: 'open' as const, actor: 'human:gh:theo', text: 'other', plan: 'pl2' }] };
        const page = (head: number, q = 'other') =>
            proj([block('h', 'heading', 'Title'), block('p', 'paragraph', 'one two'), block('q', 'paragraph', q)], { head, plans, claims });
        post({ kind: 'projection', proj: page(80) });
        const card = document.querySelector('.codoc-plan-card') as HTMLElement;
        const altBracket = () => document.dispatchEvent(new window.KeyboardEvent('keydown', { key: '‘', code: 'BracketRight', altKey: true, bubbles: true, cancelable: true }));
        altBracket();
        expect(card.hidden).toBe(false);
        expect(card.textContent).toContain('Claude');
        expect(card.querySelector('.codoc-note-code')?.textContent).toBe('x');
        post({ kind: 'projection', proj: page(81, 'other!') });          // someone else's edit elsewhere
        expect(card.hidden).toBe(false);
        expect(card.textContent).toContain('Claude');
        posted.length = 0;
        (Array.from(card.querySelectorAll('button')).find(b => b.textContent === 'Accept and hand off') as HTMLButtonElement).click();
        const subs = posted.filter(m => m.kind === 'submit').flatMap(m => (m as { subs: Submission[] }).subs);
        expect(subs.map(s => [s.kind, s.target])).toEqual([['plan.accept', { pid: 'pl1' }], ['feature.handoff', { fid: 'h' }]]);
        // jsdom lays nothing out, so no plan is "in view": the review ends and
        // the view stays put; ⌥] goes on to the next plan, in page order.
        expect(card.hidden).toBe(true);
        // The daemon answers the verdict: Claude's plan is no longer offered.
        post({ kind: 'projection', proj: proj([block('h', 'heading', 'Title'), block('p', 'paragraph', 'one two'), block('q', 'paragraph', 'other!')],
            { head: 82, plans: [plans[1]], claims: { h: [claims.h[1]] } }) });
        altBracket();
        expect(card.textContent).toContain('theo');
        expect(Array.from(card.querySelectorAll('button')).map(b => b.textContent)).toContain('Accept');
        // Its words under the pointer say nothing more while its card is open; once the review ends, they say who.
        // (This page's own edits from the tests above draw over q, so the words are set down by hand, as a paint is drawn.)
        const words = Object.assign(document.createElement('span'), { className: 'codoc-paint codoc-plan-open', textContent: 'other' });
        Object.assign(words.dataset, { tip: 'theo suggests this', plan: 'pl2' });
        document.querySelector('.codoc-page')!.append(words);
        const tip = document.querySelector('.codoc-tip') as HTMLElement;
        await sleep(850);                                               // ⌥] typed a character: the card holds back that long
        words.dispatchEvent(new window.MouseEvent('mouseover', { bubbles: true }));
        await sleep(300);
        expect(tip.hidden).toBe(true);
        document.dispatchEvent(new window.KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true }));
        expect(card.hidden).toBe(true);
        words.dispatchEvent(new window.MouseEvent('mouseover', { bubbles: true }));
        await sleep(300);
        expect(tip.hidden).toBe(false);
        expect(tip.textContent).toContain('theo');
        words.remove();
    });
});
