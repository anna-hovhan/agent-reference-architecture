/**
 * The model writes its answers in a small subset of Markdown: paragraphs, bullet and numbered
 * lists, the odd heading, **bold**, *italic* and `code`. This turns an answer into plain data the
 * page renders as React elements, so the text never reaches the page as HTML: a model (or a
 * document it quoted) cannot inject markup. Anything outside the subset stays literal text.
 * Citation markers such as [refunds-standard#0] are left as they are.
 */

export type Inline =
  | { kind: "text"; text: string }
  | { kind: "strong"; children: Inline[] }
  | { kind: "em"; children: Inline[] }
  | { kind: "code"; text: string };

export type Block =
  | { kind: "paragraph"; lines: Inline[][] }
  | { kind: "heading"; content: Inline[] }
  | { kind: "code"; text: string }
  | { kind: "list"; ordered: boolean; start: number; items: Inline[][] };

const BULLET = /^\s*[-*•]\s+(.*)$/;
const NUMBERED = /^\s*(\d{1,3})[.)]\s+(.*)$/;
const HEADING = /^ {0,3}#{1,6}[ \t]+(\S.*?)(?:[ \t]+#+)?$/;
const FENCE = /^ {0,3}(```|~~~)/;
// How far ahead a mark looks for its closing pair: bounds the work on text full of stray stars.
const CLOSE_WINDOW = 400;

/** Split an answer into blocks. A blank line ends a paragraph; a list runs on across blank
 * lines while the next line is another item of the same kind, so a spaced-out numbered list keeps
 * its numbering. A list starts at its first item, even without a blank line before it. */
export function parseAnswer(text: string): Block[] {
  const blocks: Block[] = [];
  let paragraph: string[] = [];
  let list: { ordered: boolean; start: number; items: string[] } | null = null;
  let blankSinceItem = false;

  const flushParagraph = () => {
    if (paragraph.length) blocks.push({ kind: "paragraph", lines: paragraph.map(parseInline) });
    paragraph = [];
  };
  const flushList = () => {
    if (list) {
      blocks.push({ kind: "list", ordered: list.ordered, start: list.start, items: list.items.map(parseInline) });
    }
    list = null;
    blankSinceItem = false;
  };

  let fence: { marker: string; lines: string[] } | null = null;

  for (const raw of text.replace(/\r\n?/g, "\n").split("\n")) {
    const line = raw.trimEnd();
    // Inside a fenced code block every line is literal until the closing fence.
    if (fence) {
      if (line.trim().startsWith(fence.marker)) {
        blocks.push({ kind: "code", text: fence.lines.join("\n") });
        fence = null;
      } else {
        fence.lines.push(raw);
      }
      continue;
    }
    const open = FENCE.exec(line);
    if (open) {
      flushParagraph();
      flushList();
      fence = { marker: open[1], lines: [] };
      continue;
    }
    if (!line.trim()) {
      flushParagraph();
      if (list) blankSinceItem = true;
      continue;
    }
    const heading = HEADING.exec(line);
    if (heading) {
      flushParagraph();
      flushList();
      blocks.push({ kind: "heading", content: parseInline(heading[1]) });
      continue;
    }
    const bullet = BULLET.exec(line);
    let numbered = bullet ? null : NUMBERED.exec(line);
    // As in Markdown, a number only interrupts a running paragraph when it is 1, so a sentence
    // that wraps onto "5. business days" stays a sentence.
    if (numbered && paragraph.length && numbered[1] !== "1") numbered = null;
    if (bullet || numbered) {
      const ordered = Boolean(numbered);
      const content = numbered ? numbered[2] : bullet![1];
      flushParagraph();
      if (!list || list.ordered !== ordered) {
        flushList();
        list = { ordered, start: numbered ? Number(numbered[1]) : 1, items: [] };
      }
      list.items.push(content);
      blankSinceItem = false;
      continue;
    }
    if (list && !blankSinceItem) {
      // A line under a list item without a marker continues that item.
      list.items[list.items.length - 1] += ` ${line.trim()}`;
      continue;
    }
    flushList();
    paragraph.push(line);
  }
  if (fence) blocks.push({ kind: "code", text: fence.lines.join("\n") });
  flushParagraph();
  flushList();
  return blocks;
}

/** Inline marks: `code` first (its content stays literal), then **bold**, then *italic*. A mark
 * with no closing pair stays as typed. Underscores are never emphasis: ids like issue_refund and
 * staff_ticket are common in these answers. */
export function parseInline(text: string): Inline[] {
  const out: Inline[] = [];
  const push = (node: Inline) => {
    const last = out[out.length - 1];
    if (node.kind === "text" && last?.kind === "text") last.text += node.text;
    else if (node.kind !== "text" || node.text) out.push(node);
  };

  // A mark opens after a space, punctuation or the start, and closes before one of those or the
  // end, so 2*3*4 and snake_case stay as typed.
  const edgeBefore = (k: number) => k === 0 || !/[\p{L}\p{N}]/u.test(text[k - 1]);
  const edgeAfter = (k: number) => k >= text.length || !/[\p{L}\p{N}]/u.test(text[k]);

  const closer = (mark: string, from: number) => {
    const end = text.indexOf(mark, from);
    return end !== -1 && end - from <= CLOSE_WINDOW ? end : -1;
  };

  let i = 0;
  while (i < text.length) {
    // A backslash before a mark character keeps that character literal.
    if (text[i] === "\\" && i + 1 < text.length && "\\`*_#[]-".includes(text[i + 1])) {
      push({ kind: "text", text: text[i + 1] });
      i += 2;
      continue;
    }
    if (text.startsWith("***", i) && edgeBefore(i)) {
      const end = closer("***", i + 3);
      if (end > i + 3 && !/\s/.test(text[i + 3]) && !/\s/.test(text[end - 1]) && edgeAfter(end + 3)) {
        push({ kind: "strong", children: [{ kind: "em", children: parseInline(text.slice(i + 3, end)) }] });
        i = end + 3;
        continue;
      }
    }
    if (text[i] === "`") {
      const end = closer("`", i + 1);
      if (end > i + 1) {
        push({ kind: "code", text: text.slice(i + 1, end) });
        i = end + 1;
        continue;
      }
    }
    if (text.startsWith("**", i) && edgeBefore(i)) {
      const end = closer("**", i + 2);
      if (end > i + 2 && !/\s/.test(text[i + 2]) && !/\s/.test(text[end - 1]) && edgeAfter(end + 2)) {
        push({ kind: "strong", children: parseInline(text.slice(i + 2, end)) });
        i = end + 2;
        continue;
      }
    }
    if (text[i] === "*" && text[i + 1] !== "*" && edgeBefore(i)) {
      const end = findSingleStar(text, i + 1);
      if (end > i + 1 && !/\s/.test(text[i + 1]) && !/\s/.test(text[end - 1]) && edgeAfter(end + 1)) {
        push({ kind: "em", children: parseInline(text.slice(i + 1, end)) });
        i = end + 1;
        continue;
      }
    }
    push({ kind: "text", text: text[i] });
    i += 1;
  }
  return out;
}

function findSingleStar(text: string, from: number): number {
  for (let j = from; j < Math.min(text.length, from + CLOSE_WINDOW); j++) {
    if (text[j] === "*" && text[j + 1] !== "*" && text[j - 1] !== "*") return j;
  }
  return -1;
}
