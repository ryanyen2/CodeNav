/**
 * palette.ts: ⌘K with nothing selected. One field over everything the page
 * can do and every feature in the tree: type to narrow, the arrows to move,
 * Enter to run, Escape to leave. The bar keeps only what can be done now and
 * the rest sits in ⋯; this is where all of it can be found by name.
 */

export interface Entry {
    label: string;
    /** A quiet second line: a shortcut, or where a feature sits. */
    detail?: string;
    run: () => void;
}

const LIMIT = 12;

export class Palette {
    private readonly el: HTMLElement;
    private readonly input: HTMLInputElement;
    private readonly list: HTMLElement;
    private entries: () => Entry[] = () => [];
    private shown: Entry[] = [];
    private index = 0;

    constructor(host: HTMLElement) {
        this.el = document.createElement('div');
        this.el.className = 'codoc-pop codoc-palette';
        this.el.hidden = true;
        this.el.setAttribute('role', 'dialog');
        this.input = document.createElement('input');
        this.input.className = 'codoc-find-input';
        this.input.placeholder = 'Go to a feature or run a command';
        this.input.setAttribute('aria-label', 'Go to a feature or run a command');
        this.list = document.createElement('div');
        this.list.className = 'codoc-palette-list';
        this.list.setAttribute('role', 'listbox');
        this.el.append(this.input, this.list);
        host.append(this.el);
        this.input.addEventListener('input', () => { this.index = 0; this.render(); });
        this.input.addEventListener('keydown', ev => {
            if (ev.key === 'ArrowDown') { ev.preventDefault(); this.move(1); }
            else if (ev.key === 'ArrowUp') { ev.preventDefault(); this.move(-1); }
            else if (ev.key === 'Enter') { ev.preventDefault(); this.pick(this.shown[this.index]); }
            else if (ev.key === 'Escape') { ev.preventDefault(); ev.stopPropagation(); this.close(); }
        });
        this.input.addEventListener('blur', () => window.setTimeout(() => { if (!this.el.contains(document.activeElement)) this.close(); }, 0));
    }

    get open(): boolean { return !this.el.hidden; }

    show(entries: () => Entry[]): void {
        this.entries = entries;
        this.input.value = '';
        this.index = 0;
        this.el.hidden = false;
        this.render();
        this.input.focus({ preventScroll: true });
    }

    close(): void {
        if (this.el.hidden) return;
        this.el.hidden = true;
        this.after?.();
    }

    /** Called when the palette closes, to give the document its focus back. */
    after: (() => void) | null = null;

    private move(d: number): void {
        if (!this.shown.length) return;
        this.index = (this.index + d + this.shown.length) % this.shown.length;
        this.render(false);
    }

    /** Close first, which gives the document its focus back, then run: an
     *  entry that moves focus elsewhere (Find, the filter) still can. */
    private pick(e: Entry | undefined): void {
        if (!e) return;
        this.close();
        e.run();
    }

    /** The entries whose label holds every word typed, in their order of listing. */
    private render(filter = true): void {
        if (filter) {
            const words = this.input.value.toLowerCase().split(/\s+/).filter(Boolean);
            this.shown = this.entries().filter(e => words.every(w => e.label.toLowerCase().includes(w))).slice(0, LIMIT);
        }
        this.list.replaceChildren(...this.shown.map((e, i) => {
            const row = document.createElement('div');
            row.className = `codoc-menu-item${i === this.index ? ' is-active' : ''}`;
            row.setAttribute('role', 'option');
            row.append(e.label);
            if (e.detail) {
                const d = document.createElement('span');
                d.className = 'codoc-palette-detail';
                d.textContent = e.detail;
                row.append(d);
            }
            row.addEventListener('mousedown', ev => { ev.preventDefault(); this.pick(e); });
            // The pointer moves the one selected row, so only one row is ever filled.
            row.addEventListener('mousemove', () => { if (this.index !== i) { this.index = i; this.render(false); } });
            return row;
        }));
    }
}
