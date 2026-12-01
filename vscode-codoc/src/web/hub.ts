/**
 * The page's host on the hub: defines `acquireVsCodeApi` so app.ts runs unchanged, POSTs the page's
 * messages to `/api/message`, and re-posts the `/api/events` stream (and POST replies) to the window.
 */
import type { HostToPage, PageToHost } from '../wire';

(() => {
    const w = window as unknown as { acquireVsCodeApi?: () => { postMessage(m: PageToHost): void; getState(): unknown; setState(s: unknown): void } };
    if (typeof w.acquireVsCodeApi === 'function') return;   // inside VS Code: the real one exists

    // The stream opens before the page bundle loads; hold messages until `ready`, or the first projection is lost.
    let held: HostToPage[] | null = [];
    const deliver = (m: HostToPage) => (held ? held.push(m) : window.postMessage(m, window.location.origin));
    const SIGNED_OUT: HostToPage = { kind: 'notice', text: 'your session ended; sign in again to send these edits' };
    let signedOut = false;

    w.acquireVsCodeApi = () => ({
        // Survives a reload of this tab, as a webview's state does.
        getState() {
            try { return JSON.parse(sessionStorage.getItem('codoc-page') ?? 'null'); } catch { return null; }
        },
        setState(s) {
            try { sessionStorage.setItem('codoc-page', JSON.stringify(s)); } catch { /* storage off: a reload forgets */ }
        },
        postMessage(m) {
            if (m.kind === 'ready' && held) {
                const waiting = held;
                held = null;
                for (const x of waiting) deliver(x);
            }
            void fetch('/api/message', {
                method: 'POST', credentials: 'same-origin',
                headers: { 'content-type': 'application/json', 'x-codoc-csrf': '1' },   // the hub refuses a POST without it
                body: JSON.stringify(m),
            }).then(async r => {
                if (r.status === 401) {
                    // Stay on the page: navigating to sign-in would lose the unsent words.
                    signedOut = true;
                    deliver(SIGNED_OUT);
                    return;
                }
                // Signed in again: reopen the stream the 401 closed.
                if (signedOut) { signedOut = false; listen(); }
                const body = await r.json().catch(() => null) as { kind?: string; error?: string } | null;
                if (r.ok && body && typeof body.kind === 'string') { deliver(body as HostToPage); return; }
                // 202 with `error`: the hub cannot do this one (it has no terminal).
                if (body && typeof body.error === 'string') deliver({ kind: 'notice', text: body.error });
                else if (!r.ok) console.warn('codoc hub refused', m, body);
            }).catch(err => console.warn('codoc hub unreachable', err));
        },
    });

    let es: EventSource | null = null;

    function listen(): void {
        es?.close();
        const stream = new EventSource('/api/events', { withCredentials: true });
        es = stream;
        for (const kind of ['projection', 'status', 'acks']) {
            stream.addEventListener(kind, ev => {
                try { deliver(JSON.parse((ev as MessageEvent).data)); } catch { /* torn event */ }
            });
        }
        // EventSource retries silently and hides the status, so ask whether the session ended.
        stream.onerror = () => {
            if (signedOut) return;
            void whoami().then(authenticated => {
                if (authenticated !== false) return;
                signedOut = true;
                deliver(SIGNED_OUT);
            });
        };
    }

    /** Whether the hub has a session for this viewer; undefined when it cannot be asked. */
    function whoami(): Promise<boolean | undefined> {
        return fetch('/api/whoami', { credentials: 'same-origin' })
            .then(r => r.json())
            .then((me: { authenticated?: boolean }) => !!me.authenticated)
            .catch(() => undefined);
    }

    listen();
    // A reader who signed in again elsewhere never writes, so ask on focus.
    window.addEventListener('focus', () => {
        if (!signedOut) return;
        void whoami().then(authenticated => { if (authenticated) { signedOut = false; listen(); } });
    });
})();
