# Session c411

[Documentation](../../README.md) · [English](../en/companion.md)

Sur c411, certaines choses demandent un membre connecté, pas seulement la clé API : commentaires,
votes, messages, demandes, notifications, résultats XXX et une partie de vos statistiques.
TorrentLinker se connecte lui-même.

## Se connecter à c411

*À partir de la bêta 54 : interface web sous Linux, où l'image Docker contient tout le nécessaire, et
application de bureau.*
TorrentLinker garde lui-même la session c411.

1. Ouvrez **Paramètres → Connexions → c411** et cliquez sur **Se connecter à c411** dans la carte
   **Compte c411**.
2. La page de c411 s'ouvre dans une fenêtre de TorrentLinker. Connectez-vous comme d'habitude :
   pseudo, mot de passe, case anti-robot, puis votre code 2FA si vous en avez un. Cela marche aussi
   depuis un téléphone.
3. Patientez jusqu'à 40 secondes après la dernière étape : la fenêtre se ferme seule dès que c411
   accepte la session, et la carte indique jusqu'à quand elle dure.

c411 termine chaque session au bout de 7 jours, même si elle sert. **Me prévenir la veille de la
fin** vous le rappelle ; **Renouveler** permet de se reconnecter avant.

**Enregistrer vos identifiants, comme dans tout navigateur.** Une fois connecté, le navigateur de la
fenêtre propose d'enregistrer votre mot de passe. Choisissez **Enregistrer** et la fenêtre se ferme ; la
prochaine fois, le formulaire de c411 est déjà rempli, et il ne reste que la case anti-robot, le code 2FA
et le bouton. **Terminer** finit sans enregistrer. La carte montre l'identifiant enregistré, et
**Oublier** le supprime.

La fenêtre est un Chromium ordinaire qui tourne sur votre serveur. C'est vous qui l'utilisez :
TorrentLinker transmet votre souris et votre clavier et ne lit rien dans la page. Il garde la session, et
vos identifiants si vous laissez le navigateur les enregistrer, chiffrés avec ses autres secrets ; votre
code 2FA n'est jamais enregistré. Le profil du navigateur est supprimé à la fermeture. Le compte c411 doit être celui de la clé API. Les passkeys n'y fonctionnent pas :
utilisez votre mot de passe.

Dans un conteneur, Chromium ne peut pas utiliser son propre bac à sable. TorrentLinker le lance alors
derrière un mur tenu par le noyau Linux (Landlock) : il ne peut lire ni les fichiers, ni les clés, ni
la mémoire de TorrentLinker, et n'ouvre de connexions TCP que
vers des sites HTTPS, ou vers votre proxy. Chromium affiche un
avis `--no-sandbox` que vous pouvez fermer. Si le noyau est trop ancien pour ce mur (avant
Linux 6.12), la fenêtre ne s'ouvre pas : gardez l'extension.

**Dans l'application de bureau**, c411 s'ouvre dans une fenêtre à côté de TorrentLinker : votre Chrome ou
Chromium sous Linux, avec un profil vide à part, ou une fenêtre de TorrentLinker sous Windows et Mac ou si
aucun des deux n'est installé. Cette dernière ne peut pas enregistrer votre mot de passe. Si c411 la
refuse, gardez l'extension.

**Télécharger les .torrent avec ma session c411**, sur la même carte, est décrit
[plus bas](#activer-les-téléchargements-par-session).

## Quitter l'extension

*À partir de la bêta 54.* Tant que vous n'êtes pas connecté, l'extension continue de
fonctionner et l'onglet **Compagnon** reste. Une fois connecté, l'extension se met en attente, l'onglet
disparaît et la carte **Compte c411** propose **Retirer l'extension** :

1. **Dissocier** dans TorrentLinker. Votre session c411 reste ouverte.
2. Dans votre navigateur, faites un clic droit sur l'icône de l'extension et supprimez-la. Une
   extension à jour a aussi un bouton **Supprimer l'extension** sur sa propre page.

Si vous vous déconnectez alors que l'extension est encore associée, elle reprend le relais.

## L'extension navigateur

L'extension TorrentLinker relie un onglet c411 connecté à TorrentLinker. Elle ne sert que là où
la fenêtre de connexion ne peut pas s'ouvrir. Elle prend en charge Chrome, Brave et
Edge, pas Firefox. Gérez-la dans **Paramètres → Connexions → Compagnon**.

## Ses capacités

| Fonction | Fonctionnement |
| --- | --- |
| Lire les résultats XXX | Avec **Afficher le contenu XXX** activé, Recherche lit la catégorie XXX par votre session c411. Mettez l’extension à jour pour cela. La première lecture peut prendre environ 30 secondes. |
| Synchroniser les statistiques du compte | Actualise l'identité, le solde Zen, la Classe, le niveau, les transferts, la durée totale de seed, les uploads validés et le nombre de seeds actifs toutes les deux minutes. |
| Compléter l'historique Zen | Toutes les six heures, lit environ trois mois de votre historique Zen c411 (la date et le montant de chaque opération, jamais leur motif) pour que la courbe Zen du Profil couvre les jours antérieurs aux relevés de TorrentLinker. Les jours relevés par l'API ne sont jamais remplacés. |
| Lire les demandes c411, et proposer une release | Lit les [demandes c411](upload.md#répondre-à-une-demande-c411) ouvertes avec votre session, en lecture seule, pour **Upload → Demandes c411**. Elle n’envoie une proposition à une demande que si vous la confirmez dans TorrentLinker, pour un torrent que vous avez publié sur c411. |
| Lire les retraits et remplacements c411 | Lit uniquement vos notifications sur les [torrents retirés ou remplacés](torrents.md#torrents-retirés-ou-remplacés-sur-c411), les plus récentes d’abord, jusqu’à la dernière déjà transmise à TorrentLinker. Elle ne marque jamais une notification comme lue. |
| Récupérer les fichiers `.torrent` avec la session navigateur | Facultatif et désactivé par défaut. Utilise le compte c411 connecté lorsque TorrentLinker demande les métadonnées d'un torrent, notamment pour vérifier des candidats de la Bibliothèque ou envoyer une file ou un Plan. |

L'extension complète le profil API ; elle ne remplace ni ses valeurs ni vos
réglages de Plan. La clé API c411 reste à configurer dans TorrentLinker pour la
recherche et les accès API. Elle doit disposer du droit `profile:read` pour que
TorrentLinker identifie le compte à connecter.

Le navigateur récupère les métadonnées `.torrent`, pas les médias eux-mêmes.
TorrentLinker confie toujours le téléchargement ou la vérification des fichiers
au client torrent configuré. L'extension ne gère pas directement les clients
torrent et ne publie pas d'uploads. Sa seule écriture sur une demande c411 est la proposition que vous confirmez.

## Installer et connecter

1. Ouvrez **Paramètres → Connexions → Compagnon**. Si la carte affiche un **Dossier
   géré**, utilisez ce dossier à l'étape 2 : TorrentLinker le tient à jour et
   l'extension se met à jour seule (voir [Mises à jour automatiques](#mises-à-jour-automatiques)).
   Sinon, enregistrez ou téléchargez le ZIP de l'extension, puis extrayez-le dans un
   dossier que vous conserverez. Pour une installation locale
   sur le bureau, le fichier `TorrentLinker-companion.zip` des téléchargements de
   la version convient également.
2. Ouvrez `chrome://extensions`, `brave://extensions` ou `edge://extensions` dans le
   navigateur choisi. Activez le **Mode développeur**, puis **Charger l'extension
   non empaquetée**. Sélectionnez le dossier extrait `torrentlinker-companion`
   qui contient `manifest.json`.
3. Connectez-vous à c411 dans ce navigateur avec le même compte que celui de la
   clé API configurée dans TorrentLinker. Gardez un onglet c411 ouvert.
4. Revenez dans les paramètres de l'extension et cliquez sur **Connecter
   l'extension**. TorrentLinker ouvre une page de connexion et transmet les
   informations à l'extension installée. Aucun code n'est à copier. Sur le bureau,
   la page s'ouvre dans le navigateur par défaut : installez l'extension et
   connectez-vous à c411 dans ce profil de navigateur.
5. Vérifiez l'état de connexion dans les paramètres et les statistiques dans
   **Zen → Profil**. Un clic sur l'icône de l'extension ouvre sa page d'état. Cette
   page peut être fermée ; l'onglet c411 connecté doit rester ouvert.

Si **Connecter l'extension** est désactivé, vérifiez la clé API et actualisez le
profil API dans **Zen → Profil**. Le compte API doit être identifié avant la
connexion. Si vous avez installé l'extension après l'ouverture de la page de
connexion, revenez dans TorrentLinker et cliquez à nouveau sur **Connecter
l'extension**.

### Interface web distante et Docker

Utilisez HTTPS et téléchargez l'extension depuis **Réglages → Extension sur ce
serveur**. Ce ZIP est configuré pour son adresse et son chemin de proxy inverse.
Le ZIP fourni avec une version convient au bureau local et à une WebUI sur
localhost ; il n'est pas configuré pour votre serveur distant. Installez le ZIP
du serveur dans le navigateur de votre ordinateur, pas dans le conteneur Docker.
Le navigateur doit pouvoir joindre c411 et l'interface web.

En HTTP simple, le navigateur empêche une page distante de parler à l'extension :
une adresse comme `http://100.x.y.z:8787` ne peut pas se connecter. Avec
Tailscale, lancez `tailscale serve --bg 8787` sur le serveur, ouvrez l'adresse
`https://….ts.net` affichée, puis retéléchargez l'extension depuis cette adresse.

Si un reverse proxy authentifie les utilisateurs de l'interface web, l'extension
n'envoie aucun cookie et ne peut pas passer cette connexion. Faites contourner
ses cinq chemins, comme décrit dans
[Connexion par un reverse proxy](web-docker.md#connexion-par-un-reverse-proxy).

## Activer les téléchargements par session

Une fois connecté, cochez **Télécharger les .torrent avec ma session c411** dans
**Paramètres → Connexions → c411** (avec l'extension : **Connexions → Compagnon**). L'option est
désactivée par défaut et conservée après un redémarrage.

Pour les `.torrent` absents du cache, TorrentLinker les
récupère alors avec la session c411 au lieu de la clé API. Les envois de la
file et du Plan peuvent demander jusqu'à 100 fichiers à l'avance, avec quatre
requêtes simultanées par défaut. TorrentLinker n'ajoute pas de quota
propre, mais les autorisations et limites de c411 s'appliquent toujours. Cela ne
garantit ni des téléchargements illimités ni un débit précis.

- Un refus de session, notamment HTTP 401 ou 403, arrête l'envoi. Vérifiez le
  compte puis reconnectez-vous. TorrentLinker ne bascule pas sur
  la clé API.
- HTTP 429 fait respecter l'attente demandée par c411. Les paramètres affichent
  le délai restant ; se reconnecter ne l'annule pas.
- Un torrent introuvable ou un délai dépassé sur un fichier est signalé pour cet
  élément. Un onglet fermé, déconnecté ou bloqué peut empêcher le lot de se terminer.

Décochez l'option pour utiliser la clé API lors des prochaines demandes de
`.torrent` absents du cache. Se déconnecter de c411, ou
déconnecter l'extension quand elle fait ce travail, les arrête aussi.

## Données échangées et conservées

La synchronisation du profil transmet uniquement les statistiques du compte,
sans titres de torrents, hashes ni listes de fichiers. Les téléchargements par
session échangent les hashes demandés et renvoient les fichiers `.torrent` à
TorrentLinker. Ces fichiers contiennent les métadonnées, dont les noms de fichiers
et les adresses des trackers. TorrentLinker vérifie le compte, la taille des
métadonnées et le hash attendu avant d'accepter un fichier.

L'extension n'exporte ni les cookies de connexion ni la clé API c411. Elle conserve
son jeton de connexion localement ; TorrentLinker conserve une empreinte du jeton
et le cache du profil. Les demandes par session gardent temporairement les
métadonnées en mémoire, mais les `.torrent` acceptés peuvent aussi être enregistrés
dans le cache habituel de TorrentLinker et transmis au client torrent. Leur
conservation n'est donc pas limitée à la mémoire.

## Suspendre, déconnecter et mettre à jour

- **Pause automatic sync** dans l'extension suspend les mises à jour du profil et
  la relève des demandes de téléchargement par session. Reprenez la
  synchronisation avant de réutiliser les téléchargements par session.
- **Déconnecter et effacer** dans TorrentLinker révoque la connexion, efface les
  statistiques de l'extension et désactive les téléchargements par session. Cela
  ne supprime pas les métadonnées de torrents en cache et n'arrête pas les torrents
  déjà actifs dans le client.
- Changer l'adresse de l'Indexeur ou la clé API efface la connexion et le cache du
  compte. Reconnectez l'extension pour le nouveau compte.
- Sans dossier géré, mettez à jour en téléchargeant un nouveau ZIP depuis la même
  installation de TorrentLinker, en remplaçant les fichiers du dossier extrait, puis
  en cliquant sur **Actualiser** dans la page Extensions du navigateur. Reconnectez
  l'extension si nécessaire. Une WebUI distante demande à nouveau son propre ZIP,
  pas le ZIP générique de la version.

### Mises à jour automatiques

TorrentLinker peut conserver l'extension dans un **dossier géré**. Chargez
l'extension non empaquetée depuis ce dossier une seule fois ; ensuite, chaque fois
que TorrentLinker apporte un compagnon plus récent, il réécrit le dossier et
l'extension se recharge d'elle-même à sa prochaine synchronisation (sous deux
minutes), une fois par version. Les appairages survivent au rechargement. Une
extension chargée depuis un autre dossier n'est jamais rechargée.

- **Bureau** : le dossier se trouve dans le dossier de données de l'application ;
  la carte Compagnon affiche son chemin.
- **Docker ou serveur web** : montez un dossier de l'hôte dans le conteneur et
  indiquez-le avec `TL_COMPANION_DIR`. Le serveur doit aussi connaître son adresse
  HTTPS publique, donnée par `TL_PUBLIC_URL` (sinon il attend que vous ouvriez les
  Paramètres en HTTPS). `TL_COMPANION_HOST_DIR` ne change que le chemin affiché par
  la carte, pour qu'elle nomme le dossier de l'hôte à charger dans le navigateur
  plutôt que le chemin du conteneur :

  ```yaml
  services:
    torrentlinker:
      environment:
        TL_COMPANION_DIR: /companion
        TL_PUBLIC_URL: https://torrentlinker.example.org
        TL_COMPANION_HOST_DIR: /home/moi/torrentlinker-companion
      volumes:
        - /home/moi/torrentlinker-companion:/companion
  ```

  Le navigateur qui charge le dossier doit tourner sur la machine qui possède ce
  dossier, en général l'hôte Docker. Le dossier doit être accessible en écriture
  à l'utilisateur du conteneur (UID 1000 par défaut).

La ligne « Compagnon dans le navigateur : version … · dernier contact … » de la
carte Compagnon indique la dernière version qui a contacté TorrentLinker ;
**Actualiser** la met à jour.

La connexion survit normalement aux redémarrages de l'application et du navigateur.
Si le navigateur est fermé, si c411 est déconnecté ou si le compte diffère, les
anciennes statistiques restent visibles avec leur date de synchronisation. Après
cinq minutes, elles sont signalées comme en attente d'une mise à jour navigateur.
La synchronisation du profil reprend lorsque l'onglet du bon compte est disponible
et que l'extension n'est pas en pause. Une session de téléchargement refusée peut
encore demander une reconnexion avant un nouvel envoi. *À partir de la version qui suit la bêta 52*, TorrentLinker retente la session cinq minutes après un refus : se reconnecter dans l'onglet c411 suffit.
