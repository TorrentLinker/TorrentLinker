"use strict";
// One toast for every panel: bottom-right, stacked. Errors stay long enough to read,
// then fade; both kinds can also be dismissed. Colours come from base.css.
const TLToast = (() => {
  let stack;
  function container() {
    if (!stack) {
      stack = document.createElement("div");
      stack.className = "tl-toasts";
      stack.popover = "manual";
      document.body.append(stack);
    }
    // In the top layer, above any open dialog; shown again each time so it stays on top.
    try {
      stack.hidePopover();
      stack.showPopover();
    } catch {}
    return stack;
  }
  const fr = () => document.documentElement.lang === "fr";
  // The server always sends English. Every known user-facing sentence has its French here, so
  // a panel shows the user's language; an unknown sentence stays as the server wrote it.
  const french = {
    "The built-in client is not included in this installation.": "Le client intégré n’est pas inclus dans cette installation.",
    "TorrentLinker's own client is already one of your clients.": "Le client intégré à TorrentLinker fait déjà partie de vos clients.",
    "Choose the folder of unfinished downloads.": "Choisissez le dossier des téléchargements en cours.",
    "Choose a download folder.": "Choisissez un dossier de téléchargement.",
    "A selected torrent no longer exists. Refresh the list.": "Un torrent sélectionné n’existe plus. Actualisez la liste.",
    "None of these torrents can be moved now.": "Aucun de ces torrents ne peut être transféré pour l’instant.",
    "Torrents are being moved already.": "Un transfert est déjà en cours.",
    "The built-in client is not one of your clients.": "Le client intégré ne fait pas partie de vos clients.",
    "Wait for the transfer under way to end.": "Attendez la fin du transfert en cours.",
    "The built-in client is not running.": "Le client intégré n’est pas démarré.",
    "No torrent with the same files and sizes was found": "Aucun torrent avec les mêmes fichiers et tailles",
    "Rate limited": "Limite de requêtes atteinte",
    "The torrent left the Torrent Client": "Le torrent a quitté le client torrent",
    "Stopped": "Annulée",
    "Stopped in the client": "À l’arrêt dans le client",
    "Started in the client": "Démarré dans le client",
    "The tracker did not respond (HTTP 522). Retry in one minute.": "Le tracker ne répond pas (HTTP 522). Réessayez dans une minute.",
    "No free download unit is available on C411.": "Votre solde de DL gratuits C411 est épuisé.",
    "C411 did not return a free-download receipt. The torrent was not sent.": "C411 n’a pas renvoyé de reçu pour le DL gratuit. Le torrent n’a pas été envoyé au client.",
    "C411 did not confirm free coverage. The torrent was not sent.": "C411 n’a pas confirmé la gratuité. Le torrent n’a pas été envoyé au client.",
    "The downloaded torrent does not match the selected result.": "Le fichier torrent reçu ne correspond pas à la release sélectionnée.",
    "Already in the torrent client.": "Ce torrent est déjà présent dans le client.",
    "The client refused the login. Check the username and password (or API key) in Settings, then press Test. No automatic login is tried until then.":
      "Le client a refusé la connexion. Vérifiez l’identifiant et le mot de passe (ou la clé API) dans les paramètres, puis appuyez sur Tester. Aucune connexion automatique n’est tentée d’ici là.",
    "qBittorrent has banned this IP address after too many failed logins. Restart qBittorrent (or wait for the ban to end), check the username and password in Settings, then press Test.":
      "qBittorrent a banni cette adresse IP après trop d’échecs de connexion. Redémarrez qBittorrent (ou attendez la fin du bannissement), vérifiez l’identifiant et le mot de passe dans les paramètres, puis appuyez sur Tester.",
    "Connect your Torrent Client in Settings first.":
      "Connectez d’abord votre client torrent dans les paramètres.",
    "Add your c411 API key in Settings first.":
      "Ajoutez d’abord votre clé API c411 dans les paramètres.",
    "Connect Prowlarr or Jackett first.": "Connectez d’abord Prowlarr ou Jackett.",
    "Add a mounted Library Folder in Settings first.":
      "Ajoutez d’abord un dossier de bibliothèque monté dans les paramètres.",
    "Select Local Items first.": "Sélectionnez d’abord des éléments locaux.",
    "Scan the Library and select a Local Item first.":
      "Analysez d’abord la bibliothèque et sélectionnez un élément local.",
    "Check this Local Item's Candidates first.":
      "Examinez d’abord les candidats de cet élément local.",
    "Select a current Candidate first.": "Sélectionnez d’abord un candidat actuel.",
    "Choose an Upload Category first.": "Choisissez d’abord une catégorie d’upload.",
    "Choose an Upload subcategory first.": "Choisissez d’abord une sous-catégorie d’upload.",
    "Link this app to the community first.": "Liez d’abord cette application à la communauté.",
    "Sign in to c411 in Settings → Connections first.":
      "Connectez-vous d’abord à c411 dans Paramètres → Connexions.",
    "Refresh the c411 profile first.": "Actualisez d’abord le profil c411.",
    "Turn on session downloads in Settings → Connections → c411 first.":
      "Activez d’abord les téléchargements par session dans Paramètres → Connexions → c411.",
    "A selected torrent no longer exists. Refresh the list first.":
      "Un torrent sélectionné n’existe plus. Actualisez d’abord la liste.",
    "Review the Upload description, files and category warnings first.":
      "Vérifiez d’abord la description, les fichiers et les avertissements de catégorie de l’upload.",
    "Configure and verify a mounted Download Folder in Settings first. A seedbox API connection alone cannot check existing files.":
      "Configurez et vérifiez d’abord un dossier de téléchargement monté dans les paramètres. Une connexion API à une seedbox ne suffit pas pour vérifier les fichiers existants.",
    "Cannot reach the service from this server. Check its address, port, network and proxy settings.":
      "Ce serveur ne peut pas joindre le service. Vérifiez son adresse, son port, le réseau et le proxy.",
    "Cannot connect from this server. Check the address, port, TLS certificate and proxy settings.":
      "Connexion impossible depuis ce serveur. Vérifiez l’adresse, le port, le certificat TLS et le proxy.",
    "The service refused authentication. Check the username, password or API key permissions.":
      "Le service a refusé l’authentification. Vérifiez l’identifiant, le mot de passe ou les droits de la clé API.",
    "Authentication failed. Check the username, password or client API key.":
      "Échec de l’authentification. Vérifiez l’identifiant, le mot de passe ou la clé API du client.",
    "Enter your TMDb API key.": "Saisissez votre clé API TMDb.",
    "Enter your ComicVine API key.": "Saisissez votre clé API ComicVine.",
    "ComicVine refused the API key.": "ComicVine a refusé la clé API.",
    "ComicVine did not answer. Try again later.": "ComicVine ne répond pas. Réessayez plus tard.",
    "Enter your StashDB API key.": "Saisissez votre clé API StashDB.",
    "StashDB refused the API key.": "StashDB a refusé la clé API.",
    "StashDB did not answer. Try again later.": "StashDB ne répond pas. Réessayez plus tard.",
    "Enter your TPDB API key.": "Saisissez votre clé API TPDB.",
    "TPDB refused the API key.": "TPDB a refusé la clé API.",
    "TPDB did not answer. Try again later.": "TPDB ne répond pas. Réessayez plus tard.",
    "TMDb refused the API key.": "TMDb a refusé la clé API.",
    "TMDb test failed. Check your connection and try again.":
      "Le test TMDb a échoué. Vérifiez votre connexion et réessayez.",
    "Operation failed. Check the connection, folder permissions and available space before retrying.":
      "L’opération a échoué. Vérifiez la connexion, les droits sur les dossiers et l’espace disponible avant de réessayer.",
    "TorrentLinker cannot write settings.json. Check that the file is not locked or read-only, and that its disk has free space.":
      "TorrentLinker ne peut pas écrire settings.json. Vérifiez que le fichier n’est pas verrouillé ou en lecture seule, et qu’il reste de l’espace sur son disque.",
    "Candidates were found, but none match this item's files.":
      "Des candidats ont été trouvés, mais aucun ne correspond aux fichiers de cet élément.",
    "No candidate found. Try another search.":
      "Aucun candidat trouvé. Cet élément reste orphelin ; relancez la recherche plus tard.",
    "This torrent is absent or uses another location. Check the Torrent Client.":
      "Ce torrent est absent du client ou enregistré à un autre emplacement. Vérifiez son dossier dans le client torrent.",
    "Only partial Candidates match this item. Review the missing files.":
      "Seuls des candidats partiels correspondent à cet élément. Vérifiez les fichiers manquants.",
    "A Candidate matches all required files, but its torrent also contains ignored files. Full verification requires those files.":
      "Un candidat correspond à tous les fichiers requis, mais son torrent contient aussi des fichiers ignorés. Ces fichiers sont nécessaires pour une vérification complète.",
    "A full Candidate matches files inside an archive. Extract and verify it.":
      "Un candidat complet correspond aux fichiers d’une archive. Extrayez-la et vérifiez-la.",
    "An archive matches some files. Review the missing files before extraction.":
      "Une archive correspond à certains fichiers. Vérifiez les fichiers manquants avant l’extraction.",
  };
  // Sentences that carry a name or a number.
  const patterns = [
    [/^This client still holds (\d+) torrents\. Remove them or move them to another client first\.$/, (n) => `Ce client contient encore ${n} torrents. Retirez-les ou déplacez-les vers un autre client d’abord.`],
    [/^This is not an address: (.+)$/, (text) => `Ce n’est pas une adresse : ${text}`],
    [/^This is not a tracker's address: (.+)$/, (text) => `Ce n’est pas une adresse de tracker : ${text}`],
    [/^(.+) manages this folder\.$/, (name) => `${name} gère ce dossier.`],
    [/^(.+) provided only a magnet link\. A \.torrent file is required to verify local files\.$/, (name) => `${name} ne fournit qu’un lien magnet. Le fichier .torrent est nécessaire pour vérifier les fichiers locaux.`],
    [/^C411 rejected the free-download request \(HTTP (\d+)\)\. The torrent was not sent\.$/, code => `C411 a refusé la demande de DL gratuit (HTTP ${code}). Le torrent n’a pas été envoyé au client.`],
    [/^the Indexer refused the API key \(HTTP (\d+)\).*DL gratuits \(dépense\) scope$/, code => `C411 a refusé la demande de DL gratuit (HTTP ${code}). Le torrent n’a pas été envoyé au client.`],
    [/^C411 returned HTTP (\d+) before confirming free coverage\. The torrent was not sent\.$/, code => `C411 a renvoyé HTTP ${code} sans confirmer la gratuité. Le torrent n’a pas été envoyé au client.`],
    [/^Add the API key of (.+) first\.$/, (name) => `Ajoutez d’abord la clé API de ${name}.`],
    [/^Enter your (.+) API key\.$/, (name) => `Saisissez votre clé API ${name}.`],
    [
      /^(.+) test failed\. Check its API key and your connection\.$/,
      (name) => `Le test de ${name} a échoué. Vérifiez sa clé API et votre connexion.`,
    ],
    [/^(.+) already has its own API key\.$/, (name) => `${name} a déjà sa propre clé API.`],
    [
      /^This address is (.+)'s own: turn \1 on in its Connections tab instead of adding it here\.$/,
      (name) => `Cette adresse est celle de ${name} : activez ${name} à son onglet au lieu de l’ajouter ici.`,
    ],
  ];
  function translate(message) {
    message = String(message ?? "");
    if (!fr()) return message;
    return message
      .split(" · ")
      .map((part) => {
        // A client's error may come as "Client name: sentence".
        const at = part.indexOf(": ");
        const name = at < 0 ? "" : part.slice(0, at + 2);
        for (const sentence of at < 0 ? [part] : [part, part.slice(name.length)]) {
          const prefix = sentence === part ? "" : name;
          if (french[sentence]) return prefix + french[sentence];
          for (const [pattern, build] of patterns) {
            const found = sentence.match(pattern);
            if (found) return prefix + build(...found.slice(1));
          }
        }
        return part;
      })
      .join(" · ");
  }
  function show(message, kind = "ok") {
    if (!message) return null;
    // A panel that asked before the sign-in finished: the login screen is already the answer.
    if (message === "Sign in first.") return null;
    message = translate(message);
    const failed = kind === "bad";
    // The same error, such as a client refusing its login on every refresh, shows once.
    if (failed) {
      const same = [...container().querySelectorAll(".tl-toast.bad > span")].find(
        (node) => node.textContent === message,
      );
      if (same) return same.parentNode;
    }
    const node = document.createElement("div");
    node.className = `tl-toast ${failed ? "bad" : "ok"}`;
    node.setAttribute("role", failed ? "alert" : "status");
    const text = document.createElement("span");
    text.textContent = message;
    node.append(text);
    const close = () => node.remove();
    if (failed) {
      const button = document.createElement("button");
      button.type = "button";
      button.className = "tl-toast-close";
      button.textContent = "×";
      button.setAttribute("aria-label", document.documentElement.lang === "fr" ? "Fermer" : "Close");
      button.onclick = close;
      node.append(button);
    }
    setTimeout(close, failed ? 10000 : 4000);
    container().append(node);
    return node;
  }
  // An error, from a thrown Error or a plain sentence: translated and timed.
  const error = (problem) => show(problem?.message ?? problem, "bad");
  // What a button says while its work runs.
  const busyLabel = (text) =>
    /^(save|enregistrer)/i.test(text)
      ? fr() ? "Enregistrement…" : "Saving…"
      : /^(test|tester)/i.test(text)
        ? fr() ? "Test en cours…" : "Testing…"
        : fr() ? "En cours…" : "Working…";
  // The button whose click (or form submit) is being handled right now, for work started
  // without naming it. Toggles and tabs are left alone: they have no work to wait for.
  function trigger() {
    const event = window.event;
    const node = event?.submitter || event?.currentTarget;
    if (!(node instanceof HTMLButtonElement)) return null;
    if (node.disabled || node.hasAttribute("aria-busy")) return null;
    return node.matches("[aria-pressed],[aria-expanded],[role=tab],[data-tab]") ? null : node;
  }
  // One way to run a button's action: the button is disabled and says it is busy; the work's
  // returned sentence becomes a success toast, a thrown error a sticky one. Returns the value.
  // Marks a button busy and returns the function that releases it. An icon button keeps its
  // icon; a quick action does not flash the new wording.
  function working(node) {
    if (!node) return () => {};
    const text = node.textContent;
    let swap = 0,
      label = "";
    node.disabled = true;
    node.setAttribute("aria-busy", "true");
    if (!node.children.length && text.trim().length > 2)
      swap = setTimeout(() => (node.textContent = label = busyLabel(text)), 200);
    return () => {
      clearTimeout(swap);
      node.disabled = false;
      node.removeAttribute("aria-busy");
      if (label && node.textContent === label) node.textContent = text;
    };
  }
  async function busy(node, work, { quiet = false } = {}) {
    if (node === undefined) node = trigger();
    else if (node?.disabled) return undefined;
    const release = working(node);
    try {
      const value = await work();
      if (!quiet && typeof value === "string") show(value, "ok");
      return value;
    } catch (problem) {
      error(problem);
      return undefined;
    } finally {
      release();
    }
  }
  // A line a panel writes its result to also becomes a toast, and the line is emptied so the
  // message shows once. A progress line ending in an ellipsis stays where it is.
  function mirror(line, kind = "bad") {
    if (!line) return;
    line.classList.add("tl-mirrored");
    new MutationObserver(() => {
      const text = line.textContent.trim();
      if (!text || text.endsWith("…")) return;
      show(text, kind);
      line.textContent = "";
      if (line.hasAttribute("hidden")) line.hidden = true;
    }).observe(line, { childList: true, characterData: true, subtree: true });
  }
  // A button that just runs work: busy while it runs, a sticky toast on failure, nothing else.
  const press = (node, work) => busy(node, work, { quiet: true });
  // A line marked data-toast="bad" (or "ok") in a panel's HTML is mirrored without more code.
  const mirrorMarked = () =>
    document.querySelectorAll("[data-toast]").forEach((line) => mirror(line, line.dataset.toast));
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", mirrorMarked);
  else mirrorMarked();
  return { show, error, busy, press, mirror, translate, trigger, working };
})();
