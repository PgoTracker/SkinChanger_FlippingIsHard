const el = id => document.getElementById(id);
const slots = [];
let player, busy = false;
function status(message, error = false) {
  el("status").classList.toggle("error", error);
  el("status").textContent = message;
}
async function api(url, options) {
  const res = await fetch(url, options);
  const json = await res.json().catch(() => ({}));
  if (!res.ok) throw Error(typeof json.detail === "string" ? json.detail : "Request failed. Please try again.");
  return json;
}
function render() {
  el("profile").disabled = el("detect").disabled = busy;
  for (const slot of slots) {
    const exists = player?.assets.includes(slot.kind);
    slot.state.textContent = !player ? "LOCKED" : exists ? "PUBLISHED" : "EMPTY";
    slot.state.classList.toggle("live", Boolean(exists));
    slot.file.disabled = busy || !player;
    slot.publish.disabled = busy || !player || !slot.file.files.length;
    slot.publish.textContent = exists ? "Replace" : "Publish";
  }
}
el("profile").oninput = () => {
  player = null;
  for (const slot of slots) { slot.file.value = ""; slot.file.onchange(); }
  status(""); render();
};
el("account").onsubmit = async event => {
  event.preventDefault();
  player = null; busy = true; render(); status("Checking with Steam…");
  try {
    player = await api("/api/resolve?value=" + encodeURIComponent(el("profile").value.trim()));
    status(player.display + "  ·  " + player.steamid + "  ·  Profile found");
  } catch (e) { status(e.message, true); }
  finally { busy = false; render(); }
};
for (const [kind, title, icon] of [["skin","Phone skin","▤"],["emission","Emission map","✦"],["charm","Charm","◇"]]) {
  const card = el("slot").content.firstElementChild.cloneNode(true);
  const get = q => card.querySelector(q);
  const file = get("input"), publish = get(".publish"), preview = get("img");
  const max = kind === "charm" ? 25 : 16;
  get("h2").textContent = title;
  get(".icon").textContent = icon;
  get(".description").textContent = kind === "charm" ? "UnityFS .hatbundle · up to 25 MB" : "Still PNG · up to 16 MB · 4096 px max";
  file.accept = kind === "charm" ? ".hatbundle" : "image/png";
  file.setAttribute("aria-label", "Select " + title);
  file.onchange = () => {
    const data = file.files[0];
    if (preview.src) URL.revokeObjectURL(preview.src);
    preview.hidden = true;
    if (data && data.size > max*1024*1024) {
      file.value = ""; status("Choose a file under " + max + " MB.", true);
    } else if (data && kind !== "charm" && data.type === "image/png") {
      preview.src = URL.createObjectURL(data); preview.hidden = false;
    }
    get(".filename").textContent = file.files[0]?.name || "";
    render();
  };
  publish.onclick = async () => {
    if (!player || busy || !file.files[0]) return;
    if (!confirm(publish.textContent + " " + title + " for " + player.display + " (" + player.steamid + ")? Your file, name and ID will be public on GitHub.")) return;
    busy = true; render(); status("Publishing " + title + "…");
    try {
      await api("/api/asset/" + kind + "?steamid=" + player.steamid, {method:"PUT", body:file.files[0]});
      if (!player.assets.includes(kind)) player.assets.push(kind);
      file.value = ""; file.onchange();
      status(title + " published for " + player.display + " · " + player.steamid);
    } catch (e) { status(e.message, true); }
    finally { busy = false; render(); }
  };
  slots.push({kind, file, publish, state:get(".state")});
  el("cards").append(card);
}
render();
