/**
 * Ids a page mints: block ids, batch ids (the undo unit) and client ids. The daemon drops a client
 * id it has already seen from this client, so the `page` prefix keeps two pages from colliding.
 */
const page = Math.random().toString(36).slice(2, 8);
let seq = 0;

export const newBid = (): string => `b-${Math.random().toString(16).slice(2, 14).padEnd(12, '0')}`;
export const newBatch = (): string => `t-${Math.random().toString(16).slice(2, 14)}`;
export const newCid = (): string => `ide-${page}-${Date.now().toString(36)}-${(seq++).toString(36)}`;

/** An id as a quoted CSS attribute value. Ids come from clients, so every non-`[\w-]` character is hex-escaped. */
export const attr = (id: string): string =>
    `"${id.replace(/[^\w-]/gu, c => `\\${c.codePointAt(0)!.toString(16)} `)}"`;
