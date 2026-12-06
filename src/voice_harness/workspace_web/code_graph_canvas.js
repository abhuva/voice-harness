/** Draw a saved graph layout on one canvas, with shared hit testing for its routes. */

const nodeWidth = 174;
const nodeHeight = 34;

function distanceToSegment(x, y, [ax, ay], [bx, by]) {
  const dx = bx - ax;
  const dy = by - ay;
  const fraction = Math.max(0, Math.min(1, ((x - ax) * dx + (y - ay) * dy) / (dx * dx + dy * dy || 1)));
  return Math.hypot(x - ax - fraction * dx, y - ay - fraction * dy);
}

export function graphCanvas(canvas, onSelect, signal) {
  const context = canvas.getContext("2d", { willReadFrequently: true });
  let graph, selected, drag, frame, needsFit;
  let x = 0, y = 0, scale = 1;

  function invalidate() {
    frame ??= requestAnimationFrame(draw);
  }

  function draw() {
    frame = undefined;
    const width = canvas.clientWidth;
    const height = canvas.clientHeight;
    if (!width || !height || !context) return;
    const ratio = Math.min(2, window.devicePixelRatio || 1);
    if (canvas.width !== Math.round(width * ratio)) canvas.width = Math.round(width * ratio);
    if (canvas.height !== Math.round(height * ratio)) canvas.height = Math.round(height * ratio);
    context.setTransform(ratio, 0, 0, ratio, 0, 0);
    context.clearRect(0, 0, width, height);
    if (!graph) return;
    const style = getComputedStyle(canvas);
    const color = key => style.getPropertyValue(key).trim();
    const ink = color("--ink");
    const accent = color("--mint");
    const edgeColor = color("--muted");
    context.translate(x, y);
    context.scale(scale, scale);
    for (const edge of graph.edges) {
      const active = selected?.edge === edge.id || [edge.from, edge.to].includes(selected?.node);
      context.strokeStyle = active ? accent : edgeColor;
      context.fillStyle = context.strokeStyle;
      context.globalAlpha = active ? 1 : .45;
      context.lineWidth = (active ? 2 : 1) / scale;
      context.setLineDash(edge.confidence === "inferred" ? [5, 4] : []);
      context.beginPath();
      edge.points.forEach(([px, py], index) => index ? context.lineTo(px, py) : context.moveTo(px, py));
      context.stroke();
      const [endX, endY] = edge.points.at(-1);
      const [lastX, lastY] = edge.points.at(-2);
      const angle = Math.atan2(endY - lastY, endX - lastX);
      context.beginPath();
      context.moveTo(endX, endY);
      for (const side of [-.54, .54])
        context.lineTo(endX - 7 * Math.cos(angle + side), endY - 7 * Math.sin(angle + side));
      context.fill();
    }
    context.setLineDash([]);
    context.globalAlpha = 1;
    context.font = "12px system-ui";
    context.textBaseline = "middle";
    for (const node of graph.nodes) {
      if (node.x + nodeWidth < -x / scale || node.x > (width - x) / scale ||
          node.y + nodeHeight < -y / scale || node.y > (height - y) / scale) continue;
      const active = selected?.node === node.id || graph.focus === node.id;
      context.fillStyle = color(active ? "--mint-fill" : "--raised");
      context.strokeStyle = color(active ? "--mint" : "--line");
      context.lineWidth = (active ? 2 : 1) / scale;
      context.fillRect(node.x, node.y, nodeWidth, nodeHeight);
      context.strokeRect(node.x, node.y, nodeWidth, nodeHeight);
      if (scale >= .36) {
        const label = node.kind === "module" ? node.label.split(".").at(-1) : node.label;
        context.fillStyle = active ? color("--mint-ink") : ink;
        context.fillText(label, node.x + 8, node.y + nodeHeight / 2, nodeWidth - 16);
      }
    }
  }

  function fit() {
    if (!graph) return;
    needsFit = !canvas.clientWidth || !canvas.clientHeight;
    if (needsFit) return;
    scale = fittedScale();
    x = (canvas.clientWidth - graph.width * scale) / 2;
    y = (canvas.clientHeight - graph.height * scale) / 2;
    invalidate();
  }

  function fittedScale() {
    return Math.min(1, Math.max(1, canvas.clientWidth - 16) / graph.width,
      Math.max(1, canvas.clientHeight - 16) / graph.height);
  }

  function zoom(factor, px = canvas.clientWidth / 2, py = canvas.clientHeight / 2) {
    if (!graph) return;
    const next = Math.max(Math.min(.035, fittedScale()), Math.min(3, scale * factor));
    x = px - (px - x) * next / scale;
    y = py - (py - y) * next / scale;
    scale = next;
    invalidate();
  }

  function point(event) {
    const rect = canvas.getBoundingClientRect();
    return [(event.clientX - rect.left) * canvas.clientWidth / rect.width,
      (event.clientY - rect.top) * canvas.clientHeight / rect.height];
  }

  function hit(px, py) {
    const gx = (px - x) / scale;
    const gy = (py - y) / scale;
    const node = graph.nodes.find(item => gx >= item.x && gx <= item.x + nodeWidth &&
      gy >= item.y && gy <= item.y + nodeHeight);
    if (node) return { node: node.id };
    let best, distance = 6 / scale;
    for (const edge of graph.edges) {
      for (let index = 1; index < edge.points.length; index++) {
        const candidate = distanceToSegment(gx, gy, edge.points[index - 1], edge.points[index]);
        if (candidate < distance) {
          best = edge.id;
          distance = candidate;
        }
      }
    }
    return best === undefined ? null : { edge: best };
  }

  canvas.addEventListener("pointerdown", event => {
    if (!graph || event.button !== 0) return;
    event.stopPropagation();
    canvas.setPointerCapture(event.pointerId);
    drag = { pointer: event.pointerId, start: point(event), x, y };
  }, { signal });
  canvas.addEventListener("pointermove", event => {
    if (!drag || !canvas.hasPointerCapture(event.pointerId)) return;
    const [px, py] = point(event);
    x = drag.x + px - drag.start[0];
    y = drag.y + py - drag.start[1];
    invalidate();
  }, { signal });
  canvas.addEventListener("pointerup", event => {
    if (!drag) return;
    const [px, py] = point(event);
    if (Math.hypot(px - drag.start[0], py - drag.start[1]) < 4) {
      x = drag.x;
      y = drag.y;
      const target = hit(px, py);
      if (target) onSelect(target);
      invalidate();
    }
    drag = undefined;
  }, { signal });
  canvas.addEventListener("lostpointercapture", () => { drag = undefined; }, { signal });
  canvas.addEventListener("wheel", event => {
    if (!graph) return;
    event.preventDefault();
    event.stopPropagation();
    zoom(event.deltaY < 0 ? 1.16 : 1 / 1.16, ...point(event));
  }, { passive: false, signal });
  const resize = new ResizeObserver(() => {
    if (needsFit) fit();
    else invalidate();
  });
  resize.observe(canvas);
  const theme = new MutationObserver(invalidate);
  for (const target of [document.documentElement, document.body])
    theme.observe(target, { attributes: true, attributeFilter: ["class", "data-theme", "style"] });
  signal.addEventListener("abort", () => {
    resize.disconnect();
    theme.disconnect();
    if (frame !== undefined) cancelAnimationFrame(frame);
  }, { once: true });

  return {
    setGraph(value) {
      if (drag && graph !== value) {
        const pointer = drag.pointer;
        drag = undefined;
        if (canvas.hasPointerCapture(pointer)) canvas.releasePointerCapture(pointer);
      }
      graph = value;
      selected = null;
      needsFit = false;
      invalidate();
      if (value) fit();
    },
    select(value) {
      selected = value;
      invalidate();
    },
    fit,
    zoom,
  };
}
