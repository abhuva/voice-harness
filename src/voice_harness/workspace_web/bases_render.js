import { button, positionPopover } from "./operator_forms.js";
import { element } from "./view.js";

const svg = "http://www.w3.org/2000/svg";
const tags = new Set("a abbr b blockquote br code del div em i kbd li mark ol p pre s small span strong sub sup u ul".split(" "));
const noteType = /\.(?:md|markdown|mdown|mkd)$/i;

export function display(value) {
  if (value === null || value === undefined) return "";
  if (Array.isArray(value)) return value.map(display).join(", ");
  if (value?.$link && typeof value.label === "string") return value.label;
  if (value?.$link && value.label?.$bases === "icon") return value.label.value;
  return typeof value === "object" ? JSON.stringify(value) : String(value);
}

function urlFor(value) {
  try {
    const url = new URL(value);
    if (["http:", "https:"].includes(url.protocol) && !url.username && !url.password) return url.href;
  } catch {
    return null;
  }
  return null;
}

function webLink(text, url) {
  const anchor = element("a", "", text);
  anchor.href = url;
  anchor.target = "_blank";
  anchor.rel = "noopener noreferrer";
  return anchor;
}

function markup(parent, nodes, depth = 0) {
  if (!Array.isArray(nodes) || depth >= 32) return;
  for (const node of nodes) {
    if (typeof node === "string") parent.append(node);
    else if (node && tags.has(node.tag)) {
      const url = node.tag === "a" ? urlFor(node.href) : null;
      const child = url ? webLink("", url) : element(node.tag === "a" ? "span" : node.tag);
      markup(child, node.children, depth + 1);
      parent.append(child);
    }
  }
}

export function baseRenderer(panel, { open, request, report, signal }) {
  const preview = element("aside", "workspace-popover bases-note-preview");
  preview.setAttribute("popover", "manual");
  preview.setAttribute("role", "tooltip");
  preview.id = "bases-preview-" + crypto.randomUUID();
  panel.append(preview);
  let openTarget, timer, requestController;
  const pendingImages = [];
  let loadingImages = 0;
  const images = new IntersectionObserver(items => {
    for (const { target, isIntersecting } of items) {
      if (!isIntersecting) continue;
      images.unobserve(target);
      pendingImages.push(target);
    }
    loadImages();
  }, { root: panel.querySelector(".bases-viewport"), rootMargin: "100px" });

  function loadImages() {
    while (!signal.aborted && loadingImages < 2 && pendingImages.length) {
      const target = pendingImages.shift();
      if (!target.isConnected) continue;
      loadingImages += 1;
      void request({ action: "cover", path: target.dataset.path }).then(({ image }) => {
        if (target.isConnected) target.src = image;
      }).catch(() => target.remove()).finally(() => {
        loadingImages -= 1;
        loadImages();
      });
    }
  }

  function closePreview() {
    clearTimeout(timer);
    requestController?.abort();
    openTarget?.removeAttribute("aria-describedby");
    openTarget = null;
    if (preview.matches(":popover-open")) preview.hidePopover();
  }
  function reset() {
    closePreview();
    images.disconnect();
    pendingImages.length = 0;
  }
  signal.addEventListener("abort", reset, { once: true });

  function note(parent, path, text, fragment = "") {
    const target = button(parent, text || path, () => {
      closePreview();
      void open(path, fragment).catch(failure => { if (!signal.aborted) report(failure.message); });
    });
    target.title = fragment ? path + "#" + fragment : path;
    if (!noteType.test(path)) return target;
    function schedule() {
      closePreview();
      openTarget = target;
      timer = setTimeout(async () => {
        if (!target.isConnected || signal.aborted) return;
        const controller = new AbortController();
        requestController = controller;
        try {
          const { text } = await request({ action: "note-preview", path }, controller.signal);
          if (!text || controller.signal.aborted || !target.isConnected) return;
          preview.replaceChildren(element("strong", "", target.title), element("pre", "", text));
          preview.showPopover();
          positionPopover(preview, target);
          target.setAttribute("aria-describedby", preview.id);
        } catch {
          // A deleted or inaccessible note can still report a useful error when opened.
        }
      }, 400);
    }
    target.addEventListener("pointerenter", schedule);
    target.addEventListener("focus", schedule);
    target.addEventListener("pointerleave", closePreview);
    target.addEventListener("blur", closePreview);
    target.addEventListener("keydown", event => {
      if (event.key === "Escape") closePreview();
    });
    return target;
  }

  function image(target, cover) {
    if (cover?.color && /^#(?:[0-9a-f]{3}|[0-9a-f]{6})$/i.test(cover.color)) {
      target.style.backgroundColor = cover.color;
    } else if (urlFor(cover?.url)) {
      target.referrerPolicy = "no-referrer";
      target.src = urlFor(cover.url);
    } else if (typeof cover?.path === "string") {
      target.dataset.path = cover.path;
      images.observe(target);
    }
  }

  function value(parent, data) {
    if (Array.isArray(data)) {
      data.forEach((item, index) => {
        if (index) parent.append(", ");
        value(parent, item);
      });
    } else if (data?.$link === "note" && typeof data.target === "string") {
      const target = note(parent, data.target, display(data), typeof data.fragment === "string" ? data.fragment : "");
      if (data.label?.$bases === "icon") {
        target.replaceChildren();
        value(target, data.label);
      }
    } else if (data?.$link === "url" && urlFor(data.target)) {
      const target = webLink("", urlFor(data.target));
      value(target, data.label);
      parent.append(target);
    } else if (data?.$bases === "html") {
      markup(parent, data.value);
    } else if (data?.$bases === "icon" && typeof data.value === "string" && /^[a-z0-9-]{1,80}$/.test(data.value)) {
      const icon = document.createElementNS(svg, "svg");
      icon.setAttribute("class", "bases-formula-icon");
      icon.setAttribute("viewBox", "0 0 24 24");
      icon.setAttribute("fill", "none");
      icon.setAttribute("stroke", "currentColor");
      icon.setAttribute("stroke-width", "2");
      icon.setAttribute("stroke-linecap", "round");
      icon.setAttribute("stroke-linejoin", "round");
      icon.setAttribute("role", "img");
      icon.setAttribute("aria-label", data.value);
      const use = document.createElementNS(svg, "use");
      use.setAttribute("href", "/vendor/lucide-bases.svg#" + data.value);
      icon.append(use);
      parent.append(icon);
    } else if (data?.$bases === "image") {
      const target = element(data.value?.color ? "span" : "img", "bases-formula-image");
      if (target.tagName === "IMG") {
        target.alt = "";
        target.loading = "lazy";
      }
      parent.append(target);
      image(target, data.value);
    } else {
      parent.append(display(data));
    }
  }

  return { reset, note, value };
}
