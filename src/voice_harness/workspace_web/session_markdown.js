// Render Markdown as DOM nodes with text-only content.
const rendered = new WeakMap();
const word = /[\p{L}\p{N}]/u;

const linkLabel = /\[((?:\\[^\n]|[^\[\]\\\n])*)\]\([ \t]*/y;
const linkTarget = /<([^<>\n]+)>|((?:\\[^\n]|[^()\s\\]|\([^()\n]*\))+)/y;
const linkEnd = /(?:[ \t]+(?:"[^"\n]*"|'[^'\n]*'))?[ \t]*\)/y;
const autolink = /<(https?:\/\/[^<>\s]+)>/iy;
const bareUrl = /https?:\/\/[^\s<>"'\\\x60]+/iy;
const wikiLink = /\[\[([^\[\]\n]+)\]\]/y;

function readWikiLink(text, index) {
  wikiLink.lastIndex = index;
  const match = wikiLink.exec(text);
  if (!match) return null;
  const split = match[1].indexOf("|");
  const destination = (split < 0 ? match[1] : match[1].slice(0, split)).trim();
  const alias = split < 0 ? "" : match[1].slice(split + 1).trim();
  return destination && { destination, label: alias || destination, literal: !alias, wiki: true, end: wikiLink.lastIndex };
}

function readLink(text, index) {
  if (text[index] === "<") {
    autolink.lastIndex = index;
    const match = autolink.exec(text);
    return match && { label: match[1], destination: match[1], end: autolink.lastIndex, literal: true };
  }
  if (text[index - 1] === "!") return null;
  linkLabel.lastIndex = index;
  const label = linkLabel.exec(text);
  if (!label) return null;
  linkTarget.lastIndex = linkLabel.lastIndex;
  const target = linkTarget.exec(text);
  if (!target) return null;
  linkEnd.lastIndex = linkTarget.lastIndex;
  if (!linkEnd.test(text)) return null;
  return { label: label[1], destination: (target[1] ?? target[2]).replace(/\\([()<> ])/g, "$1"),
    end: linkEnd.lastIndex };
}

function readBareUrl(text, index, emphasis) {
  bareUrl.lastIndex = index;
  const match = bareUrl.exec(text);
  if (!match) return null;
  const depth = { ")": 0, "]": 0, "}": 0 };
  const closers = { "(": ")", "[": "]", "{": "}" };
  let end = bareUrl.lastIndex;
  for (let cursor = index; cursor < end; cursor++) {
    const char = text[cursor];
    if (closers[char]) depth[closers[char]]++;
    else if (char in depth && --depth[char] < 0) end = cursor;
  }
  let url = text.slice(index, end).replace(/[.,!?:;]+$/, "");
  const marker = emphasis.marker?.repeat(emphasis.size);
  if (marker && url.endsWith(marker)) url = url.slice(0, -marker.length).replace(/[.,!?:;]+$/, "");
  return { label: url, destination: url, end: index + url.length, literal: true };
}

function browserUrl(destination) {
  try {
    const url = new URL(destination);
    if ((url.protocol === "https:" || url.protocol === "http:") && url.hostname
        && !url.username && !url.password && url.origin !== location.origin) return url.href;
  } catch {
    // Keep invalid destinations as text.
  }
  return null;
}

function projectLink(destination) {
  return !/^(?:[/\\]{2}|\w[\w+.-]*:)/u.test(destination) || /^[a-z]:[/\\]/i.test(destination);
}

export function headingSlug(text) {
  return text.toLowerCase().trim().replace(/[^\p{L}\p{N}\p{M}_\s-]/gu, "").replace(/\s+/g, "-");
}

function inline(target, text, links = false) {
  const codexLinks = links === "codex";
  const nextCode = new Map();
  const previousCode = new Map();
  for (const run of text.matchAll(/\x60+/g)) {
    const length = run[0].length;
    if (previousCode.has(length)) nextCode.set(previousCode.get(length), run.index);
    previousCode.set(length, run.index);
  }
  const stack = [{ content: target }];
  const tokens = /\\([\\\x60*_#>+.!~\[\]()<\-])|\x60+|\*+|_+|\[|<|(?<![\p{L}\p{N}_:/])https?:\/\//giu;
  const append = (...nodes) => stack.at(-1).content.append(...nodes);
  let end = 0;
  for (let match; (match = tokens.exec(text));) {
    const token = match[0];
    if (end < match.index) append(text.slice(end, match.index));
    end = tokens.lastIndex;
    if (match[1]) {
      append(!links && match[1] === "<" ? token : match[1]);
      continue;
    }
    const plainUrl = codexLinks && /^https?:\/\//i.test(token);
    if (plainUrl || token === "[" || token === "<") {
      const link = plainUrl ? readBareUrl(text, match.index, stack.at(-1)) :
        (codexLinks && token === "[" && readWikiLink(text, match.index)) || (links && readLink(text, match.index));
      if (!link) append(token);
      else {
        const href = codexLinks && browserUrl(link.destination);
        end = tokens.lastIndex = link.end;
        if (codexLinks && !href && !projectLink(link.destination)) {
          append(text.slice(match.index, end));
          continue;
        }
        const anchor = document.createElement("a");
        if (href) {
          anchor.href = href;
          anchor.target = "_blank";
          anchor.rel = "noopener noreferrer";
        } else {
          anchor.setAttribute("role", "link");
          anchor.tabIndex = 0;
          anchor.dataset.destination = link.destination;
          if (link.wiki) anchor.dataset.wiki = "";
        }
        anchor.title = link.destination;
        if (link.literal) anchor.textContent = link.label;
        else inline(anchor, link.label || link.destination);
        append(anchor);
      }
      continue;
    }
    if (token[0] === "\x60") {
      const close = nextCode.get(match.index);
      if (close === undefined) {
        append(token);
      } else {
        const code = document.createElement("code");
        const value = text.slice(end, close).replaceAll("\n", " ");
        code.textContent = value.startsWith(" ") && value.endsWith(" ") && value.trim() ? value.slice(1, -1) : value;
        append(code);
        end = tokens.lastIndex = close + token.length;
      }
      continue;
    }
    const marker = token[0];
    const before = text[match.index - 1] ?? " ", after = text[end] ?? " ";
    const insideWord = marker === "_" && word.test(before) && word.test(after);
    if (insideWord || token.length > 3) {
      append(token);
      continue;
    }
    let remaining = token.length;
    let frame = stack.at(-1);
    while (!/\s/.test(before) && frame.marker === marker && frame.size <= remaining) {
      stack.pop();
      const emphasis = document.createElement(frame.size === 1 ? "em" : "strong");
      emphasis.append(frame.content);
      append(emphasis);
      remaining -= frame.size;
      frame = stack.at(-1);
    }
    if (remaining && !/\s/.test(after) && stack.length < 16) {
      for (const size of remaining === 3 ? [2, 1] : [remaining])
        stack.push({ marker, size, content: document.createDocumentFragment() });
    } else if (remaining) {
      append(marker.repeat(remaining));
    }
  }
  if (end < text.length) append(text.slice(end));
  while (stack.length > 1) {
    const { marker, size, content } = stack.pop();
    append(marker.repeat(size), content);
  }
}

function block(line) {
  if (!line.trim()) return { tag: "" };
  const heading = /^ {0,3}(#{1,6})[ \t]+([^\n]*)$/.exec(line);
  if (heading) {
    const text = heading[2].trimEnd().replace(/(^|[ \t])#+$/, "").trimEnd();
    return { tag: "h" + heading[1].length, text };
  }
  const fence = /^ {0,3}(\x60{3,}|~{3,})([^\n]*)$/.exec(line);
  if (fence && (fence[1][0] === "~" || !fence[2].includes("\x60")))
    return { tag: "pre", fence: fence[1], language: fence[2].trim() };
  if (/^ {0,3}(?:-{3,}|\*{3,}|_{3,})[ \t]*$/.test(line)) return { tag: "hr" };
  const item = /^ {0,3}([-+*]|\d{1,9}[.)])[ \t]+([^\n]*)$/.exec(line);
  if (item) return { tag: item[1].length === 1 ? "ul" : "ol", marker: item[1], text: item[2] };
  const quote = /^ {0,3}>[ \t]?([^\n]*)$/.exec(line);
  return quote ? { tag: "blockquote", text: quote[1] } : { tag: "p", text: line };
}

function readCode(lines, start, fence) {
  let end = start;
  for (; end < lines.length; end++) {
    const close = /^ {0,3}(\x60+|~+)[ \t]*$/.exec(lines[end]);
    if (close && close[1][0] === fence[0] && close[1].length >= fence.length) break;
  }
  return [lines.slice(start, end).join("\n"), end + 1];
}

function tableCells(line, links) {
  const cells = [];
  const text = line.trim();
  let start = 0;
  const separators = links === "codex" ? /\\[\\|\[]|\[\[[^\[\]\n]+\]\]|\|/g : /\\[\\|]|\|/g;
  for (const match of text.matchAll(separators)) {
    if (match[0] !== "|") continue;
    if (match.index) cells.push(text.slice(start, match.index));
    start = match.index + 1;
  }
  if (!start) return null;
  if (start < text.length) cells.push(text.slice(start));
  return cells.map(cell => cell.trim().replace(/\\([\\|])/g, (escape, char) => char === "|" ? char : escape));
}

function tableHeader(lines, index, links) {
  if (!lines[index]?.includes("|") || !lines[index + 1]?.includes("-") || block(lines[index]).tag !== "p")
    return null;
  const rules = tableCells(lines[index + 1], links);
  if (!rules?.length || !rules.every(rule => /^:?-+:?$/.test(rule))) return null;
  const titles = tableCells(lines[index], links);
  return titles?.length === rules.length ? { titles, rules } : null;
}

function readTable(lines, index, { titles, rules }, links) {
  const wrapper = document.createElement("div");
  wrapper.className = "markdown-table";
  const table = document.createElement("table");
  wrapper.append(table);
  const header = table.createTHead().insertRow();
  const body = table.createTBody();
  const alignment = rules.map(rule => rule.endsWith(":") ? (rule.startsWith(":") ? "center" : "right") : "left");
  function row(target, tag, cells) {
    for (const [column, text] of cells.slice(0, alignment.length).entries()) {
      const cell = document.createElement(tag);
      cell.dataset.align = alignment[column];
      if (tag === "th") cell.scope = "col";
      inline(cell, text, links);
      target.append(cell);
    }
    if (cells.length < alignment.length) target.insertCell().colSpan = alignment.length - cells.length;
  }
  row(header, "th", titles);
  let next = index + 2;
  while (next < lines.length && block(lines[next]).tag === "p") {
    const cells = tableCells(lines[next], links);
    if (!cells?.length) break;
    row(body.insertRow(), "td", cells);
    next++;
  }
  return [wrapper, next];
}

export function splitFrontmatter(text) {
  const opening = /^---[ \t]*\n/.exec(text);
  if (!opening) return { body: text, frontmatter: null };
  const contents = text.slice(opening[0].length);
  const closing = /^(?:---|\.\.\.)[ \t]*(?:\n|$)/m.exec(contents);
  if (!closing) return { body: text, frontmatter: null };
  const frontmatter = contents.slice(0, closing.index).replace(/\n$/, "");
  const firstProperty = frontmatter.split("\n").map(line => line.trim())
    .find(line => line && !line.startsWith("#"));
  if (frontmatter.trim() && !/^(?:[^:]+:(?:[ \t]|$)|\{)/.test(firstProperty ?? ""))
    return { body: text, frontmatter: null };
  return {
    body: contents.slice(closing.index + closing[0].length),
    frontmatter,
  };
}

function inlineBlock(node, text, links, blocks) {
  const marker = blocks && /(?:^|\s)\^([A-Za-z0-9-]+)\s*$/.exec(text);
  if (marker) node.dataset.block = marker[1];
  inline(node, marker ? text.slice(0, marker.index) : text, links);
}

function baseDestination(line) {
  return /^ {0,3}!\[\[([^\[\]\n]+?\.base(?:#[^\[\]\n]+)?)\]\][ \t]*$/i.exec(line)?.[1];
}

export function renderMarkdown(target, body, { tables = false, links = false, blocks = false, bases = null } = {}) {
  const text = body ?? "";
  const previous = rendered.get(target);
  if (previous?.text === text && previous.tables === tables && previous.links === links
      && previous.blocks === blocks && previous.bases === bases) return;
  const lines = text.replace(/\r\n?/g, "\n").split("\n");
  const contents = document.createDocumentFragment();
  const headings = links === true || links === "codex" ? new Map() : null;
  for (let index = 0; index < lines.length;) {
    const destination = bases && baseDestination(lines[index]);
    if (destination) {
      contents.append(bases({ destination }));
      index++;
      continue;
    }
    const table = tables && tableHeader(lines, index, links);
    if (table) {
      const [node, next] = readTable(lines, index, table, links);
      contents.append(node);
      index = next;
      continue;
    }
    const current = block(lines[index++]);
    if (!current.tag) continue;
    const standalone = blocks && current.tag === "p" && /^\^([A-Za-z0-9-]+)\s*$/.exec(current.text);
    if (standalone && contents.lastElementChild) {
      contents.lastElementChild.dataset.block = standalone[1];
      continue;
    }
    const node = document.createElement(current.tag);
    if (current.tag === "pre") {
      const [text, next] = readCode(lines, index, current.fence);
      if (bases && current.language.toLowerCase() === "base") {
        contents.append(bases({ source: text }));
        index = next;
        continue;
      }
      const code = document.createElement("code");
      code.textContent = text;
      node.append(code);
      index = next;
    } else if (current.tag === "ul" || current.tag === "ol") {
      if (current.tag === "ol") node.start = Number.parseInt(current.marker, 10);
      let item = current;
      while (item.tag === current.tag) {
        const row = document.createElement("li");
        inlineBlock(row, item.text, links, blocks);
        node.append(row);
        item = block(lines[index] ?? "");
        if (item.tag === current.tag) index++;
      }
    } else if (current.tag !== "hr") {
      const content = [current.text];
      if (current.tag === "p" || current.tag === "blockquote") {
        while (index < lines.length) {
          const next = block(lines[index]);
          if (next.tag !== current.tag || (tables && current.tag === "p" && tableHeader(lines, index, links))
              || (bases && baseDestination(lines[index]))) break;
          content.push(next.text);
          index++;
        }
      }
      inlineBlock(node, content.join("\n"), links, blocks);
      if (headings && /^h[1-6]$/.test(current.tag)) {
        const slug = headingSlug(node.textContent);
        let suffix = headings.get(slug) ?? 0;
        let id = suffix ? `${slug}-${suffix}` : slug;
        while (headings.has(id)) id = `${slug}-${++suffix}`;
        headings.set(slug, suffix + 1);
        if (id !== slug) headings.set(id, 1);
        node.dataset.heading = id;
      }
    }
    contents.append(node);
  }
  target.replaceChildren(contents);
  rendered.set(target, { text, tables, links, blocks, bases });
}
