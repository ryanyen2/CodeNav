/** The editor's ProseMirror schema: one node per store block kind, a `kindBlock` card for any
 *  other kind, and the marks bold, code, link, cite and comment (docs/editor.md, section 2). */
import { Mark, Node, getSchema, mergeAttributes } from '@tiptap/core';
import Document from '@tiptap/extension-document';
import Text from '@tiptap/extension-text';
import type { Node as PMNode } from '@tiptap/pm/model';

import { fenceOf } from '../calc/markdown';
import { MAX_LEVEL, type Layout } from '../calc/projection';

export const clampLevel = (level: number): number => Math.min(MAX_LEVEL, Math.max(1, Math.round(level) || 1));

function idAttrs() {
    return {
        bid: {
            default: null,
            parseHTML: (el: HTMLElement) => el.getAttribute('data-bid'),
            renderHTML: (attrs: Record<string, unknown>) => (attrs.bid ? { 'data-bid': String(attrs.bid) } : {}),
        },
        head: {
            default: 0,
            parseHTML: (el: HTMLElement) => Number(el.getAttribute('data-head') || 0),
            renderHTML: (attrs: Record<string, unknown>) => ({ 'data-head': String(attrs.head ?? 0) }),
        },
    };
}

const levelAttr = () => ({
    default: 1,
    parseHTML: (el: HTMLElement) => clampLevel(Number(el.getAttribute('data-level') || 1)),
    renderHTML: (attrs: Record<string, unknown>) => ({ 'data-level': String(attrs.level ?? 1) }),
});

const Heading = Node.create({
    name: 'heading',
    group: 'block',
    content: 'inline*',
    defining: true,
    addAttributes() {
        return { ...idAttrs(), level: levelAttr() };
    },
    parseHTML() {
        return [{ tag: 'div[data-heading]' },
                ...[1, 2, 3, 4, 5, 6].map(level => ({ tag: `h${level}`, attrs: { level } }))];
    },
    renderHTML({ node, HTMLAttributes }) {
        return ['div', mergeAttributes(HTMLAttributes, { 'data-heading': '', class: `codoc-heading codoc-h${node.attrs.level}` }), 0];
    },
});

const Paragraph = Node.create({
    name: 'paragraph',
    group: 'block',
    content: 'inline*',
    addAttributes() {
        return idAttrs();
    },
    parseHTML() {
        return [{ tag: 'p' }];
    },
    renderHTML({ HTMLAttributes }) {
        return ['p', mergeAttributes(HTMLAttributes, { class: 'codoc-paragraph' }), 0];
    },
});

/** How deep an HTML list item sits: one level per enclosing list. */
function listDepth(el: HTMLElement): number {
    let depth = 0;
    for (let p = el.parentElement; p; p = p.parentElement) if (p.tagName === 'UL' || p.tagName === 'OL') depth++;
    return clampLevel(depth);
}

function listItem(name: 'bullet' | 'numbered', ordered: boolean) {
    return Node.create({
        name,
        group: 'block',
        content: 'inline*',
        addAttributes() {
            return { ...idAttrs(), level: levelAttr() };
        },
        parseHTML() {
            return [{ tag: `div[data-item="${name}"]` },
                    { tag: 'li', getAttrs: (el: HTMLElement) => ((el.parentElement?.tagName === 'OL') === ordered ? { level: listDepth(el) } : false) }];
        },
        renderHTML({ node, HTMLAttributes }) {
            return ['div', mergeAttributes(HTMLAttributes, { 'data-item': name, class: `codoc-item codoc-${name}`,
                                                             style: `--codoc-level: ${node.attrs.level}` }), 0];
        },
    });
}

/** A table, a diagram or a code block: its `source` field as plain lines. */
const Source = Node.create({
    name: 'source',
    group: 'block',
    content: 'text*',
    marks: '',
    code: true,
    defining: true,
    addAttributes() {
        return {
            ...idAttrs(),
            kind: { default: 'code', parseHTML: (el: HTMLElement) => el.getAttribute('data-source') || 'code' },
            lang: { default: null, parseHTML: (el: HTMLElement) => el.getAttribute('data-lang') },
            derived: { default: false, parseHTML: (el: HTMLElement) => el.hasAttribute('data-derived') },
        };
    },
    parseHTML() {
        return [{ tag: 'pre', preserveWhitespace: 'full' as const }];
    },
    renderHTML({ node, HTMLAttributes }) {
        const { kind, lang, derived } = node.attrs;
        const label = kind === 'code' ? (lang || 'code') : derived ? `${kind} (derived)` : kind;
        return ['pre', mergeAttributes(HTMLAttributes, {
            'data-source': kind, 'data-label': label, class: `codoc-source codoc-source-${kind}`,
            ...(lang ? { 'data-lang': lang } : {}), ...(derived ? { 'data-derived': '' } : {}),
        }), ['code', 0]];
    },
});

/** Any kind without a node type here (a plugin kind, a newer codoc's), drawn by card.ts. */
const KindBlock = Node.create({
    name: 'kindBlock',
    group: 'block',
    atom: true,
    selectable: false,
    draggable: false,
    addAttributes() {
        return {
            ...idAttrs(),
            kind: { default: '', parseHTML: (el: HTMLElement) => el.getAttribute('data-kind') ?? '',
                    renderHTML: (attrs: Record<string, unknown>) => ({ 'data-kind': String(attrs.kind ?? '') }) },
            fields: { default: {}, renderHTML: () => ({}) },
            layout: { default: { text: [], flow: true, export: true }, renderHTML: () => ({}) },
            // Read back from a copy, so a paste gets the block as its `codoc:` fence.
            fence: { default: null, parseHTML: (el: HTMLElement) => el.getAttribute('data-fence'), renderHTML: () => ({}) },
        };
    },
    parseHTML() { return [{ tag: 'div[data-kind]' }]; },
    renderHTML({ node, HTMLAttributes }) {
        return ['div', mergeAttributes(HTMLAttributes, { class: 'codoc-kind', 'data-kind': node.attrs.kind, 'data-fence': cardFence(node) })];
    },
});

/** A card node as its `codoc:` fence. */
export const cardFence = (node: PMNode): string =>
    (node.attrs.fence as string | null) ?? fenceOf(String(node.attrs.kind), node.attrs.fields as Record<string, unknown>, node.attrs.layout as Layout);

const Bold = Mark.create({
    name: 'bold',
    inclusive: true,
    parseHTML() { return [{ tag: 'strong' }, { tag: 'b' }]; },
    renderHTML({ HTMLAttributes }) { return ['strong', mergeAttributes(HTMLAttributes, { class: 'codoc-focus' }), 0]; },
});

const Code = Mark.create({
    name: 'code',
    inclusive: false,
    parseHTML() { return [{ tag: 'code' }]; },
    renderHTML({ HTMLAttributes }) { return ['code', mergeAttributes(HTMLAttributes, { class: 'codoc-code' }), 0]; },
});

const Link = Mark.create({
    name: 'link',
    inclusive: false,
    excludes: 'cite',
    addAttributes() {
        return { href: { default: '' } };
    },
    parseHTML() { return [{ tag: 'a[href]' }]; },
    renderHTML({ HTMLAttributes }) { return ['a', mergeAttributes(HTMLAttributes, { class: 'codoc-consult', rel: 'noopener' }), 0]; },
});

const Cite = Mark.create({
    name: 'cite',
    inclusive: false,
    excludes: 'link',
    addAttributes() {
        return { symbol: { default: '' } };
    },
    parseHTML() { return [{ tag: 'span[data-cite]' }]; },
    renderHTML({ mark, HTMLAttributes }) {
        return ['span', mergeAttributes(HTMLAttributes, { 'data-cite': '', class: 'codoc-cite', 'data-symbol': String(mark.attrs.symbol) }), 0];
    },
});

const Comment = Mark.create({
    name: 'comment',
    inclusive: false,
    addAttributes() {
        return { block: { default: '' } };
    },
    parseHTML() { return [{ tag: 'span[data-comment]' }]; },
    renderHTML({ mark, HTMLAttributes }) { return ['span', mergeAttributes(HTMLAttributes, { 'data-comment': mark.attrs.block, class: 'codoc-comment' }), 0]; },
});

export function codocSchema() {
    return getSchema([Document, Text, Heading, Paragraph, listItem('bullet', false), listItem('numbered', true), Source, KindBlock,
                      Bold, Code, Link, Cite, Comment]);
}
