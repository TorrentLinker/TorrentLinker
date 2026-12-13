"use strict";

function seerrDialog() {
  const dialog = element("dialog", undefined, "member-dialog seerr-dialog");
  dialog.setAttribute("aria-label", say("Import from Seerr / Ombi", "Importer depuis Seerr / Ombi"));
  const heading = element("h2", dialog.getAttribute("aria-label"));
  heading.append(" ", arrInfo(say("Selected users receive a one-use invitation. No media server passwords or tokens are imported.",
    "Les utilisateurs sélectionnés reçoivent une invitation à usage unique. Aucun mot de passe ni jeton du serveur multimédia n’est importé.")));
  const grid = element("div", undefined, "seerr-grid");
  const kind = element("select");
  kind.append(new Option("Seerr (Overseerr, Jellyseerr)", "seerr"), new Option("Ombi", "ombi"));
  const url = inputOf("url", "", "http://seerr:5055");
  const key = inputOf("password", "", say("Never saved", "Jamais enregistrée"));
  grid.append(labelled("Type", kind), labelled(say("Address", "Adresse"), url), labelledInfo(say("API key", "Clé API"), key, say("Used for this import only.", "La clé sert uniquement à cet import.")));
  const data = () => ({ kind: kind.value, url: url.value.trim(), api_key: key.value });
  const result = element("div");
  let generation = 0;
  const invalidate = () => { generation++; result.replaceChildren(); };
  kind.onchange = () => {
    url.placeholder = kind.value === "ombi" ? "http://ombi:3579" : "http://seerr:5055";
    invalidate();
  };
  url.oninput = key.oninput = invalidate;
  const read = button(say("Read", "Lire"), async () => {
    invalidate();
    const version = generation;
    const preview = await request("seerr", { action: "preview", value: data() });
    if (version === generation && dialog.open) showPreview(preview);
  }, "primary");
  const controls = element("div", undefined, "settings-actions");
  controls.append(read);
  const close = element("div", undefined, "settings-actions");
  close.append(button(say("Close", "Fermer"), () => dialog.close()));
  dialog.append(heading, grid, controls, result, close);

  function showPreview(preview) {
    const source = preview.source, users = preview.users;
    const picked = new Set(users.filter(u => !u.imported || u.needs_jellyfin_link).map(u => u.id));
    const label = source.kind === "ombi" ? "Ombi" : "Seerr";
    const members = arrHeading(say("Proposed members", "Membres proposés"), say("Film and series quotas become a weekly request limit.", "Les quotas de films et de séries deviennent un plafond hebdomadaire de demandes."));
    result.append(note([label, source.version === "ombi" ? "" : source.version, source.url].filter(Boolean).join(" · ")),
      members);
    const table = element("table", undefined, "seerr-users"), body = table.createTBody();
    for (const user of users) {
      const row = body.insertRow(), check = inputOf("checkbox");
      check.checked = picked.has(user.id); check.disabled = user.imported && !user.needs_jellyfin_link;
      check.setAttribute("aria-label", user.name);
      check.onchange = () => {
        if (check.checked) picked.add(user.id); else picked.delete(user.id);
        updateLabel();
      };
      row.insertCell().append(check);
      row.insertCell().append(element("strong", user.name), element("small", user.email));
      row.insertCell().textContent = user.requests_per_week == null ? say("No limit", "Sans limite") :
        user.requests_per_week + say(" requests / week", " demandes / semaine");
      row.insertCell().textContent = user.pending_requests ? say("Pending requests", "Demandes en attente") + " · " + user.pending_requests : "";
      if (user.imported) row.insertCell().textContent = user.needs_jellyfin_link
        ? say("Link existing member to Jellyfin", "Lier le membre existant à Jellyfin")
        : say("Already imported", "Déjà importé");
    }
    const options = element("div", undefined, "seerr-options");
    const requests = inputOf("checkbox"); requests.checked = true;
    const pending = element("label", undefined, "seerr-check");
    pending.append(requests, say("Import pending requests", "Importer les demandes en attente") + " (" + preview.requests.pending + ")");
    const days = element("select");
    for (const n of [1, 3, 7]) days.append(new Option(say(n + (n === 1 ? " day" : " days"), n + (n === 1 ? " jour" : " jours")), n));
    days.value = "3";
    options.append(pending, labelled(say("Invitation valid for", "Lien valable"), days));
    const permission = note(say("Permissions: Films, Series, Request. You can change them in Users.",
      "Permissions données : Films, Séries, Demander. Modifiables ensuite dans Utilisateurs.") +
      (source.kind === "ombi" ? say(" Ombi imports films only, without quotas.", " Ombi : films seulement, sans quota.") : ""));
    const go = button("", async () => {
      const value = { ...data(), users: [...picked], requests: requests.checked, days: Number(days.value), base: memberBase() };
      for (const field of [kind, url, key, read]) field.disabled = true;
      try {
        const done = await request("seerr", { action: "import", value });
        key.value = "";
        grid.remove(); controls.remove(); result.replaceChildren();
        showDone(done, users);
      } finally {
        for (const field of [kind, url, key, read]) field.disabled = false;
      }
    }, "primary");
    function updateLabel() {
      go.textContent = say("Import " + picked.size + (picked.size === 1 ? " member" : " members"),
        "Importer " + picked.size + (picked.size === 1 ? " membre" : " membres"));
    }
    updateLabel();
    result.append(table, options, permission, go);
  }
  function showDone(done, users) {
    result.append(element("h3", say("Invited members", "Membres invités")));
    for (const invited of done.invited) {
      const line = element("div", undefined, "seerr-invited"), text = element("span");
      text.append(element("strong", invited.name), element("code", invited.link));
      line.append(text, button(say("Copy link", "Copier le lien"), async () => {
        await navigator.clipboard.writeText(invited.link);
      }));
      result.append(line);
    }
    for (const skip of done.skipped) {
      const name = users.find(user => user.id === skip.user)?.name || "#" + skip.user;
      const reasons = {
        no_name: say("No name", "Sans nom"),
        jellyfin_linked: say("Existing member linked to Jellyfin", "Membre existant lié à Jellyfin"),
        jellyfin_conflict: say("Existing Jellyfin account link or refusal preserved", "Lien ou refus Jellyfin existant conservé")
      };
      result.append(note(name + " · " + (reasons[skip.reason] || say("Already imported", "Déjà importé"))));
    }
    const outcomes = {
      request: say("Request created", "Demande créée"), no_member: say("User was not imported", "Son auteur n’est pas importé"),
      unknown_title: say("Unknown TMDb title", "TMDb ne connaît pas ce titre"), cap_reached: say("Cap reached", "Plafond atteint"),
      not_permitted: say("Permission missing", "Permission manquante"), no_seasons: say("No seasons", "Aucune saison"),
      no_tmdb_id: say("Missing TMDb ID", "Sans numéro TMDb"), refused: say("Refused", "Refusée"),
    };
    if (done.requests.length) result.append(element("h3", say("Requests", "Demandes")));
    for (const item of done.requests) {
      const line = element("div", undefined, "seerr-request");
      line.append(element("span", item.title || (item.tmdb_id ? "TMDb #" + item.tmdb_id : "#" + item.request)),
        element("span", (outcomes[item.result] || item.result) + (item.detail ? " · " + item.detail : "")));
      result.append(line);
    }
    result.append(note(say("Running the import again adds only new items.", "Relancer l’import n’ajoute que ce qui est nouveau.")));
  }
  dialog.onclose = () => { key.value = ""; dialog.remove(); };
  document.body.append(dialog); dialog.showModal();
}
