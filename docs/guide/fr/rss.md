# Abonnements RSS

Ouvrez **RSS**, sous Recherche, pour suivre des flux c411 nommés. Le bouton **S'abonner au RSS** de Recherche prépare aussi un abonnement. L'éditeur prévisualise le flux lui-même. Un abonnement nouveau ou dont les filtres source changent exige un aperçu réussi de la même définition dans les 15 dernières minutes ; l'enregistrement le lance pour vous. L'application réutilise la clé c411 configurée. Ne collez ni clé ni URL privée dans l'abonnement.

La **Source** de l’éditeur liste chaque indexeur configuré. c411 peut se suivre sans titre ; un indexeur importé ou ajouté à la main n’a pas de flux : il est interrogé par requête et le titre est requis. Les releases qu’il liste sont téléchargées par cet indexeur, dans ses limites. Un abonnement suit des mots du titre et une ou plusieurs catégories, choisies par nom dans la liste de l'indexeur. Les catégories utilisent des identifiants Torznab, qui diffèrent des catégories natives de Recherche. Plusieurs sous-catégories natives partagent un même identifiant Torznab : RSS ne distingue donc pas les objets, personnages et packs 3D par catégorie. Les filtres natifs (uploader, année, options de catégorie) ne sont pas copiés dans le flux. Un identifiant sans nom connu reste dans l'abonnement et s'affiche `#ID`.

## L'éditeur d'abonnement

**Nouvel abonnement** (ou le ＋ de la barre latérale, ou **S'abonner au RSS** dans Recherche) ouvre un éditeur en quatre parties :

- **Ce qu'il faut suivre.** Nom, mots que le titre doit contenir et catégories.
- **Ce que vous acceptez.** Taille minimale et maximale en Mio ou Gio, et seeders minimum. Qualité, codec, audio et sous-titres sont des pastilles : cliquez sur une valeur pour la préférer, encore pour l'exiger, encore pour l'éviter. Les valeurs préférées affichent leur rang, et un clic droit en déplace une plus haut ou plus bas. Saisissez une valeur dans **Ajouter…** si la source en utilise une que l'éditeur ne propose pas ; après un aperçu, les pastilles proposent aussi les valeurs réellement renvoyées par la source. **Autres critères** regroupe format, débit, plateforme et licence. **Ce qui compte le plus** fixe l'ordre de classement, seeders et taille plus petite compris.
- **Ce qui se passe.** Trois cartes : **Me prévenir** (lecture seule), **Ajouter à la file** et **Télécharger automatiquement**. Le client et le dossier apparaissent pour les deux dernières. Taille par jour, torrents par jour, espace disque à garder libre et heures autorisées n'apparaissent que pour les téléchargements automatiques. Les heures s'affichent et se modifient en heure locale (À tout moment, La nuit seulement, ou une grille d'heures) et sont stockées en UTC.
- **Fréquence.** Repliée : fréquence de vérification, attente de meilleures publications, et les deux cases pour les publications actuelles et le remplacement des choix en attente.

Une bande sous l'éditeur indique « Correspondrait maintenant : 3 publications sur 87 » avec les premiers titres. Elle interroge la source quand vous changez le titre ou les catégories, et rejuge les publications déjà récupérées, sans nouvelle requête, quand vous changez autre chose. L'enregistrement d'un nouvel abonnement, ou dont le titre ou les catégories ont changé, lance d'abord un aperçu : il n'y a plus d'étape Aperçu séparée. **Avancé : définition complète** montre la règle entière, y compris ce qu'un assistant ou un agent a défini et que les contrôles n'affichent pas.

La barre latérale liste chaque abonnement avec son mode et son nombre de non lus, et signale ceux en pause. L'en-tête de la page indique la dernière mise à jour, un bouton principal (**Actualiser maintenant**, ou **Nouvel abonnement** sous Tous les flux) et un menu **⋯** : Modifier, Suspendre ou Reprendre, Évaluer les règles, Décisions, Supprimer, Comparer les clients et Sélections enregistrées. Sélectionner des lignes fait apparaître Marquer lus, Enregistrer, Masquer, Enregistrer la sélection et Ajouter à la file. Tous les flux regroupe les torrents identiques par infohash. Filtrez les lignes non lues, enregistrées, présentes dans un client ou en file. La sélection permet de marquer comme lu, enregistrer, masquer, conserver une liste durable, comparer les clients ou ajouter à la file de l'application. Un double clic ouvre l'aperçu de métadonnées existant. La découverte est la première observation locale ; la publication vient de la source et peut être ancienne ou désordonnée.

![Recherche d’un livre par titre dans le catalogue Open Library](../images/book-follow.png)

L'actualisation a lieu toutes les 30 minutes par défaut, sans appel à un modèle de langage. Vous pouvez actualiser, suspendre, modifier ou supprimer un flux. Une actualisation lit au maximum trois pages de 100 lignes avec recouvrement et détecte les pages répétées. La couverture reste toujours limitée. Ni une page courte ni une page répétée ne prouve un historique complet ou une absence de lacunes. Le dernier succès, les erreurs et la limite restent affichés. À l'activation, les lignes déjà accessibles constituent la référence initiale. Les règles ne traitent que les découvertes suivantes, sauf choix explicite **Inclure les torrents actuels**.

## Modes de règle

- **Lecture seule** découvre les torrents pour votre examen.
- **File de l'application** enregistre les résultats dans TorrentLinker. Ce mode ne contacte jamais un client et ne télécharge aucun fichier `.torrent`. Comparez explicitement les clients pour fournir un inventaire local récent. Un inventaire absent ou périmé bloque les décisions. La file peut dépasser l'espace disque ou les limites journalières.
- **Téléchargements automatiques** utilise la même file, puis les contrôles existants de permissions, octets et nombre de torrents journaliers, et réserve disque. Choisissez le client cible et l'un de ses dossiers configurés. La règle ne modifie aucun dossier global. Définissez les heures UTC autorisées et cochez l'autorisation explicite. Une demande de l'assistant exige toujours l'approbation du propriétaire pour activer ou modifier ce mode. Les entrées attendent lorsque les limites ou l'horaire empêchent leur démarrage. Un échec ou un envoi incertain nécessite un examen ; aucun envoi incertain n'est relancé automatiquement.

L'origine d'une entrée conserve l'abonnement, le mode, l'identité de l'œuvre et la raison du choix. Les décisions expliquent la référence initiale, les métadonnées manquantes, les doublons, l'attente, les alternatives et la mise en file. L'espace et les limites sont contrôlés au démarrage du téléchargement.

## Préférences de version

La plage de taille, la taille maximale, le minimum de seeders et les métadonnées `required` ou `excluded` sont des contraintes obligatoires. Les listes `preferred` classent les versions acceptables. Réordonnez `priorities` pour choisir le critère prioritaire. `prefer_small` classe les petites tailles au rang du critère `size`.

Ajoutez `seeders` à `priorities` pour privilégier les torrents les mieux partagés. Sa position détermine si la disponibilité prime sur la qualité, le codec ou la taille. Les nombres de seeders inconnus passent après les nombres connus. Cette préférence est distincte du minimum obligatoire `min_seeders`.

Les champs disponibles sont `quality`, `codec`, `audio`, `subtitles`, `format`, `bitrate`, `platform` et `license`. Seules des données structurées vérifiées comptent. Le titre, la description, le NFO ou une langue générale ne prouvent pas la langue audio ou des sous-titres. Le réglage **Faire confiance aux noms des releases** (`trust_names` dans les préférences ReleaseScore, désactivé par défaut) change cela pour `quality`, `codec`, `audio` et `subtitles`. S'il est activé et que la source ne donne pas de valeur, la résolution, la source, le codec et la langue du nom de la release comptent, et l'aperçu indique qu'ils viennent du nom. Une valeur structurée l'emporte toujours sur le nom. Le nom ne donne jamais l'identité de l'œuvre. Une information obligatoire inconnue bloque la règle. Une préférence inconnue est classée après les valeurs préférées connues. Les critères propres à la musique, aux livres et à la 3D restent bloqués si la source ne fournit pas la donnée vérifiée.

Par exemple, pour accepter 1080p et 720p, préférer 1080p et HEVC, accepter H264, exclure CAM et AV1, et exiger l'audio français vérifié :

```json
{
  "min_size": 0,
  "max_size": 8000000000,
  "min_seeders": 3,
  "required": {"quality": ["1080p", "720p"], "codec": ["HEVC", "H264"], "audio": ["fr"]},
  "excluded": {"quality": ["CAM"], "codec": ["AV1"]},
  "preferred": {"quality": ["1080p", "720p"], "codec": ["HEVC", "H264"]},
  "priorities": ["quality", "codec", "audio", "subtitles", "size"],
  "prefer_small": true
}
```

L'aperçu expose les exclusions, informations inconnues, rangs déterministes et identifiants d'œuvre. Une attente de zéro minute choisit la première version observée admissible. Un délai plus long rassemble les alternatives avant le choix. L'infohash identifie exactement un torrent ; le regroupement par œuvre exige un identifiant fiable du film, de l'épisode ou un identifiant vérifié dans un espace de noms approprié. Les noms semblables ne sont jamais fusionnés. Une identité inconnue bloque la règle ; vous pouvez toujours examiner et mettre le torrent en file manuellement.

La comparaison reconnaît les infohashes dans les clients configurés et activés, et conserve les identifiants d'œuvre indépendamment de la visibilité dans les flux. Une recherche bornée de métadonnées peut identifier les versions déjà présentes dans les clients. Une identité encore inconnue dans un client ou la file bloque la sélection automatique jusqu'à une comparaison complète. Le titre ne comble jamais cette lacune. L'examen et la mise en file manuels restent disponibles.

**Remplacer par un meilleur choix uniquement en attente** peut remplacer une entrée encore en attente créée par la même règle. La prise en charge avant envoi est atomique. Aucun téléchargement démarré, envoyé, en échec ou incertain n'est remplacé silencieusement. Les règles n'effectuent aucune mise à niveau des téléchargements existants.

Les critères préférés absents de `priorities` sont ajoutés à la fin, dans leur ordre déclaré : une préférence de format ou de plateforme reste donc effective. Il en va de même pour `size` lorsque `prefer_small` est activé.

## Suivre un titre, un artiste ou un auteur

Avec le compte propriétaire, ouvrez **RSS → Suivis**. Les onglets filtrent les suivis par type. Dans la barre latérale, **À valider** affiche les releases en attente de votre accord. Pour suivre un film ou une série, ouvrez sa fiche dans **Médias**. Pour les autres types, cliquez sur **Suivre…**.

| Onglet | Créer le suivi |
| --- | --- |
| Musique | Choisissez **Artiste** ou **Album**, cherchez son nom sur MusicBrainz et sélectionnez un résultat. Pour un artiste, choisissez les types d'albums à suivre et cochez **Les albums déjà sortis** pour les inclure. |
| Livres | Choisissez **Livre** ou **Auteur** et cherchez son nom dans le catalogue Open Library installé localement. Sélectionnez un résultat et classez les formats souhaités. Pour saisir l'ISBN d'un livre, ouvrez **Avancé**. |
| Comics | Saisissez l'identifiant ou l'adresse du volume ComicVine. Vous pouvez inclure les numéros déjà parus. |
| XXX | Après avoir activé le contenu adulte, saisissez un identifiant StashDB ou TPDB. Vous pouvez préciser le titre et le studio si le service est indisponible. |

Dans le menu **⋯ → Modifier…** d'une ligne, vous pouvez changer la bibliothèque, le téléchargement automatique ou le délai avant de choisir une release. Les boutons **Valider** et **Ignorer** apparaissent sur les releases à examiner. Si vous ignorez une release, le suivi continue. Pour un comic ou un titre adulte, une correspondance sur le seul titre demande toujours votre validation.

*À partir de la version qui suit la bêta 52*, un artiste suivi indique combien d’albums manquent à votre bibliothèque. Cliquez sur **3 albums manquants** dans la ligne pour les voir, chacun avec la release trouvée ou **Pas encore sur les Indexers**. **Suivre** fait chercher cet album par le suivi ; **Suivre les 3** prend tous ceux qui restent. La release trouvée attend ensuite votre validation, ou se télécharge dans vos limites journalières si **Télécharger automatiquement** est actif. Les types d’albums se changent dans **⋯ → Modifier…**. La liste vient de MusicBrainz une fois par semaine et demande que **Paramètres → Connexions → Musique** soit activé. Un suivi créé pour les nouveaux albums seulement ne prend plus un ancien album qui arrive plus tard sur un tracker.

Avec un client SABnzbd ou NZBGet activé, les suivis consultent aussi les indexeurs Newznab configurés. Pour la musique et les livres, l’indexeur doit fournir l’identifiant du groupe de parutions MusicBrainz ou un ISBN. Les suivis de comics et de titres adultes appliquent leurs critères ComicVine, StashDB et TPDB. Une correspondance sur le seul titre demande toujours une validation. Le suivi envoie le NZB au premier client Usenet activé et y suit le téléchargement.

Si le client cesse de répondre pendant l’envoi, le suivi conserve la réservation du quota et suspend tous les NZB et torrents pour le même film, épisode, album ou autre cible du suivi. Les autres cibles peuvent toujours être téléchargées. Vérifiez la file et l’historique du client avant de la renvoyer depuis la Recherche.

Après la mise à niveau d’un film ou d’une série, le torrent précédent reste en partage jusqu’à la vérification du nouveau fichier dans la bibliothèque du suivi et au respect de la règle de fin de partage. Pour un pack de saison, chaque épisode encore fourni par l’ancien torrent compte.

### Lorsqu’un téléchargement suivi se bloque

Pour un film ou une série, **Essayer une autre release** permet au suivi de reprendre la recherche après un échec confirmé. Dans l’en-tête web des **Suivis**, **Sans progrès depuis** règle le seuil commun de blocage en heures, entre 1 et 720. La valeur initiale est de 72 heures. La ligne du suivi indique la cause de l’échec. Une release qui contient un exécutable dangereux à côté du média peut être bloquée pour tous les suivis. Son retrait du client conserve les données. Un envoi dont le résultat est incertain attend votre validation.

## Utiliser les annonces IRC avec un suivi

Dans **Paramètres → Connexions → Indexeurs**, modifiez l’indexeur et ouvrez **Annonces IRC (optionnel)**. Renseignez le serveur, le pseudo et le canal d’annonces. Si le tracker exige une invitation, ajoutez la commande ou la clé, puis vérifiez que le canal a été rejoint.

Quand une annonce correspond à un suivi ou à une règle RSS, TorrentLinker demande la release à cet indexeur. Les seuils, les préférences de format et les limites d’envoi continuent de s’appliquer. Si la release n’est pas encore indexée, laissez les annonces activées pour que TorrentLinker réessaie.

## Assistant et MCP

`list_feeds`, `preview_feed`, `refresh_feed`, `feed_inbox` et `compare_feed_clients` permettent l'inspection. `select_feed_items` conserve une sélection exacte et durable ; `get_feed_selections` retrouve son identifiant après une perte de contexte. `process_feed_action` enregistre, modifie, suspend ou supprime les abonnements, marque les lignes, évalue les règles et met une sélection en file selon les permissions existantes. Utilisez des identifiants de requête stables pour les modifications. Les filtres natifs de Recherche ne sont pas des paramètres RSS. L'actualisation et l'envoi automatiques ne font aucun appel à un modèle de langage.
