"use strict";
// ---- #282 / #283 Subtitles (Services) -------------------------------------------------------------
const SUB_PROVIDERS = {
  opensubtitles: { label: "OpenSubtitles", key: "opensubtitles_api_key", note: ["API key needed", "Clé API requise"] },
  podnapisi: { label: "Podnapisi", note: ["No key", "Sans clé"] },
  subdl: { label: "Subdl", key: "subdl_api_key", note: ["API key needed", "Clé API requise"] },
  gestdown: { label: "Gestdown", note: ["Series only, no key", "Séries seulement, sans clé"] },
};
async function settingsSubtitles(parent) {
  const data = await connectionApi("subtitles/settings");
  const state = { languages: [...data.languages], providers: [...data.providers], disabled: new Set(data.disabled), automatic: data.automatic };
  const typed = {};
  const status = Object.fromEntries(data.status.map((row) => [row.provider, row]));
  const card = plainCard(say("Subtitles", "Sous-titres"));
  const fields = element("div", undefined, "sub-top");
  // Preferred languages, in order.
  const langs = element("div", undefined, "settings-field");
  const langLabel = element("span", say("Preferred languages", "Langues préférées"));
  const chips = element("div", undefined, "sub-chips");
  const add = inputOf("text", "", say("Add: en, es…", "Ajouter : en, es…"));
  add.maxLength = 2; add.className = "sub-add";
  const drawLangs = () => {
    chips.replaceChildren(...state.languages.map((code, index) => {
      const chip = element("span", undefined, "sub-chip");
      const remove = element("button", "×", "quiet"); remove.type = "button";
      remove.setAttribute("aria-label", `${say("Remove", "Retirer")} ${code}`);
      remove.onclick = () => { state.languages.splice(index, 1); drawLangs(); };
      chip.append(`${index + 1}. ${code}`, remove);
      return chip;
    }), add);
  };
  add.onkeydown = (event) => {
    if (event.key !== "Enter") return;
    event.preventDefault();
    const code = add.value.trim().toLowerCase();
    if (/^[a-z]{2}$/.test(code) && !state.languages.includes(code)) state.languages.push(code);
    add.value = ""; drawLangs();
  };
  langs.append(langLabel, chips);
  drawLangs();
  const auto = element("label", undefined, "settings-check");
  const autoBox = element("input"); autoBox.type = "checkbox"; autoBox.checked = state.automatic; autoBox.onchange = () => (state.automatic = autoBox.checked);
  auto.append(autoBox, ` ${say("Search new downloads automatically", "Recherche automatique des nouveaux téléchargements")} `,
    infoNode(say("Subtitles are searched first by the file's fingerprint, then by TMDb number and episode. Your keys stay in the server's credentials.",
      "Les sous-titres sont cherchés d’abord par empreinte du fichier, puis par numéro TMDb et épisode. Ta clé reste dans les identifiants du serveur.")));
  fields.append(langs, auto);
  card.append(fields);
  // Providers, in the order they are tried.
  const head = element("h4", say("Providers", "Fournisseurs"), "sub-title");
  head.append(" ", infoNode(say("Providers are tried in order. No provider that needs an anti-bot check is offered.",
    "Les fournisseurs sont essayés dans l’ordre. Aucun fournisseur qui exige de passer une protection anti-robot n’est proposé.")));
  const list = element("div", undefined, "sub-providers");
  let dragged = null;
  const drawProviders = () => {
    list.replaceChildren(...state.providers.map((name, index) => {
      const spec = SUB_PROVIDERS[name] || { label: name }, row = status[name] || {};
      const item = element("div", undefined, `sub-provider${state.disabled.has(name) ? " off" : ""}`);
      item.draggable = true;
      item.ondragstart = () => (dragged = name);
      item.ondragover = (event) => event.preventDefault();
      item.ondrop = () => {
        if (!dragged || dragged === name) return;
        state.providers.splice(state.providers.indexOf(dragged), 1);
        state.providers.splice(state.providers.indexOf(name), 0, dragged);
        dragged = null; drawProviders();
      };
      const grip = element("span", "⋮⋮", "sub-grip"); grip.title = say("Drag to reorder", "Glisser pour réordonner");
      const up = element("button", "▲", "quiet"), down = element("button", "▼", "quiet");
      up.type = down.type = "button";
      up.setAttribute("aria-label", say("Move up", "Monter")); down.setAttribute("aria-label", say("Move down", "Descendre"));
      up.disabled = index === 0; down.disabled = index === state.providers.length - 1;
      const move = (by) => { const [x] = state.providers.splice(index, 1); state.providers.splice(index + by, 0, x); drawProviders(); };
      up.onclick = () => move(-1); down.onclick = () => move(1);
      const title = element("div", undefined, "sub-name");
      title.append(element("b", spec.label));
      if (!spec.key || !row.key) title.append(element("small", say(...spec.note), "muted"));
      const on = element("label", undefined, "settings-check sub-on");
      const box = element("input"); box.type = "checkbox"; box.checked = !state.disabled.has(name);
      box.onchange = () => { box.checked ? state.disabled.delete(name) : state.disabled.add(name); drawProviders(); };
      on.append(box, ` ${say("On", "Activé")}`);
      item.append(grip, element("span", undefined, "sub-arrows"), title, on);
      item.children[1].append(up, down);
      const extra = element("div", undefined, "sub-extra");
      if (spec.key) {
        const input = inputOf("password"); input.autocomplete = "new-password";
        input.placeholder = row.key || say("Not saved", "Non enregistré");
        input.setAttribute("aria-label", `${say("API key", "Clé API")} ${spec.label}`);
        input.oninput = () => { typed[spec.key] = input.value; };
        const wrap = element("label", undefined, "settings-field sub-key");
        wrap.append(element("span", `${say("API key", "Clé API")}${row.key ? ` · ${say("saved", "enregistrée")}` : ""}`), input);
        extra.append(wrap);
      }
      if (name === "opensubtitles" && !state.disabled.has(name) && row.quota_allowed != null) {
        const reset = row.quota_reset ? new Date(row.quota_reset) : null;
        const day = reset && !Number.isNaN(reset.getTime()) ? reset.toLocaleDateString(language, { day: "numeric", month: "long" }) : "";
        extra.append(element("p", say(`Downloads left: ${row.quota_remaining} of ${row.quota_allowed}${day ? `, reset on ${day}` : ""}`,
          `Téléchargements restants : ${row.quota_remaining} sur ${row.quota_allowed}${day ? `, remise à zéro le ${day}` : ""}`), "muted sub-quota"));
      }
      if (row.rate_limited_for > 0 && !state.disabled.has(name))
        extra.append(element("p", say(`Rate limit: wait ${row.rate_limited_for} s`, `Limite de débit : attendre ${row.rate_limited_for} s`), "indexer-error sub-quota"));
      if (extra.children.length) item.append(extra);
      return item;
    }));
  };
  drawProviders();
  card.append(head, list);
  // The OpenSubtitles account some downloads need.
  const account = element("details", undefined, "sub-advanced");
  account.append(element("summary", say("Advanced", "Avancé")));
  const accountFields = element("div", undefined, "settings-fields");
  const user = inputOf("text"), pass = inputOf("password");
  user.oninput = () => (typed.opensubtitles_username = user.value);
  pass.oninput = () => (typed.opensubtitles_password = pass.value);
  accountFields.append(labelled(say("OpenSubtitles account (optional)", "Compte OpenSubtitles (facultatif)"), user), labelled(say("Account password", "Mot de passe du compte"), pass));
  account.append(accountFields);
  card.append(account);
  const actions = element("div", undefined, "settings-actions");
  actions.append(button(say("Save subtitles", "Enregistrer les sous-titres"), async () => {
    const body = { languages: state.languages, providers: state.providers, disabled: [...state.disabled], automatic: state.automatic };
    for (const [key, value] of Object.entries(typed)) if (value) body[key] = value;
    await connectionApi("subtitles/settings", body);
    TLToast.show(say("Subtitles saved", "Sous-titres enregistrés"), "ok");
    const fresh = element("div"); await settingsSubtitles(fresh); card.replaceWith(fresh.firstChild);
  }, "primary"));
  card.append(actions);
  parent.append(card);
}
