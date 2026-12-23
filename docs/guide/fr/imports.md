# Importer une bibliothèque existante

Avec le compte propriétaire, ouvrez **Paramètres → Connexions → Imports** et choisissez l’application à reprendre. Indiquez son adresse telle que TorrentLinker la voit. Sous Docker, si les deux conteneurs partagent un réseau, vous pouvez utiliser le nom et le port du service. Par exemple, un service Radarr nommé `radarr` répond généralement sur `http://radarr:7878`.

## Sonarr, Radarr, Lidarr et Whisparr

1. Saisissez l’adresse et la clé API de l’application. Cliquez sur **Tester**, puis sur **Enregistrer la connexion**. Whisparr apparaît quand le contenu adulte est activé.
2. Cliquez sur **Simuler l’importation**. Dépliez un dossier racine pour voir le chemin local et les éléments qui ont permis de les faire correspondre. Les totaux détaillent les enregistrements prêts à importer, ignorés ou en conflit. **Télécharger le rapport complet** enregistre la simulation au format JSON.
3. Vérifiez les profils de qualité. Pour Radarr et Sonarr, la feuille indique les qualités, seuils et formats personnalisés que TorrentLinker peut reprendre. Pour Lidarr, elle indique le format audio exigé ou préféré et les types d’albums de ses profils de métadonnées.
4. Choisissez le moment de la reprise. **Attendre l’arrêt de Radarr** est présélectionné pour Radarr. Les autres applications proposent le même choix à leur nom. Vous pouvez importer maintenant et arrêter l’ancienne application plus tard. Ses suivis restent en attente jusque-là. Pour une reprise immédiate, choisissez **Désactiver les clients de Radarr maintenant** et vérifiez la liste des clients avant de confirmer.
5. Cliquez sur **Importer**. Vous pouvez fermer la feuille et la rouvrir avec **Voir l’import**. Sous **Téléchargements en cours adoptés**, la pastille **Suivi** indique qu’un suivi est associé au téléchargement. **Auto** indique que TorrentLinker le rangera automatiquement après la reprise. « Téléchargement Usenet introuvable » signifie que le téléchargement n’a pas été retrouvé chez un client connecté.

Après la reprise, **Annuler l’import** affiche les enregistrements et les réglages que TorrentLinker peut annuler. Il garde les enregistrements que vous avez modifiés depuis et les liste à la fin. Les téléchargements en cours se poursuivent et les fichiers déjà déplacés restent à leur emplacement.

![Simulation Radarr avec le détail des enregistrements et les options de reprise](../images/radarr-import-preview-fr.png)

Dans cet exemple, le dossier racine est encore indiqué « Non vérifié ». Dépliez-le pour contrôler la correspondance avant de confirmer.

### Retirer Sonarr ou Radarr

Sauvegardez la configuration et la base de données de l’ancienne application. Laissez le client de téléchargement en marche. Si vous avez choisi d’attendre l’arrêt de la source, désactivez son redémarrage automatique, arrêtez son service puis rouvrez l’import dans TorrentLinker. Vérifiez la prise de relais et la bibliothèque d’un suivi importé. Dans le client, ouvrez un téléchargement repris et vérifiez que son chemin mène toujours aux mêmes fichiers.

Une fois le téléchargement arrivé dans la bonne bibliothèque, vous pouvez désinstaller l’ancienne application ou retirer son conteneur. Conservez la sauvegarde, les dossiers de téléchargement et les bibliothèques. Dans un projet Compose partagé, retirez uniquement le service Sonarr ou Radarr. Pour revenir à votre ancienne configuration, examinez les opérations proposées par l’annulation de l’import et vérifiez quels clients doivent être réactivés avant de relancer les tâches de l’ancienne application.

## Readarr, Mylar3 et Kapowarr

![Les connexions et les dossiers de Readarr](../images/import-readarr.png)

Choisissez **Readarr** pour les livres ou **Mylar3 / Kapowarr** pour les comics. Quand l’application est connectée, TorrentLinker y lit l’inventaire et les dossiers racines. Si elle est arrêtée, saisissez vos dossiers de bibliothèque, un par ligne, ou indiquez son dossier ou fichier de configuration. Le chemin doit être accessible à TorrentLinker. Pour Readarr, il lit la base de données. Pour Mylar3, il lit `config.ini`, et pour Kapowarr, `kapowarr.db`.

Cliquez sur **Importer**. Le résultat indique les dossiers enregistrés, déjà connus ou introuvables, ainsi que le nombre de livres ou de comics trouvés. Si l’application répond, vous voyez aussi les suivis créés et les motifs des éléments ignorés. Ces imports de dossiers se terminent sans étape d’annulation.

## Seerr et Ombi

Sur un serveur web où les comptes membres sont activés, choisissez **Seerr / Ombi → Importer depuis Seerr / Ombi**. Sélectionnez le type de source, saisissez son adresse et sa clé API, puis cliquez sur **Lire**. TorrentLinker utilise la clé pour cet import. Il ne lit aucun mot de passe ni jeton du serveur multimédia.

Cochez les personnes à inviter, vérifiez les plafonds hebdomadaires et choisissez la durée de validité des liens. Laissez **Importer les demandes en attente** coché pour reprendre aussi ces demandes. Les quotas de Seerr deviennent des plafonds hebdomadaires. Ombi fournit les demandes de films, sans quota. Après l’import, copiez le lien à usage unique de chaque membre pour le lui transmettre. Le résultat indique le sort de chaque demande en attente. Un nouvel import reprend les nouveaux enregistrements.

## Connexions utilisées après la migration

- **Usenet** permet de connecter SABnzbd avec sa clé API ou NZBGet avec son identifiant et son mot de passe. Testez la connexion, choisissez la catégorie d’envoi et renseignez la correspondance des chemins si le client et TorrentLinker voient le dossier des téléchargements terminés sous des noms différents.
- **Sous-titres**, sur le serveur web, permet de choisir les langues, l’ordre des fournisseurs et la recherche automatique pour les nouveaux téléchargements. OpenSubtitles et Subdl demandent une clé API. Podnapisi fonctionne sans clé et Gestdown couvre les séries. Le compte OpenSubtitles facultatif se règle sous **Avancé**.
- **Serveurs multimédia**, sur le serveur web, permet aux règles de nettoyage de lire l’état de lecture dans Jellyfin ou Plex. Indiquez la clé API Jellyfin ou le jeton Plex, puis associez les dossiers vus par le serveur à ceux de TorrentLinker. **Tester** affiche les utilisateurs accessibles avec ces identifiants.
- **Métadonnées** reçoit la clé ComicVine pour les séries de comics. Quand le contenu adulte est activé, vous y trouverez également les clés StashDB et TPDB.
- **Musique**, sur le serveur web, complète vos albums avec MusicBrainz et, si vous ajoutez un jeton, Discogs. Voir [Compléter vos albums](media.md#compléter-vos-albums).
- **Indexeurs → Modifier → Annonces IRC (optionnel)** permet d’écouter le canal d’annonces d’un tracker. Renseignez le serveur, le pseudo, le canal et, si nécessaire, la commande d’invitation ou la clé. L’état indique si TorrentLinker a rejoint le canal. Une annonce déclenche la vérification de la release par les suivis et les règles RSS concernés, avec leurs limites habituelles. Si l’indexeur ne liste pas encore la release, TorrentLinker réessaie jusqu’à trois fois tant que les annonces IRC restent activées.
