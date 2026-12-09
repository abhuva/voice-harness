import { button, status } from "./operator_forms.js";
import { element, reconcile, setText } from "./view.js";

const endpoint = "/api/music-player";

export function musicPlayer(request) {
  return {
    title: "Music Player", icon: "♫", singleton: true, minSize: { width: 230, height: 150 },
    mount(root, view) {
      const lifetime = new AbortController();
      const { signal } = lifetime;
      const panel = element("section", "view-body music-player");
      const toolbar = element("div", "music-toolbar");
      const add = button(toolbar, "Add MP3s", choose);
      const play = button(toolbar, "Play", () => change(data?.state === "playing" ? "pause" : "play"));
      const stop = button(toolbar, "Stop", () => change("stop"));
      const list = element("ul", "music-playlist");
      list.setAttribute("aria-label", "Playlist");
      panel.append(toolbar);
      const message = status(panel, "Loading playlist…");
      panel.append(list);
      root.append(panel);

      const rows = new Map();
      let data, pending, reading = false, revision = 0, failure = "";
      const send = payload => request(endpoint, payload, false,
        AbortSignal.any([signal, AbortSignal.timeout(5000)]));

      function render() {
        const tracks = data?.tracks ?? [];
        const state = data?.state;
        add.disabled = Boolean(pending);
        play.disabled = Boolean(pending) || !tracks.length || state === "loading";
        stop.disabled = Boolean(pending) || !state || state === "stopped";
        setText(play, state === "playing" ? "Pause" : "Play");
        const label = {
          loading: "Loading track…", playing: "Playing", paused: "Paused",
          stopped: tracks.length ? `${tracks.length} ${tracks.length === 1 ? "track" : "tracks"}` : "No tracks yet.",
        }[state] ?? "Loading playlist…";
        const error = failure || data?.error;
        setText(message, pending === "picker" ? "Choose MP3 files…" : pending ? "Updating playlist…" : error || label);
        if (error && !pending) message.dataset.kind = "error";
        else delete message.dataset.kind;
        reconcile(list, tracks, rows, track => track.id, track => {
          const row = element("li");
          button(row, track.name, () => change("play", { id: track.id }));
          button(row, "×", () => change("remove", { id: track.id }));
          row.lastChild.setAttribute("aria-label", `Remove ${track.name}`);
          row.lastChild.title = "Remove from playlist";
          row.firstChild.title = track.name;
          return row;
        }, (row, track) => {
          const active = track.id === data.current;
          if (active) row.firstChild.setAttribute("aria-current", "true");
          else row.firstChild.removeAttribute("aria-current");
          row.firstChild.disabled = row.lastChild.disabled = Boolean(pending);
        });
      }

      async function refresh() {
        if (reading || pending || signal.aborted) return;
        const version = revision;
        reading = true;
        try {
          const result = await send();
          if (version === revision && !signal.aborted) {
            if (!data) failure = "";
            data = result;
          }
        } catch (error) {
          if (version === revision && !signal.aborted && !data) failure = error.message;
        } finally {
          reading = false;
          if (!signal.aborted) render();
        }
      }

      function begin(action) {
        if (pending) return false;
        revision++;
        pending = action;
        failure = "";
        render();
        return true;
      }

      async function change(action, fields) {
        if (!begin(action)) return;
        try {
          data = await send({ action, ...fields });
        } catch (error) {
          failure = error.message;
        } finally {
          pending = undefined;
          if (!signal.aborted) {
            render();
            if (failure) void refresh();
          }
        }
      }

      function choose() {
        if (begin("picker")) window.open("/native/picker/music-files", "_blank");
      }
      window.addEventListener("music-files", ({ detail }) => {
        pending = undefined;
        if (detail.selection) {
          void change("add", { selection: detail.selection });
          return;
        }
        failure = detail.error || "";
        render();
        if (!data && !failure) void refresh();
      }, { signal });

      render();
      const unsubscribe = view.on("visibility", visible => { if (visible) void refresh(); });
      queueMicrotask(() => { if (view.visible) void refresh(); });
      const timer = setInterval(() => {
        if (view.visible && (!data || data.current !== null)) void refresh();
      }, 750);
      return () => {
        unsubscribe();
        clearInterval(timer);
        lifetime.abort();
      };
    },
  };
}
