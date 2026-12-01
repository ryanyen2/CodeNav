/**
 * wire.ts: the messages the editor page and its host exchange.
 *
 * The page (web/editor/app.ts) is one bundle that runs in two places. In VS
 * Code it is a webview and its host is the extension (host/provider.ts). On the
 * hub it is a browser tab and its host is `codoc serve`; web/hub.ts carries
 * the same messages over HTTP and SSE. Either host relays the daemon's
 * published files to the page and the page's submissions to the daemon's
 * inbox without interpreting them. The payload shapes are the daemon's own:
 * web/calc/projection.ts and web/calc/window.ts.
 *
 * Nothing here imports `vscode` or touches the DOM.
 */
import type { Ack, Projection, Submission } from './web/calc/projection';
import type { HistoryWindow } from './web/calc/window';

/** The file a citation's symbol is in, for its preview: `lines` start at line
 *  `first` (1-based; the whole file unless it is very long), and lines `from`
 *  to `to` are the symbol's own. */
export interface Peek {
    symbol: string;
    file: string;
    first: number;
    lines: string[];
    from: number;
    to: number;
    /** Lines of the symbol past the last one shown. */
    more: number;
}

export type HostToPage =
    /** `projection.json`. */
    | { kind: 'projection'; proj: Projection }
    /** `status.json` (the tree's language included, as the daemon resolved it), plus
     *  whether the host has a terminal (`terminal`: false on the hub), and on the hub the
     *  viewer's actor and role. */
    | { kind: 'status'; status: Record<string, unknown> }
    /** The daemon's answers to this client's submissions. */
    | { kind: 'acks'; acks: Ack[] }
    /** `history.json`, sent in reply to a `history` request. */
    | { kind: 'history'; history: HistoryWindow }
    /** A sentence for the status line: something the host could not do, and why. */
    | { kind: 'notice'; text: string }
    /** Open the find widget (the VS Code keybinding reaches the page this way). */
    | { kind: 'find'; replace: boolean }
    /** A VS Code keybinding the page cannot take itself (VS Code acts on every
     *  key pressed in a webview): show or hide the outline; go to a feature. */
    | { kind: 'outline' }
    | { kind: 'go-to' }
    /** The answer to a `peek`: null when the code could not be read or the symbol is not in it. */
    | { kind: 'peek'; symbol: string; peek: Peek | null };

export type PageToHost =
    /** The page has loaded and wants the projection and the status. */
    | { kind: 'ready' }
    /** Ops to append to this client's inbox. */
    | { kind: 'submit'; subs: Submission[] }
    | { kind: 'history' }
    /** Run `codoc realize` where the person can watch it. */
    | { kind: 'realize' }
    /** Open the code a citation names. */
    | { kind: 'open-cite'; symbol: string }
    /** Send back a few lines of the code a citation names. */
    | { kind: 'peek'; symbol: string }
    /** Set the language the tree is written in. */
    | { kind: 'set-language'; tag: string };
