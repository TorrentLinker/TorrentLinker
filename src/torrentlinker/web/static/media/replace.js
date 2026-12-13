"use strict";
/* Replace a library film with a better release (ADR-0029, #203, #204). On a film of "Meilleures
   versions sur le tracker", the Owner sees the old and the new release side by side, two switches
   and, once Télécharger has sent the release, the timeline of what happens next. A Member sees
   nothing here: they ask (requests.js). */
const mediaReplaceDefault = {use_time: true, hours: 168, use_ratio: true, ratio: 1, combine: "any"};
const mediaReplaceOptions = {replace: false, wait: true, rule: mediaReplaceRule()};
function mediaReplaceRule() {
  try { return {...mediaReplaceDefault, ...JSON.parse(localStorage.getItem("tl-media-fin-du-partage") || "{}")}; } catch { return {...mediaReplaceDefault}; }
}
function mediaReplaceSaveRule(rule) {
  mediaReplaceOptions.rule = rule;
  try { localStorage.setItem("tl-media-fin-du-partage", JSON.stringify(rule)); } catch { /* the rule still applies to this page */ }
}
// What Télécharger sends along: nothing for a film that is not being replaced.
let mediaReplaceRefresh = null;
const mediaReplaceBody = () => ({client_id: mediaClient(), replace: mediaReplaceOptions.replace, wait: mediaReplaceOptions.replace && mediaReplaceOptions.wait, rule: mediaReplaceOptions.rule});
// The ⓘ info box (panel/info.js), as a node.
function mediaReplaceTip(en, french) {
  const holder = document.createElement("span");
  holder.innerHTML = TLInfo.html(say(en, french));
  return holder.firstChild;
}
// The library folder's own name, not its full path (the old release sits one level below it).
function mediaReplaceFolder(path) {
  const parts = String(path).split("/").filter(Boolean), node = element("b", parts.length > 1 ? parts[parts.length - 2] : parts[0] || path);
  node.title = path;
  return node;
}
const mediaReplaceNumber = value => String(value).replace(".", say(".", ","));
function mediaReplaceSize(bytes) {
  const gb = bytes / 1e9;
  if (gb >= 1000) return `${mediaReplaceNumber((gb / 1000).toFixed(1))} ${say("TB", "To")}`;
  return gb >= 1 ? `${mediaReplaceNumber(gb.toFixed(1))} ${say("GB", "Go")}` : `${Math.round(bytes / 1e6)} ${say("MB", "Mo")}`;
}
function mediaReplaceRuleText(rule) {
  const parts = [];
  if (rule.use_time) parts.push(rule.hours % 24 === 0 ? `${rule.hours / 24} ${say("d", "j")}` : `${mediaReplaceNumber(rule.hours)} h`);
  if (rule.use_ratio) parts.push(`ratio ${mediaReplaceNumber(rule.ratio)}`);
  if (!parts.length) return say("no wait", "sans attente");
  return parts.length === 2 ? parts.join(rule.combine === "all" ? say(" and ", " et ") : say(" or ", " ou ")) : parts[0];
}
function mediaReplaceSteps(run, seeds) {
  const list = [["send", say("Sent to the client", "Envoyée au client")], ["download", say("Downloading", "Téléchargement")],
    ["done", say("Done", "Terminé"), say("The new version plays and your watch state is kept.", "La nouvelle version joue et votre état de lecture est conservé.")]];
  if (run.replace && run.wait && seeds) list.push(["fin", say("Old version ending its share", "Ancienne version en fin de partage"), say(`Rule: ${mediaReplaceRuleText(run.rule)}. It is hidden from Media and stays visible in Torrents.`, `Règle : ${mediaReplaceRuleText(run.rule)}. Elle est cachée de Médias et reste visible dans Torrents.`)]);
  if (run.replace) list.push(["trash", say("Old version in the Trash", "Ancienne version à la corbeille"), say("Removed from the client, its files can be restored for 7 days.", "Retirée du client, ses fichiers sont restaurables 7 jours.")]);
  return list;
}
function mediaReplaceToggle(id, on, label, hint, disabled) {
  const toggle = element("div", undefined, "media-replace-toggle");
  toggle.setAttribute("role", "switch"); toggle.tabIndex = 0; toggle.dataset.toggle = id;
  toggle.setAttribute("aria-checked", String(on)); toggle.setAttribute("aria-disabled", String(!!disabled));
  const text = element("span"); text.append(label, " ", ...hint);
  toggle.append(element("span", undefined, "media-replace-switch"), text);
  return toggle;
}
function mediaReplaceRuleDialog(onSave) {
  const rule = mediaReplaceOptions.rule, dialog = element("dialog", undefined, "media-replace-dialog");
  const days = rule.hours % 24 === 0;
  dialog.innerHTML = `<h2></h2>
    <label class="rule"><input type="checkbox" id="mr-use-time"> <span></span>
      <input type="number" id="mr-amount" min="1" step="1"><select id="mr-unit"><option value="h"></option><option value="d"></option></select></label>
    <label class="rule"><input type="checkbox" id="mr-use-ratio"> <span></span><input type="number" id="mr-ratio" min="0.1" step="0.1"></label>
    <div class="combine" id="mr-combine-row"><span></span><select id="mr-combine"><option value="any"></option><option value="all"></option></select></div>
    <div id="mr-none" hidden></div><div class="actions"></div>`;
  const $$ = id => dialog.querySelector("#" + id);
  dialog.querySelector("h2").append(say("End of sharing", "Fin du partage"), " ", mediaReplaceTip("When the replaced old version has finished sharing and may be removed.", "Quand l'ancienne version, remplacée, a fini son partage et peut être retirée."));
  const labels = dialog.querySelectorAll("label.rule span"); labels[0].textContent = say("Shared at least", "Partagée au moins"); labels[1].textContent = say("Ratio of at least", "Ratio d'au moins");
  const [hours, daysOption] = $$("mr-unit").options; hours.textContent = say("hours", "heures"); daysOption.textContent = say("days", "jours");
  dialog.querySelector("#mr-combine-row span").textContent = say("It takes", "Il faut");
  const [any, all] = $$("mr-combine").options; any.textContent = say("either one", "l'un ou l'autre"); all.textContent = say("both", "les deux");
  $$("mr-none").append(say("No wait", "Sans attente"), " ", mediaReplaceTip("No condition ticked: the old version is removed as soon as the new one is complete.", "Aucune condition cochée : l'ancienne version est retirée dès que la nouvelle est complète."));
  $$("mr-use-time").checked = rule.use_time; $$("mr-use-ratio").checked = rule.use_ratio;
  $$("mr-amount").value = days ? rule.hours / 24 : rule.hours; $$("mr-unit").value = days ? "d" : "h";
  $$("mr-ratio").value = rule.ratio; $$("mr-combine").value = rule.combine;
  const sync = () => {
    $$("mr-combine-row").hidden = !($$("mr-use-time").checked && $$("mr-use-ratio").checked);
    $$("mr-none").hidden = $$("mr-use-time").checked || $$("mr-use-ratio").checked;
  };
  dialog.addEventListener("change", sync); sync();
  const cancel = button(say("Cancel", "Annuler"), () => dialog.close()), save = button(say("Save", "Enregistrer"), () => {
    const amount = Math.max(1, Number($$("mr-amount").value) || 1);
    onSave({use_time: $$("mr-use-time").checked, hours: $$("mr-unit").value === "d" ? amount * 24 : amount, use_ratio: $$("mr-use-ratio").checked,
      ratio: Math.max(0.1, Number($$("mr-ratio").value) || 1), combine: $$("mr-combine").value});
    dialog.close();
  }, "primary");
  dialog.querySelector(".actions").append(cancel, save);
  dialog.addEventListener("close", () => dialog.remove());
  document.body.append(dialog); dialog.showModal();
}
// One line beside Télécharger: a switch and its ⓘ; once sent, where the replacement stands.
// The banner keeps its height: the details live in the info box, never in a block.
function mediaReplaceRender(box, context, run) {
  const old = context.old, started = !!run, where = context.placement;
  const replace = started ? run.replace : mediaReplaceOptions.replace, wait = started ? run.wait : mediaReplaceOptions.wait;
  box.replaceChildren();
  const score = value => value === undefined || value === null ? "" : ` · ReleaseScore ${value}`;
  const sharing = old.seeding ? say(`sharing (${old.hours} h, ratio ${mediaReplaceNumber(old.ratio)})`, `en partage (${old.hours} h, ratio ${mediaReplaceNumber(old.ratio)})`) : say("no longer sharing", "ne partage plus");
  const folder = where ? String(where.folder).split("/").filter(Boolean).slice(-2, -1)[0] || where.folder : "";
  const rule = mediaReplaceRuleText(started ? run.rule : mediaReplaceOptions.rule);
  const details = [
    say("Yours", "La vôtre"), old.name, `${mediaReplaceSize(old.size)}${score(old.own_score)} · ${sharing}`, "",
    say("This one", "Celle-ci"), context.new.name, `${mediaReplaceSize(context.new.size)}${score(context.new_score)}`, "",
    where ? (where.fallback ? say(`Downloaded in ${folder}: not enough room beside yours.`, `Téléchargée dans ${folder} : pas assez de place à côté de la vôtre.`) : say(`Downloaded in ${folder}, beside yours.`, `Téléchargée dans ${folder}, à côté de la vôtre.`)) : context.problem,
    old.seeding ? say(`When it is complete, yours leaves Media, ends its sharing (${rule}) and goes to the Trash.`, `Quand elle est complète, la vôtre quitte Médias, finit son partage (${rule}) puis part à la corbeille.`)
      : say("When it is complete, yours goes to the Trash (restorable 7 days).", "Quand elle est complète, la vôtre part à la corbeille (restaurable 7 jours)."),
  ].join("\n");
  if (!started) {
    const toggle = mediaReplaceToggle("replace", replace, say("Replace the old version", "Remplacer l'ancienne version"), [mediaReplaceTip(details, details)], !where);
    box.append(toggle);
    if (old.seeding && replace) {
      const edit = button("⚙", () => mediaReplaceRuleDialog(rule => { mediaReplaceSaveRule(rule); mediaReplaceRender(box, context, run); }), "media-replace-link media-replace-gear");
      edit.setAttribute("aria-label", say("Set the end of sharing", "Régler la fin du partage")); edit.title = say("End of sharing", "Fin du partage");
      box.append(edit);
    }
    return;
  }
  const list = mediaReplaceSteps(run, old.seeding);
  const at = {downloading: 1, "seeding-out": list.findIndex(([key]) => key === "fin"), done: list.length, "trash-failed": list.length - 1}[run.state] ?? 1;
  const now = at >= list.length ? say("done", "terminé") : list[at][1].toLowerCase();
  const steps = list.map(([, text], index) => `${index < at ? "✓" : index === at ? "●" : "○"} ${text}`).join("\n");
  const line = element("span", undefined, "media-replace-status");
  line.append(say(`Replacement: ${now}`, `Remplacement : ${now}`), " ", mediaReplaceTip(`${steps}${run.error ? "\n" + run.error : ""}\n\n${details}`, `${steps}${run.error ? "\n" + run.error : ""}\n\n${details}`));
  const key = list[at]?.[0];
  if (key === "fin") line.append(" ", button(say("Torrents", "Torrents"), () => host("go", {view: "torrents"}), "media-replace-link"));
  if (key === "trash" || at >= list.length && run.replace) line.append(" ", button(say("Restore", "Restaurer"), () => host("go", {view: "files", section: "trash"}), "media-replace-link"));
  box.append(line);
}
async function mediaReplaceCard(row, actions, queue) {
  const hash = row.tracker.hash;
  let context;
  try { context = await api(`media/tracker/${encodeURIComponent(hash)}/replace?${mediaQuery({})}`); } catch { return; }
  if (!context?.available || !actions.isConnected) return;
  context.new_score = row.tracker.score;
  context.old.own_score ??= row.tracker.own_score;
  const box = element("div", undefined, "media-replace");
  box.addEventListener("click", event => {
    const toggle = event.target.closest("[data-toggle]");
    if (!toggle || toggle.getAttribute("aria-disabled") === "true" || event.target.closest("button")) return;
    if (toggle.dataset.toggle === "replace") mediaReplaceOptions.replace = !mediaReplaceOptions.replace; else mediaReplaceOptions.wait = !mediaReplaceOptions.wait;
    mediaReplaceRender(box, context, null);
  });
  box.addEventListener("keydown", event => {
    if ((event.key === " " || event.key === "Enter") && event.target.matches("[data-toggle]")) { event.preventDefault(); event.target.click(); }
  });
  actions.append(box);  // one line in the actions row: the banner keeps its height
  let timer = 0;
  const refresh = async () => {
    clearTimeout(timer);
    if (!box.isConnected) return;
    let run = null;
    try { run = (await api(`media/replacements?client_id=${encodeURIComponent(mediaClient())}`)).replacements.find(r => r.film === context.film && r.new_hash === hash.toLowerCase()) || null; } catch { /* the card stays as it was */ }
    mediaReplaceRender(box, context, run);
    if (run) { queue.textContent = say("Sent", "Envoyée"); queue.disabled = true; }
    if (!run || ["downloading", "seeding-out"].includes(run.state)) timer = setTimeout(refresh, run ? 10000 : 30000);
  };
  mediaReplaceRender(box, context, null);
  mediaReplaceRefresh = refresh;
  await refresh();
}
