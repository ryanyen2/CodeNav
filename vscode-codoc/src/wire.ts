/** Messages between the editor page and its host: host/provider.ts in VS Code, web/hub.ts on the hub. */
import type { Ack, Projection, Submission } from './web/calc/projection';
import type { HistoryWindow } from './web/calc/window';

/** A citation's file for its preview: `lines` start at line `first` (1-based); `from`..`to` are the symbol's. */
export interface Peek {
    symbol: string;
    file: string;
    first: number;
    lines: string[];
    from: number;
    to: number;
}

export type HostToPage =
    | { kind: 'projection'; proj: Projection }
    /** `status.json`, plus `terminal` (false on the hub) and, on the hub, the viewer's actor and role. */
    | { kind: 'status'; status: Record<string, unknown> }
    | { kind: 'acks'; acks: Ack[] }
    /** `history.json`, in reply to `history`. */
    | { kind: 'history'; history: HistoryWindow }
    /** Something the host could not do, and why. */
    | { kind: 'notice'; text: string }
    /** VS Code keybindings the webview cannot take itself. */
    | { kind: 'find'; replace: boolean }
    | { kind: 'outline' }
    | { kind: 'go-to' }
    /** null when the code could not be read or the symbol is not in it. */
    | { kind: 'peek'; symbol: string; peek: Peek | null };

export type PageToHost =
    /** Loaded: send the projection and the status. */
    | { kind: 'ready' }
    /** Ops to append to this client's inbox. */
    | { kind: 'submit'; subs: Submission[] }
    | { kind: 'history' }
    /** Run `codoc realize` in a terminal. */
    | { kind: 'realize' }
    | { kind: 'open-cite'; symbol: string }
    | { kind: 'peek'; symbol: string }
    | { kind: 'set-language'; tag: string };
