const formats = {
  icon: { type: "image/png", edge: 96 },
  wallpaper: { type: "image/jpeg", edge: 1920 },
};

export function workspaceImages(request) {
  const icons = new Map();
  return {
    async import(file, kind) {
      if (file.size > 20 * 1024 * 1024) throw new Error("Choose an image up to 20 MiB.");
      const { type, edge } = formats[kind];
      let bitmap;
      try {
        bitmap = await createImageBitmap(file);
      } catch {
        throw new Error("Choose a readable PNG, JPEG, or WebP image.");
      }
      const canvas = document.createElement("canvas");
      try {
        const scale = Math.min(1, edge / Math.max(bitmap.width, bitmap.height));
        canvas.width = Math.max(1, Math.round(bitmap.width * scale));
        canvas.height = Math.max(1, Math.round(bitmap.height * scale));
        const context = canvas.getContext("2d", { alpha: kind === "icon" });
        context.drawImage(bitmap, 0, 0, canvas.width, canvas.height);
      } finally {
        bitmap.close();
      }
      const image = canvas.toDataURL(type, .88).split(",")[1];
      const { id } = await request("/api/workspace-images", { kind, image });
      return id;
    },
    read(id) {
      const fetch = () => request(`/api/workspace-images/${encodeURIComponent(id)}`).then(result => result.image);
      if (!id.startsWith("icon-")) return fetch();
      if (!icons.has(id)) {
        if (icons.size >= 32) icons.delete(icons.keys().next().value);
        const load = fetch();
        icons.set(id, load);
        load.catch(() => { if (icons.get(id) === load) icons.delete(id); });
      }
      return icons.get(id);
    },
  };
}

export function imageInput() {
  const input = document.createElement("input");
  input.type = "file";
  input.accept = "image/png,image/jpeg,image/webp";
  input.hidden = true;
  return input;
}
