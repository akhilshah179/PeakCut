import { setHeader, store } from "../app.js";
import { mountMaker } from "../maker.js";
import { mountLibrary } from "../clips.js";

export async function render(el) {
  setHeader("All videos", `${store.boot.videos} video${store.boot.videos === 1 ? "" : "s"} · ${store.boot.clips} clips`);
  const lib = { reload: () => {} };
  const stopMaker = mountMaker(el, { heading: "", onJobDone: () => lib.reload() });
  const l = mountLibrary(el);
  lib.reload = l.reload;
  const onBoot = (b) => setHeader("All videos", `${b.videos} video${b.videos === 1 ? "" : "s"} · ${b.clips} clips`);
  store.listeners.add(onBoot);
  return () => { stopMaker(); l.stop(); store.listeners.delete(onBoot); };
}
