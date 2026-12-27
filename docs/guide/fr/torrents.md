# Gérer les torrents

![Gestion des torrents, trackers et catégories](../images/torrents.png)

*Interface web, données d’exemple.*

L'onglet **Torrents** affiche tous les torrents du client choisi dans les Paramètres. Il fonctionne avec qBittorrent, Deluge et Transmission, y compris sur une seedbox ou un serveur distant. L'affichage et les commandes ne nécessitent pas d'accéder aux fichiers depuis cet ordinateur.

La liste occupe la page. Au-dessus, une seule ligne contient la recherche, **Filtres** et le menu **⋯**, qui réunit **Colonnes…**, **Actualiser**, **Vue par tracker…**, **Transferts…**, **Trackers c411…** et **Audit c411…**. En dessous, une ligne donne le nombre de torrents et les vitesses totales. Quand une tâche est en cours, l’état en haut à droite l’indique ; cliquez dessus pour l’ouvrir.

Le nom d’un tracker vient de ses URL d'annonce, jamais de vos tags personnels. Les chemins privés et les passkeys restent masqués. Si le client ne fournit que le tracker courant, seul celui-ci apparaît.

Les tags de catégorie TorrentLinker définissent la hiérarchie des catégories. Les autres torrents utilisent la catégorie de leur client. Les tags personnels restent des filtres distincts.

Recherchez un nom, ou ouvrez **Filtres** pour choisir un état, une catégorie, un tracker, un tag, une taille, une note, une durée de seed ou un nombre de sources. Le bouton indique combien de filtres sont actifs. Cliquez sur les en-têtes pour trier et faites glisser leur bordure pour redimensionner les colonnes. Sur un téléphone, chaque torrent est une carte, et le tri se choisit dans **Filtres**. Une note ou un Zen vide signifie que la valeur est inconnue. Une grande bibliothèque se parcourt directement : la barre de défilement représente toute la liste, et la recherche, le tri et la sélection répondent sans attendre le client.

La colonne **Sources / pairs** affiche le nombre de connexions, puis le total de l'essaim entre parenthèses. Par exemple, `0 (42)` signifie aucune source connectée et 42 annoncées dans l'essaim. `?` indique que le client ne dispose pas du nombre, tandis que `0` est une valeur connue. Le tri utilise le total lorsqu'il est connu, sinon le nombre de connexions. Cet affichage s'applique aussi à la vue de tous les clients.

Cochez un ou plusieurs torrents : leurs commandes remplacent la ligne de recherche. **Tout** sélectionne tous les torrents qui correspondent aux filtres, et ✕ annule la sélection. Vous pouvez **Reprendre**, **Suspendre**, **Transférer…** ou **Retirer…** les torrents cochés ; **Plus…** permet de vérifier leurs fichiers, de les réannoncer, de limiter leur vitesse, de changer leur catégorie, leurs tags ou leur dossier. Chaque commande liste les torrents concernés et demande confirmation. Le retrait conserve les fichiers téléchargés. Les torrents en cours de vérification de remise en partage par TorrentLinker sont ignorés pour laisser cette vérification se terminer.

Pour supprimer aussi les fichiers téléchargés, choisissez **Retirer…**, puis cochez **Supprimer aussi les fichiers**. Une seconde confirmation donne les noms et les dossiers. Le client supprime les fichiers sur sa propre machine, y compris sur un serveur distant ou une seedbox. Des fichiers partagés peuvent servir à d'autres torrents, et TorrentLinker ne peut pas annuler la suppression. Le bouton Annuler est sélectionné par défaut.

Cliquez sur un torrent pour ouvrir ses informations à côté de la liste, ou en plein écran sur un téléphone ; ✕ ou Échap les ferme. L’onglet **Fichiers** se charge à la demande et permet de choisir les fichiers à télécharger ou à ignorer. Il ne renomme et ne déplace aucun fichier. La liste s'actualise toutes les cinq secondes lorsque la page est visible. Une page masquée ne lance pas d'actualisation périodique.

Depuis la file de Recherche ou la Bibliothèque, **Voir dans Torrents** permet de suivre les téléchargements et les remises en partage. Dans Recherche, sélectionner une seule entrée ouvre ce torrent si son hash est connu.

## Vérifier les torrents non enregistrés sur le tracker

Sur la page **Torrents**, ouvrez **Filtres**, puis **Non enregistrés** pour le client sélectionné ou pour tous les clients. La colonne **Message du tracker** indique la réponse qui a fait apparaître chaque torrent. Le panneau signale les clients injoignables et ceux qui ne communiquent pas les messages du tracker, notamment rTorrent et µTorrent. Une liste vide pour ces clients ne confirme donc pas l’inscription de leurs torrents. La consultation laisse les torrents en partage. Avant d’utiliser l’action habituelle de retrait, vérifiez le message du tracker et vos obligations de partage.

## Torrents retirés ou remplacés sur c411

c411 prévient ses membres, dans leurs notifications, quand il retire un torrent ou le remplace par une nouvelle version validée. Sur la page **Torrents**, l’onglet **Remplacements c411** liste ceux que vos clients partagent encore, avec le nombre à traiter à côté de son nom. Il suit le client choisi en haut, ou tous les clients.

À partir de la beta.53, cochez des lignes dans l’onglet (ou **Tout sélectionner**, **Sélectionner les remplaçables**, **Sélectionner les retirés sans remplaçant**) : une barre en bas propose **Remplacer (n)** et **Retirer du client (m)**. Chaque action groupée demande confirmation, liste les titres (les remplacements sont répartis entre encore gratuits et délai dépassé) et traite les lignes l’une après l’autre. Une ligne en échec affiche sa propre erreur, les autres continuent. Aucun fichier n’est supprimé, et l’ancien torrent n’est retiré qu’une fois son remplaçant terminé.

Chaque ligne donne le titre, la qualité et le client, **Retiré** ou **Nouvelle version**, et le remplaçant que c411 indique quand il y en a un. Une date limite de téléchargement gratuit (« Gratuit jusqu’au 20 déc. ») s’affiche quand c411 en donne une ; la liste est triée dessus, la plus proche d’abord, puis les dates dépassées (signalées comme comptant désormais dans votre download), puis les torrents sans date. **Aussi dans votre Bibliothèque** apparaît quand un élément de la Bibliothèque est le contenu de ce torrent, liens physiques compris. Cliquez sur ⓘ pour lire pourquoi c411 a agi et la note de l’uploader.

**Actualiser** relit vos notifications ; l’onglet les lit aussi à sa première ouverture. Il faut pour cela votre [session c411](companion.md). TorrentLinker ne lit que ces deux types de notifications et n’en marque jamais une comme lue : votre compteur de non-lues sur c411 ne change pas. Une notification qui concerne un torrent qu’aucun de vos clients ne partage est conservée mais pas listée. Une suppression annoncée par c411 compte aussi comme confirmée dans l’audit c411, sans attendre une seconde vérification. Les agents lisent la même liste avec `list_c411_replacements`.

Un torrent retiré par c411 sans remplaçant a un bouton **Retirer du client**. Il demande d’abord confirmation, puis sort le torrent de ce client : ses fichiers ne sont jamais supprimés, vos fichiers de la Bibliothèque restent en place. La ligne passe alors sous **Terminés** avec « Retiré du client ». Si le client refuse, la raison s’affiche sur la ligne et le bouton reste ; si le client ne répond pas, la ligne indique que le résultat est incertain et rien n’est renvoyé tout seul. Un agent peut seulement proposer le retrait (`propose_c411_removal`) ; il n’a lieu qu’après votre accord dans TorrentLinker.

Un torrent qui a une nouvelle version a un bouton **Remplacer**. Il demande d’abord confirmation, en indiquant ce qui est téléchargé, où (le même client et le même emplacement que l’ancien torrent) et si la date limite de téléchargement gratuit est dépassée : passé ce délai, la fenêtre dit que le téléchargement compte désormais dans votre download. Après votre accord, TorrentLinker récupère le nouveau `.torrent` par son info hash avec votre clé API c411 et l’envoie à ce client ; la ligne affiche « Téléchargement du remplaçant » avec sa progression. L’ancien torrent continue de partager tant que le nouveau n’est pas terminé. Les fichiers sont alors échangés par le parcours « Remplacer » habituel (un élément de la Bibliothèque suit la nouvelle version, avec son état de visionnage, et les anciens fichiers vont à la Corbeille), puis l’ancien torrent est retiré du client sans ses données ; s’il partage encore, la règle **Fin du partage** s’applique d’abord. La ligne passe sous **Terminés** avec « Fichiers échangés ». Si une étape échoue (récupération, envoi, téléchargement ou échange), l’ancien torrent et vos fichiers de la Bibliothèque ne sont pas touchés et la raison s’affiche sur la ligne ; rien n’est retenté tout seul, et un envoi que le client n’a pas confirmé est marqué incertain et n’est jamais renvoyé. Remplacer échange des fichiers : il faut que **Fichiers** soit activé dans les Paramètres, et cela fonctionne de la même façon dans le service web et dans l’application de bureau (qui suit le téléchargement tant qu’elle est ouverte et le reprend après un redémarrage). Un agent peut seulement le proposer (`propose_c411_replacement`) ; rien n’est téléchargé ni retiré avant votre accord dans TorrentLinker.

### Recevoir les avis de remplacement

![Notification du propriétaire pour deux torrents retirés et une nouvelle version](../images/c411-owner-notification-fr.png)

Lorsqu’une lecture trouve de nouveaux retraits ou de nouvelles versions, une ligne de la page **Notifications** du propriétaire en indique le nombre. Cliquez dessus pour ouvrir la liste des remplacements. Pour transmettre ces nombres à un destinataire, cochez **Remplacements c411** dans les réglages de son webhook. La case est décochée sur les webhooks existants. Examinez chaque proposition dans TorrentLinker avant de retirer ou de remplacer la release.

## Nettoyer les torrents d’un tracker disparu

Quand un tracker disparaît (tr4ker a été le premier), ses torrents restent dans le client sans rien partager : ils portent encore les étiquettes `cross-seed` et `tr4ker`, s’annoncent à un hôte qui ne répond plus et, étant privés, ne trouvent aucun pair. Sur la page **Torrents**, l’onglet **Trackers disparus** les liste, avec leur nombre à côté de son nom. Il suit le client choisi en haut, « tous » compris. Il ne fait que lire : rien n’est envoyé à un client avant votre confirmation.

Un torrent est listé quand chacun de ses trackers a été retiré de TorrentLinker, ou ne répond plus depuis **Sans réponse depuis N jours** (14 par défaut, de 1 à 365, retenu pour la prochaine fois). TorrentLinker le sait par les listes de torrents qu’il lit déjà dans vos clients et ne contacte jamais un tracker. Un hôte qu’il n’a jamais vu répondre compte à partir du jour où il l’a vu pour la première fois, et une longue pause sans lecture (le client était peut-être éteint) relance le compte. Un torrent en pause n’est jamais listé pour son seul silence, et un client qui ne dit pas ce que ses trackers répondent (µTorrent, rTorrent) n’y ajoute rien.

Les torrents sont en deux groupes cochables, chacun expliqué derrière ⓘ. Les **Cross-seeds** ont des fichiers qu’un autre torrent ou un élément de la Bibliothèque utilise aussi : les retirer ne fait rien perdre, et l’original continue son partage. Les **Seuls à détenir leurs fichiers** n’ont aucun autre torrent sur leurs fichiers (par exemple un téléchargement ou un upload fait sur ce tracker) : le torrent peut partir et les fichiers restent où ils sont. Chaque ligne liste tous les trackers du torrent avec leur état (répond, retiré de TorrentLinker, ou sans réponse depuis N jours) et une phrase simple sur ce que fait le retrait : l’autre torrent, nommé, continue de partager les mêmes fichiers sur son tracker (ou la Bibliothèque les garde), ou les fichiers restent dans leur dossier. Aucun fichier n’est supprimé (à partir de la beta.53 ; avant, une ligne ne nommait que le premier tracker).

Cochez ce qu’il faut retirer ; une barre fixée sous la liste donne le nombre et la taille totale. **Retirer les torrents (n)** demande d’abord confirmation, dans une fenêtre courte intitulée « Retirer n torrents de <client> ? » : les nombres par groupe, le client et la taille totale, « Aucun fichier n’est supprimé. », et chaque torrent listé avec ses trackers (ce libellé date de la beta.53 ; avant, le bouton s’appelait **Retirer du client**). Seuls les torrents que la liste contient encore sont retirés, et jamais avec leurs fichiers, quel que soit le client.

**Étiquettes obsolètes** liste les torrents qui restent (ils partagent sur un tracker actif, par exemple les mêmes fichiers sur c411) mais portent encore l’étiquette d’un tracker disparu, ou `cross-seed` en partageant des fichiers avec un torrent listé. **Retirer ces étiquettes** a sa propre confirmation et ne retire que ces étiquettes ; les torrents restent dans leur client, et les labels de Transmission fonctionnent de la même façon.

**Trackers morts sur des torrents actifs** (à partir de la beta.53) liste les torrents qui ont encore un tracker qui répond mais portent aussi un tracker retiré ou muet (mêmes N jours ; un torrent en pause ne compte qu’un tracker retiré). Ils continuent de partager. Cochez les lignes à nettoyer et appuyez sur **Retirer ces trackers (n)**, ou sur **Retirer le tracker** d’une ligne ; après confirmation, seules les adresses des trackers morts quittent le torrent, jamais son dernier tracker actif, et un torrent dont les trackers ont changé depuis la liste est ignoré. qBittorrent, Deluge et Transmission 4 le permettent ; pour un autre client, la ligne le dit et n’a pas de bouton.

**Chercher un remplaçant** (sur une ligne, ou pour les lignes cochées dans la barre) cherche la même release sur un autre tracker, parmi les indexers que vous choisissez ; ceux de votre dernière recherche sont cochés. Seul un torrent avec exactement les mêmes fichiers et tailles est proposé, et rien n’est téléchargé. La ligne indique alors **1 remplaçant trouvé** avec **Ajouter**, ou la raison pour laquelle il n’y en a pas. **Ajouter** demande d’abord confirmation (le torrent, le client et le dossier), puis ajoute la proposition arrêtée et vérifie ses fichiers, comme tout Cross-seed. Si un indexer limite les requêtes ou refuse sa clé, la recherche s’arrête, le dit au-dessus de la liste, et les lignes déjà traitées gardent leur résultat. Cela marche aussi quand le Cross-seed automatique est coupé.

Un agent peut les lister (`list_gone_tracker_torrents`, lecture seule) et seulement proposer les trois actions (`propose_gone_tracker_removal`, `propose_gone_tracker_untag` et, à partir de la beta.53, `propose_gone_tracker_untracker`) ; rien n’a lieu avant votre accord dans TorrentLinker.

## Reprendre les dossiers du client

Dans **Paramètres → Dossiers de téléchargement**, cliquez sur **Importer les dossiers du client torrent…**. L’application interroge le client choisi dans Connexions, avec les informations de connexion que vous venez de saisir.

- **qBittorrent** : dossier par défaut et dossiers des catégories, y compris les sous-catégories.
- **Deluge** : dossier de téléchargement, dossier des téléchargements terminés si activé, et dossiers de fin de téléchargement configurés par le plugin standard Label si activé. Label est facultatif pour cet import.
- **Transmission** : dossier de téléchargement par défaut. Le dossier des téléchargements incomplets est affiché à titre indicatif si activé. Transmission ne propose pas de dossiers par catégorie à importer.

L’aperçu affiche les chemins côté client et côté TorrentLinker, après application des correspondances de chemins actuelles. Pour chaque dossier à reprendre, choisissez la destination par défaut ou une catégorie. Les valeurs existantes sont conservées sauf si vous choisissez de les remplacer. Les dossiers temporaires activés sont affichés à titre indicatif et ne peuvent pas servir de destination finale. Sur une seedbox, les chemins peuvent rester distants ; l’import ne nécessite ni ne crée de montage local. Le scan des fichiers locaux nécessite toujours un accès aux fichiers.

Cliquez sur **Utiliser les dossiers sélectionnés**, puis enregistrez les paramètres. L’import copie uniquement les chemins. Il ne déplace aucun fichier, n’attribue aucune catégorie ou étiquette et ne modifie ni les réglages du client ni ses règles de déplacement en fin de téléchargement.

## µTorrent Classic : prise en charge expérimentale

Choisissez **µTorrent Classic** dans Paramètres → Connexions. Il s’agit de la WebUI de Classic, pas du produit distinct µTorrent Web. Activez cette interface dans Préférences → Avancé → Interface Web, définissez un identifiant et un mot de passe, puis saisissez son adresse dans TorrentLinker. Le suffixe `/gui/` est accepté ou ajouté automatiquement. Les mots de passe restent dans le trousseau du système.

L’adaptateur a été testé localement avec Classic 3.6.0 build 47390 sous Wine 10.0. Il permet de lister les torrents, de les regrouper par tracker, de modifier les priorités des fichiers, de démarrer, arrêter, revérifier et retirer les torrents sans supprimer les données. Il peut importer les dossiers par défaut et de fin de téléchargement. L’étiquette personnelle du client est conservée ; TorrentLinker n’y synchronise pas ses tags de catégorie.

Les nouveaux téléchargements nécessitent l’option **Ne pas démarrer le téléchargement automatiquement** de µTorrent et un dossier par défaut explicite dans Préférences → Dossiers. TorrentLinker peut utiliser ce dossier ou ses sous-dossiers. Il vérifie le chemin retourné pendant que le torrent est arrêté, puis le démarre. Les correspondances de chemins s’appliquent normalement. Une destination extérieure à cette arborescence est refusée. L’application ne change pas les préférences globales de µTorrent.

Les remises en partage complètes et le partage des uploads ajoutent le torrent arrêté, demandent une vérification et le démarrent uniquement lorsque tous les fichiers sont vérifiés. La même restriction de dossier s’applique. Désactivez d’abord le suffixe des fichiers incomplets, le déplacement des téléchargements terminés, l’ajout du label au dossier et les commandes d’exécution de programmes dans µTorrent. TorrentLinker refuse ces réglages sans les modifier.

**Lorsque les noms diffèrent, µTorrent nécessite de renommer les fichiers sur le disque.** Une confirmation affiche chaque chemin actuel et son nouveau chemin, prévient que cela peut casser d’autres torrents ou applications utilisant les anciens chemins, et sélectionne Annuler par défaut. L’accord concerne uniquement ce torrent, y compris pour les lots et les Plans. TorrentLinker vérifie le contenu avant le renommage, n’écrase jamais une destination existante, puis demande la vérification de µTorrent. Le contenu des fichiers reste inchangé. En cas d’échec ou d’interruption, un journal permet de restaurer les noms d’origine si les fichiers n’ont pas changé et si les anciens noms sont libres. Un conflit arrête la restauration et conserve le journal. qBittorrent, Transmission et Deluge continuent à renommer dans le torrent.

Les correspondances partielles, y compris celles auxquelles il manque des fichiers ignorés, restent indisponibles car cette WebUI ne fournit pas les pièces vérifiées. Cet adaptateur ne fournit pas encore de durée de partage pour les estimations Zen.

Pour le développement, `tests/test_utorrent_integration.py` s’exécute uniquement si `TL_UTORRENT_CONNECTION` désigne un fichier JSON contenant `url`, `username` et `password`, et si `TL_UTORRENT_DATA` désigne le chemin local du dossier de téléchargement par défaut. Utilisez une instance de test vide et dédiée. Les tests créent des fichiers jetables uniques, exercent l’API, retirent leurs propres torrents et vérifient que les fichiers sont intacts.

## rTorrent

Choisissez **rTorrent** dans Paramètres → Connexions. Saisissez l’adresse XML-RPC indiquée par votre seedbox ou ruTorrent, souvent terminée par `/RPC2` (ajouté à une adresse sans chemin), avec l’identifiant et le mot de passe du serveur web placé devant. Si vous joignez directement le port SCGI de rTorrent, saisissez `scgi://hôte:port` ; l’application de bureau accepte aussi un socket local sous la forme `scgi:///chemin/du/socket`. rTorrent 0.15.2 est testé.

TorrentLinker range ses propres étiquettes dans un champ distinct de rTorrent : votre label ruTorrent reste inchangé. Téléchargements, Plans, vue Partage, démarrage et arrêt, vérification, priorités de fichiers et retrait fonctionnent comme avec les autres clients. Avant de démarrer un téléchargement, TorrentLinker demande à rTorrent de créer le dossier sur sa propre machine : un torrent démarré dont le dossier manque reste inactif sans explication.

rTorrent a ses propres limites (voir l’[ADR-0017](../../adr/0017-rtorrent-through-xml-rpc-with-disk-renames.md)) :

- **Il ne sait pas renommer un fichier à l’intérieur d’un torrent.** Si les noms diffèrent, la remise en partage demande la même confirmation de renommage sur le disque qu’avec µTorrent : chaque chemin est affiché, les données locales sont vérifiées d’abord, et les noms d’origine reviennent en cas d’échec.
- **Les correspondances partielles sont refusées**, car la vérification de rTorrent crée dans votre dossier chaque fichier manquant du torrent.
- **Pas de téléchargement séquentiel** : films et séries se téléchargent dans l’ordre habituel de rTorrent.
- **Retirer un torrent ne supprime jamais ses fichiers** ; supprimez-les vous-même si vous le souhaitez.

Pour le développement, `tests/test_rtorrent_integration.py` s’exécute contre un rTorrent jetable dans Docker : voir `scripts/rtorrent_sandbox.py`.

## Transférer vers ou depuis une seedbox

Pour passer des torrents au client de TorrentLinker, sans copier les fichiers, voir [Y passer vos torrents](client-integre.md#y-passer-vos-torrents).

Sélectionnez les torrents, puis ouvrez **Transférer vers un autre client**. Choisissez le client de destination. Ses dossiers par catégorie sont proposés automatiquement ; vous pouvez changer un dossier pour ce transfert sans modifier les réglages enregistrés.

Pour des fichiers qui ne sont pas montés localement, choisissez **Configurer l’accès aux fichiers** pour la source ou la destination. Saisissez le serveur SFTP, le port, l’utilisateur et le mot de passe ou la clé privée SSH non chiffrée. Faites correspondre le dossier vu par le client torrent au dossier vu en SFTP. Testez l’accès, comparez l’empreinte affichée à celle fournie par votre hébergeur, puis confirmez-la et testez à nouveau. Les identifiants utilisent le stockage sécurisé existant et restent séparés de la connexion au client torrent.

TorrentLinker copie les données depuis l’ordinateur de bureau ou le serveur Web. Un transfert entre deux seedboxes passe par cette machine. Le navigateur ne transporte pas les fichiers. Le serveur doit fournir l’espace disponible ; les dossiers contenant des liens symboliques ne sont pas pris en charge. Tous les éléments du plan doivent passer les contrôles avant l’activation du bouton de démarrage.

Chaque torrent affiche les octets copiés, le débit et le temps restant. Après une interruption, ouvrez son historique de transfert et reprenez après vérification. TorrentLinker contrôle les données partielles avant de continuer. Le nettoyage à la source demande une confirmation séparée, disponible seulement après vérification du contenu et du seed à destination.

## À la fin du téléchargement

Dans **Paramètres → Connexions → Indexeurs → Cross-seed**, cochez **Activer le cross-seed**, puis **Cross-seed à la fin du téléchargement**. Le torrent terminé passe en priorité pour la recherche d’une correspondance sur les autres indexeurs. Chacun conserve sa propre limite de requêtes. Vérifiez le résultat du contrôle des fichiers dans le client.

Dans **Fichiers → Organisation**, cochez **Décompresser à la fin** pour extraire les téléchargements ZIP et 7z à côté de l’archive. Gardez l’original à sa place pour le partage. Un torrent ajouté uniquement pour vérifier des données déjà présentes ne déclenche pas d’extraction.
