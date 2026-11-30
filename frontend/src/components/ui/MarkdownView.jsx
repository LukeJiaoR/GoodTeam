/**
 * [INPUT]: 接收对话和项目概览的 Markdown，使用 ChatRichContent 渲染交互内容。
 * [OUTPUT]: 渲染 Markdown，在可回答的消息中支持选择题表单。
 * [POS]: 工作台和项目概览共用的 Markdown 分块和行内渲染器。
 * [PROTOCOL]: Update this header on change, then check AGENTS.md
 */
import { useMemo, useState } from 'react';
import { Check, Copy } from 'lucide-react';
import ChatRichContent, { InteractiveTable } from './ChatRichContent';
import { parseChatRichContent } from './chatRichContentParser';
import { groupMarkdownChoices } from './markdownChoiceLists';

const OPENING_FENCE = /^(`{3,})([^`]*)$/;
const HORIZONTAL_RULE = /^(\*\*\*|---|___)$/;
const LIST_ITEM = /^([ \t]*)([-*+]|\d+\.)\s+(.*)$/;
const TEXT_TAGS = { paragraph: 'p', blockquote: 'blockquote' };
const INLINE_EMPHASIS = [
  ['**', 'strong', 'md-bold'],
  ['*', 'em', 'md-italic'],
  ['~~', 'del', 'md-del'],
];

function tableCells(line) {
  const text = line?.trim();
  if (!text?.startsWith('|') || !text.endsWith('|')) return null;
  return text.slice(1, -1).split('|').map((cell) => cell.trim());
}

function tableHeader(lines, index) {
  const cells = tableCells(lines[index]);
  return cells && tableCells(lines[index + 1])?.every((cell) => /^:?-+:?$/.test(cell)) ? cells : null;
}

function endsParagraph(lines, index) {
  const text = lines[index].trim();
  return !text || text.startsWith('#') || text.startsWith('>') ||
    OPENING_FENCE.test(text) || HORIZONTAL_RULE.test(text) ||
    LIST_ITEM.test(lines[index].trimStart()) || Boolean(tableHeader(lines, index));
}

function renderInlineMarkdown(text) {
  if (!text) return null;
  const tokenRegex = /(`[^`]+`|\*\*[^*]+\*\*|\*[^*]+\*|~~[^~]+~~|\[[^\]]+\]\([^)]+\))/g;
  const parts = text.split(tokenRegex);

  return parts.map((part, index) => {
    if (!part) return null;

    // Inline code
    if (part.startsWith('`') && part.endsWith('`') && part.length >= 2) {
      return (
        <code key={index} className="md-inline-code">
          {part.slice(1, -1)}
        </code>
      );
    }

    for (const [marker, Tag, className] of INLINE_EMPHASIS) {
      if (part.length >= 2 * marker.length && part.startsWith(marker) && part.endsWith(marker)) {
        const inner = part.slice(marker.length, -marker.length);
        return <Tag key={index} className={className}>{renderInlineMarkdown(inner)}</Tag>;
      }
    }

    // Links: [label](url)
    const linkMatch = part.match(/^\[([^\]]+)\]\(([^)]+)\)$/);
    if (linkMatch) {
      const [, label, url] = linkMatch;
      return (
        <a
          key={index}
          href={url}
          target="_blank"
          rel="noopener noreferrer"
          className="md-link"
        >
          {label}
        </a>
      );
    }

    return part;
  });
}

/**
 * Parses markdown blocks and returns structured AST items.
 */
function parseMarkdownBlocks(markdown) {
  if (!markdown || typeof markdown !== 'string') return [];

  const rawLines = markdown.split('\n');
  const blocks = [];
  let i = 0;

  while (i < rawLines.length) {
    const line = rawLines[i];
    const trimmed = line.trim();

    // 1. Fenced Code Block
    const openingFence = trimmed.match(OPENING_FENCE);
    if (openingFence) {
      const lang = openingFence[2].trim();
      const closingFence = new RegExp('^`{' + openingFence[1].length + ',}\\s*$');
      const codeLines = [];
      i++;
      while (i < rawLines.length && !closingFence.test(rawLines[i].trim())) {
        codeLines.push(rawLines[i]);
        i++;
      }
      i++; // skip closing ```
      blocks.push({
        type: 'code',
        lang: lang || 'text',
        content: codeLines.join('\n'),
      });
      continue;
    }

    // 2. Empty line
    if (!trimmed) {
      i++;
      continue;
    }

    // 3. Headings (# H1 - ###### H6)
    const headingMatch = line.match(/^(#{1,6})\s+(.*)$/);
    if (headingMatch) {
      const level = headingMatch[1].length;
      const content = headingMatch[2].trim();
      blocks.push({
        type: 'heading',
        level,
        content,
      });
      i++;
      continue;
    }

    // 4. Horizontal Rule
    if (HORIZONTAL_RULE.test(trimmed)) {
      blocks.push({ type: 'hr' });
      i++;
      continue;
    }

    // 5. Blockquote
    if (line.startsWith('>')) {
      const quoteLines = [];
      while (i < rawLines.length && rawLines[i].startsWith('>')) {
        quoteLines.push(rawLines[i].replace(/^>\s?/, ''));
        i++;
      }
      blocks.push({
        type: 'blockquote',
        content: quoteLines.join('\n'),
      });
      continue;
    }

    // 6. GFM Table (| col1 | col2 | followed by separator |---|---|)
    const headers = tableHeader(rawLines, i);
    if (headers) {
      i += 2;
      const rows = [];
      while (i < rawLines.length) {
        const cells = tableCells(rawLines[i]);
        if (!cells) break;
        rows.push(cells);
        i++;
      }
      blocks.push({ type: 'table', headers, rows });
      continue;
    }

    // 7. Lists: retain indentation and marker kind instead of flattening a plan.
    if (LIST_ITEM.test(line)) {
      const lists = [];
      const stack = [];
      while (i < rawLines.length && rawLines[i].trim()) {
        const currentLine = rawLines[i];
        const match = currentLine.match(LIST_ITEM);
        const indent = currentLine.match(/^[ \t]*/)[0].replace(/\t/g, '    ').length;
        if (!match) {
          // A continuation belongs to the nearest containing item, not whichever
          // deeply nested item happened to precede it.
          while (stack.length && indent <= stack.at(-1).indent) stack.pop();
          if (!stack.length) break;
          const item = stack.at(-1).list.items.at(-1);
          if (item.children.length) {
            const previous = item.children.at(-1);
            if (previous.type === 'continuation') previous.content += `\n${currentLine.trim()}`;
            else item.children.push({ type: 'continuation', content: currentLine.trim() });
          } else item.content += `\n${currentLine.trim()}`;
          i++;
          continue;
        }

        const ordered = /^\d+\./.test(match[2]);
        while (stack.length && indent < stack.at(-1).indent) stack.pop();
        if (stack.length && indent === stack.at(-1).indent && ordered !== stack.at(-1).list.ordered) {
          stack.pop();
        }
        if (!stack.length || indent > stack.at(-1).indent) {
          const list = { type: 'list', ordered, start: ordered ? Number.parseInt(match[2], 10) : undefined, items: [] };
          const parent = stack.at(-1)?.list.items.at(-1);
          (parent ? parent.children : lists).push(list);
          stack.push({ indent, list });
        }
        let content = match[3];
        let checked = null;
        const taskMatch = content.match(/^\[([ xX])\]\s+(.*)$/);
        if (taskMatch) {
          checked = taskMatch[1].toLowerCase() === 'x';
          content = taskMatch[2];
        }
        stack.at(-1).list.items.push({ isOrdered: ordered, checked, content, children: [] });
        i++;
      }
      blocks.push(...lists);
      continue;
    }

    // 8. Paragraph
    const paraLines = [line];
    i++;
    while (i < rawLines.length && !endsParagraph(rawLines, i)) {
      paraLines.push(rawLines[i]);
      i++;
    }
    blocks.push({
      type: 'paragraph',
      content: paraLines.join('\n'),
    });
  }

  return blocks;
}

function MarkdownList({ block }) {
  const ListTag = block.ordered ? 'ol' : 'ul';
  return (
    <ListTag start={block.ordered ? block.start : undefined} className={`md-list ${block.ordered ? 'md-ol' : 'md-ul'}`}>
      {block.items.map((item, index) => (
        <li key={index} className={item.checked !== null ? 'md-task-item' : 'md-list-item'}>
          {item.checked !== null && (
            <input type="checkbox" checked={item.checked} readOnly className="md-task-checkbox" />
          )}
          <div>
            <span className={item.checked ? 'md-task-done' : undefined}>
              {renderInlineMarkdown(item.content)}
            </span>
            {item.children.map((child, childIndex) => child.type === 'continuation'
              ? <div key={childIndex}>{renderInlineMarkdown(child.content)}</div>
              : <MarkdownList key={childIndex} block={child} />)}
          </div>
        </li>
      ))}
    </ListTag>
  );
}

function CodeBlock({ lang, content }) {
  const [copied, setCopied] = useState(false);

  const handleCopy = async () => {
    try {
      await navigator.clipboard.writeText(content);
      setCopied(true);
      setTimeout(() => setCopied(false), 2000);
    } catch {
      // ignore clipboard error
    }
  };

  return (
    <div className="md-code-block">
      <div className="md-code-header">
        <span className="md-code-lang">{lang || 'text'}</span>
        <button
          type="button"
          className="md-code-copy-btn"
          onClick={handleCopy}
          title="Copy code"
        >
          {copied ? <Check size={13} color="#34d399" /> : <Copy size={13} />}
          <span>{copied ? 'Copied' : 'Copy'}</span>
        </button>
      </div>
      <pre className="md-code-content">
        <code>{content}</code>
      </pre>
    </div>
  );
}

export default function MarkdownView({ content, interactive = false, language = 'en', renderChoices }) {
  const acceptsChoices = Boolean(renderChoices);
  const blocks = useMemo(() => {
    const parsed = parseMarkdownBlocks(content);
    return acceptsChoices ? groupMarkdownChoices(parsed) : parsed;
  }, [content, acceptsChoices]);

  if (!content) return null;

  return (
    <div className="md-renderer">
      {blocks.map((block, idx) => {
        switch (block.type) {
          case 'choices':
            return renderChoices(block.questions, idx);
          case 'heading':
          case 'paragraph':
          case 'blockquote': {
            const Tag = block.type === 'heading' ? `h${block.level}` : TEXT_TAGS[block.type];
            return <Tag key={idx} className={`md-${Tag}`}>{renderInlineMarkdown(block.content)}</Tag>;
          }
          case 'code': {
            const rich = interactive && block.lang === 'goodteam-ui' ? parseChatRichContent(block.content) : null;
            if (rich) return <ChatRichContent key={`${idx}:${block.content}`} value={rich} language={language} renderCell={renderInlineMarkdown} />;
            return <CodeBlock key={idx} lang={block.lang} content={block.content} />;
          }
          case 'table': {
            if (interactive) return <InteractiveTable key={`${idx}:${JSON.stringify(block)}`} headers={block.headers} rows={block.rows} language={language} renderCell={renderInlineMarkdown} />;
            return (
              <div key={idx} className="md-table-wrap">
                <table className="md-table">
                  <thead>
                    <tr>
                      {block.headers.map((h, hIdx) => (
                        <th key={hIdx}>{renderInlineMarkdown(h)}</th>
                      ))}
                    </tr>
                  </thead>
                  <tbody>
                    {block.rows.map((row, rIdx) => (
                      <tr key={rIdx}>
                        {row.map((cell, cIdx) => (
                          <td key={cIdx}>{renderInlineMarkdown(cell)}</td>
                        ))}
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            );
          }
          case 'list': {
            return <MarkdownList key={idx} block={block} />;
          }
          case 'hr': {
            return <hr key={idx} className="md-hr" />;
          }
          default:
            return null;
        }
      })}
    </div>
  );
}
