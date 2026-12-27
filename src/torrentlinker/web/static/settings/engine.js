"use strict";
// Settings › Connections › Clients, for the client built into TorrentLinker (ADR-0039): no address
// or password, but its port, its folders, and every other option in folded groups that say what
// they are set to. The values come from the server, defaults included.
const engineOpen = new Set(); // the groups left open, across redraws
// The connection torrents take ("Réseau et VPN"), and what it means when it cannot carry them.
function engineWay(way) {
  const name = way.name || (way.state === "unfit" ? say("a removed connection", "une connexion retirée") : say("direct connection", "connexion directe"));
  const text = `${say("Torrents go through", "Les torrents passent par")} : ${name}`;
  if (way.state === "unfit") return `${text}. ${say("It cannot carry torrents: they are stopped. Choose a VPN or a SOCKS proxy.", "Elle ne peut pas transporter les torrents : ils sont arrêtés. Choisissez un VPN ou un proxy SOCKS.")}`;
  if (way.state === "down") return `${text}. ${say("It is down: torrents wait for it.", "Elle est coupée : les torrents l’attendent.")}`;
  return text;
}
// What « Tester le port » found. Only another member coming in proves that the port is open.
function enginePort(result) {
  if (result.port === "busy") throw Error(say("Another program already uses this port. Choose another one.", "Un autre programme utilise déjà ce port. Choisissez-en un autre."));
  return {
    reached: say("The port is open: other members connect to you", "Le port est ouvert : d’autres membres se connectent à vous"),
    open: say("Ready on this machine. No member has connected from outside yet: if none does, open the port on your router", "Prêt sur cette machine. Aucun membre ne s’est encore connecté de l’extérieur : si cela dure, ouvrez le port sur votre box"),
    free: say("This port is free on this machine", "Ce port est libre sur cette machine"),
    behind: say("Through a VPN or a proxy this port is not used: TorrentLinker connects to the other members", "Avec un VPN ou un proxy, ce port ne sert pas : TorrentLinker se connecte aux autres membres"),
  }[result.port];
}
function engineSettings(form, client) {
  const builtin = snapshot.builtin_client, data = (client.options ??= structuredClone(builtin.options));
  // The ⓘ sits beside the label, as on the other connection cards.
  const explain = (input, text, info) => {
    const caption = element("span", text); caption.append(" ", infoNode(info));
    input.closest("label").firstChild.replaceWith(caption);
  };
  const port = field(form, say("Port", "Port"), data, "port", "number");
  port.min = 1024; port.max = 65535;
  explain(port, say("Port", "Port"), say("Other members connect to you through it. It was picked at random for this install. With Docker, publish it (TCP and UDP). Through a VPN or a proxy it is not used: TorrentLinker connects to the others.", "Les autres membres se connectent à vous par ce port. Il a été tiré au hasard pour cette installation. Sous Docker, publiez-le (TCP et UDP). Avec un VPN ou un proxy, il ne sert pas : c’est TorrentLinker qui se connecte aux autres."));
  const usual = field(form, say("Use my download folders", "Utiliser mes dossiers de téléchargement"), data, "default_folders", "checkbox");
  usual.closest("label").append(" ", infoNode(say("Each torrent goes to the folder of its category, or to the default folder if it has no category: the ones set in Settings › Download Folders. Tags do not change the folder. Unticked, everything goes to a single folder you choose here.", "Chaque torrent va dans le dossier de sa catégorie, ou dans le dossier par défaut s’il n’a pas de catégorie : ceux réglés dans Paramètres › Dossiers de téléchargement. Les tags ne changent pas le dossier. Décoché, tout va dans un seul dossier choisi ici.")));
  const line = usual.closest("label"), words = element("span");
  words.append(...[...line.childNodes].filter((node) => node !== usual)); words.style.minWidth = "0"; words.style.flex = "1"; line.append(words);
  Object.assign(line.style, { gridColumn: "1 / -1", display: "flex", flexWrap: "nowrap", alignItems: "center" });
  const folders = builtin.folders, known = element("div", undefined, "client-folders file-access-note"), list = element("div");
  for (const [name, path] of [[say("No category (default)", "Sans catégorie (par défaut)"), folders.default], ...Object.entries(folders.by_category || {}).map(([id, path]) => [categoryName(id), path])])
    list.append(element("div", `${name} : ${path || say("no folder chosen", "aucun dossier choisi")}`));
  known.append(list, button(say("Change", "Modifier"), () => { section = "downloads"; render(); }));
  Object.assign(known.style, { display: "flex", flexWrap: "wrap", alignItems: "center", justifyContent: "space-between", gap: ".5rem .75rem", gridColumn: "1 / -1", overflowWrap: "anywhere" });
  form.append(known);
  const single = field(form, say("Download folder", "Dossier de téléchargement"), data, "save_path");
  const showFolders = () => {
    known.style.display = usual.checked ? "flex" : "none";
    single.closest("label").style.display = usual.checked ? "none" : ""; single.required = !usual.checked;
  };
  usual.addEventListener("input", () => {
    if (!usual.checked && !data.save_path) single.value = data.save_path = folders.default || "";
    showFolders();
  });
  showFolders();
  const via = builtin.way, network = element("p", undefined, "client-network file-access-note");
  network.append(element("span", engineWay(via)), button(say("Change", "Modifier"), () => { connectionTab = "network"; render(); }));
  network.lastChild.style.flex = "none"; // its text wraps first
  form.append(network);
  const rules = element("p", say("Trackers see “TorrentLinker”.", "Les trackers voient « TorrentLinker »."), "file-access-note");
  rules.append(" ", infoNode(say("TorrentLinker never pretends to be another client. Some private trackers only accept certain clients: check their rules first.", "TorrentLinker ne se fait jamais passer pour un autre client. Certains trackers privés n’acceptent que certains clients : vérifiez leurs règles avant."), say("Tracker rules", "Règles des trackers")));
  form.append(rules);
  const stopped = field(form, say("Add torrents stopped", "Ajouter les torrents à l’arrêt"), data, "start_stopped", "checkbox");
  stopped.closest("label").style.gridColumn = "1 / -1";
  if (builtin.desktop) engineWindow(form, data, builtin.desktop.tray);
  engineGroups(form, data);
  Object.assign(network.style, { display: "flex", alignItems: "center", justifyContent: "space-between", gap: ".5rem .75rem" });
}
// The desktop app only: what closing its window does, and starting with the computer.
function engineWindow(form, data, tray) {
  // Without an icon near the clock, the question at closing is the only way to quit.
  if (!tray && data.on_close === "stay") data.on_close = "ask";
  field(form, say("When I close the window", "Quand je ferme la fenêtre"), data, "on_close", "", [["ask", say("Ask", "Demander")], ...(tray ? [["stay", say("Keep sharing", "Continuer à partager")]] : []), ["quit", say("Quit", "Quitter")]]);
  const text = say("Start with the computer", "Démarrer avec l’ordinateur"), login = field(form, text, data, "at_login", "checkbox"), line = login.closest("label"), words = element("span", text);
  words.append(" ", infoNode(say("TorrentLinker opens without its window and goes on sharing.", "TorrentLinker s’ouvre sans fenêtre et reprend le partage.")));
  line.replaceChildren(login, words); line.classList.add("engine-login");
}
const engineAdvanced = () => [
  [say("Disk and memory", "Disque et mémoire"), [
    ["aio_threads", say("Disk threads", "Fils d’exécution du disque")], ["hashing_threads", say("Checking threads", "Fils d’exécution de vérification")],
    ["file_pool_size", say("Files kept open", "Fichiers gardés ouverts")], ["checking_mem_usage", say("Memory for checks (× 16 KiB)", "Mémoire des vérifications (× 16 Kio)")],
    ["max_queued_disk_bytes", say("Disk queue (MiB)", "File d’attente du disque (Mio)")], ["disk_io_read_mode", say("Reading", "Lecture"), [["cache", say("System cache", "Cache du système")], ["direct", say("Without cache", "Sans cache")]]],
    ["disk_io_write_mode", say("Writing", "Écriture"), [["cache", say("System cache", "Cache du système")], ["direct", say("Without cache", "Sans cache")], ["through", say("Written at once", "Écriture immédiate")]]],
    ["save_interval", say("Save the list every (min)", "Enregistrer la liste toutes les (min)")]]],
  [say("Connections", "Connexions"), [
    ["connection_speed", say("New connections per second", "Nouvelles connexions par seconde")], ["listen_queue_size", say("Waiting connections", "Connexions en attente")],
    ["outgoing_port", say("Outgoing ports, from (0: any)", "Ports sortants, de (0 : tous)")], ["num_outgoing_ports", say("Outgoing ports, how many", "Ports sortants, nombre")],
    ["send_socket_buffer_size", say("Send buffer (KiB, 0: system)", "Tampon d’envoi (Kio, 0 : système)")], ["recv_socket_buffer_size", say("Receive buffer (KiB, 0: system)", "Tampon de réception (Kio, 0 : système)")],
    ["peer_dscp", say("Traffic mark (DSCP)", "Marque du trafic (DSCP)")], ["upnp_lease_duration", say("Router port lease (s, 0: permanent)", "Bail du port sur la box (s, 0 : permanent)")],
    ["mixed_mode_algorithm", say("TCP and µTP together", "TCP et µTP ensemble"), [["peer", say("Shared fairly", "Partage équitable")], ["tcp", say("TCP first", "TCP d’abord")]]],
    ["seeding_outgoing_connections", say("Connect to members while seeding", "Se connecter aux membres pendant le seed")], ["allow_multiple_connections_per_ip", say("Several connections from one address", "Plusieurs connexions depuis une même adresse")],
    ["no_connect_privileged_ports", say("Never connect to ports below 1024", "Ne jamais se connecter aux ports sous 1024")]]],
  [say("Sending", "Envoi"), [
    ["send_buffer_watermark", say("Data prepared per member (KiB)", "Données préparées par membre (Kio)")], ["send_buffer_low_watermark", say("At least (KiB)", "Au moins (Kio)")], ["send_buffer_watermark_factor", say("Factor (%)", "Facteur (%)")],
    ["choking_algorithm", say("Upload slots", "Emplacements d’envoi"), [["fixed", say("Fixed number", "Nombre fixe")], ["rate", say("By upload speed", "Selon la vitesse d’envoi")]]],
    ["seed_choking_algorithm", say("Who is served first", "Qui est servi d’abord"), [["robin", say("Each in turn", "Chacun son tour")], ["fast", say("The fastest", "Les plus rapides")], ["leech", say("Those starting or finishing", "Ceux qui commencent ou finissent")]]],
    ["suggest_mode", say("Suggest pieces to members", "Suggérer des morceaux aux membres")],
    ["max_out_request_queue", say("Requests to one member", "Requêtes vers un membre")], ["max_allowed_in_request_queue", say("Requests from one member", "Requêtes d’un membre")]]],
  [say("Trackers", "Trackers"), [
    ["announce_ip", say("Address told to trackers (empty: automatic)", "Adresse annoncée aux trackers (vide : automatique)")], ["announce_port", say("Port told to trackers (0: the real one)", "Port annoncé aux trackers (0 : le vrai)")],
    ["max_concurrent_http_announces", say("Announces at once", "Annonces simultanées")], ["stop_tracker_timeout", say("Wait for trackers when closing (s)", "Attente des trackers à la fermeture (s)")],
    ["announce_to_all_trackers", say("Announce to every tracker of a tier", "Annoncer à tous les trackers d’un groupe")], ["announce_to_all_tiers", say("Announce to every tier", "Annoncer à tous les groupes")],
    ["validate_https_trackers", say("Check HTTPS trackers’ certificates", "Vérifier le certificat des trackers HTTPS")], ["ssrf_mitigation", say("Block announces aimed at the home network", "Bloquer les annonces visant le réseau local")]]],
  [say("Members", "Membres"), [
    ["peer_turnover", say("Members replaced (%)", "Membres remplacés (%)")], ["peer_turnover_cutoff", say("Once connections reach (%)", "Quand les connexions atteignent (%)")], ["peer_turnover_interval", say("Every (s)", "Toutes les (s)")],
    ["dht_bootstrap_nodes", say("DHT starting points", "Points d’entrée DHT")]]],
];
function engineGroups(form, data) {
  const ENGINE_ADVANCED = engineAdvanced(); // now: the language is known
  const usual = snapshot.builtin_client.advanced;
  const yes = (on, text) => (on ? text : null), join = (...parts) => parts.filter(Boolean).join(" · ");
  const speed = (n) => (n ? `${n} ${say("KiB/s", "Kio/s")}` : say("unlimited", "illimité"));
  const root = element("div", undefined, "engine-groups"); form.append(root);
  const group = (title, state, fill) => {
    const node = element("details", undefined, "engine-group"), head = element("summary"), now = element("span", undefined, "muted"), body = element("div", undefined, "settings-fields");
    head.append(element("strong", title), now); node.append(head, body); fill(body);
    node.open = engineOpen.has(title);
    node.addEventListener("toggle", () => (node.open ? engineOpen.add(title) : engineOpen.delete(title)));
    node.addEventListener("invalid", () => { node.open = true; }, true); // Save shows what to correct
    const refresh = () => { now.textContent = state(); }; refresh();
    node.addEventListener("input", refresh); root.append(node);
  };
  // A label with its ⓘ; `needs` hides the field until another one is ticked.
  const add = (body, key, label, type = "number", info = "", options = null, needs = null, on = data) => {
    const input = field(body, label, on, key, type, options), line = input.closest("label");
    if (type === "number") { input.min = key === "checks" ? 1 : 0; if (["ratio", "time", "idle"].includes(key)) input.step = "any"; }
    if (type === "checkbox") {
      const words = element("span"); words.append(...[...line.childNodes].filter((n) => n !== input)); line.append(words); line.classList.add("engine-check");
      if (info) words.append(" ", infoNode(info));
    } else if (info) { const words = element("span", label); words.append(" ", infoNode(info)); line.firstChild.replaceWith(words); }
    if (type === "textarea") { input.rows = 3; line.classList.add("engine-wide"); }
    if (needs) { const show = () => { line.style.display = needs() ? "" : "none"; }; show(); body.addEventListener("input", show); }
    return input;
  };
  // A tick that opens other fields has its own line, so that those stay in pairs.
  const wide = (input, when = () => true) => { const line = input.closest("label"), set = () => line.classList.toggle("engine-wide", when()); set(); input.addEventListener("input", set); };
  const title = (body, text) => body.append(element("h4", text, "engine-wide"));
  group(say("Files", "Fichiers"), () => join(data.incomplete ? say("separate folder while downloading", "dossier à part pendant le téléchargement") : say("downloaded in place", "téléchargés sur place"), yes(data.watched, say("watched folder", "dossier surveillé"))), (b) => {
    add(b, "incomplete", say("Separate folder while downloading", "Dossier à part pendant le téléchargement"), "checkbox", say("Files move to their final folder once complete.", "Les fichiers rejoignent leur dossier final une fois complets."));
    add(b, "incomplete_path", say("Folder of unfinished downloads", "Dossier des téléchargements en cours"), "text", "", null, () => data.incomplete);
    add(b, "preallocate", say("Reserve disk space in advance", "Réserver l’espace disque à l’avance"), "checkbox");
    add(b, "recheck_done", say("Check again once complete", "Revérifier une fois terminé"), "checkbox");
    add(b, "merge_trackers", say("Torrent already there: add its new trackers", "Torrent déjà présent : ajouter ses nouveaux trackers"), "checkbox", say("Never for a private torrent.", "Jamais pour un torrent privé."));
    add(b, "watched", say("Watched folder", "Dossier surveillé"), "text", say("Every .torrent dropped there is added.", "Chaque .torrent déposé dedans est ajouté."));
    add(b, "copy_torrents", say("Keep a copy of .torrent files in", "Garder une copie des .torrent dans"), "text");
    add(b, "excluded_names", say("File names to skip", "Noms de fichiers à ignorer"), "textarea", say("One per line, * for anything: *.lnk. A skipped file is not downloaded.", "Un par ligne, * remplace tout : *.lnk. Un fichier ignoré n’est pas téléchargé."));
  });
  group(say("Connections", "Connexions"), () => join({ both: "TCP + µTP", tcp: "TCP", utp: "µTP" }[data.protocol], `${data.connections} ${say("connections", "connexions")}`, yes(data.ip_filter || data.banned, say("addresses blocked", "adresses bloquées"))), (b) => {
    add(b, "protocol", say("Protocol", "Protocole"), "", "", [["both", "TCP + µTP"], ["tcp", "TCP"], ["utp", "µTP"]]);
    add(b, "open_port", say("Open the port on the router by itself", "Ouvrir le port sur la box automatiquement"), "checkbox", say("UPnP or NAT-PMP. Never used through a VPN or proxy.", "UPnP ou NAT-PMP. Jamais utilisé avec un VPN ou un proxy."));
    add(b, "connections", say("Connections, in all", "Connexions, au total")); add(b, "connections_torrent", say("Connections per torrent", "Connexions par torrent"));
    add(b, "slots", say("Uploads at once, in all", "Envois simultanés, au total")); add(b, "slots_torrent", say("Uploads at once per torrent", "Envois simultanés par torrent"));
    add(b, "ip_filter", say("Address filter file", "Fichier de filtrage d’adresses"), "text", say("A .dat, .p2p or .p2b list.", "Une liste .dat, .p2p ou .p2b."));
    add(b, "banned", say("Blocked addresses", "Adresses bloquées"), "textarea", say("One per line.", "Une par ligne."));
  });
  group(say("Speed", "Vitesse"), () => join(`↓ ${speed(data.down)}`, `↑ ${speed(data.up)}`, yes(data.slow, `${say("reduced", "réduite")} ${data.slow_from}–${data.slow_to}`)), (b) => {
    const unit = say("0: unlimited.", "0 : illimité.");
    add(b, "down", say("Download (KiB/s)", "Réception (Kio/s)"), "number", unit); add(b, "up", say("Upload (KiB/s)", "Envoi (Kio/s)"), "number", unit);
    wide(add(b, "slow", say("Reduced speed at set hours", "Vitesse réduite à certaines heures"), "checkbox")); const on = () => data.slow;
    add(b, "slow_down", say("Reduced download (KiB/s)", "Réception réduite (Kio/s)"), "number", "", null, on); add(b, "slow_up", say("Reduced upload (KiB/s)", "Envoi réduit (Kio/s)"), "number", "", null, on);
    add(b, "slow_from", say("From", "De"), "time", "", null, on); add(b, "slow_to", say("To", "À"), "time", "", null, on);
    add(b, "slow_days", say("Days", "Jours"), "", "", [["all", say("Every day", "Tous les jours")], ["week", say("Weekdays", "En semaine")], ["weekend", say("Weekends", "Le week-end")], ...(say("en", "fr") === "fr" ? ["Lundi", "Mardi", "Mercredi", "Jeudi", "Vendredi", "Samedi", "Dimanche"] : ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]).map((d, i) => [String(i), d])], on);
    add(b, "limit_utp", say("Limit µTP too", "Limiter aussi le µTP"), "checkbox"); add(b, "limit_overhead", say("Count protocol overhead", "Compter le trafic de service"), "checkbox"); add(b, "limit_lan", say("Limit the home network too", "Limiter aussi le réseau local"), "checkbox");
  });
  group(say("Queue", "File d’attente"), () => (data.queue ? `${data.active_down} ${say("downloads", "téléchargements")} · ${data.active_up} ${say("seeds", "seeds")}` : say("everything runs at once", "tout tourne en même temps")), (b) => {
    wide(add(b, "queue", say("Limit how many torrents run at once", "Limiter le nombre de torrents actifs"), "checkbox", say("The others wait their turn. Waiting seeds do not share: leave this off if your tracker counts seeding time.", "Les autres attendent leur tour. Un seed en attente ne partage pas : laissez décoché si votre tracker compte le temps de seed."))); const on = () => data.queue;
    add(b, "active_down", say("Downloads at once", "Téléchargements simultanés"), "number", "", null, on); add(b, "active_up", say("Seeds at once", "Seeds simultanés"), "number", "", null, on); add(b, "active_all", say("In all", "Au total"), "number", "", null, on);
    add(b, "ignore_slow", say("Do not count idle torrents", "Ne pas compter les torrents inactifs"), "checkbox", "", null, on);
    add(b, "checks", say("Checks at once", "Vérifications simultanées"));
  });
  group(say("Seeding limits", "Limites de partage"), () => join(yes(data.ratio_on, `ratio ${data.ratio}`), yes(data.time_on, `${data.time} ${say("days", "jours")}`), yes(data.idle_on, `${data.idle} ${say("idle days", "jours sans envoi")}`)) || say("none, torrents seed for ever", "aucune, partage sans fin"), (b) => {
    for (const [key, label, value] of [["ratio_on", say("Stop at a ratio", "S’arrêter à un ratio"), ["ratio", say("Ratio", "Ratio")]], ["time_on", say("Stop after a seeding time", "S’arrêter après un temps de partage"), ["time", say("Days of seeding", "Jours de partage")]], ["idle_on", say("Stop when nobody downloads", "S’arrêter quand plus personne ne télécharge"), ["idle", say("Days without sending", "Jours sans envoi")]]]) {
      wide(add(b, key, label, "checkbox", key === "ratio_on" ? say("Your trackers’ minimum seeding times still apply: set more than they ask.", "Les durées minimales de vos trackers restent valables : réglez au-dessus.") : ""), () => !data[key]); add(b, value[0], value[1], "number", "", null, () => data[key]);
    }
    const any = () => data.ratio_on || data.time_on || data.idle_on;
    add(b, "reached", say("Applies when", "S’applique quand"), "", "", [["any", say("One limit is reached", "Une limite est atteinte")], ["all", say("All are reached", "Toutes sont atteintes")]], any);
    add(b, "then", say("Then", "Ensuite"), "", "", [["stop", say("Stop the torrent", "Arrêter le torrent")], ["remove", say("Remove it, keep the files", "Le retirer, garder les fichiers")], ["trash", say("Remove it, files to the Trash", "Le retirer, fichiers à la Corbeille")], ["super", say("Super seeding", "Super-partage")]], any);
  });
  group(say("Privacy", "Confidentialité"), () => join(data.dht || data.pex || data.lsd ? [yes(data.dht, "DHT"), yes(data.pex, "PeX"), yes(data.lsd, say("local", "local"))].filter(Boolean).join(", ") : say("trackers only", "trackers seulement"), { allow: say("encryption accepted", "chiffrement accepté"), require: say("encryption required", "chiffrement exigé"), off: say("no encryption", "sans chiffrement") }[data.encryption]), (b) => {
    add(b, "dht", say("Find members through DHT", "Trouver des membres par DHT"), "checkbox", say("Never for private torrents, as for the next two.", "Jamais pour les torrents privés, comme les deux suivants."));
    add(b, "pex", say("Find members through other members (PeX)", "Trouver des membres par les autres membres (PeX)"), "checkbox"); add(b, "lsd", say("Find members on the home network", "Trouver des membres sur le réseau local"), "checkbox");
    add(b, "encryption", say("Encryption", "Chiffrement"), "", "", [["allow", say("Accepted", "Accepté")], ["require", say("Required", "Exigé")], ["off", say("Off", "Désactivé")]]);
    add(b, "anonymous", say("Anonymous mode", "Mode anonyme"), "checkbox", say("Other members and public trackers no longer see the name TorrentLinker. Private trackers still do, and many refuse anonymous members.", "Les autres membres et les trackers publics ne voient plus le nom TorrentLinker. Les trackers privés le voient toujours, et beaucoup refusent les membres anonymes."));
    add(b, "extra_trackers", say("Trackers added to new downloads", "Trackers ajoutés aux nouveaux téléchargements"), "textarea", say("One per line. Never added to a private torrent.", "Un par ligne. Jamais ajoutés à un torrent privé."));
  });
  const count = () => ENGINE_ADVANCED.flatMap(([, rows]) => rows).filter(([key]) => data.advanced[key] !== usual[key]).length;
  group(say("Advanced", "Avancé"), () => (count() ? `${count()} ${say("changed", count() > 1 ? "modifiés" : "modifié")}` : say("default values", "valeurs par défaut")), (b) => {
    const search = element("input"); search.type = "search"; search.placeholder = say("Find an option", "Chercher une option"); search.setAttribute("aria-label", search.placeholder); search.className = "engine-wide"; b.append(search);
    const parts = ENGINE_ADVANCED.map(([name, rows]) => { title(b, name); const head = b.lastChild; return [head, rows.map(([key, label, options]) => add(b, key, label, options ? "" : { boolean: "checkbox", number: "number" }[typeof usual[key]] || "text", "", options || null, null, data.advanced).closest("label"))]; });
    search.addEventListener("input", (event) => { event.stopPropagation(); const wanted = search.value.trim().toLowerCase(); for (const [head, lines] of parts) { for (const line of lines) line.style.display = line.textContent.toLowerCase().includes(wanted) ? "" : "none"; head.style.display = lines.some((l) => l.style.display === "") ? "" : "none"; } });
    const reset = button(say("Back to default values", "Revenir aux valeurs par défaut"), () => { data.advanced = { ...usual }; $("settings-status").textContent = say("Unsaved changes", "Modifications non enregistrées"); render(); }); reset.classList.add("engine-start"); b.append(reset);
  });
}
