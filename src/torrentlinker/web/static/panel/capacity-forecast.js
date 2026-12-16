/* Account and physical-disk projections shared by Demandes and the Search hosts. */
function c411ProjectedVolume(release, margin) {
  const accountRate = margin?.account_rate ?? 1;
  if (accountRate === 0 || release.free_download) return 0;
  // Express the counted debit in the same downloadable bytes as the headline.
  return release.size * Math.min(accountRate, release.download_factor ?? 1) / accountRate;
}

// `plain`: Demandes' stat cards, sized by `format` and without the disk dialog.
function renderCapacityForecast(root, {storage, margin, queue, selected, reservations, missing, say, plain = false, format = null}) {
  const el = (tag, text, cls) => {
    const node = document.createElement(tag);
    if (text != null) node.textContent = text;
    if (cls) node.className = cls;
    return node;
  };
  const fmt = format ? n => format(n) : (n, forceGiB = false) => {
    if (!Number.isFinite(n)) return say("Unavailable", "Indisponible");
    const big = !forceGiB && Math.abs(n) >= 2 ** 40;
    return (n / (big ? 2 ** 40 : 2 ** 30)).toLocaleString(say("en","fr"), {minimumFractionDigits:3,maximumFractionDigits:3})
      + (big ? say(" TiB"," To") : say(" GiB"," Go"));
  };
  const ago = stamp => {
    if (!Number.isFinite(stamp)) return null;
    const seconds = Math.max(0, Date.now() / 1000 - stamp);
    if (seconds < 60) return say("just now", "à l’instant");
    if (seconds < 3600) return `${Math.floor(seconds / 60)} min${say(" ago", "")}`;
    if (seconds < 86400) return `${Math.floor(seconds / 3600)} h${say(" ago", "")}`;
    return `${Math.floor(seconds / 86400)}${say(" d ago", " j")}`;
  };
  const sources = {
    "mounted-filesystem": say("Mounted filesystem", "Système de fichiers monté"),
    "sftp-statvfs": say("Remote client (SFTP)", "Client distant (SFTP)"),
  };
  const disks = storage?.disks || [];
  // Where the disk figures come from, how old they are and whether the last reading failed.
  const provenance = [...new Set(disks.map(d => sources[d.source] || d.source).filter(Boolean))].join(", ");
  const oldest = disks.length && disks.every(d => Number.isFinite(d.measured_at)) ? Math.min(...disks.map(d => d.measured_at)) : null;
  const diskFresh = [provenance, ago(oldest) && say("measured ", "mesuré ") + ago(oldest), disks.some(d => d.stale) && say("stale measurement", "mesure ancienne")].filter(Boolean).join(" · ");
  const marginKnown = Number.isFinite(margin?.capacity);
  const marginFresh = [marginKnown && margin.updated_at != null && say("Measured ", "Mesuré ") + ago(margin.updated_at), margin?.stale && say("stale measurement", "mesure ancienne")].filter(Boolean).join(" · ");
  const sum = k => disks.length && disks.every(d => Number.isFinite(d[k])) ? disks.reduce((a,d)=>a+d[k],0) : null;
  const total = sum("total_bytes"), free = sum("free_bytes");
  const unique = new Map();
  function add(rows, bucket) {
    for(const r of rows || []) {
      const key = String(r.hash || r.key || "").toLowerCase();
      if(key) unique.set(key,{r:{...unique.get(key)?.r, ...r},bucket});
    }
  }
  add(reservations,1);
  add(queue?.filter(r=>r.status === "queued"),2);
  add(selected,0);
  const definitions = [
    [plain?say("Available for requests","Disponible pour les demandes"):say("Available after reservations","Disponible après réservations"),sum("available_bytes"),total,say("After safety margins and transfers","Après marges et réservations de transfert")],
    [say("Library","Bibliothèque")+" · "+disks.length+(disks.length>1?say(" disks"," disques"):say(" disk"," disque")),free,total,[say("Physical capacity","Capacité physique")+" · "+fmt(total),diskFresh].filter(Boolean).join(" · ")],
    [say("C411 download margin","Marge C411"),margin?.capacity,Number.isFinite(margin?.uploaded)?margin.uploaded/0.8 * (margin.account_rate === 0.5 ? 2 : 1):null,
      marginKnown ? [margin?.account_rate === 0.5 ? say("Silverleech · 50% counted", "Silverleech · 50 % décomptés") : say("Download credit included","Crédit de téléchargement inclus"),marginFresh].filter(Boolean).join(" · ")
        : [say("Tracker reading required","Relevé du tracker requis"),margin?.stale&&say("stale measurement","mesure ancienne")].filter(Boolean).join(" · ")]
  ];
  root.classList.add("capacity-forecast");
  root.replaceChildren();
  for(const [index,[label,before,scale,detail]] of definitions.entries()) {
    const amounts=[0,0,0];
    for(const {r,bucket} of unique.values()) {
      if (index !== 2) amounts[bucket] += r.size;
      else if (String(r.tracker).toLowerCase() === "c411") {
        amounts[bucket] += c411ProjectedVolume(r, margin);
      }
    }
    const debit=amounts.reduce((a,b)=>a+b,0), after=Number.isFinite(before)?before-debit:null;
    const card=el(plain?"article":"button",null,plain?"forecast-card plain":"forecast-card");if(!plain){card.type="button";card.setAttribute("aria-haspopup","dialog");}
    const shown=plain&&index===1&&Number.isFinite(before)?fmt(before)+say(" free"," libres"):fmt(before);
    card.append(el("small",label,"forecast-label"),el("strong",shown,"forecast-number"),el("span",detail));
    if(!plain)card.append(el("small",say("Projected volume","Volume à prévoir")+" · "+fmt(debit)));
    const bar=el("span",null,"forecast-track");bar.setAttribute("aria-hidden","true");
    for(const [value,cls] of [[after,"remaining"],[amounts[2],"queued"],[amounts[1],"requests"],[amounts[0],"selected"]]){
      const seg=el("i",null,cls);
      seg.style.width=(scale>0?Math.min(100,Math.max(0,value/scale*100)):0)+"%";
      if(value>0 && cls!=="remaining" && scale>0)seg.style.minWidth="2px";
      bar.append(seg);
    }
    const legend=el("span",null,"forecast-legend");
    [say("Selection","Sélection"),say("Requests","Demandes"),say("Queued","En file")].forEach((name,i)=>legend.append(el("span",name+" · "+fmt(amounts[i],true),["selected","requests","queued"][i])));
    const balance=el("span",null,"forecast-balance");
    balance.append(el("span",say("After the whole queue","Après toute la file")),el("b",fmt(after)));
    card.append(bar,legend);if(!plain)card.append(balance);root.append(card);
    if(plain)continue;
    card.onclick=()=>{
      const dialog=el("dialog",null,"forecast-dialog");dialog.setAttribute("aria-label",label);
      const header=el("header");const close=el("button",say("Close","Fermer"));close.type="button";close.onclick=()=>dialog.close();
      header.append(el("h2",label),close);dialog.append(header);
      const line=(k,v)=>{const row=el("p");row.append(el("span",k),el("b",v));dialog.append(row)};
      if(index===2){
        line("Upload",fmt(margin?.uploaded));line(say("Included credit","Dont crédit"),fmt(margin?.upload_credit));line("Download",fmt(margin?.downloaded));line("Ratio",margin?.downloaded>0?(margin.uploaded/margin.downloaded).toLocaleString(say("en","fr"),{minimumFractionDigits:3,maximumFractionDigits:3}):"—");
        line(say("Upload ÷ 0.8 − download","Upload ÷ 0,8 − download"),fmt(margin?.counted_margin ?? before));
        if (margin?.account_rate === 0.5) line(say("Downloadable with Silverleech (×2)", "Téléchargeable en Silverleech (×2)"), fmt(before));
      }else{
        for(const disk of disks){dialog.append(el("h3",disk.folders.join(" · ")));for(const [key,title] of [["total_bytes","Total"],["free_bytes",say("Free","Libre")],["margin_bytes",say("Safety margin","Marge de sécurité")],["reserved_bytes",say("Reserved","Réservé")],["available_bytes",say("Usable","Utilisable")]])line(title,fmt(disk[key]));}
        for(const dest of storage?.destinations||[])if(!dest.verified)line(dest.local_path,say("Unverified","Non vérifiée"));
        for(const path of storage?.unavailable_folders||[])line(path,say("Unavailable","Indisponible"));
        for(const t of storage?.transfers||[])line(t.source_path+" → "+t.destination_path,fmt(t.reserved_bytes));
      }
      document.body.append(dialog);dialog.onclose=()=>{dialog.remove();if(card.isConnected)card.focus()};dialog.showModal();
    };
  }
  if(missing)root.append(el("small",missing+say(" pending without a known release size"," demande(s) sans taille de release connue"),"forecast-note"));
}
