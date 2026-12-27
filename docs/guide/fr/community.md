# Communauté

Ouvrez **Zen → Communauté**, sur ordinateur ou dans la WebUI. Connectez-vous
d'abord à c411 dans Paramètres → Connexions → c411 ; l'application de bureau utilise plutôt
l'[extension navigateur](companion.md), avec un onglet c411 connecté gardé ouvert. L'application ou le serveur doit rester actif. Les uploads
ne font pas partie de cette fonction.

Les torrents en seed et les canaux général/de classe se chargent automatiquement
à l'ouverture de Communauté. La recherche parcourt les pages en arrière-plan.
Recherchez un titre dans **Torrents**, puis sélectionnez-le pour consulter vos
actions locales, écrire un commentaire ou préparer un vote. **Actualiser la
bibliothèque** relance la recherche ; sinon le cache est renouvelé après six
heures. Aucun disque ni liste de fichiers de torrent n'est parcouru. Le site vérifie l'éligibilité avant chaque envoi.

Choisissez un commentaire, votre vote de confiance ou un message de chat.
Rédigez le texte, choisissez le canal si nécessaire et réglez **Envoyer après**
à votre heure locale. **Brouillon** ne publie rien. **Programmer** ajoute l’action à la file.
L’icône des réglages permet d’activer les envois.
Vous pouvez modifier les modèles de commentaire/chat, la limite de chaque action
et l'intervalle minimum. Par défaut, chaque action est limitée à cinq par jour,
avec 60 secondes entre commentaires/votes et 600 secondes entre messages de chat.
Les envois sont initialement désactivés. Une limite de zéro désactive l'action.

Le sélecteur français propose 200 citations, blagues et petits poèmes modifiables.
Choisir une suggestion remplit l'éditeur et son aperçu. L'auteur reste dans le texte
des citations. Les canaux général et de classe partagent le même quota de chat.
Un message de chat doit contenir au moins cinq mots ; les répétitions sont refusées.
Vous choisissez vous-même votre vote. Aucun avis positif n'est créé automatiquement.

*À partir de la version qui suit la bêta 52.* **Envoyer maintenant** envoie un élément programmé dès que c411 est prêt,
sans attendre son créneau ; le quota du jour et l'intervalle de c411 restent appliqués.
En mode manuel, vous pouvez suspendre la file entière. Dans les deux modes, vous pouvez suspendre un élément, le passer en premier,
l'annuler ou le modifier. **Modifier** le suspend immédiatement. Une fois
réenregistré, il redevient brouillon et doit être remis en file. Les éléments
déjà en cours d'envoi ou publiés ne sont pas modifiables ici. Une suspension
ne peut pas rappeler une requête déjà envoyée au site.

![La file Communauté avec un élément programmé ouvert et Envoyer maintenant](../images/community-waitlist.png)

La file affiche délais, compteurs du site, usage local et résultats. L'heure
indiquée est la première heure possible : TorrentLinker vérifie environ toutes
les 30 secondes. Le site peut imposer un délai supplémentaire ou refuser le
message. Chaque action est plafonnée à cinq par jour, avec une limite utilisateur
plus basse possible. Les quotas du site et de l'application sont remis à zéro à minuit,
heure de Paris, y compris lors des changements d'heure. L'intervalle entre
deux publications reste applicable à cheval sur minuit. Les actions
faites ailleurs sur le site consomment également le quota disponible.

La file, les modèles et les reçus survivent aux redémarrages. Le journal suit
l'identifiant du compte c411 : changer de clé API ne remet pas les garde-fous
contre les doublons à zéro. Sans navigateur connecté, les éléments attendent.
Une limitation du site conserve le délai de reprise demandé.

Si une requête a pu réussir sans réponse, l'élément devient **Incertain** et
n'est jamais renvoyé automatiquement. Vérifiez c411 avant toute autre action.
Un commentaire publié indique **XP en attente, 24 h**, puis **XP non confirmée**.
La publication ne prouve pas l'attribution d'XP. Cette version ne rattache pas
les lignes du journal XP aux publications et ne promet pas de gain Zen fixe.

## Calendrier et historique

Dans **File d’attente**, le **Calendrier** affiche les opérations par semaine ou par mois et
leur détail quotidien. L'origine manuelle ou automatique est indiquée. Ouvrez
une opération pour lire son texte, la suspendre, l'annuler ou modifier sa date.
Le bouton **Liste** affiche les cartes de la file. Le même calendrier est disponible
sur ordinateur et dans la WebUI. Les horaires locaux tiennent compte des créneaux réservés et des
limites. Ils restent estimés.

L'**Historique** conserve les textes et les changements d'état de chaque opération.
Recherchez un titre ou un message, filtrez par action et choisissez aujourd'hui,
7 jours, 30 jours, tout l'historique ou une plage de dates incluse. Parcourez les
mois puis cliquez sur un jour pour retrouver les opérations anciennes. Chaque
entrée détaille ses modifications, tentatives et reçu. **Exporter** enregistre
les opérations filtrées au format JSON.

## Mode automatique

Ouvrez **Mode automatique** au-dessus des quatre onglets de Communauté, puis
activez **Planifier automatiquement** et choisissez les commentaires, votes
préparés et/ou messages du chat. Les envois programmés sont alors actifs. Si le site refuse la session, la file attend au moins 15 minutes. TorrentLinker vérifie à nouveau le compte et les limites du site avant de réessayer.
Réglez les plafonds, intervalles, heures de publication et fuseau IANA, par exemple
`Europe/Paris`. Le planning réserve jusqu'à sept jours à l'avance.

Les commentaires utilisent votre modèle ; `{titre}` ou `{title}` insère le titre
du torrent. Les votes conservent le choix et la date enregistrés. Si les votes
automatiques sont activés, enregistrer un vote le rend disponible pour la
planification automatique. L'application ne choisit pas un avis positif à votre
place. Le chat utilise vos messages sélectionnés, un par ligne, et les canaux
choisis. Ajoutez les suggestions une par une ou collez vos propres textes. Les
deux canaux partagent un seul quota.

Désactiver une action annule ses créneaux automatiques non envoyés et conserve
les opérations manuelles. Modifier les messages ou canaux retire les anciens
créneaux du chat ; changer le modèle actualise les commentaires automatiques non
envoyés. Une annulation explicite reste respectée. Le mode et les textes choisis
sont conservés après redémarrage.

## Où se trouvent les commandes de la communauté

Dans Assistant et ReleaseScore, **Partager** et **Parcourir** sont réunis dans un menu **Communauté**. Dans Flux, **Règles communautaires** se trouve sous la liste des règles. Parcourir dit ce qu’il liste, montre les états de chargement, de liste vide et d’indisponibilité, et renvoie vers les Paramètres si l’application n’est pas liée.

## Succès de l’application sur torrentlinker.fr

Ouvrez **Paramètres → Rejoindre la communauté** pour voir les succès locaux et la date
de début du suivi. Une remise en partage compte après une vérification complète puis
une observation ultérieure du partage. **Vérifier l’historique conservé** retrouve les
preuves disponibles et reconnaît séparément les torrents actuellement complets en
partage, sans estimer votre activité passée.

Autorisez le partage des succès sur le site, puis choisissez **Partager les prochains
succès** dans l’application. **Partager aussi les succès obtenus** reste un choix séparé.
**Suspendre sur cette installation** vide sa file. Sur le site, **Consentement et
visibilité des succès** permet d’arrêter le partage du compte entier et de conserver
ou masquer les succès publiés. Seuls les identifiants des succès sont envoyés, jamais
les noms, hash de torrents ou autres preuves d’origine.

Dans **Mes installations**, activez l’appairage sur les deux installations du même
compte. Indiquez leur adresse HTTPS privée sur le réseau local ou VPN et leur port,
échangez les invitations, vérifiez l’identité et l’empreinte, puis confirmez des deux
côtés. Les invitations expirent après cinq minutes. Les registres privés fusionnent
par TLS mutuel lorsque les installations sont joignables, sans ouverture de port sur
le routeur. Retirer un appairage arrête les prochains échanges et conserve les preuves
déjà fusionnées.

**Sauvegarde et remise à zéro** conserve les preuves privées. Restaurer une sauvegarde
vérifiée exige le même compte et arrête le partage et les appairages. Les identifiants
de connexion et consentements ne sont jamais restaurés. Changer de compte sépare les
historiques. Les succès de l’application n’accordent ni crédit de contribution à la
communauté ni droit de modération.

## Voter pour plusieurs torrents à la fois

Chaque torrent de **Torrents** a une case à cocher. Dès qu’une case est cochée, une barre affiche le nombre avec **Tout sélectionner**, **Effacer**, **Approuver** et **Désapprouver…**. Une désapprobation demande une raison d’au moins cinq caractères, commune à tous. Une revue liste les titres exacts ; **Mettre en file** crée alors une action par torrent dans la file d’attente : les limites et intervalles quotidiens s’appliquent toujours et un grand lot prend plusieurs jours. Un torrent qui a déjà un vote, en file ou envoyé, ne peut pas être coché et est ignoré et compté si une autre source le sélectionne. Quand c411 refuse des votes pour `permission` (pas encore éligible), **Relancer les votes refusés (permission)** les remet en file en groupe, une fois, après une revue. Un agent ne peut le faire que par une carte d’approbation dans TorrentLinker (voir Agents et MCP).

*À partir de la version qui suit la bêta 52*, un torrent doit être partagé depuis trois jours avant de pouvoir recevoir votre vote. En attendant, sa ligne indique **Vote possible dans 2 j**. Le délai se change dans **Réglages & modèles → Jours de partage avant un vote** ; 0 le supprime. Les torrents partagés le plus récemment, une fois le délai passé, partent en premier, avant les votes plus anciens déjà en attente. La file contient 500 actions au plus : une sélection plus grande remplit les places restantes, et un panneau liste chaque torrent laissé de côté avec la raison. µTorrent et les clients qui n’indiquent pas la durée de partage ne sont pas concernés par le délai.
