# Installer et configurer

[Documentation](../../README.md) · [English](../en/getting-started.md)

[Installation](#installation) · [Configuration initiale](#configuration-initiale) · [Client torrent dans Docker, sur un NAS ou sur un autre ordinateur](#client-torrent-dans-docker-sur-un-nas-ou-sur-un-autre-ordinateur) · [VPN et proxys](#vpn-et-proxys) · [Se repérer dans l’interface](#se-repérer-dans-linterface)

Commencez par connecter votre indexeur et votre client torrent. Vous pourrez ensuite ajouter vos dossiers et choisir les fonctions qui vous intéressent.

Captures de l’interface française en thème sombre, avec des données d’exemple.

## Installation

Téléchargez le fichier Windows ou Linux depuis la [dernière version](https://github.com/TorrentLinker/TorrentLinker/releases/latest). Sous Windows, lancez `TorrentLinker.exe`. Sous Linux, rendez l’AppImage exécutable dans les propriétés du fichier, puis ouvrez-la.

Si le texte disparaît, quittez TorrentLinker. Dans le menu des applications, faites un clic droit sur TorrentLinker et choisissez **Démarrer avec le rendu logiciel**. Si vous ouvrez directement l’AppImage ou utilisez un ancien lanceur, créez un raccourci dans l’éditeur de menus avec la commande ci-dessous. Remplacez le chemin entre guillemets par celui de votre AppImage. Ce raccourci fonctionne aussi avec la bêta 49.

```text
env QTWEBENGINE_CHROMIUM_FLAGS=--disable-gpu "/path/to/TorrentLinker-x86_64.AppImage"
```

### AppImage : erreur GLX au démarrage

Sur certains systèmes Mesa récents, les anciennes AppImages embarquent une `libstdc++.so.6` trop ancienne pour les pilotes du système. Le lancement échoue avec `Could not initialize GLX`. Sur Ubuntu x86_64, ce contournement utilise les bibliothèques du système pour ce lancement :

```sh
LD_PRELOAD=/usr/lib/x86_64-linux-gnu/libstdc++.so.6:/usr/lib/x86_64-linux-gnu/libgcc_s.so.1 ./TorrentLinker-x86_64.AppImage
```

Ne désactivez pas GLX avec `QT_XCB_GL_INTEGRATION=none` : Qt peut alors échouer à créer la fenêtre. La correction retire ces deux bibliothèques des prochaines AppImages. Celles du système doivent être au moins compatibles avec Ubuntu 22.04, le système de compilation.

## Configuration initiale

Au premier lancement, ou si aucune clé API d’indexeur n’est enregistrée, un message vous renvoie vers **Paramètres → Connexions**. Les chargements automatiques attendent la configuration. Après enregistrement de la clé, l’application charge vos données sans redémarrage. Si vous annulez ou enregistrez sans clé, elle reste en attente avec un lien vers les Paramètres.

1. Activez l’interface Web de votre client torrent :
   - **qBittorrent** : **Outils → Options → Interface Web**.
   - **Transmission** 4.x : activez l’accès distant dans **Préférences → Distant**. L’ajout de `.part` aux noms des fichiers incomplets doit être désactivé pour les remises en seed, sinon Transmission renommerait vos fichiers pendant la vérification. TorrentLinker propose de désactiver cette option. Transmission ne sait renommer les fichiers et dossiers que sur place : une correspondance nécessitant une autre organisation des dossiers ne peut pas être remise en seed avec ce client. Voir [ADR-0010](../../adr/0010-transmission-with-whole-file-names-and-in-place-renames.md).
   - **Deluge** 2.x : lancez son interface Web (`deluge-web`, port 8112 par défaut), connectez-la à son daemon et activez le plugin **Label** dans **Préférences → Plugins**. TorrentLinker utilise les labels `torrentlinker`, `torrentlinker-verifying`, `torrentlinker-partial` et `torrentlinker-zen` pour suivre ses torrents, comme il utilise les tags de qBittorrent.
   - **rTorrent** : saisissez l’adresse XML-RPC indiquée par votre seedbox ou ruTorrent, souvent terminée par `/RPC2`, avec l’identifiant et le mot de passe du serveur web, ou le port SCGI de rTorrent sous la forme `scgi://hôte:port`. Voir [rTorrent](torrents.md#rtorrent).
   - **µTorrent Classic / BitTorrent Classic** : activez **Préférences → Avancé → Interface Web** et définissez un identifiant et un mot de passe. Dans Dossiers, choisissez un dossier de téléchargement par défaut et activez **Ne pas démarrer les téléchargements automatiquement**. Utilisez le port de l'interface Web indiqué par le client. TorrentLinker accepte ce dossier et ses sous-dossiers. La remise en seed et la mise en seed des uploads peuvent demander une confirmation pour renommer les fichiers sur le disque ; les correspondances partielles ne sont pas prises en charge. Cette intégration est expérimentale. BitTorrent Web est une autre application et ne fonctionne pas avec cette connexion.
2. Ouvrez **Paramètres → Connexions**, choisissez votre **Client** et renseignez sa connexion, puis l’URL et la clé API de l’indexeur. Ajoutez votre URL d’annonce pour les uploads. qBittorrent accepte un nom d’utilisateur et un mot de passe, ou une clé API d’interface Web lorsqu’elle est disponible. Deluge utilise l’adresse et le mot de passe de son interface Web. Transmission utilise son adresse distante et, si vous en avez défini, ses identifiants.
3. Ajoutez vos dossiers depuis **Bibliothèque → Ajouter un dossier…**, ou dans les Paramètres, pour trouver les fichiers à remettre en seed.
4. Définissez les dossiers de téléchargement des catégories à inclure dans les Plans, ou un dossier par défaut. Les catégories sans dossier résolu sont exclues.
5. Si votre client fonctionne dans Docker, sur un NAS ou sur un autre ordinateur, configurez **Paramètres → Chemins du client**, comme expliqué dans la section suivante.

![Paramètres de connexion](../images/connexions.png)

## Client torrent dans Docker, sur un NAS ou sur un autre ordinateur

![Correspondances de chemins](../images/chemins.png)

Le client voit alors vos dossiers sous des chemins différents. Par exemple, un conteneur Docker voit `/data`, alors que cet ordinateur accède aux mêmes fichiers par `/mnt/nas` ou `Z:\`. TorrentLinker doit connaître cette correspondance pour reconnaître les torrents existants, remettre les fichiers en seed et envoyer les téléchargements vers un dossier accessible au client.

Dans **Paramètres → Chemins du client** :

1. Renseignez d’abord la connexion au client et vos dossiers de Bibliothèque ou de téléchargement.
2. Cliquez sur **Détecter**. TorrentLinker lit quelques torrents de chaque dossier utilisé par le client et recherche leurs fichiers par nom et taille dans vos dossiers et leurs dossiers parents. Il ajoute les correspondances trouvées, par exemple `/mnt/nas` ↔ `/data`, avec le nombre de torrents reconnus.
3. **Vérifier** compte les torrents dont le dossier existe sur cet ordinateur pour chaque correspondance. L’application signale aussi les dossiers de téléchargement probablement inaccessibles au client.
4. Enregistrez.

Vous pouvez ajouter une correspondance manuellement avec **Ajouter un dossier…** : choisissez le dossier sur cet ordinateur, puis indiquez son chemin tel que le client le voit. Une correspondance couvre tous les sous-dossiers ; si plusieurs correspondent, la plus précise s’applique.

Sous Windows, un lecteur réseau comme `Y:\` peut apparaître dans la file sous sa forme réseau complète, par exemple `\\nas\partage\`. Si Transmission dans Docker refuse un téléchargement avec « download directory path is not absolute », comparez le Dossier de téléchargement affiché dans la file avec la colonne **Sur cet ordinateur**. Sur les versions jusqu'à beta.27, utilisez le même chemin réseau complet dans cette colonne. Gardez le chemin Linux du conteneur, par exemple `/downloads/complete`, dans **Dans le client**. Voir les torrents existants confirme la connexion, mais ne garantit pas que le chemin d'un nouvel envoi est correctement traduit.

| Installation | Sur cet ordinateur | Dans le client |
| --- | --- | --- |
| Docker local, volume `-v /srv/media:/data` | `/srv/media` | `/data` |
| Client sur NAS, partage monté sous Linux | `/mnt/nas/media` | `/volume1/media` |
| Client sur NAS, partage monté comme lecteur Windows | `Z:\` | `/volume1/media` |
| Docker sur NAS, partage monté ici | `/mnt/nas/media` | `/data` |

La détection et les vérifications communiquent uniquement avec votre client torrent.

## Vous utilisez déjà Sonarr ou Radarr

Avec deux disques et une instance de Transmission, une seule connexion à Transmission suffit dans TorrentLinker. Montez les deux disques dans le conteneur TorrentLinker et définissez `TL_STORAGE_ROOTS=/data/extdrivemovies:/data/extdrive` pour autoriser les deux racines. Dans **Paramètres → Chemins du client**, ajoutez une ligne par point de montage partagé.

| Dans TorrentLinker | Dans Transmission |
| --- | --- |
| `/data/extdrivemovies` | `/extdrivemovies` |
| `/data/extdrive` | `/extdrive` |

Par exemple, Transmission partage un fichier sous `/extdrivemovies/transmission/complete/radarr`. Avec la première correspondance, TorrentLinker retrouve ce même fichier sous `/data/extdrivemovies/transmission/complete/radarr`. Un lien physique créé par Radarr peut lui donner un second nom sous `/data/extdrivemovies/Movies`. Conservez les deux entrées sur le disque. Associer directement le dossier de téléchargement terminé à `Movies` ferait chercher le fichier sous le mauvais nom.

Ajoutez séparément les cinq dossiers dans **Paramètres → Dossiers de bibliothèque**. Sur le premier disque, ajoutez `Movies` comme films. Sur le second, ajoutez `Kids animes` comme films et `Kids TV Show`, `Manga animes` et `TV Shows` comme séries. Ces trois dernières bibliothèques peuvent recevoir des fichiers du même dossier de catégorie Transmission, `/extdrive/transmission/complete/tv-sonarr`. Une seule correspondance couvre les trois.

Tant que Sonarr ou Radarr gère ces fichiers, laissez ses dossiers de bibliothèque et de téléchargement sans rôle dans Organisation. En particulier, attribuer le rôle Provenance à un dossier de téléchargements terminés permet à Auto de ranger le prochain torrent terminé.

## VPN et proxys

**Paramètres → Connexions → Réseau et VPN** liste les VPN et les proxys que TorrentLinker peut utiliser. Il les ouvre lui-même, sans droits d’administrateur, et le reste de l’ordinateur n’est pas concerné.

1. Choisissez **Ajouter un VPN ou un proxy**, puis son type :
   - **WireGuard** ou **OpenVPN** : donnez le fichier `.conf` ou `.ovpn` de votre fournisseur. Un fichier OpenVPN doit contenir ses certificats.
   - **VPN d’entreprise** : Cisco AnyConnect, GlobalProtect, Fortinet, F5, Pulse ou Juniper, avec une adresse, un identifiant et un mot de passe. Un VPN qui demande de se connecter sur une page web n’est pas pris en charge.
   - **Tailscale** : une clé d’accès et le nœud de sortie à utiliser.
   - **VPN déjà actif sur cette machine** : choisissez son réseau. Dans Docker, seuls les réseaux du conteneur sont listés.
   - Un proxy **SOCKS5, SOCKS4, HTTP** ou **HTTPS**, ou un **tunnel SSH**.
   - Un lien **Shadowsocks, VLESS, VMess, Trojan, Hysteria 2** ou **TUIC**.
   - **Tor**, inclus dans l’image Docker, pour certains services seulement : il est lent et beaucoup de sites le refusent.
2. **Tester** affiche l’adresse vue par c411.
3. Dans **Ce qui passe par ces connexions**, choisissez une connexion pour toute l’application, ou une par service : c411 et les autres indexeurs, fiches et affiches, notifications et IRC, Assistant, mises à jour.

Votre réseau local reste toujours en direct : clients torrent, serveurs multimédia et tout ce qui a une adresse locale. Vos clients torrent gardent leurs propres réglages réseau pour les torrents eux-mêmes ; TorrentLinker n’y touche pas. Seul le [client intégré](client-integre.md#avec-un-vpn-ou-un-proxy) suit les connexions choisies ici.

**Tout arrêter si la connexion tombe** est activé par défaut : rien ne sort par votre adresse habituelle avant le retour de la connexion. **Résoudre aussi les noms par cette connexion** évite que votre fournisseur d’accès voie quels sites l’application contacte.

Si vous retirez une connexion encore utilisée, ce qui l’utilisait s’arrête jusqu’à ce que vous en choisissiez une autre. Les clés, mots de passe et fichiers sont enregistrés chiffrés. Le proxy réglé dans une version précédente est repris avec les mêmes choix.

Certains trackers limitent les changements d’adresse : vérifiez d’abord leurs règles sur les VPN.

Les installateurs de bureau contiennent le moteur VPN (sing-box) dont WireGuard, OpenVPN et les autres types ont besoin. Si vous lancez TorrentLinker depuis son code source, installez sing-box vous-même ; les simples proxys SOCKS5, HTTP et HTTPS fonctionnent sans lui.

## Application de bureau

*À partir de la bêta 54*, l’application de bureau affiche les mêmes pages que l’interface web, dans sa propre fenêtre : tout ce que ce guide dit de l’interface web s’y applique. La fenêtre ajoute :

- les boîtes de dialogue de votre système pour choisir des dossiers et des fichiers, partout sur l’ordinateur ;
- un lecteur intégré pour les films et séries, qui lit des formats qu’un navigateur ne lit pas ;
- la question posée avant que µTorrent ou rTorrent renomme des fichiers sur le disque.

Vos réglages, vos clés enregistrées et vos données sont conservés. Fermer la fenêtre arrête l’application et son travail en arrière-plan, sauf si vous choisissez de [continuer à partager](client-integre.md#fermer-la-fenêtre-sans-arrêter-le-partage) avec le client intégré. L’ouvrir une seconde fois affiche la fenêtre déjà ouverte.

## Se repérer dans l’interface

Sur un petit écran, vous pouvez réduire la fenêtre : la zone de travail devient défilante si son contenu ne tient plus. La navigation reste visible. Utilisez les barres de défilement pour atteindre les commandes à droite ou en bas.

Utilisez la navigation principale pour ouvrir **Zen**, **Bibliothèque**, **Upload**, **Recherche**, **RSS**, **Torrents**, **Assistant**, **Médias**, **Salon de lecture**, **Activité**, **Documentation** ou **Paramètres**. Sur un écran étroit, **Navigation** ouvre ou referme ce menu. Dans **Paramètres → Général → Thème**, choisissez Système, Clair ou Sombre. Le mode Système suit les préférences du bureau, y compris le mode sombre explicite de GNOME. Le changement de thème s’applique dès l’enregistrement. **Taille de l’interface** (de 75 % à 200 %) agrandit ou réduit toute l’interface du bureau, en plus de la mise à l’échelle du système, pour les écrans où celle-ci ne convient pas ; elle s’applique après le redémarrage de l’application.

Cliquez sur l’en-tête d’une colonne pour trier, puis une seconde fois pour inverser l’ordre. Faites glisser la séparation entre deux en-têtes pour redimensionner une colonne, ou double-cliquez pour l’ajuster au contenu. Les tailles, nombres de seeders et estimations de Zen se trient numériquement. La Bibliothèque et la liste des torrents en partage disposent aussi d’un filtre textuel. Les actions de la Bibliothèque restent au-dessus de la liste ; le menu **Analyser** contient l’analyse complète qui ignore le cache. **Raccourcis clavier**, en bas du menu, liste les raccourcis.


[Documentation](../../README.md) · [English](../en/getting-started.md)

## Ce que l’application vous dit

Chaque action reçoit une réponse sous forme de notification, et un bouton indique qu’il travaille. Les erreurs connues du serveur s’affichent comme alertes dans votre langue. Une barre d’en-tête porte la navigation sur ordinateur, un tiroir sur téléphone. Les lignes de tracker de Médias disent pourquoi elles sont vides, et **Activité** décrit les tâches en mots simples.

## Consulter les guides dans l’application

Cliquez sur **Documentation**, juste au-dessus des **Paramètres**. Recherchez un guide dans la liste de gauche, puis choisissez un chapitre. Les liens entre guides restent dans l’application ; **Précédent** et **Suivant** retrouvent vos lectures. Le sélecteur propose les guides français et anglais. **Ouvrir en ligne** ouvre la version du dépôt dans votre navigateur.

![Documentation intégrée en français](../images/documentation.png)

Les guides et leurs captures sont fournis avec l’application. Aucune clé API ni connexion à un client torrent n’est nécessaire pour les lire. Pour installer l’interface web sur un NAS ou une seedbox, suivez le [guide Web et Docker](web-docker.md).
