"use strict";
// ---- #291 IRC announces (Indexers) ---------------------------------------------------------------------
const ircStates = () => ({
  off: [say("Offline", "Hors ligne"), ""], connecting: [say("Connecting…", "Connexion…"), "warn"], connected: [say("Connected", "Connecté"), "on"],
  joined: [say("In the channel", "Dans le canal"), "on"], disconnected: [say("Disconnected", "Déconnecté"), "bad"],
});
// The pastille of an Indexer row; empty when its channel is not listened to.
function ircTag(view) {
  if (!view?.settings.enabled) return null;
  const [text, kind] = ircStates()[view.status.state] || ircStates().off;
  const retry = view.status.state === "disconnected" ? ` · ${say(`retry in ${Math.round(view.status.retry_in)} s`, `nouvel essai dans ${Math.round(view.status.retry_in)} s`)}` : "";
  return tag(`IRC · ${text}${retry}`, kind);
}
function ircLine(view) {
  if (!view?.settings.enabled) return null;
  const { status } = view, last = status.last_announce?.title ? status.last_announce : null;
  const parts = [];
  if (status.state === "disconnected" && status.error) parts.push(status.error);
  if (last) parts.push(`${say("Last announce", "Dernière annonce")} : ${last.title} (${ago(last.at)})`);
  parts.push(say(`${status.announces} read · ${status.matched} looked at`, `${status.announces} lues · ${status.matched} regardées`));
  return element("p", parts.join(" · "), `muted indexer-irc${status.state === "disconnected" ? " bad" : ""}`);
}
// The folded "Annonces IRC" section of an Indexer's dialog; `save()` writes it.
function ircSection(entry, view) {
  const cfg = view.settings, typed = {};
  const node = element("details", undefined, "irc-section");
  node.open = cfg.enabled;
  const summary = element("summary", say("IRC announces (optional)", "Annonces IRC (optionnel)"));
  summary.append(" ", infoNode(say("TorrentLinker joins the tracker's announce channel with its own rules. An announce downloads nothing: it makes follows of the same title and the RSS rules that follow this Indexer look at it at once; the release is verified, proposed or sent with the usual rules and limits.",
    "TorrentLinker rejoint le canal d’annonces du tracker avec ses propres règles. Une annonce ne télécharge rien : elle fait chercher tout de suite cet Indexer par les suivis du même titre et par les règles RSS qui le suivent ; la release est vérifiée, proposée ou envoyée avec les mêmes règles et les mêmes limites que d’habitude.")));
  node.append(summary);
  const on = element("label", undefined, "settings-check");
  const onBox = element("input"); onBox.type = "checkbox"; onBox.checked = cfg.enabled;
  on.append(onBox, ` ${say("Listen to the announce channel", "Écouter le canal d’annonces")}`);
  const fields = element("div", undefined, "settings-fields");
  const server = inputOf("text", cfg.server, "irc.tracker.example"), nick = inputOf("text", cfg.nick, "tl_maison"), channel = inputOf("text", cfg.channel, "#annonces");
  const invite = element("textarea"); invite.value = cfg.invite_command; invite.rows = 1; invite.placeholder = "/msg Bot enter {nick} {key}";
  const key = inputOf("password"); key.autocomplete = "new-password"; key.placeholder = cfg.has_key ? "••••••••" : "";
  const keyField = labelledInfo(say("Key", "Clé"), key, say("The tracker's invite or channel key. If the invite command has no {key}, it serves as the channel key.",
    "La clé d’invitation ou de canal du tracker. Si la commande d’invitation n’a pas de {key}, elle sert de clé du canal."));
  fields.append(labelled(say("Server", "Serveur"), server), labelled(say("Nick", "Pseudo"), nick), labelled(say("Channel", "Canal"), channel), labelled(say("Invite command", "Commande d’invitation"), invite), keyField);
  const advanced = element("details", undefined, "irc-advanced");
  advanced.append(element("summary", say("Advanced", "Avancé")));
  const adv = element("div", undefined, "settings-fields");
  const port = inputOf("number", String(cfg.port)); const tls = element("input"); tls.type = "checkbox"; tls.checked = cfg.tls;
  const tlsRow = element("label", undefined, "settings-check"); tlsRow.append(tls, ` ${say("Encrypted connection (TLS)", "Connexion chiffrée (TLS)")}`);
  const bots = element("textarea"); bots.rows = 2; bots.value = cfg.announcers.join("\n"); bots.placeholder = say("one per line; empty = everyone", "un par ligne ; vide = tout le monde");
  const password = inputOf("password"); password.autocomplete = "new-password"; password.placeholder = cfg.has_password ? "••••••••" : "";
  const pattern = element("textarea"); pattern.rows = 3; pattern.value = cfg.pattern; pattern.className = "mono";
  pattern.placeholder = "New Torrent: (?P<title>.+?) :: Category: (?P<category>.+?) :: Size: (?P<size>.+?) :: (?P<url>https?://\\S+)";
  const patternField = labelledInfo(say("Announce expression", "Expression des annonces"), pattern, say("Regular expression with a (?P<title>…) group, and optionally url, size, category. Empty = the generic reading of “New Torrent: Name :: Category: … :: Size: … :: link”.",
    "Expression régulière avec un groupe (?P<title>…), et en option url, size, category. Vide = lecture générique de « New Torrent: Nom :: Category: … :: Size: … :: lien »."));
  adv.append(labelled("Port", port), tlsRow, labelled(say("Bots listened to", "Robots écoutés"), bots), labelled(say("Password", "Mot de passe"), password), patternField);
  advanced.append(adv);
  node.append(on, fields, advanced);
  const line = ircLine(view); if (line) node.append(line);
  return {
    node,
    async save() {
      const body = { enabled: onBox.checked, server: server.value.trim(), nick: nick.value.trim(), channel: channel.value.trim(), port: Number(port.value) || 6697, tls: tls.checked,
        announcers: bots.value.split("\n").map((l) => l.trim()).filter(Boolean), invite_command: invite.value.trim(), pattern: pattern.value.trim() };
      if (key.value) body.key = key.value; if (password.value) body.password = password.value;
      await connectionApi(`indexers/${entry.id}/irc`, body);
    },
  };
}
