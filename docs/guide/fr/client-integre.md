# Le client torrent intégré

*À partir de la bêta 54*, TorrentLinker peut télécharger et partager lui-même, sans qBittorrent ni autre programme. Vous pouvez l’utiliser seul ou à côté de vos autres clients.

Il est inclus dans l’image Docker et dans les applications Windows, Linux et macOS. Sur Mac, il demande macOS 15 ou plus récent.

## L’ajouter

1. Ouvrez **Paramètres → Connexions → Clients** et choisissez **Ajouter un client**.
2. Dans **Type de client**, prenez **TorrentLinker (intégré)**. Il n’y a ni adresse ni mot de passe à saisir.
3. Vérifiez les dossiers, puis enregistrez.

![Réglages du client intégré](../images/client-integre.png)

- **Utiliser mes dossiers de téléchargement** envoie chaque torrent dans le dossier de sa catégorie, ou dans le dossier par défaut. Décochez-le pour tout envoyer dans un seul dossier.
- **Ajouter les torrents à l’arrêt** vous laisse les démarrer vous-même.
- Les autres options sont repliées en dessous : fichiers, connexions, vitesse, file d’attente, limites de partage, confidentialité. Chaque groupe indique son réglage actuel. **Avancé** a un champ de recherche.

Les trackers voient le nom **TorrentLinker**. Certains trackers privés n’acceptent que certains clients : vérifiez leurs règles d’abord.

## Ouvrir le port

Les autres membres se connectent à vous par le **Port** du client. Fermé, vous partagez moins. Il est tiré au hasard à l’installation, et vous pouvez le changer.

- **À la maison**, ouvrez ce port sur votre box, en TCP et en UDP, vers cet ordinateur. L’option **Ouvrir le port sur la box automatiquement**, dans **Connexions**, le fait si la box l’accepte.
- **Avec Docker**, publiez aussi le port, en TCP et en UDP. Remplacez 54321 par le vôtre :

  ```yaml
  ports:
    - "54321:54321/tcp"
    - "54321:54321/udp"
  ```

**Tester le port** vérifie qu’il est libre sur cette machine. TorrentLinker n’interroge aucun service extérieur : il affiche que le port est ouvert quand un premier membre s’y est connecté.

## Avec un VPN ou un proxy

Dans **Paramètres → Connexions → Réseau et VPN**, la ligne **Torrents du client intégré** choisit la connexion que prennent les torrents. Il faut un VPN ou un proxy SOCKS ; avec une connexion d’un autre type, les torrents s’arrêtent. Si la connexion tombe, ils attendent son retour et ne passent jamais par votre adresse habituelle.

Personne ne peut alors se connecter à vous : TorrentLinker se connecte aux autres, et vous partagez moins. Voir [VPN et proxys](demarrage.md#vpn-et-proxys).

## Y passer vos torrents

Vos fichiers restent où ils sont. Catégorie, tags, ratio et temps de partage sont gardés.

1. Dans **Torrents**, cochez les torrents d’un autre client, ou **Tout**, puis choisissez **Transférer…**.
2. Choisissez la vérification. **Rapide** contrôle les noms, les tailles et quelques morceaux ; le reste est vérifié avant d’être envoyé. **Complète** relit tous les fichiers.
3. Choisissez **Passer**. Vous pouvez fermer la fenêtre : le passage continue, et reprend si TorrentLinker redémarre.

![Passer des torrents au client intégré](../images/passer-torrents.png)

Les torrents passent un par un. L’ancien client n’oublie un torrent qu’une fois TorrentLinker prêt à le partager, et jamais avec ses fichiers. Si une étape échoue, le torrent reste dans l’ancien client et y reprend.

Certains restent où ils sont, et la fenêtre dit pourquoi : téléchargement incomplet, fichiers que TorrentLinker ne trouve pas, ou `.torrent` manquant. Seul qBittorrent donne ses fichiers `.torrent` ; depuis un autre client, seuls passent les torrents dont TorrentLinker a gardé le `.torrent`.

Commencez par quelques torrents et vérifiez que votre tracker les voit en partage avant de passer les autres.

Pour envoyer les nouveaux téléchargements au client intégré, choisissez **Définir par défaut** dans **Paramètres → Connexions → Clients**. Médias garde sa bibliothèque et votre progression. Un abonnement RSS réglé sur un autre client continue de l’utiliser.

## Fermer la fenêtre sans arrêter le partage

Cette partie concerne l’application de bureau. Quand des torrents sont actifs, fermer la fenêtre demande quoi faire : **Continuer à partager** ou **Quitter**. Ouvrir TorrentLinker à nouveau ramène la fenêtre.

Là où le système l’affiche, une icône près de l’horloge donne les vitesses et permet de tout suspendre, de passer en vitesse réduite ou de quitter. GNOME ne l’affiche pas sans extension.

Les réglages du client proposent aussi **Quand je ferme la fenêtre** et **Démarrer avec l’ordinateur**, qui reprend le partage sans ouvrir la fenêtre.

## Bon à savoir

- **Fichiers introuvables.** Si un disque n’est pas branché, ses torrents restent à l’arrêt et rien n’est téléchargé à nouveau. Rebranchez-le, puis reprenez-les.
- **Fichier abîmé.** Un morceau qui ne correspond plus n’est jamais envoyé. Le torrent s’arrête et TorrentLinker vous prévient ; le reprendre télécharge ce morceau.
- **Trackers privés.** Leurs torrents n’utilisent ni DHT, ni PeX, ni la recherche sur le réseau local.
- **Limites de partage.** Il n’y en a aucune par défaut. Si vous en réglez une, restez au-dessus de la durée demandée par vos trackers.
- **Supprimer le client** n’est possible qu’une fois sa liste vide : plus rien ne partagerait ses torrents.
- **Arrêt.** Laissez-lui le temps d’enregistrer sa liste. Avec Docker, gardez `stop_grace_period: 1m`, déjà présent dans le fichier Compose fourni.
- **Retour à une version plus ancienne.** Une version antérieure à la bêta 54 ne peut pas lire les réglages qui contiennent ce client. Sauvegardez-les avant de mettre à jour ; voir [Données et dépannage](donnees.md).
