"use strict";
Object.defineProperty(exports, "__esModule", { value: true });
exports.parseInline = parseInline;
exports.parseMarkdown = parseMarkdown;
const INLINE_TOKEN_SOURCE = '(`[^`]+`|\\*\\*[^*]+\\*\\*|__[^_]+__|\\[[^\\]]+\\]\\([^)]+\\))';
function textNode(text) {
    return { type: 'text', text };
}
function sanitizeLink(label, url) {
    const cleanUrl = String(url || '').trim();
    const lower = cleanUrl.toLowerCase();
    if (!cleanUrl || lower.startsWith('javascript:') || lower.startsWith('data:')) {
        return label;
    }
    return `${label}（${cleanUrl}）`;
}
/** 行内解析：粗体 / 行内代码 / 链接（链接仅文本展示，不生成可跳转锚点）。 */
function parseInline(source) {
    const text = String(source || '');
    const nodes = [];
    let cursor = 0;
    // 每次调用独立正则实例：parseInline 递归解析粗体时不会污染外层匹配游标。
    const pattern = new RegExp(INLINE_TOKEN_SOURCE, 'g');
    let match = pattern.exec(text);
    while (match) {
        if (match.index > cursor) {
            nodes.push(textNode(text.slice(cursor, match.index)));
        }
        const token = match[0];
        if (token.startsWith('`') && token.endsWith('`') && token.length > 2) {
            nodes.push({
                name: 'span',
                attrs: { class: 'cq-md-inline-code' },
                children: [textNode(token.slice(1, -1))],
            });
        }
        else if ((token.startsWith('**') && token.endsWith('**') && token.length > 4)
            || (token.startsWith('__') && token.endsWith('__') && token.length > 4)) {
            nodes.push({
                name: 'strong',
                children: parseInline(token.slice(2, -2)),
            });
        }
        else if (token.startsWith('[')) {
            const linkMatch = /^\[([^\]]+)\]\(([^)]+)\)$/.exec(token);
            if (linkMatch) {
                nodes.push(textNode(sanitizeLink(linkMatch[1], linkMatch[2])));
            }
            else {
                nodes.push(textNode(token));
            }
        }
        else {
            nodes.push(textNode(token));
        }
        cursor = match.index + token.length;
        match = pattern.exec(text);
    }
    if (cursor < text.length) {
        nodes.push(textNode(text.slice(cursor)));
    }
    return nodes;
}
function splitTableRow(line) {
    let value = String(line || '').trim();
    if (value.startsWith('|')) {
        value = value.slice(1);
    }
    if (value.endsWith('|')) {
        value = value.slice(0, -1);
    }
    return value.split('|').map((cell) => cell.trim());
}
function isTableSeparator(line) {
    if (!line || !line.includes('-') || !line.includes('|')) {
        return false;
    }
    const cells = splitTableRow(line);
    return cells.length > 0 && cells.every((cell) => /^:?-{2,}:?$/.test(cell));
}
function isBlockStart(lines, index) {
    const line = lines[index] || '';
    if (!line.trim()) {
        return true;
    }
    if (/^\s*```/.test(line)) {
        return true;
    }
    if (/^\s{0,3}#{1,4}\s+/.test(line)) {
        return true;
    }
    if (/^\s{0,3}>\s?/.test(line)) {
        return true;
    }
    if (/^\s{0,3}([-*+]|\d+[.)])\s+/.test(line)) {
        return true;
    }
    if (/^\s{0,3}([-*_])\1{2,}\s*$/.test(line)) {
        return true;
    }
    if (line.includes('|') && index + 1 < lines.length && isTableSeparator(lines[index + 1] || '')) {
        return true;
    }
    return false;
}
/** 把 Markdown 文本解析为安全渲染块。 */
function parseMarkdown(source) {
    const lines = String(source || '').replace(/\r\n?/g, '\n').split('\n');
    const blocks = [];
    let index = 0;
    while (index < lines.length) {
        const line = lines[index] || '';
        if (!line.trim()) {
            index += 1;
            continue;
        }
        const fence = /^\s*```([\w-]*)\s*$/.exec(line);
        if (fence) {
            const lang = fence[1] || '';
            const codeLines = [];
            index += 1;
            while (index < lines.length && !/^\s*```/.test(lines[index] || '')) {
                codeLines.push(lines[index] || '');
                index += 1;
            }
            if (index < lines.length) {
                index += 1;
            }
            blocks.push({ type: 'code', lang, code: codeLines.join('\n') });
            continue;
        }
        const heading = /^\s{0,3}(#{1,4})\s+(.*)$/.exec(line);
        if (heading) {
            blocks.push({
                type: 'heading',
                level: heading[1].length,
                nodes: parseInline(heading[2].trim()),
            });
            index += 1;
            continue;
        }
        if (line.includes('|')
            && index + 1 < lines.length
            && isTableSeparator(lines[index + 1] || '')) {
            const headers = splitTableRow(line).map((cell) => ({ text: cell, nodes: parseInline(cell) }));
            index += 2;
            const rows = [];
            while (index < lines.length && (lines[index] || '').includes('|')) {
                const rowLine = lines[index] || '';
                if (!rowLine.trim()) {
                    break;
                }
                const cells = splitTableRow(rowLine);
                rows.push(cells.map((cell) => ({ text: cell, nodes: parseInline(cell) })));
                index += 1;
            }
            blocks.push({ type: 'table', headers, rows });
            continue;
        }
        if (/^\s{0,3}>\s?/.test(line)) {
            const quoteLines = [];
            while (index < lines.length && /^\s{0,3}>\s?/.test(lines[index] || '')) {
                quoteLines.push((lines[index] || '').replace(/^\s{0,3}>\s?/, ''));
                index += 1;
            }
            blocks.push({ type: 'quote', nodes: parseInline(quoteLines.join('\n')) });
            continue;
        }
        const listMatch = /^\s{0,3}([-*+]|\d+[.)])\s+(.*)$/.exec(line);
        if (listMatch) {
            const ordered = /\d/.test(listMatch[1]);
            const items = [];
            while (index < lines.length) {
                const current = lines[index] || '';
                const itemMatch = ordered
                    ? /^\s{0,3}\d+[.)]\s+(.*)$/.exec(current)
                    : /^\s{0,3}[-*+]\s+(.*)$/.exec(current);
                if (!itemMatch) {
                    break;
                }
                items.push({
                    name: 'li',
                    children: parseInline(itemMatch[1]),
                });
                index += 1;
            }
            blocks.push({
                type: 'list',
                ordered,
                listNodes: [{
                        name: ordered ? 'ol' : 'ul',
                        attrs: { class: 'cq-md-list' },
                        children: items,
                    }],
            });
            continue;
        }
        if (/^\s{0,3}([-*_])\1{2,}\s*$/.test(line)) {
            index += 1;
            continue;
        }
        const paraLines = [line];
        index += 1;
        while (index < lines.length && !isBlockStart(lines, index)) {
            paraLines.push(lines[index] || '');
            index += 1;
        }
        blocks.push({
            type: 'paragraph',
            nodes: parseInline(paraLines.join('\n')),
        });
    }
    return blocks;
}
