// Render the formatting used in chat as DOM nodes with text-only content.
const rendered = new WeakMap();
const word = /[\p{L}\p{N}]/u;

function inline(target, text) {
  const nextCode = new Map();
  const previousCode = new Map();
  for (const run of text.matchAll(/\x60+/g)) {
    const length = run[0].length;
    if (previousCode.has(length)) nextCode.set(previousCode.get(length), run.index);
    previousCode.set(length, run.index);
  }
  const stack = [{ content: target }];
  const tokens = /\\([\\\x60*_#>+.!~\[\]()-])|\x60+|\*+|_+/g;
  const append = (...nodes) => stack.at(-1).content.append(...nodes);
  let end = 0;
  for (let match; (match = tokens.exec(text));) {
    const token = match[0];
    if (end < match.index) append(text.slice(end, match.index));
    end = tokens.lastIndex;
    if (match[1]) {
      append(match[1]);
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
  if (fence && (fence[1][0] === "~" || !fence[2].includes("\x60"))) return { tag: "pre", fence: fence[1] };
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

export function renderMarkdown(target, body) {
  const text = body ?? "";
  if (rendered.get(target) === text) return;
  const lines = text.replace(/\r\n?/g, "\n").split("\n");
  const contents = document.createDocumentFragment();
  for (let index = 0; index < lines.length;) {
    const current = block(lines[index++]);
    if (!current.tag) continue;
    const node = document.createElement(current.tag);
    if (current.tag === "pre") {
      const [text, next] = readCode(lines, index, current.fence);
      const code = document.createElement("code");
      code.textContent = text;
      node.append(code);
      index = next;
    } else if (current.tag === "ul" || current.tag === "ol") {
      if (current.tag === "ol") node.start = Number.parseInt(current.marker, 10);
      let item = current;
      while (item.tag === current.tag) {
        const row = document.createElement("li");
        inline(row, item.text);
        node.append(row);
        item = block(lines[index] ?? "");
        if (item.tag === current.tag) index++;
      }
    } else if (current.tag !== "hr") {
      const content = [current.text];
      if (current.tag === "p" || current.tag === "blockquote") {
        while (index < lines.length) {
          const next = block(lines[index]);
          if (next.tag !== current.tag) break;
          content.push(next.text);
          index++;
        }
      }
      inline(node, content.join("\n"));
    }
    contents.append(node);
  }
  target.replaceChildren(contents);
  rendered.set(target, text);
}
