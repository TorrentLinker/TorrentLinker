"use strict";
// Settings > Connections > c411: the session TorrentLinker holds itself, and the window where the
// Owner signs in. That window shows an ordinary browser of the server: the picture is an image, and
// the person's own pointer and keys are passed on.
const c411Session = (action, value) => request("c411-session", { action, value });
const c411SessionDay = (at) =>
  new Date(at * 1000).toLocaleString(language === "fr" ? "fr-FR" : "en-GB", { weekday: "long", day: "numeric", month: "long", hour: "2-digit", minute: "2-digit" });
function c411SessionCard(form) {
  const card = plainCard(
    say("c411 account", "Compte c411"),
    say(
      "For what the API key cannot do: comments, votes, messages, requests, notifications and your statistics. You sign in on c411’s own page; its browser can save your login, as usual. Everything is stored encrypted.",
      "Pour ce que la clé API ne permet pas : commentaires, votes, messages, demandes, notifications et vos statistiques. Vous vous connectez sur la page de c411 ; son navigateur peut retenir vos identifiants, comme d’habitude. Tout est enregistré chiffré.",
    ),
  );
  card.id = "c411-session";
  const body = element("div");
  card.append(body);
  form.append(card);
  const client = environment.client_id;
  const draw = (s) => {
    if (!card.isConnected || client !== environment.client_id) return;
    const tabbed = companionTab();
    c411Known = s;
    if (tabbed !== companionTab()) {
      const fresh = element("div");
      connectionTabBar(fresh);
      form.querySelector(".conn-tabs").replaceWith(fresh.firstChild);
    }
    const again = () => (s.own_window ? c411OwnWindow : c411SessionDialog)(draw);
    const line = element("p", undefined, "test-result");
    line.setAttribute("role", "status");
    const acts = element("div", undefined, "settings-actions");
    if (s.state === "on") {
      line.classList.add("ok");
      line.textContent = `${say("Signed in as", "Connecté en tant que")} ${s.username} · ${say("until", "jusqu’au")} ${c411SessionDay(s.ends)}`;
      const renew = button(say("Renew now", "Renouveler"), again);
      renew.disabled = Boolean(s.missing);
      acts.append(
        renew,
        button(say("Sign out", "Se déconnecter"), async () => {
          if (confirm(s.extension
            ? say("Sign out? The browser extension takes over.", "Se déconnecter ? L’extension du navigateur prend le relais.")
            : say("Sign out? Comments, votes and messages wait until you sign in again.", "Se déconnecter ? Les commentaires, votes et messages attendront votre prochaine connexion.")))
            draw(await c411Session("sign-out"));
        }),
      );
    } else {
      if (s.state === "ended") {
        line.className = "note-warn";
        line.textContent = say("The session has ended.", "La session est terminée.");
        if (s.waiting)
          line.textContent += s.waiting === 1
            ? say(" 1 action is waiting; it will leave once you sign in.", " 1 action attend ; elle partira dès votre connexion.")
            : say(` ${s.waiting} actions are waiting; they will leave once you sign in.`, ` ${s.waiting} actions attendent ; elles partiront dès votre connexion.`);
      } else line.textContent = say("Not signed in", "Non connecté");
      const open = button(say("Sign in to c411", "Se connecter à c411"), again, "primary");
      open.disabled = Boolean(s.missing);
      acts.append(open);
    }
    const warn = element("label", undefined, "settings-check"),
      box = element("input"),
      words = element("span", say("Notify me the day before it ends", "Me prévenir la veille de la fin"));
    box.type = "checkbox";
    box.checked = s.warn;
    box.setAttribute("aria-label", words.textContent);
    box.onchange = () => guard(async () => draw(await c411Session("warn", { enabled: box.checked })));
    words.append(" ", infoNode(say("c411 ends every session after 7 days, even when it is used. Signing in again takes a minute.", "c411 termine chaque session au bout de 7 jours, même si elle sert. Se reconnecter prend une minute.")));
    warn.append(box, words);
    const files = element("label", undefined, "settings-check"),
      pick = element("input"),
      about = element("span", say("Download .torrent files with my c411 session", "Télécharger les .torrent avec ma session c411"));
    pick.type = "checkbox";
    pick.checked = s.downloads;
    pick.disabled = s.state !== "on";
    pick.setAttribute("aria-label", about.textContent);
    pick.onchange = () => guard(async () => draw(await c411Session("downloads", { enabled: pick.checked })));
    about.append(" ", infoNode(say("If c411 refuses the session, these downloads stop. They never fall back to the API key.", "Si c411 refuse la session, ces téléchargements s’arrêtent. Ils ne passent jamais par la clé API.")));
    files.append(pick, about);
    body.replaceChildren(line, warn, files);
    if (s.saved) {
      const kept = element("p", undefined, "session-saved"),
        forget = element("button", say("Forget", "Oublier"), "conn-link");
      forget.type = "button";
      forget.onclick = () =>
        guard(async () => {
          if (confirm(say("Forget the saved login? The current session stays open.", "Oublier l’identifiant enregistré ? La session en cours reste ouverte.")))
            draw(await c411Session("forget"));
        });
      kept.append(say("Saved login: ", "Identifiant enregistré : "), element("b", s.saved), " · ", forget);
      body.append(kept);
    }
    body.append(acts);
    if (s.extension) {
      const old = element("div", undefined, "session-old");
      if (s.state === "on")
        old.append(
          element("p", say("The browser extension is no longer used. You can remove it.", "L’extension du navigateur ne sert plus. Vous pouvez la retirer.")),
          button(say("Remove the extension", "Retirer l’extension"), () => removeExtension(draw)),
        );
      else if (!s.missing)
        old.append(element("p", say("For now your browser extension does this work. Sign in here and TorrentLinker takes over.", "Pour l’instant, l’extension de votre navigateur fait ce travail. Connectez-vous ici et TorrentLinker prend le relais.")));
      if (old.firstChild) body.append(old);
    }
    if (s.missing)
      body.append(element("p", s.missing === "kernel"
        ? say("The sign-in window needs a Linux 6.12 kernel or newer on this server. The browser extension still works.", "La fenêtre de connexion demande un noyau Linux 6.12 ou plus récent sur ce serveur. L’extension navigateur fonctionne toujours.")
        : say("The sign-in window needs Chromium and TigerVNC on the server. The Docker image has both.", "La fenêtre de connexion demande Chromium et TigerVNC sur le serveur. L’image Docker contient les deux."), "muted"));
  };
  queueMicrotask(() => guard(async () => draw(await c411Session("state"))));
}
// Unpairs the extension here; only the browser can delete it.
function removeExtension(draw) {
  const { dialog, form } = aDialog(say("Remove the extension", "Retirer l’extension"));
  const steps = element("ol", undefined, "session-steps"),
    acts = element("div", undefined, "settings-actions");
  steps.append(
    element("li", say("TorrentLinker unpairs it. Your c411 session stays open.", "TorrentLinker la dissocie. Votre session c411 reste ouverte.")),
    element("li", say("In your browser, right-click the TorrentLinker extension’s icon, then remove it.", "Dans votre navigateur, faites un clic droit sur l’icône de l’extension TorrentLinker, puis supprimez-la.")),
  );
  acts.append(
    button(say("Unpair", "Dissocier"), async () => {
      const s = await c411Session("unpair");
      dialog.close();
      draw(s);
      return say("Extension unpaired", "Extension dissociée");
    }, "primary"),
    button(say("Cancel", "Annuler"), () => dialog.close()),
  );
  form.onsubmit = (event) => event.preventDefault();
  form.append(steps, acts);
}
// The desktop app: c411's page opens in a real browser window of this computer.
function c411OwnWindow(done) {
  const { dialog, form } = aDialog(say("Sign in to c411", "Se connecter à c411"));
  const words = element("p", say("Opening c411…", "Ouverture de c411…")),
    acts = element("div", undefined, "settings-actions"),
    finish = button(say("Done", "Terminer"), () => c411Session("done"), "primary");
  words.setAttribute("role", "status");
  finish.hidden = true;
  acts.append(finish, button(say("Cancel", "Annuler"), () => dialog.close()));
  form.onsubmit = (event) => event.preventDefault();
  form.append(words, acts);
  let live = true, signed = false;
  dialog.addEventListener("close", () => {
    if (live) c411Session("close").then((s) => signed && done(s)).catch(() => {});
    live = false;
  });
  (async () => {
    try {
      await c411Session("open", { width: 520, height: 760, scale: 1, language: language === "fr" ? "fr" : "en" });
      while (live) {
        const s = await c411Session("state");
        if (!live) return;
        if (s.window === "open") {
          signed = s.offer;
          finish.hidden = !s.offer;
          words.textContent = s.offer
            ? say("Signed in. Save your password in the c411 window, or finish.", "Connecté. Enregistrez votre mot de passe dans la fenêtre de c411, ou terminez.")
            : say("Sign in in the c411 window that has just opened. It closes by itself.", "Connectez-vous dans la fenêtre de c411 qui vient de s’ouvrir. Elle se ferme toute seule.");
          await new Promise((r) => setTimeout(r, 700));
          continue;
        }
        live = false;
        if (s.window === "done") {
          dialog.close();
          done(s);
        } else if (/^Different c411 account/.test(s.error))
          words.textContent = say("This is another c411 account. Sign in with the account of the API key.", "C’est un autre compte c411. Connectez-vous avec le compte de la clé API.");
        else if (s.error) words.textContent = say("The session could not be saved. Close and try again.", "La session n’a pas pu être enregistrée. Fermez et réessayez.");
        else words.textContent = say("The window was closed. Close and try again.", "La fenêtre a été fermée. Fermez et réessayez.");
      }
    } catch (error) {
      live = false;
      words.textContent = /profile first/.test(error.message) ? say("Enter your c411 API key below first.", "Saisissez d’abord votre clé API c411, plus bas.") : error.message;
    }
  })();
}
function c411SessionDialog(done) {
  const { dialog, form } = aDialog(say("Sign in to c411", "Se connecter à c411"));
  dialog.classList.add("session-dialog");
  const frame = element("div", undefined, "session-window"),
    bar = element("div", "🔒 c411.org", "session-address mono"),
    page = element("div", undefined, "session-page"),
    view = element("img"),
    keys = element("input"),
    status = element("p", say("Opening c411…", "Ouverture de c411…"), "session-status");
  status.setAttribute("role", "status");
  view.alt = say("c411’s sign-in page", "Page de connexion de c411");
  view.hidden = true;
  view.draggable = false;
  // An invisible field takes the typing, so that a phone shows its keyboard.
  keys.className = "session-keys";
  keys.type = "password";
  keys.autocomplete = "off";
  keys.setAttribute("aria-label", say("Typing for c411’s page", "Saisie pour la page de c411"));
  page.append(view, keys, status);
  frame.append(bar, page);
  const leave = button("✕", () => dialog.close()),
    head = element("div", undefined, "session-head");
  leave.setAttribute("aria-label", say("Cancel", "Annuler"));
  head.append(form.querySelector("h2"), leave);
  form.onsubmit = (event) => event.preventDefault();
  // Signed in: the browser's own offer to save the login gets the time it needs.
  const offer = element("div", undefined, "session-offer"),
    words = element("p");
  words.append(element("b", say("Signed in.", "Connecté.")), " ", say("Save your password above, or finish.", "Enregistrez votre mot de passe ci-dessus, ou terminez."));
  offer.append(words, button(say("Done", "Terminer"), () => c411Session("done")));
  offer.hidden = true;
  offer.setAttribute("role", "status");
  page.append(offer);
  form.append(head, frame);
  let live = true, sending = false, waiting = [], moved = 0, touch = null;
  // One request at a time, in order; what comes meanwhile leaves together.
  const send = async (event) => {
    if (event.type === "move" && waiting.at(-1)?.type === "move") waiting.pop();
    waiting.push(event);
    if (sending) return;
    sending = true;
    try {
      while (live && waiting.length) await c411Session("input", { events: waiting.splice(0, 100) });
    } catch {
      waiting = [];
    } finally {
      sending = false;
    }
  };
  // The window keeps the size it opened with, whatever happens to the dialog since.
  let size = null;
  const at = (event) => {
    const box = view.getBoundingClientRect(),
      zoom = Math.min(box.width / size.width, box.height / size.height);
    return {
      x: (event.clientX - box.left - (box.width - size.width * zoom) / 2) / zoom,
      y: (event.clientY - box.top - (box.height - size.height * zoom) / 2) / zoom,
    };
  };
  const mouse = (event) => event.pointerType !== "touch";
  view.onpointermove = (event) => {
    if (!mouse(event) || performance.now() - moved < 30) return;
    moved = performance.now();
    send({ type: "move", ...at(event) });
  };
  view.onpointerdown = (event) => {
    if (!mouse(event) || event.button !== 0) return;
    event.preventDefault();
    view.setPointerCapture(event.pointerId);
    keys.focus({ preventScroll: true });
    send({ type: "down", ...at(event) });
  };
  view.onpointerup = (event) => {
    if (mouse(event) && event.button === 0) send({ type: "up", ...at(event) });
  };
  view.onclick = (event) => {
    if (mouse(event)) return;
    keys.focus({ preventScroll: true });
    for (const type of ["move", "down", "up"]) send({ type, ...at(event) });
  };
  view.onwheel = (event) => {
    event.preventDefault();
    send({ type: "wheel", dy: event.deltaY });
  };
  view.ontouchstart = (event) => (touch = event.touches[0].clientY);
  view.ontouchmove = (event) => {
    event.preventDefault();
    const y = event.touches[0].clientY;
    if (Math.abs(touch - y) < 12) return;
    send({ type: "wheel", dy: touch - y });
    touch = y;
  };
  keys.oninput = () => {
    if (keys.value) send({ type: "text", text: keys.value });
    keys.value = "";
  };
  keys.onkeydown = (event) => {
    if (!["Backspace", "Enter", "Tab", "ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown", "Delete", "Home", "End"].includes(event.key)) return;
    event.preventDefault();
    send({ type: "key", key: event.key });
  };
  dialog.addEventListener("close", () => {
    const signed = !offer.hidden;
    if (live) c411Session("close").then((s) => signed && done(s)).catch(() => {});
    live = false;
  });
  const stop = (text) => {
    view.hidden = true;
    status.hidden = false;
    status.textContent = text;
  };
  // The previous picture stays until the next one is there.
  const picture = () =>
    new Promise((resolve) => {
      view.onload = () => resolve(true);
      view.onerror = () => resolve(false);
      view.src = `../../api/c411-session/frame?n=${Date.now()}`;
    });
  // Whether the window goes on: it ends by itself once c411 has accepted the session.
  const goesOn = async () => {
    const s = await c411Session("state");
    offer.hidden = !s.offer;
    if (!live || s.window === "open") return live;
    live = false;
    if (s.window === "done") {
      dialog.close();
      done(s);
    } else if (s.error)
      stop(/^Different c411 account/.test(s.error)
        ? say("This is another c411 account. Sign in with the account of the API key.", "C’est un autre compte c411. Connectez-vous avec le compte de la clé API.")
        : say("The session could not be saved. Close and try again.", "La session n’a pas pu être enregistrée. Fermez et réessayez."));
    else stop(say("The window has closed. Close and try again.", "La fenêtre s’est refermée. Fermez et réessayez."));
    return false;
  };
  (async () => {
    try {
      size = { width: page.clientWidth, height: page.clientHeight };
      await c411Session("open", { ...size, scale: devicePixelRatio, language: language === "fr" ? "fr" : "en" });
      let asked = 0;
      while (live) {
        const next = await picture();
        view.hidden = !next;
        if (next) status.hidden = true;
        if (!next || performance.now() - asked > 1500) {
          asked = performance.now();
          if (!(await goesOn())) return;
          if (!next) await new Promise((r) => setTimeout(r, 500));
        }
      }
    } catch (error) {
      if (live) stop(/profile first/.test(error.message)
        ? say("Test the c411 API key first: it says which account to use.", "Testez d’abord la clé API c411 : elle dit quel compte utiliser.")
        : say("c411’s page could not open. Close and try again.", "La page de c411 ne s’est pas ouverte. Fermez et réessayez."));
    }
  })();
}
