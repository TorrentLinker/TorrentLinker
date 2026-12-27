"use strict";
// Settings › Connections › Network and VPN: every VPN or proxy the app can use, and what goes
// through which (network.py). In the Web UI only: the desktop app keeps its one proxy.
Object.assign(settingsMessages, {
  "The VPN or proxy refused the username, password or key.": "Le VPN ou le proxy a refusé l’identifiant, le mot de passe ou la clé.",
  "The server's certificate was refused.": "Le certificat du serveur a été refusé.",
  "This network no longer exists on this computer.": "Ce réseau n’existe plus sur cette machine.",
  "The server's name was not found.": "Le nom du serveur est introuvable.",
  "The server refuses the connection. Check the address and the port.": "Le serveur refuse la connexion. Vérifiez l’adresse et le port.",
  "No answer through this connection. Check its settings, then try again.": "Aucune réponse par cette connexion. Vérifiez ses réglages, puis réessayez.",
  "Torrents need a VPN or a SOCKS proxy. Choose another connection.": "Les torrents ont besoin d’un VPN ou d’un proxy SOCKS. Choisissez une autre connexion.",
  "This proxy does not answer.": "Ce proxy ne répond pas.",
  "This proxy does not answer. Check its address, username and password.": "Ce proxy ne répond pas. Vérifiez son adresse, l’identifiant et le mot de passe.",
  "The VPN engine did not start.": "Le moteur VPN n’a pas démarré.",
  "The VPN engine is not installed here.": "Le moteur VPN n’est pas installé ici.",
  "Tor is not installed here.": "Tor n’est pas installé ici.",
  "Tor is for searches and details only. Choose it service by service.": "Tor sert aux recherches et aux fiches seulement. Choisissez-le service par service.",
  "This SSH server is not the one of the first connection. If you changed it, remove this connection and add it again.": "Ce serveur SSH n’est pas celui de la première connexion. Si vous l’avez changé, retirez cette connexion et ajoutez-la à nouveau.",
  "This SSH server does not answer. Check its address and port.": "Ce serveur SSH ne répond pas. Vérifiez son adresse et son port.",
  "Unknown connection.": "Connexion inconnue.",
  "Unknown kind of connection.": "Type de connexion inconnu.",
  "Unknown company VPN.": "VPN d’entreprise inconnu.",
  "This connection no longer exists. Choose another one.": "Cette connexion n’existe plus. Choisissez-en une autre.",
  "This file is too large to be a VPN configuration.": "Ce fichier est trop gros pour une configuration VPN.",
  "Check the address: a name or an IP address only.": "Vérifiez l’adresse : un nom ou une adresse IP seulement.",
  "Check the port: a number from 1 to 65535.": "Vérifiez le port : un nombre de 1 à 65535.",
  "Choose the network of the VPN.": "Choisissez le réseau du VPN.",
  "Tailscale needs an exit node: the machine the traffic leaves from.": "Tailscale demande un nœud de sortie : la machine par laquelle le trafic sort.",
  "The server address in this file is not valid.": "L’adresse du serveur dans ce fichier n’est pas valide.",
  "This is not a WireGuard file (.conf).": "Ce n’est pas un fichier WireGuard (.conf).",
  "This is not a complete WireGuard file: a key or the server is missing.": "Ce fichier WireGuard est incomplet : il manque une clé ou le serveur.",
  "This is an AmneziaWG file. Ask your provider for a WireGuard one.": "C’est un fichier AmneziaWG. Demandez un fichier WireGuard à votre fournisseur.",
  "This WireGuard file gives no address (Address).": "Ce fichier WireGuard ne donne pas d’adresse (Address).",
  "This WireGuard file does not name its server (Endpoint).": "Ce fichier WireGuard n’indique pas son serveur (Endpoint).",
  "A key in this WireGuard file is not valid.": "Une clé de ce fichier WireGuard n’est pas valide.",
  "An address in this WireGuard file is not valid.": "Une adresse de ce fichier WireGuard n’est pas valide.",
  "A line of this OpenVPN file could not be read.": "Une ligne de ce fichier OpenVPN est illisible.",
  "This OpenVPN file is cut short.": "Ce fichier OpenVPN est incomplet.",
  "This OpenVPN file uses <connection> blocks, which are not supported.": "Ce fichier OpenVPN utilise des blocs <connection>, qui ne sont pas pris en charge.",
  "This OpenVPN file uses a network bridge (tap), which is not supported.": "Ce fichier OpenVPN utilise un pont réseau (tap), qui n’est pas pris en charge.",
  "This OpenVPN file does not name its server (remote).": "Ce fichier OpenVPN n’indique pas son serveur (remote).",
  "This OpenVPN file has no certificate authority (ca).": "Ce fichier OpenVPN n’a pas d’autorité de certification (ca).",
  "This OpenVPN file refers to another file (certificate or key). Ask your provider for a single file that contains everything.": "Ce fichier OpenVPN renvoie à un autre fichier (certificat ou clé). Demandez à votre fournisseur un seul fichier qui contient tout.",
  "This OpenVPN file needs a .p12 certificate, which is not supported.": "Ce fichier OpenVPN demande un certificat .p12, qui n’est pas pris en charge.",
  "This OpenVPN file needs a security key, which is not supported.": "Ce fichier OpenVPN demande une clé de sécurité, qui n’est pas prise en charge.",
  "This OpenVPN file uses a shared key instead of certificates: not supported.": "Ce fichier OpenVPN utilise une clé partagée au lieu de certificats : ce n’est pas pris en charge.",
  "This OpenVPN file goes through another proxy, which is not supported.": "Ce fichier OpenVPN passe par un autre proxy, ce qui n’est pas pris en charge.",
  "This VPN asks for a username and a password.": "Ce VPN demande un identifiant et un mot de passe.",
  "This link could not be read. Copy it again, whole.": "Ce lien est illisible. Copiez-le à nouveau, en entier.",
  "This link is not one the app knows: ss, vless, vmess, trojan, hysteria2 or tuic.": "Ce lien n’est pas d’un type connu : ss, vless, vmess, trojan, hysteria2 ou tuic.",
  "The server in this link is not valid.": "Le serveur de ce lien n’est pas valide.",
  "This link uses a transport that is not supported.": "Ce lien utilise un transport qui n’est pas pris en charge.",
  "This link uses an encryption that is not supported.": "Ce lien utilise un chiffrement qui n’est pas pris en charge.",
  "This link disguises its traffic in a way that is not supported.": "Ce lien déguise son trafic d’une façon qui n’est pas prise en charge.",
  "This link needs a Shadowsocks plugin, which is not supported.": "Ce lien demande une extension Shadowsocks, qui n’est pas prise en charge.",
  "This link pins a certificate, which is not supported.": "Ce lien impose un certificat, ce qui n’est pas pris en charge.",
});
const NET_KINDS = () => [
  ["VPN", [["wireguard", "WireGuard"], ["openvpn", "OpenVPN"], ["openconnect", say("Company VPN (Cisco, Fortinet…)", "VPN d’entreprise (Cisco, Fortinet…)")], ["tailscale", "Tailscale"], ["interface", say("VPN already on this computer", "VPN déjà actif sur cette machine")]]],
  ["Proxy", [["socks5", "SOCKS5"], ["socks4", "SOCKS4"], ["http", "HTTP"], ["https", "HTTPS"], ["ssh", say("SSH tunnel", "Tunnel SSH")], ["link", "Shadowsocks, VLESS, VMess, Trojan, Hysteria 2, TUIC"]]],
  [say("Anonymous networks", "Réseaux anonymes"), [["tor", "Tor"]]],
];
const NET_NATIVE = ["socks5", "http", "https"]; // the others need the engine
const netKindName = (kind) => NET_KINDS().flatMap(([, list]) => list).find(([id]) => id === kind)?.[1] || kind;
// Torrents: only those of the client built into TorrentLinker; another client has its own way out.
const netServices = () => [
  ["trackers", say("c411 and the other indexers", "c411 et les autres indexeurs"), say("Some trackers limit changes of address: use the same connection as your torrents, and check their rules on VPNs.", "Certains trackers limitent les changements d’adresse : prenez la même connexion que vos torrents et vérifiez leurs règles sur les VPN.")],
  ...(snapshot.clients.some((c) => c.client === "builtin") ? [["torrents", say("Torrents of the built-in client", "Torrents du client intégré"), say("A VPN or a SOCKS proxy: the other kinds cannot carry torrents.", "Un VPN ou un proxy SOCKS : les autres types ne transportent pas les torrents.")]] : []),
  ["info", say("Details, posters and subtitles", "Fiches, affiches et sous-titres")],
  ["notify", say("Notifications and IRC announces", "Notifications et annonces IRC")],
  ["assistant", say("Assistant", "Assistant")],
  ["updates", say("App updates", "Mises à jour de l’application")],
];
const netApi = (action, body) => connectionApi(action ? `network/${action}` : "network", body);
function netPlace(c) {
  if (!c.address) return c.server;
  let country = c.country || "";
  try { if (country) country = new Intl.DisplayNames([language], { type: "region" }).of(country); } catch { /* the code is shown */ }
  return [c.address, country].filter(Boolean).join(", ");
}
function netState(c) {
  const place = netPlace(c);
  const text = !c.used ? (c.address ? say("Tested", "Testé") : say("Not used", "Non utilisé"))
    : c.state === "on" ? say("Connected", "Connecté")
    : c.state === "down" ? `${say("Disconnected", "Déconnecté")} · ${settingsError(c.reason || "")}`.replace(/ · $/, "")
    : say("Connecting…", "Connexion en cours…");
  return [[text, place].filter(Boolean).join(" · "), c.used && c.state === "down" ? "bad" : c.used && c.state === "on" ? "ok" : ""];
}
function netSelect(data, value, label, extra = [], usable = () => true) {
  const node = element("select");
  node.setAttribute("aria-label", label);
  const options = [["", say("Direct connection", "Connexion directe")], ...data.connections.filter(usable).map((c) => [c.id, c.name]), ...extra];
  // A removed connection stays chosen, and blocks, until another one is.
  if (!options.some(([id]) => id === value)) options.push([value, say("Removed: choose another one", "Retirée : choisissez-en une autre")]);
  for (const [id, text] of options) { const o = element("option", text); o.value = id; node.append(o); }
  node.value = value;
  return node;
}
async function settingsNetwork(root) {
  netDraw(root, await netApi());
}
function netDraw(root, data) {
  if (!root.isConnected) return;
  const lines = new Map();
  const card = plainCard(say("VPN and proxies", "VPN et proxys"), say("TorrentLinker opens these connections itself, without administrator rights. The rest of the computer is not affected.", "TorrentLinker ouvre lui-même ces connexions, sans droits d’administrateur. Le reste de l’ordinateur n’est pas concerné."));
  card.id = "network-card";
  if (!data.engine)
    card.append(element("p", say("The VPN engine (sing-box) is not installed here: only SOCKS5, HTTP and HTTPS proxies can be used.", "Le moteur VPN (sing-box) n’est pas installé ici : seuls les proxys SOCKS5, HTTP et HTTPS sont utilisables."), "note-warn"));
  for (const c of data.connections) {
    const row = element("div", undefined, "net-row"), who = element("div"), head = element("div", undefined, "net-head");
    head.append(element("b", c.name), tag(netKindName(c.kind)));
    const line = element("p", undefined, "test-result");
    line.setAttribute("role", "status");
    lines.set(c.id, line);
    who.append(head, line);
    const acts = element("div", undefined, "net-actions");
    acts.append(
      button(say("Test", "Tester"), async () => {
        const seen = await netApi("test", { id: c.id });
        show(await netApi());
        return `${say("Address seen by c411", "Adresse vue par c411")} : ${netPlace(seen)}`;
      }),
      button(say("Edit", "Modifier"), () => netDialog(data, c, (next) => netDraw(root, next))),
      button(say("Remove", "Retirer"), async () => {
        if (!confirm(say(`Remove ${c.name}? What used it stops until you choose another connection.`, `Retirer ${c.name} ? Ce qui l’utilise s’arrête jusqu’à ce que vous choisissiez une autre connexion.`))) return;
        netDraw(root, await netApi("remove", { id: c.id }));
      }),
    );
    row.append(who, acts);
    card.append(row);
  }
  function show(next) {
    for (const c of next.connections) {
      const line = lines.get(c.id);
      if (!line) continue;
      const [text, kind] = netState(c);
      if (line.textContent !== text) line.textContent = text;
      line.className = `test-result ${kind}`.trim();
    }
  }
  show(data);
  const add = element("div", undefined, "settings-actions");
  add.append(button(say("Add a VPN or proxy", "Ajouter un VPN ou un proxy"), () => netDialog(data, null, (next) => netDraw(root, next)), "primary"));
  card.append(add);

  const choice = { all: data.all, by: { ...data.by }, block: data.block, dns: data.dns, clients: data.clients };
  const route = plainCard(say("What goes through them", "Ce qui passe par ces connexions"), say("Addresses on your home network (clients, media servers) always stay direct.", "Les adresses de votre réseau local (clients, serveurs multimédia) restent toujours en direct."));
  route.id = "network-routes";
  const everything = netSelect(data, choice.all, say("The whole app", "Toute l’application"), [["by", say("Choose for each service…", "Choisir pour chaque service…")]], (c) => c.kind !== "tor");
  const fields = element("div", undefined, "settings-fields"), rows = element("div", undefined, "net-services");
  fields.append(labelled(say("The whole app", "Toute l’application"), everything));
  route.append(fields, rows);
  const drawServices = () => {
    rows.hidden = choice.all !== "by";
    rows.replaceChildren(...(rows.hidden ? [] : netServices().map(([id, label, help]) => {
      const line = element("label", undefined, "net-service"), text = element("span", label);
      if (help) text.append(" ", infoNode(help));
      const pick = netSelect(data, choice.by[id], label);
      pick.onchange = () => (choice.by[id] = pick.value);
      line.append(text, pick);
      return line;
    })));
  };
  everything.onchange = () => {
    if (everything.value !== "by") for (const id in choice.by) choice.by[id] = everything.value;
    choice.all = everything.value;
    drawServices();
  };
  drawServices();
  const check = (key, label, help) => {
    const line = element("label", undefined, "settings-check"), box = element("input"), text = element("span", label);
    box.type = "checkbox"; box.checked = choice[key]; box.setAttribute("aria-label", label);
    box.onchange = () => (choice[key] = box.checked);
    text.append(" ", infoNode(help));
    line.append(box, text);
    route.append(line);
  };
  // Only for who had ticked it on the single proxy of earlier versions.
  if (data.clients) check("clients", say("Also for the Torrent Clients, even at home", "Aussi pour les clients torrent, même sur votre réseau"), say("Kept from your earlier proxy setting. Untick it to reach them directly.", "Repris de votre ancien réglage de proxy. Décochez pour les joindre directement."));
  check("block", say("Stop if the connection drops", "Tout arrêter si la connexion tombe"), say("Nothing goes out through your normal address meanwhile. Searches and notifications resume by themselves once it is back.", "Rien ne sort par votre adresse habituelle en attendant. Les recherches et les notifications reprennent seules à son retour."));
  check("dns", say("Look names up through it too", "Résoudre aussi les noms par cette connexion"), say("Otherwise your internet provider still sees which sites the app contacts.", "Sinon, votre fournisseur d’accès voit encore quels sites l’application contacte."));
  const save = element("div", undefined, "settings-actions");
  save.append(button(say("Save", "Enregistrer"), async () => {
    netDraw(root, await netApi("choose", choice));
    return say("Settings saved", "Paramètres enregistrés");
  }, "primary"));
  route.append(save);
  root.replaceChildren(card, route);
  // The states move by themselves; the choices being made below are left alone.
  if (data.connections.some((c) => c.used)) {
    const again = async () => {
      if (!card.isConnected) return;
      if (!document.hidden) try { show(await netApi()); } catch { /* the next look tells */ }
      setTimeout(again, 3000);
    };
    setTimeout(again, 1500);
  }
}
function netDialog(data, current, done) {
  const { dialog, form } = aDialog(current ? `${say("Edit", "Modifier")} ${current.name}` : say("Add a VPN or proxy", "Ajouter un VPN ou un proxy"));
  const c = { name: "", kind: data.engine ? "wireguard" : "socks5", ...(current || {}) };
  const kept = (key) => Boolean(current && current.kind === kind.value && current.secrets.includes(key));
  const kind = element("select");
  for (const [group, list] of NET_KINDS()) {
    const usable = list.filter(([id]) => id === c.kind || ((data.engine || NET_NATIVE.includes(id)) && (id !== "tor" || data.tor)));
    if (!usable.length) continue;
    const g = element("optgroup");
    g.label = group;
    for (const [id, text] of usable) { const o = element("option", text); o.value = id; g.append(o); }
    kind.append(g);
  }
  kind.value = c.kind;
  const name = inputOf("text", c.name, say("Home VPN", "VPN maison"));
  const top = element("div", undefined, "settings-fields"), fields = element("div", undefined, "settings-fields net-fields"), result = element("p", undefined, "test-result");
  result.setAttribute("role", "status");
  top.append(labelled("Type", kind), labelled(say("Name", "Nom"), name));
  let inputs = {}; // key: the control whose value is sent
  const typed = () => {
    const body = { id: current?.id || "", kind: kind.value, name: name.value };
    for (const [key, input] of Object.entries(inputs))
      // A secret left empty is kept; one never saved is simply not there.
      if (input.value !== "" || !["password", "config", "key", "link"].includes(key)) body[key] = input.value;
    return body;
  };
  const pick = (key, label, options) => {
    const s = element("select");
    for (const [v, t] of options) { const o = element("option", t); o.value = v; s.append(o); }
    if (options.some(([v]) => v === c[key])) s.value = c[key];
    inputs[key] = s;
    return labelled(label, s);
  };
  const text = (key, label, hint = "", type = "text", value = c[key] ?? "") => { inputs[key] = inputOf(type, value, hint); return labelled(label, inputs[key]); };
  const user = (hint = say("If needed", "Si nécessaire")) => text("username", say("Username", "Identifiant"), hint);
  const pass = (label = say("Password", "Mot de passe"), hint = say("If needed", "Si nécessaire")) => text("password", label, kept("password") ? "••••••••" : hint, "password", "");
  const address = (hint, port) => [text("host", say("Address", "Adresse"), hint), text("port", "Port", "", "number", c.port || port)];
  const file = (key, label, accept, paste) => {
    const f = inputOf("file"), area = element("textarea");
    f.accept = accept;
    area.rows = 4;
    area.placeholder = kept(key) ? say("Already saved. Paste another one to replace it.", "Déjà enregistré. Collez-en un autre pour le remplacer.") : say("…or paste its content", "…ou collez son contenu");
    area.setAttribute("aria-label", paste);
    area.className = "mono";
    area.spellcheck = false;
    f.onchange = async () => {
      if (!f.files[0]) return;
      area.value = await f.files[0].text();
      if (!name.value) name.value = f.files[0].name.replace(/\.[^.]+$/, "");
    };
    inputs[key] = area;
    const w = element("div", undefined, "net-wide");
    w.append(labelled(label, f), area);
    return w;
  };
  const shapes = {
    wireguard: () => [file("config", say("Provider’s file (.conf)", "Fichier du fournisseur (.conf)"), ".conf", say("WireGuard configuration", "Configuration WireGuard"))],
    openvpn: () => [file("config", say("Provider’s file (.ovpn)", "Fichier du fournisseur (.ovpn)"), ".ovpn,.conf", say("OpenVPN configuration", "Configuration OpenVPN")), user(), pass()],
    openconnect: () => [pick("brand", say("Brand", "Marque"), [["anyconnect", "Cisco AnyConnect"], ["gp", "GlobalProtect (Palo Alto)"], ["fortinet", "Fortinet"], ["f5", "F5"], ["pulse", "Pulse / Ivanti"], ["nc", "Juniper Network Connect"]]), text("host", say("Address", "Adresse"), "vpn.exemple.fr"), user(), pass()],
    tailscale: () => [pass(say("Auth key", "Clé d’accès"), "tskey-auth-…"), text("exit_node", say("Exit node", "Nœud de sortie"), say("Name or address", "Nom ou adresse"))],
    interface: () => [pick("interface", say("Network", "Réseau"), data.interfaces.map((i) => [i.name, [i.name, i.address].filter(Boolean).join(" · ")]))],
    socks5: () => [...address("192.168.1.5", 1080), user(), pass()],
    socks4: () => [...address("192.168.1.5", 1080), user()],
    http: () => [...address("proxy.exemple.fr", 8080), user(), pass()],
    https: () => [...address("proxy.exemple.fr", 443), user(), pass()],
    ssh: () => [...address("serveur.exemple.fr", 22), user(""), pass(), file("key", say("Private key, instead of a password", "Clé privée, à la place du mot de passe"), "", say("Private key", "Clé privée"))],
    link: () => { const w = text("link", say("Link from the provider", "Lien donné par le fournisseur"), kept("link") ? "••••••••" : "ss://…  vless://…  hysteria2://…", "text", ""); w.classList.add("net-wide"); return [w]; },
    tor: () => [element("p", say("For searches and details only: Tor is too slow for torrents, and its project asks not to use it for them.", "Pour les recherches et les fiches seulement : Tor est trop lent pour les torrents, et son projet demande de ne pas l’utiliser pour cela."), "file-access-note net-wide")],
  };
  const draw = () => { inputs = {}; fields.replaceChildren(...shapes[kind.value]()); result.textContent = ""; };
  kind.onchange = draw;
  draw();
  const footer = element("div", undefined, "settings-actions");
  footer.append(
    button(say("Test", "Tester"), async () => {
      result.className = "test-result";
      result.textContent = say("Connecting…", "Connexion en cours…");
      try {
        const seen = await netApi("test", typed());
        result.className = "test-result ok";
        result.textContent = `${say("Connected · address seen by c411", "Connecté · adresse vue par c411")} : ${netPlace(seen)}`;
      } catch (error) {
        result.textContent = "";
        throw error;
      }
    }),
    button(current ? say("Save", "Enregistrer") : say("Add", "Ajouter"), async () => {
      const next = await netApi("save", typed());
      dialog.close();
      done(next);
    }, "primary"),
    button(say("Cancel", "Annuler"), () => dialog.close()),
  );
  form.onsubmit = (event) => event.preventDefault();
  form.append(top, fields, result, footer);
}
