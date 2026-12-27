# Interface web et Docker

L'image est publiée sur `ghcr.io/torrentlinker/torrentlinker` pour amd64 et arm64. Choisissez son tag :

| Tag | Contenu |
| --- | --- |
| `beta` | dernière préversion (recommandé) |
| `latest` | dernière version stable |
| `1.0.0-beta.53` | une version précise, pour ne pas changer de version sans le décider |

## Démarrage sans les sources

Copiez [deploy/compose.example.yaml](../../../deploy/compose.example.yaml) dans un dossier vide sous le nom `compose.yaml`. Placez à côté un fichier `web-password.txt` (12 caractères au moins, `chmod 600`), remplacez `/srv/media` par le dossier de vos téléchargements, puis lancez :

```bash
docker compose pull
docker compose up -d
```

Pour mettre à jour, relancez ces deux commandes. Le volume `config` conserve vos paramètres.

## Démarrage depuis les sources

Depuis la racine du dépôt, créez le fichier de mot de passe. Choisissez au moins 12 caractères. La commande suivante masque la saisie et crée un fichier privé :

```bash
python3 - <<'PY'
import getpass, os
password = getpass.getpass('Mot de passe de l’interface web : ')
if len(password) < 12:
    raise SystemExit('Il faut au moins 12 caractères.')
fd = os.open('deploy/web-password.txt', os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
with os.fdopen(fd, 'w') as output:
    output.write(password)
PY
docker compose up -d --build
```

Sans `--build`, Compose utilise l'image publiée indiquée par `TL_IMAGE_TAG` (`latest` par défaut ; `TL_IMAGE_TAG=beta` pour la préversion).

Ouvrez `http://localhost:8787` et saisissez ce mot de passe. Le serveur est accessible uniquement depuis la machine hôte par défaut. Pour un accès sur le réseau local, définissez `TL_BIND_ADDRESS` avec l'adresse LAN de l'hôte. Pour l'accès distant, utilisez un reverse proxy HTTPS et `TL_SECURE_COOKIE=1`, qui peut aussi remplacer ce mot de passe (voir [Connexion par un reverse proxy](#connexion-par-un-reverse-proxy)) ; n'exposez pas directement un port HTTP sur Internet.

Seulement si vous utilisez encore l'extension navigateur : pour qu'elle se mette à jour seule, montez un dossier de l'hôte et définissez `TL_COMPANION_DIR`, `TL_PUBLIC_URL` et éventuellement `TL_COMPANION_HOST_DIR` : voir [Mises à jour automatiques](companion.md#mises-à-jour-automatiques).

## Accès au GPU pour la lecture

Suivez les instructions pour la machine **qui héberge le conteneur**. Le spectateur sur Windows, Mac ou iPhone peut utiliser le lecteur web sans toucher à Docker. Par défaut, le processeur convertit la vidéo. Après avoir donné accès à une carte, le propriétaire peut la cocher dans **Médias → Options → Conversion vidéo**. Les vérifications ci-dessous permettent de savoir si le conteneur la voit.

**Windows avec une carte NVIDIA.** Utilisez Docker Desktop en mode conteneurs Linux avec le moteur WSL 2, un pilote NVIDIA Windows récent et un noyau WSL à jour (`wsl --update`). Sur l'hôte, `nvidia-smi -L` affiche les cartes. L'exemple donne au service accès à la carte NVIDIA numéro 0. Adaptez ce numéro à la carte que vous souhaitez utiliser. Fusionnez ces clés avec le service existant en conservant ses variables d'environnement. [Prérequis de Docker Desktop](https://docs.docker.com/desktop/features/gpu/) · [Réservation d'un GPU dans Compose](https://docs.docker.com/compose/how-tos/gpu-support/)

```yaml
services:
  torrentlinker:
    environment:
      NVIDIA_DRIVER_CAPABILITIES: compute,video,utility
    deploy:
      resources:
        reservations:
          devices:
            - driver: nvidia
              device_ids: ["0"]
              capabilities: [gpu]
```

Dans le dossier du fichier Compose, lancez `docker compose config --quiet`. Quand aucune lecture ni opération sur les fichiers n'est en cours, appliquez la modification avec `docker compose up -d --no-deps --no-build --pull never torrentlinker`. Vérifiez ensuite avec `docker compose exec -T torrentlinker nvidia-smi -L`. La carte choisie doit apparaître. Si seul Windows la voit, vérifiez le moteur WSL et le pilote.

**Windows avec une carte AMD Radeon.** Docker Desktop documente sa prise en charge du GPU sous WSL 2 pour les cartes NVIDIA. Avec l'image standard de TorrentLinker, utilisez la conversion sur le processeur ou testez la Radeon depuis [l'application Windows native](media.md#carte-graphique-sous-windows-et-macos). Ajouter uniquement un chemin Linux comme `/dev/dri/renderD128` ne configure pas le GPU d'un hôte Windows. [Prise en charge du GPU par Docker Desktop](https://docs.docker.com/desktop/features/gpu/)

**Mac avec Docker Desktop.** Conservez la conversion sur le processeur dans le conteneur Linux. Docker Desktop sous macOS ne donne pas accès à VideoToolbox dans cette image. Sur Mac Intel ou Apple silicon, suivez le [guide de l'application Mac native](media.md#carte-graphique-sous-windows-et-macos) pour tester l'encodeur matériel. [Prise en charge du GPU par Docker Desktop](https://docs.docker.com/desktop/features/gpu/) · [VideoToolbox d'Apple](https://developer.apple.com/documentation/videotoolbox)

**Linux avec NVIDIA CDI.** Si `nvidia-ctk cdi list` affiche `nvidia.com/gpu=0`, vous pouvez sélectionner cette carte avec `devices: ["nvidia.com/gpu=0"]` directement sous le service. Conservez les capacités du pilote indiquées ci-dessus et omettez la réservation avec cette méthode. Ce réglage a permis de décoder et d'encoder une vidéo sur une RTX 5070 sous Linux. [Guide CDI de NVIDIA](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/cdi-support.html)

**Linux avec une carte AMD Radeon.** Utilisez une image avec FFmpeg, VA-API et le pilote vidéo Mesa pour Radeon. Sur l’hôte, listez `/dev/dri/by-path/*-render` pour identifier la carte par son adresse PCI. Ajoutez son périphérique de rendu à `devices` (par exemple `/dev/dri/renderD128:/dev/dri/renderD128`). Ajoutez le groupe numérique du périphérique à `group_add`. Le mode utilisateur non-root direct décrit ci-dessous conserve les groupes supplémentaires. Vérifiez que l’utilisateur de l’application peut lire et écrire sur le périphérique, puis cochez la carte dans Médias. Laissez décochées celles réservées à d’autres services. L’encodage vidéo AMD sous Linux reste à vérifier sur une carte physique avec cette version.

## Utilisateur du conteneur et permissions

L'image démarre toujours avec l'UID/GID 1000 par défaut. Les déploiements existants avec `cap_drop: [ALL]` ne changent pas. `TL_UID` et `TL_GID` restent disponibles à la construction.

La prise en charge de PUID/PGID au démarrage est disponible à partir de **1.0.0-beta.21**. Choisissez cette version ou le tag `beta` ; l'ancienne image stable `latest` ne la contient pas. Pour utiliser un compte du NAS, activez explicitement l’initialisation. Une fois la bêta 52 publiée, cette commande permet de conserver cette version précise de l’image.

```bash
TL_IMAGE_TAG=1.0.0-beta.53 PUID=1001 PGID=100 docker compose \
  -f compose.yaml -f deploy/compose.identity.yaml up -d --pull always
```

La surcharge démarre le point d'entrée en root et rétablit `CHOWN`, `DAC_OVERRIDE`, `SETUID` et `SETGID`, retirées par le fichier Compose de base. Elle corrige les propriétaires uniquement sous `/config`, puis lance l'application sous `PUID:PGID`, sans groupes supplémentaires ni capacités effectives. Les deux identifiants doivent être des entiers strictement positifs. Sans ces variables, l'initialisation utilise les identifiants du compte défini à la construction. Définir uniquement `PUID`/`PGID` n'active pas l'initialisation.

Dans un fichier Compose autonome, définissez `user: "0:0"`, ajoutez `PUID` et `PGID` dans `environment`, puis `cap_add: [CHOWN, DAC_OVERRIDE, SETUID, SETGID]` en conservant `cap_drop: [ALL]`. Avec `docker run`, utilisez `--user 0:0 -e PUID=1001 -e PGID=100` ; les capacités Docker par défaut suffisent. N'utilisez pas `--privileged` pour cela.

Autre possibilité : `user: "1001:100"` avec un volume de configuration déjà accessible en écriture. Ce mode ne change ni l'identité ni les propriétaires, ignore `PUID`/`PGID` et conserve les groupes supplémentaires fournis par `group_add`. Utilisez-le pour un stockage NFS avec root squash dont les droits doivent être préparés sur le NAS.

Réservez `/config` aux données de l'application. La correction ne suit pas les liens symboliques, ne modifie pas les fichiers avec plusieurs liens physiques et ne touche pas aux montages imbriqués, même sur le même système de fichiers. Elle conserve les propriétaires déjà corrects et ne lance pas chmod. Linux peut retirer les bits setuid/setgid lors d’un changement de propriétaire. Montez les médias hors de `/config`, en lecture seule si possible. Ne modifiez pas l'arborescence de configuration pendant l'initialisation. Un chemin différent fourni par `TL_CONFIG_DIR` ou `--config` n'étend pas la liste autorisée ; préparez ses droits vous-même.

L'image utilise `/config/home`, `/config/cache` et `/config/tmp` pour `HOME`, `XDG_CACHE_HOME` et `TMPDIR`. Elle crée ces dossiers sous l'utilisateur de l'application. Avec `TL_CONFIG_DIR` ou `--config`, ces dossiers suivent le chemin de configuration effectif, sans étendre la correction root au-delà de `/config`. Si une correction échoue, l'initialisation avertit puis abandonne les privilèges. Le démarrage peut ensuite échouer si la configuration ou ces dossiers ne sont pas accessibles en écriture ; l'application ne s'exécute jamais en root comme solution de repli. Des capacités manquantes ou des identifiants invalides arrêtent le démarrage avant toute correction.

Tini est inclus dans l'image pour transmettre les signaux d'arrêt et récupérer les processus orphelins, y compris avec `docker run` sans `--init`. Le réglage Compose existant `init: true` reste compatible.

## Première configuration

Sur une nouvelle installation, l’interface web ouvre **Paramètres → Connexions**.

![Paramètres de connexion dans le navigateur](../images/connexions.png)

1. Dans **Clients**, choisissez qBittorrent, Deluge, Transmission, rTorrent ou µTorrent. Indiquez son adresse, testez la connexion, puis enregistrez-la. Deluge utilise le mot de passe de son interface Web.
2. Dans **Chemins du client**, vérifiez les dossiers fournis par le client. Vous pouvez continuer sans accès aux fichiers pour gérer une seedbox à distance.
3. Dans **c411**, ajoutez votre clé ou choisissez de le faire plus tard. La recherche nécessite `torznab:read` ; le profil Zen nécessite `profile:read`.
4. Ouvrez **Torrents**. Les paramètres restent accessibles à tout moment.

Le bouton de test ne remplace pas votre configuration enregistrée. Les mots de passe laissés vides conservent la valeur enregistrée. Les clés configurées par fichier secret se modifient dans ce fichier, pas dans l'interface. Un VPN ou un proxy pour l'application se règle dans [Réseau et VPN](demarrage.md#vpn-et-proxys) ; le conteneur n'a besoin d'aucun droit de plus.

## NAS et dossiers partagés

Montez vos médias en plus du volume de configuration :

```bash
TL_MEDIA_PATH=/srv/media docker compose \
  -f compose.yaml -f deploy/compose.storage.yaml up -d --build
```

Le dossier doit déjà exister. TorrentLinker le voit sous `/data`. Si votre client voit les mêmes fichiers sous `/downloads`, l'assistant permet de relier `/data` à `/downloads`. Utilisez **Detect matching folders** pour obtenir des suggestions, ou sélectionnez les deux chemins et vérifiez la correspondance. Si aucun fichier existant ne la confirme, TorrentLinker crée un fichier temporaire aléatoire de 16 Kio. Le client vérifie ses hashes avec un torrent privé sans tracker, gardé à l'arrêt. Le torrent de test est ensuite retiré sans suppression des données du client, puis TorrentLinker supprime son propre fichier temporaire. Aucun fichier témoin à déposer ni téléchargement n'est nécessaire.

Cette vérification des dossiers vides nécessite un montage accessible en écriture à TorrentLinker. Le montage d'exemple étant en lecture seule, passez-le en lecture/écriture pour utiliser le test temporaire. Les fichiers déjà présents permettent toujours de vérifier un montage en lecture seule. Le test prouve que le client peut lire le contenu, pas qu'il dispose des droits d'écriture.

Le montage de l'exemple est en lecture seule : le client torrent, et non TorrentLinker, écrit les nouveaux téléchargements. Une demande explicite de suppression de fichiers agit également dans le client et n'est donc pas bloquée par le montage en lecture seule de TorrentLinker.

Les dossiers proposés par **Parcourir** appartiennent au serveur. Les chemins sortant des racines déclarées sont refusés. Les analyses web refusent les arbres contenant des liens symboliques ; choisissez directement le dossier réel.

### Ajouter plusieurs dossiers partagés avec Docker Compose

Docker rend chaque dossier visible grâce à un montage dans `volumes`. TorrentLinker autorise l’accès aux chemins indiqués dans `TL_STORAGE_ROOTS` et à leurs sous-dossiers. Si vous voyez « This path is outside the configured storage roots » pour `/data1`, vérifiez les deux réglages. Autoriser `/data` ne couvre pas `/data1`.

Dans le service `torrentlinker` de votre fichier Compose, modifiez les sections existantes comme dans cet extrait. Remplacez les chemins à gauche par ceux de votre NAS. Conservez le montage de `/config`, le mot de passe et les autres réglages.

```yaml
services:
  torrentlinker:
    environment:
      TL_STORAGE_ROOTS: "/data:/data1"
    volumes:
      - /volume1/video:/data:ro
      - /volume2/films:/data1:ro
```

Séparez les chemins **dans le conteneur** par `:` dans une seule ligne `TL_STORAGE_ROOTS`. Le suffixe `:ro` garde les médias en lecture seule et figure uniquement dans `volumes`.

Redéployez le projet dans Container Manager ou lancez `docker compose up -d` depuis le dossier du projet. Dans **Bibliothèque → Ajouter un dossier → Parcourir**, vérifiez que `/data` et `/data1` apparaissent. Ajoutez-les un par un et choisissez le type de contenu de chacun.

## Seedbox hébergée

Utilisez l'adresse HTTPS et les identifiants fournis par l'hébergeur, en conservant le préfixe de chemin éventuel. **localhost** dans un conteneur désigne ce conteneur, pas votre navigateur ni le serveur de la seedbox.

Sans montage, vous pouvez gérer les torrents, suivre les estimations Zen et rechercher sur c411. Pour analyser, comparer, préparer un Upload, télécharger avec protection contre les écrasements ou planifier selon l'espace disponible, montez le stockage de la seedbox sur l'hôte, puis utilisez le même exemple Compose. TorrentLinker ne crée pas automatiquement de montage SSHFS/NFS/SMB.

Une seedbox accessible en SFTP, FTPS ou FTP peut être montée sur l'hôte avec rclone, comme l'explique [Plusieurs clients torrent](clients.md#fichiers-dune-seedbox-en-sftp-ftps-ou-ftp). Ajoutez `--allow-other` à la commande `rclone mount` pour que l'utilisateur du conteneur puisse lire le montage ; sous Linux, cela nécessite `user_allow_other` dans `/etc/fuse.conf`. Démarrez le montage avant le conteneur, et liez-le avec une propagation esclave pour que le conteneur retrouve le montage après un redémarrage de rclone :

```yaml
    volumes:
      - config:/config
      - type: bind
        source: /mnt/seedbox
        target: /data
        read_only: true
        bind:
          propagation: rslave
```

Un chemin saisi ne rend pas les fichiers accessibles. Si le dossier n'est pas monté, TorrentLinker affiche ce qui manque et refuse l'opération concernée. Il ne prend pas l'espace libre du conteneur pour celui de la seedbox.

### Disques montés après le démarrage de Docker

Un conteneur ne voit un disque de l'hôte que s'il était monté avant son démarrage. Un disque déclaré avec `nofail` dans `/etc/fstab` peut finir de se monter après que Docker a lancé ses conteneurs, par exemple un gros disque dur lent à démarrer. Le conteneur voit alors le dossier vide qui se trouve sous le point de montage. TorrentLinker n'y trouve aucun média, et ce que le client torrent y écrit part sur le disque système.

Pour vérifier, comparez le disque vu par l'hôte et celui vu par chaque conteneur. Remplacez `/library` par votre point de montage et `qbittorrent` par le nom du conteneur de votre client :

```bash
findmnt /library
```

```bash
docker exec torrentlinker df -h /library
```

```bash
docker exec qbittorrent df -h /library
```

Les trois doivent indiquer le même périphérique, par exemple `/dev/sdc1`. Si un conteneur affiche le disque système, redémarrez-le. Les téléchargements s'interrompent quelques secondes :

```bash
docker restart qbittorrent torrentlinker
```

Pour que cela ne se reproduise pas au prochain démarrage, faites attendre vos disques à Docker. Ce fichier nomme les unités de montage systemd de `/library`, `/saves` et `/storage`. Listez les vôtres avec `systemctl list-units --type=mount`, puis lancez :

```bash
sudo mkdir -p /etc/systemd/system/docker.service.d && printf '[Unit]\nWants=library.mount saves.mount storage.mount\nAfter=library.mount saves.mount storage.mount\n' | sudo tee /etc/systemd/system/docker.service.d/wait-for-disks.conf && sudo systemctl daemon-reload
```

`systemctl show docker -p After` doit maintenant lister les trois unités. Si un disque ne se monte pas du tout, Docker démarre quand même pour que vos autres conteneurs tournent, et le dossier de ce disque est de nouveau vide dans les conteneurs. Si vous préférez que Docker ne démarre pas sans le disque, écrivez `RequiresMountsFor=/library /saves /storage` à la place des deux lignes. Tous les autres conteneurs restent alors arrêtés jusqu'au retour du disque.

## Clients sur le même hôte

Deux services Docker sur un même réseau peuvent utiliser un nom de service, par exemple `http://qbittorrent:8080`. Pour un client exécuté sur l'hôte Docker Desktop, utilisez `host.docker.internal`. Avec Docker Engine sous Linux, une configuration `extra_hosts: ["host.docker.internal:host-gateway"]` peut être nécessaire. Le service doit écouter sur une interface accessible et le pare-feu doit autoriser la connexion.

## Données et tâches

Le volume `torrentlinker_config` conserve les paramètres, le catalogue, la file, l'historique des tâches et les vérifications. Fermer un onglet ne les arrête pas. **Activité** permet de suivre et d'arrêter les tâches ; l'arrêt intervient au prochain point d'interruption, pas au milieu d'une commande déjà envoyée.

Après un arrêt brutal du serveur, une tâche inachevée est marquée interrompue. Vérifiez son résultat dans le client torrent avant de la relancer. Les vérifications de Reseed enregistrées reprennent leur suivi. Un envoi incertain reste visible dans la file ; il n'est pas renvoyé automatiquement.

Répéter la même action pour le même client avec les mêmes paramètres suit la tâche existante tant qu’elle est en attente ou en cours. Des paramètres différents créent des tâches distinctes. Une fois la tâche terminée, vous pouvez relancer la même action. Les confirmations restent nécessaires. Des propositions d’agent distinctes conservent chacune leur approbation et leur budget ; répéter l’approbation d’une même proposition suit sa tâche existante. La mise à jour automatique du Catalogue ne récupère que les nouveautés et reste distincte d’une collecte manuelle de l’historique.

Les identifiants saisis dans l'interface sont chiffrés dans `credentials.enc`. La clé de chiffrement `credentials.key` est dans le même volume : protégez le volume et sauvegardez les deux fichiers ensemble. Le chiffrement ne protège pas contre quelqu'un qui peut lire tout le volume. L'application de bureau continue d'utiliser le trousseau système.

Sauf si un reverse proxy authentifie les utilisateurs, le mot de passe de l’interface web provient de `TL_WEB_PASSWORD_FILE` (recommandé). Si les fichiers sont peu pratiques, par exemple avec une pile Portainer, définissez `TL_WEB_PASSWORD`. Le fichier l’emporte si les deux sont définis. Les variables d’environnement sont visibles via `docker inspect` : préférez le fichier quand c’est possible.

Dans une pile Portainer, ou si vous préférez éviter un fichier, remplacez la ligne `TL_WEB_PASSWORD_FILE` et le secret `web_password` par `TL_WEB_PASSWORD: ${WEB_PASSWORD}`, puis définissez `WEB_PASSWORD` dans les variables d’environnement de la pile.

Les fichiers secrets Docker sont pris en charge avec `TL_INDEXER_API_KEY_FILE`, `TL_QBIT_PASSWORD_FILE`, `TL_QBIT_API_KEY_FILE`, `TL_DELUGE_PASSWORD_FILE`, `TL_TRANSMISSION_PASSWORD_FILE`, `TL_UTORRENT_PASSWORD_FILE` , `TL_ANNOUNCE_URL_FILE` et `TL_PROXY_PASSWORD_FILE`. Leur contenu n'est pas renvoyé au navigateur.

## Connexion par un reverse proxy

Un reverse proxy qui authentifie déjà les utilisateurs (Traefik, Caddy, nginx ou un autre), par forward auth vers un fournisseur d'identité comme Authentik ou par authentification basique, peut remplacer le mot de passe de l'interface web. Définissez `TL_WEB_AUTH=proxy` et indiquez les adresses du proxy dans `TL_TRUSTED_PROXIES` (séparées par des virgules, CIDR accepté), ou passez `--web-auth proxy --trusted-proxy ADRESSE`. Le serveur n'a alors plus besoin de mot de passe et refuse de démarrer sans proxy de confiance.

Toute requête venant de ces adresses agit comme le propriétaire ; les autres adresses reçoivent `403`. Ne faites confiance qu'à l'adresse du proxy lui-même, pas à son réseau Docker, et ne publiez aucun port : une requête par un port publié arrive depuis la passerelle Docker, qui fait partie de ce réseau. Donnez au proxy une adresse fixe hors de la plage dynamique du réseau (`--ip-range`), pour qu'aucun autre conteneur ne la reçoive pendant que le proxy est arrêté. Tout conteneur qui peut rejoindre ce réseau est dans le périmètre de confiance.

Chaque mode ignore les réglages de l'autre : en mode proxy, `TL_WEB_PASSWORD` et `TL_WEB_PASSWORD_FILE` ne protègent rien, et en mode mot de passe, `TL_TRUSTED_PROXIES` n'est pas lu. Toute valeur de `TL_WEB_AUTH` autre que `password` ou `proxy` arrête le serveur au démarrage : une faute de frappe ne peut pas revenir en silence au mot de passe.

Deux clients ne peuvent pas passer par la connexion du proxy et s'authentifient eux-mêmes :

- Les agents se connectent à `/mcp`. Ce sont des programmes, pas des navigateurs : ils ne peuvent pas suivre une page de connexion. Chaque requête porte le jeton d'agent que vous créez, et pouvez révoquer, dans l'interface web.
- L'extension navigateur, utile seulement quand TorrentLinker n'est pas [connecté lui-même à c411](companion.md), utilise cinq chemins sous `/api/companion/`. Il tourne en arrière-plan et n'envoie aucun cookie : il ne porte donc jamais la session du proxy. Chaque requête porte le jeton reçu lors de l'appairage depuis le Profil, et doit venir de l'extension appairée.

Pour qu'ils fonctionnent, faites contourner la connexion du proxy à ces seuls chemins : `/mcp` et tout ce qui est sous `/mcp/`, et exactement `/api/companion/pair`, `/api/companion/snapshot`, `/api/companion/disconnect`, `/api/companion/commands` et `/api/companion/result`. Ne contournez jamais un préfixe plus large : une requête qui contourne la connexion arrive quand même depuis l'adresse du proxy, et tout autre chemin sous `/api/` la traiterait comme le propriétaire. Avec l'authentification basique, les agents ont besoin de ce contournement, car leur en-tête `Authorization` porte leur jeton. N'ajoutez pas le contournement d'un client que vous n'utilisez pas.

Avec `TL_ROOT_PATH`, le contournement porte sur les chemins publics, par exemple `/torrentlinker/mcp` et `/torrentlinker/api/companion/pair`.

La déconnexion se fait sur le proxy : dans ce mode, l'interface masque son bouton **Déconnexion**.

Pour Traefik, [deploy/compose.traefik.yaml](../../../deploy/compose.traefik.yaml) est un exemple prêt à l'emploi :

```bash
docker compose -f compose.yaml -f deploy/compose.traefik.yaml up -d
```

Sans les sources, copiez l'override à côté de votre `compose.yaml` et passez `-f compose.traefik.yaml`. Gardez-y un seul middleware : le forward auth d'Authentik, ou un fichier d'utilisateurs pour l'authentification basique. Son routeur optionnel `torrentlinker-tokens` est le contournement des jetons décrit ci-dessus.

## Sans Docker

```bash
pip install '.[web]'
torrentlinker serve --config ./torrentlinker-data \
  --password-file ./deploy/web-password.txt --root /chemin/des/medias
```

Le serveur vise Linux et les NAS Linux. Pour installer l'interface de bureau depuis les sources, utilisez `pip install '.[desktop]'`. Un seul processus serveur peut utiliser un dossier de configuration. Pour un reverse proxy sous `/torrentlinker`, définissez `TL_ROOT_PATH=/torrentlinker`, retirez ce préfixe en amont et ouvrez l'URL avec son slash final.

## Limites de cette première interface

L'extraction d'archives et les renommages sur disque nécessaires à certains reseeds µTorrent et rTorrent restent dans l'application de bureau. L'éditeur web prépare les descriptions, NFO, options de catégorie, images hébergées et brouillons ; la prévisualisation 3D reste dans l'application de bureau. La publication finale d'un brouillon se fait sur c411. Un Upload préparé peut être envoyé au client depuis la même session serveur ; après un redémarrage, vérifiez d'abord le brouillon et utilisez l'application de bureau si nécessaire.

## Corriger les dossiers et utiliser le cache

Les paramètres permettent de retirer un dossier, même si son montage est déjà déconnecté. Les téléchargements et le planificateur vérifient la destination avec un fichier existant ou un fichier temporaire. Un test réussi est mémorisé cinq minutes pour le même client, les mêmes chemins et la même identité du dossier monté, sans persister après redémarrage. Un échec bloque l'opération.

Créer un plan actualise les entrées récentes du catalogue. Les estimations Zen et les notes restent provisoires. Le statut indique les limites de pagination connues et la présence de données Zen Lab. Si l’actualisation est lente ou indisponible, arrêtez-la dans Activité, puis cochez **Utiliser le catalogue en cache sans actualiser** et recréez le plan.

## Utiliser l’interface web au quotidien

La rubrique et l’onglet sélectionnés sont conservés dans le fragment de l’URL, par exemple `#/library/folders` ou `#/zen/plan`. Un rechargement, une reconnexion et les boutons Précédent/Suivant du navigateur restaurent cet emplacement. Vous pouvez l’ajouter aux favoris, même si TorrentLinker utilise un préfixe d’URL. Le contenu des formulaires et les fichiers sélectionnés ne sont pas enregistrés dans l’URL.

Une fois connecté, **Torrents** affiche le client connecté. Filtrez la liste par tracker, catégorie ou état, puis sélectionnez les torrents à gérer. Les commandes demandent confirmation lorsque nécessaire. **Activité** suit leur progression et permet d’annuler une tâche encore en cours.

![Gestion des torrents dans le navigateur](../images/web/torrents-fr.png)

**Paramètres → Chemins du client** permet de reprendre le stockage : importez les chemins du client et associez-les aux dossiers accessibles au serveur. Si vous n’avez aucun montage, passez cette étape pour gérer les torrents à distance ; les fonctions nécessitant les fichiers restent indisponibles.

![Chemins du client dans le navigateur](../images/chemins.png)

**Documentation**, au-dessus des **Paramètres**, ouvre ces mêmes guides sans quitter l’interface. Choisissez un guide dans le sélecteur ; la flèche revient au guide précédent. Le sélecteur de langue de la barre latérale change aussi la langue des guides. Le lien **GitHub** ouvre leur version en ligne.

### Activité

*À partir de la version qui suit la bêta 52.* **Activité** est le tableau de bord du propriétaire. Chaque information n’apparaît qu’une fois. La bêta 52 et les précédentes n’affichent que la liste des tâches.

![Tableau de bord Activité](../images/activity.png)

- **En ce moment** liste les lectures en cours (titre, qui regarde, direct ou transcodage, débit actuel), vos clients torrent (vitesses, torrents actifs et bloqués, ou « Ne répond pas ») et les tâches en cours, que vous pouvez arrêter.
- **Indicateurs** bascule entre 7 et 30 jours. Chaque carte se compare à la période précédente et dessine une tendance : ajouts à la bibliothèque, titres vus, pic de lectures simultanées, part de transcodage, titres les plus regardés, demandes satisfaites avec leur délai médian, téléchargements en échec, espace libre et jours restants avant saturation, espace libéré par les règles de nettoyage. Upload, ratio, marge c411 et torrents en partage restent dans Profil, les chiffres de la Communauté dans Communauté et la fraîcheur du Catalogue dans Catalogue. Les chiffres sans historique propre (titres vus, espace libre, streaming) sont enregistrés à partir du jour de la mise à jour ; tant qu’il n’y a pas deux jours, la carte indique « Données collectées depuis le » cette date.
- **Par membre** donne pour chaque membre les heures regardées, les demandes et la bande passante de streaming. Le serveur ajoute au total du jour le débit de chaque lecture multiplié par sa durée : le chiffre est ce qui a réellement été diffusé. Un membre ne reçoit que sa propre ligne ; le propriétaire voit tout le monde.
- **Santé** liste ce qui mérite un coup d’œil : limites des indexeurs et session c411, ou l’extension navigateur tant qu’elle fait ce travail. Cliquez sur ⓘ pour l’explication. Les problèmes de client torrent sont dans En ce moment, pas ici.
- **Historique** regroupe les tâches identiques (« ×48 aujourd’hui »). Filtrez par **Tout**, **Échecs seulement** ou **Aujourd’hui** ; **Détails** ouvre le résultat de la tâche. Une actualisation du Catalogue n’apparaît ici que si elle a échoué.

### Fonctionnalités

Le propriétaire peut activer ou désactiver **Cross-seed**, **Fichiers**, **Organisation**, **Ranger** et **Disques** dans **Paramètres → Fonctionnalités**, chacun séparément. Organisation et Disques s’appuient sur Fichiers, et Ranger (avec Auto) sur Organisation : désactiver l’un arrête aussi ce qui en dépend. Une fonctionnalité désactivée ne fait aucun travail en arrière-plan, ne déplace ni ne supprime rien, répond « introuvable » sur ses routes et aucun outil d’agent n’agit pour elle. L’opération en cours se termine, la suivante est refusée. Réactiver restaure les réglages et l’historique. Sur une nouvelle installation, Fichiers, Organisation, Ranger et Disques démarrent désactivés jusqu’à ce que le propriétaire les active. Une installation mise à niveau les garde activés, comme avant l’arrivée de ces réglages, si un dossier a déjà un rôle dans Organisation. Sans rôle, ils ne faisaient rien : ils démarrent désactivés, comme sur une nouvelle installation. Une fonctionnalité qui agit seule, ajoutée dans une version ultérieure, démarre désactivée. Cross-seed garde un choix déjà fait. Les membres et les agents ne peuvent pas modifier ces réglages.

Le propriétaire peut aussi masquer des pages du menu. Par exemple, masquer les flux RSS laisse tourner les abonnements automatiques déjà approuvés. La bibliothèque, Reseed, les torrents, les tâches, les paramètres et la documentation restent accessibles.

Pour imposer ce choix sur le serveur, définissez `TL_WEB_FEATURES_OFF=files,cross-seed` avant de lancer le serveur web ou le conteneur. Séparez les noms par des virgules. Une fonctionnalité forcée désactive aussi ce qui en dépend. Les paramètres indiquent les fonctionnalités verrouillées. Retirez un nom et redémarrez pour retrouver le choix enregistré. Pour les pages, les noms acceptés sont `zen`, `search`, `upload`, `feeds`, `media`, `assistant`, `community` et `profile`. Le réglage des comptes membres reste indépendant.

### Membres facultatifs

Les membres sont désactivés par défaut. Définissez `TL_WEB_MEMBERS=on` ou passez `--members on` pour activer les comptes personnels, invitations, écrans partagés et demandes. Redémarrez le serveur après modification.

Lorsque les membres sont désactivés, le mot de passe du serveur ou un proxy de confiance connecte toujours le propriétaire. Les en-têtes d'identité du proxy sont ignorés, y compris ceux d'Authelia ou Authentik. Les routes des membres répondent 404 et leurs commandes sont masquées. La désactivation révoque les liens d'invitation et de mot de passe, les sessions des membres et les jetons des écrans partagés. Les comptes et leur historique sont conservés, mais une nouvelle connexion est nécessaire après réactivation.

### Utiliser les membres

Le propriétaire ouvre **Paramètres → Utilisateurs** pour créer un membre, choisir ses permissions (fonctions, dossiers de la bibliothèque, types de contenu, contenu adulte, faire ou accepter des demandes, gérer les membres) et envoyer un lien d’invitation. Un membre se connecte avec son nom et son mot de passe, ne voit que ce que ses permissions autorisent, et gère son mot de passe, ses spectateurs et ses codes PIN dans **Mon compte**.

Pour proposer **Se connecter avec Jellyfin**, connectez le serveur dans **Paramètres → Connexions → Serveurs multimédia**, puis activez la connexion Jellyfin dans **Utilisateurs**. Vous pouvez lier un compte Jellyfin à un membre existant. Un membre importé de Seerr qui possède déjà ce lien peut se connecter sans invitation. Un nouvel utilisateur Jellyfin attend votre approbation. Après l’avoir approuvé, accordez-lui ses permissions dans sa fiche. [Importer des membres de Seerr](imports.md).

![Demande de connexion Jellyfin en attente dans Utilisateurs](../images/jellyfin-approval.png)

- **Spectateurs et écrans partagés.** Un spectateur regarde sous un compte sans se connecter, avec sa propre progression et ses listes de lecture. Un navigateur marqué comme écran partagé demande qui regarde ; un spectateur moins restreint demande un code PIN.
- **Classifications d’âge.** Les films et séries ont un âge minimum (Tous publics, −10, −12, −16, −18). La limite d’âge d’un membre masque ce qui la dépasse, et les titres sans classification sous toute limite.
- **Demandes de titres.** Dans **Médias → Mes demandes**, cherchez un film ou une série. Pour une série, choisissez les saisons. Un approbateur examine la demande, choisit la release ou indique le motif du refus. Vous pouvez aussi demander un film depuis **Sur le tracker**. [Demandes et suivis de séries](media.md).
- **Demandes du foyer.** Dans **Mon compte**, le titulaire d’un compte (ou le propriétaire) peut activer **Peut demander des films** pour un spectateur, désactivé par défaut. Ce spectateur peut alors demander un film depuis un écran partagé ; la demande attend dans **Mes demandes** du titulaire (la cloche → **Mes demandes**, dans Médias), sous **Demandes de mon foyer**, où il l’accepte en une demande à lui, sur son propre quota, ou la refuse avec un mot. Sur le compte du propriétaire, accepter ouvre le choix de la release et télécharge directement.
- **Assistant des membres.** Chaque membre a un assistant privé, avec des plafonds quotidiens fixés par le propriétaire.

### Envoyer les notifications du propriétaire à un webhook

Dans **Paramètres → Notifications → Webhooks**, cliquez sur **Ajouter un webhook** et indiquez un nom et l’adresse du destinataire. Choisissez **JSON générique**, Discord, ntfy ou Gotify. Sous **Reçoit**, cochez les téléchargements, les demandes, le cross-seed ou les échecs. Enregistrez puis cliquez sur **Envoyer une notification de test** pour vérifier la livraison. Pour transmettre le nombre de nouveaux retraits et de nouvelles versions à ce destinataire, cochez **Remplacements c411**.

Après l’enregistrement, seul le nom d’hôte reste visible. Utilisez **Remplacer l’adresse** pour changer de destinataire. En cas d’échec, TorrentLinker réessaie après 30 secondes, une minute et deux minutes. Si tous les essais échouent, **Notifications non livrées** affiche l’erreur et le nombre de tentatives. Corrigez la destination, testez-la puis cliquez sur **Ignorer** pour retirer l’ancienne erreur. Les membres règlent de leur côté les notifications par courriel et dans le navigateur.

### Notifications des membres

Lorsque les membres sont activés, une cloche dans la barre du haut de chaque page, celle de Médias comprise, indique combien de lignes de vos notifications sont nouvelles. Cliquez dessus pour voir les six dernières lignes, **Tout voir** (la page Notifications) et, pour un membre qui demande, **Mes demandes** (le tiroir de demandes de Médias, avec le quota, les suivis et les demandes du foyer). Ouvrir le panneau ou la page marque comme lues les lignes affichées ; leur point reste jusqu’à votre départ. Sur un téléphone, la cloche est une entrée du menu ☰ avec son compteur, et ☰ porte un point tant que quelque chose est nouveau. Les spectateurs d’un écran partagé n’ont pas de cloche.

La page Notifications affiche une ligne par demande (une série et ses saisons font une ligne) ou par lot (les cross-seeds ajoutés dans la même minute), avec qui, l’état actuel, l’heure et, sous la flèche, chaque élément. Cliquez sur une ligne pour agir là où elle mène : Demandes sur cette demande, Paramètres → Utilisateurs, ou Torrents. Des filtres séparent Demandes, Membres, Torrents et Système. Les notifications lues sont supprimées au bout de 90 jours ; les non lues restent jusqu’à leur lecture.

Les approbateurs reçoivent les nouvelles demandes et les souhaits ; les demandeurs reçoivent les décisions, les annonces de disponibilité et l’annulation d’une demande faite par le serveur ou un approbateur (l’annulation par le membre lui-même prévient les approbateurs). Le propriétaire reçoit aussi les événements d’invitation, d’écran partagé, de blocage de connexion et de marge de téléchargement configurée.

Dans Paramètres → Notifications, le propriétaire active les e-mails SMTP et les notifications du navigateur, définit les choix par défaut et renseigne l’adresse publique de l’application. Le préréglage OVHcloud MX Plan utilise `ssl0.ovh.net`, le port 465 et SSL/TLS. L’identifiant est l’adresse e-mail complète. Chaque compte choisit ensuite ses préférences. Les e-mails et notifications du navigateur sont désactivés au départ ; les notifications dans l’application restent disponibles. Les e-mails contiennent le titre, l’état et le lien vers l’application. Les notes de refus restent dans l’application.

Les notifications du navigateur nécessitent HTTPS et une autorisation dans ce navigateur. La déconnexion supprime son abonnement. Un envoi échoué est retenté jusqu’à cinq tentatives. Les identifiants SMTP et les clés du navigateur utilisent le stockage des secrets configuré. Les liens d’invitation et de mot de passe peuvent aussi être envoyés depuis Utilisateurs après configuration SMTP.
