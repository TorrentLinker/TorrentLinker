"use strict";
// ---- #265 Webhooks (Notifications) --------------------------------------------------------------
const hookFormats = () => ({ json: say("Generic JSON", "JSON générique"), discord: "Discord", ntfy: "ntfy", gotify: "Gotify" });
const hookCategories = () => ({
  downloads: say("Downloads", "Téléchargements"), requests: say("Requests", "Demandes"),
  "cross-seed": "Cross-seed", failures: say("Failures", "Échecs"),
  "c411-replacements": say("c411 replacements", "Remplacements c411"),
});
async function settingsWebhooks(parent) {
  const [list, lost] = await Promise.all([connectionApi("webhooks"), connectionApi("webhooks/failures")]);
  const card = plainCard(
    "Webhooks",
    say(
      "The Owner's notices are sent to this address in the chosen format. A failed delivery is retried three times (30 s, 1 min, 2 min) and then reported here. Members keep their own channels (email, browser). The address, often a token, is kept with the credentials and never shown again.",
      "Les notifications du propriétaire sont envoyées à cette adresse dans le format choisi. Une livraison qui échoue est retentée trois fois (30 s, 1 min, 2 min) puis signalée ici. Les notifications des membres gardent leurs propres canaux (e-mail, navigateur). L’adresse, souvent un jeton, est conservée avec les identifiants et n’est jamais réaffichée.",
    ),
  );
  card.id = "webhooks-card";
  const redraw = () => guard(async () => { const fresh = element("div"); await settingsWebhooks(fresh); card.replaceWith(fresh.firstChild); });
  for (const hook of list.webhooks) {
    const row = element("div", undefined, "hook-row");
    const head = element("div", undefined, "hook-head");
    const names = element("div");
    names.append(element("b", hook.name), element("p", hook.url, "muted hook-url"));
    const tags = element("div", undefined, "hook-tags");
    tags.append(tag(hookFormats()[hook.format] || hook.format, "on"));
    for (const category of hook.categories) tags.append(tag(hookCategories()[category] || category));
    if (hook.failed)
      tags.append(tag(say(`${hook.failed} undelivered`, `${hook.failed} non livrée${hook.failed > 1 ? "s" : ""}`), "bad"));
    head.append(names, tags);
    const actions = element("div", undefined, "settings-actions");
    actions.append(
      button(say("Send a test notice", "Envoyer une notification de test"), async () => {
        const result = await connectionApi(`webhooks/${hook.id}/test`, {});
        TLToast.show(result.ok ? say("Received", "Reçue") : result.error, result.ok ? "ok" : "bad");
      }),
      button(say("Edit", "Modifier"), () => webhookDialog(hook, redraw)),
      button(say("Remove", "Retirer"), async () => {
        if (!confirm(say(`Remove ${hook.name}?`, `Retirer ${hook.name} ?`))) return;
        await connectionApi(`webhooks/${hook.id}`, undefined, "DELETE");
        redraw();
      }),
    );
    row.append(head, actions);
    card.append(row);
  }
  if (!list.webhooks.length) card.append(element("p", say("No webhook yet.", "Aucun webhook."), "muted"));
  const add = element("div", undefined, "settings-actions");
  add.append(button(say("Add a webhook", "Ajouter un webhook"), () => webhookDialog(null, redraw), "primary"));
  card.append(add);
  if (lost.failures.length) {
    card.append(element("h4", say("Undelivered notices", "Notifications non livrées"), "hook-lost-title"));
    for (const item of lost.failures) {
      const row = element("div", undefined, "hook-lost");
      const text = element("div");
      text.append(
        element("b", item.title),
        element("p", `${item.webhook} · ${item.error} · ${say(`${item.attempts} attempts`, `${item.attempts} tentatives`)} · ${ago(item.at)}`, "muted"),
      );
      row.append(text, button(say("Dismiss", "Ignorer"), async () => { await connectionApi(`webhooks/failures/${item.id}`, undefined, "DELETE"); redraw(); }));
      card.append(row);
    }
  }
  parent.append(card);
}
function webhookDialog(hook, done) {
  const { dialog, form } = aDialog(hook ? `${say("Edit", "Modifier")} ${hook.name}` : say("Add a webhook", "Ajouter un webhook"));
  const name = inputOf("text", hook?.name || "", "Discord de la maison");
  const url = inputOf("text", "", "https://…");
  const format = element("select");
  for (const [value, text] of Object.entries(hookFormats())) { const o = element("option", text); o.value = value; format.append(o); }
  format.value = hook?.format || "json";
  const fields = element("div", undefined, "settings-fields");
  fields.append(labelled(say("Name", "Nom"), name));
  // The saved address is never shown: the field holds its masked host until it is replaced.
  const address = labelled(say("Address (URL)", "Adresse (URL)"), url);
  if (hook) {
    url.hidden = true;
    const masked = element("div", undefined, "hook-masked");
    masked.append(element("code", hook.url), button(say("Replace the address", "Remplacer l’adresse"), () => { masked.hidden = true; url.hidden = false; url.focus(); }));
    address.append(masked);
  }
  fields.append(address, labelled(say("Format", "Format"), format));
  const receives = element("fieldset", undefined, "hook-receives");
  const legend = element("legend", say("Receives", "Reçoit"));
  legend.append(" ", infoNode(
    say("Downloads: a download finished in an Auto folder. Requests: Request notices. Cross-seed: added, to review, orphan. Failures: Cross-seed failed, disk alert, margin, locked sign-in, an Auto ranging that failed.",
      "Téléchargements : un téléchargement terminé dans un dossier Auto. Demandes : les avis de demande. Cross-seed : ajouté, à examiner, orphelin. Échecs : cross-seed en échec, alerte disque, marge, connexion bloquée, rangement Auto en échec."),
  ));
  receives.append(legend);
  const boxes = {};
  for (const [id, label] of Object.entries(hookCategories())) {
    const row = element("label", undefined, "settings-check");
    const box = element("input"); box.type = "checkbox"; box.checked = hook ? hook.categories.includes(id) : id !== "c411-replacements";
    boxes[id] = box; row.append(box, ` ${label}`); receives.append(row);
  }
  const footer = element("div", undefined, "settings-actions");
  footer.append(
    button(hook ? say("Save", "Enregistrer") : say("Add", "Ajouter"), async () => {
      const body = { name: name.value.trim(), url: url.value.trim(), format: format.value, categories: Object.keys(boxes).filter((id) => boxes[id].checked) };
      await connectionApi(hook ? `webhooks/${hook.id}` : "webhooks", body, hook ? "PUT" : "POST");
      dialog.close(); done();
    }, "primary"),
    button(say("Cancel", "Annuler"), () => dialog.close()),
  );
  form.onsubmit = (event) => event.preventDefault();
  form.append(fields, receives, footer);
}
