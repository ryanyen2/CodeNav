// @vitest-environment jsdom
import { describe, expect, it } from 'vitest';

// The hub's stream opens before the page bundle loads, so an event can arrive
// before the page listens; the shim holds every message until the page posts
// `ready`, in order, or the first projection is lost and the page stays blank.
describe('the hub shim', () => {
    it('holds what the stream delivers until the page is ready, then delivers it in order', async () => {
        const listeners = new Map<string, (ev: MessageEvent) => void>();
        (globalThis as unknown as { EventSource: unknown }).EventSource = class {
            onerror: unknown = null;
            addEventListener(kind: string, fn: (ev: MessageEvent) => void) { listeners.set(kind, fn); }
            close() { /* nothing */ }
        };
        globalThis.fetch = (async () => new Response('{"ok": true}', { status: 200 })) as typeof fetch;
        await import('../../web/hub');
        const got: string[] = [];
        window.addEventListener('message', ev => got.push((ev.data as { kind: string }).kind));
        listeners.get('status')!(new MessageEvent('status', { data: JSON.stringify({ kind: 'status', status: {} }) }));
        listeners.get('projection')!(new MessageEvent('projection', { data: JSON.stringify({ kind: 'projection', proj: null }) }));
        await new Promise(r => setTimeout(r, 0));
        expect(got).toEqual([]);
        const api = (window as unknown as { acquireVsCodeApi: () => { postMessage(m: unknown): void } }).acquireVsCodeApi();
        api.postMessage({ kind: 'ready' });
        await new Promise(r => setTimeout(r, 0));
        expect(got).toEqual(['status', 'projection']);
        listeners.get('acks')!(new MessageEvent('acks', { data: JSON.stringify({ kind: 'acks', acks: [] }) }));
        await new Promise(r => setTimeout(r, 0));
        expect(got).toEqual(['status', 'projection', 'acks']);
    });
});
