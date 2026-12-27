# Développer et tester

[Documentation](../../README.md) · [English](../en/development.md)

[Développement](#développement) · [Traductions](#traductions) · [Tests avec des services réels](#tests-avec-des-services-réels)

## Développement

Exécutez les commandes suivantes depuis la racine du dépôt.

```bash
python -m venv .venv && .venv/bin/pip install -e '.[dev]'
.venv/bin/torrentlinker
.venv/bin/pytest
```

Python 3.11 ou plus récent est nécessaire. Pour lancer les contrôles locaux :

```bash
.venv/bin/ruff check src tests
.venv/bin/ruff format --check src tests
.venv/bin/mypy
QT_QPA_PLATFORM=offscreen .venv/bin/pytest -q
```

Pour une installation Linux depuis les sources, enregistrez le lanceur pour que Wayland associe la fenêtre au nom et à l’icône du dock. Exécutez ces commandes depuis le dépôt utilisé, puis quittez et relancez complètement l’application :

```bash
python3 packaging/install_linux_launcher.py
```

## Traductions

Les textes de l’interface sont en anglais dans le code ; leur traduction française se trouve dans `src/torrentlinker/i18n/`. Après modification d’un texte :

```bash
.venv/bin/pyside6-lupdate $(find src/torrentlinker -name "*.py") -ts src/torrentlinker/i18n/torrentlinker_fr.ts
.venv/bin/pyside6-linguist src/torrentlinker/i18n/torrentlinker_fr.ts
.venv/bin/pyside6-lrelease src/torrentlinker/i18n/torrentlinker_fr.ts -qm src/torrentlinker/i18n/torrentlinker_fr.qm
```

## Publier une version

Les versions publiées contiennent le Catalogue, chiffré dans l’application (ADR-0019). Chaque publication commence donc par un export à jour :

1. Actualisez le Catalogue dans l’application de bureau (**Zen → Catalogue**). Exportez-le ensuite et remplacez le fichier de la version privée. L’application peut rester ouverte ; la copie locale est supprimée après l’envoi :

   ```bash
   .venv/bin/python scripts/export_catalogue.py
   ```

2. Si la version change ce que les utilisateurs voient ou font, mettez à jour les guides de `docs/guide/en` et `docs/guide/fr`, ainsi que leurs captures d’écran. Vérifiez aussi le README et `CONTEXT.md`.
3. Comparez la version de sing-box du `Dockerfile` avec ses [versions publiées](https://github.com/SagerNet/sing-box/releases) et ses [avis de sécurité](https://github.com/SagerNet/sing-box/security/advisories). Pour la changer, mettez à jour ses deux empreintes, la version et les empreintes de `packaging/engine.py`, et `docs/third-party.md`, puis lancez `TL_SING_BOX=/chemin/vers/sing-box .venv/bin/pytest tests/test_network_tunnels.py`.
4. Indiquez la version dans `pyproject.toml` et dans `TL_IMAGE_TAG` de `docs/guide/{en,fr}/web-docker.md`, puis rédigez `docs/releases/v<version>.md`.
5. Vous pouvez essayer d’abord les applications Windows et macOS : `gh workflow run release.yml --ref main -f trial=true`. Rien n’est publié, et cela montre si une machine macOS est libre ; sinon, ajoutez `-f mac=macos-26`.
6. Quand la CI est verte, validez « Release <version> », créez le tag `v<version>` et poussez-le.

Le workflow de publication télécharge l’export avec le secret `CATALOGUE_TOKEN`, un jeton à portée fine en lecture seule sur le contenu de `TorrentLinker/torrentlinker-catalogue`. Une version taguée refuse un export de plus de deux jours : exportez de nouveau, puis relancez les tâches en échec. Sans le secret, la version ne contient aucun Catalogue.

## Tests avec des services réels

La suite multiclient démarre deux instances qBittorrent, Deluge et Transmission sur un réseau Docker interne. Elle vérifie les identifiants des profils, les correspondances de chemins, le reseed, la mise en seed des uploads, les destinations des files et des Plans, le transfert réel de fichiers via un tracker local et l'isolation des actions de l'API web. Elle utilise des données générées et supprime ses conteneurs et son réseau à la fin.

Sous Linux, téléchargez les images une première fois, puis lancez :

```bash
docker pull qbittorrentofficial/qbittorrent-nox:5.2.4-1
docker pull lscr.io/linuxserver/deluge:2.2.0
docker pull lscr.io/linuxserver/transmission:4.1.3
TL_MULTI_DOCKER=1 .venv/bin/pytest -s -q tests/test_multi_client_docker.py
```

Ces tests nécessitent l'accès à Docker. Ils n'utilisent ni vos clients configurés ni votre clé API c411. Chaque conteneur dispose d'un stockage temporaire et d'identifiants séparés. Les ports des interfaces web ne sont pas publiés. Cette suite ne couvre pas µTorrent.

Pour tester une remise en seed avec qBittorrent, utilisez une instance temporaire accessible uniquement en local, jamais votre client habituel :

```bash
python scripts/qbit_sandbox.py /tmp/qbt-sandbox
qbittorrent-nox --profile=/tmp/qbt-sandbox &
TL_QBIT_SANDBOX=http://127.0.0.1:18080 .venv/bin/pytest tests/test_qbit_integration.py
```

Pour Deluge, utilisez un conteneur Docker temporaire qui voit un dossier temporaire sous le même chemin :

```bash
data=$(mktemp -d)
docker run -d --rm --name tl-deluge -p 127.0.0.1:18112:8112 -e PUID=$(id -u) -e PGID=$(id -g) -v "$data:$data" lscr.io/linuxserver/deluge:2.2.0
python scripts/deluge_sandbox.py http://127.0.0.1:18112
TL_DELUGE_SANDBOX=http://127.0.0.1:18112 TL_DELUGE_DATA="$data" .venv/bin/pytest tests/test_deluge_integration.py
docker stop tl-deluge
```

`tests/test_deluge_docker_paths.py` teste aussi les correspondances de chemins, avec un dossier vu comme `/data` dans Deluge. Sa docstring contient les commandes.

Transmission suit le même principe avec `scripts/transmission_sandbox.py`, `tests/test_transmission_integration.py` et `tests/test_transmission_docker_paths.py`. Leurs docstrings donnent les commandes.

Pour rechercher un vrai fichier sur c411, renseignez d’abord votre clé API dans **Paramètres → Connexions** :

```bash
TL_LIVE=1 .venv/bin/pytest tests/test_live.py -s
```

## Catalogues de livres et de musique

La commande `edition-catalogue` construit une base SQLite séparée sur SSD. Elle lit les fichiers tabulés des éditions, œuvres et auteurs d’Open Library et le fichier JSON Lines des parutions de MusicBrainz. Pour MusicBrainz, extraire d’abord le fichier de données des parutions de son archive. Les fichiers texte, gzip et xz sont pris en charge. Un extrait composé de lignes complètes suffit pour un essai. [Données Open Library](https://openlibrary.org/developers/dumps) · [Données MusicBrainz](https://musicbrainz.org/doc/MusicBrainz_Database/Download)

```bash
torrentlinker edition-catalogue --database editions.sqlite import openlibrary editions.txt.gz
torrentlinker edition-catalogue --database editions.sqlite import openlibrary works.txt.gz
torrentlinker edition-catalogue --database editions.sqlite import openlibrary authors.txt.gz
torrentlinker edition-catalogue --database editions.sqlite import musicbrainz release.jsonl
torrentlinker edition-catalogue --database editions.sqlite lookup openlibrary 9780261102217
torrentlinker edition-catalogue --database editions.sqlite search musicbrainz "the dark side"
```

La recherche renvoie jusqu’à 50 éditions dont le titre commence par le texte saisi. La recherche par identifiant accepte un ISBN, un identifiant d’édition Open Library ou un identifiant de parution MusicBrainz selon la source choisie. Chaque import met à jour les enregistrements fournis en une transaction. Une ligne invalide annule cet import et son numéro est indiqué. Les couvertures sont conservées sous forme de liens.

Pour enrichir les sélections du catalogue local d’un serveur, placer la base terminée `editions.sqlite` à côté de son fichier `settings.json` après la fermeture de l’importateur. Un ISBN doit correspondre à une seule édition importée. Pour la musique, la correspondance utilise l’identifiant exact de la parution MusicBrainz. La recherche par titre permet de comparer les éditions manuellement. La consultation se fait hors ligne.

Pour rapprocher les albums du catalogue, utilisez le fichier des groupes de parutions de MusicBrainz. Le rapport indique pour chaque entrée les groupes candidats et le résultat. Le rapprochement tient compte du crédit d’artiste complet, du titre et du type album, EP ou single lorsqu’il est connu. En l’absence de candidat pour le titre complet, il peut retirer une mention finale de remastérisation ou d’édition deluxe. La base conserve le groupe lorsqu’un seul candidat convient. Plusieurs éditions peuvent appartenir à ce groupe. Une édition précise nécessite son propre identifiant de parution. Le rapprochement tient aussi compte des accents, des mentions de bande originale et du crédit complet dans le nom de la release. Un identifiant d’artiste MusicBrainz précise l’artiste, mais le titre de l’album doit aussi correspondre. Le rapport relève séparément les mentions explicites de rip vinyle ou de nombre de disques LP. La résolution audio seule ne permet pas de déduire le support.

```bash
torrentlinker edition-catalogue --database editions.sqlite match-music catalogue.sqlite release-group.tar.xz --snapshot 2026-12-05 --report matches.jsonl
```

Pour les albums encore sans correspondance, `verify-music-tracks evidence.jsonl --report track-matches.jsonl` complète la même base. Chaque ligne contient le tracker, le hash, le titre du torrent (`listing`), les métadonnées `music`, les chemins des fichiers du torrent (`files`) et les éditions MusicBrainz avec leurs artistes, leur groupe et leurs pistes numérotées par disque (`references`). Indiquez les autres groupes plausibles dans `competing_groups`. La correspondance concerne uniquement ce torrent. Tous ses disques et toutes ses pistes doivent correspondre à un seul album. Le pressage reste ouvert.

## Catalogue Discogs hors ligne

Placez les quatre archives XML officielles du même mois sur un SSD, avec leur fichier de sommes de contrôle nommé `SHA256SUMS`. Installez la dépendance Python facultative avec `pip install '.[discogs]'`. La construction vérifie les SHA-256 et indexe tous les artistes, labels, masters et éditions, ainsi que les codes-barres UPC/EAN valides. Les XML compressés restent disponibles pour consulter les fiches originales, les formats et les listes de pistes. [Archives mensuelles Discogs](https://data.discogs.com/)

```bash
torrentlinker discogs-catalogue --snapshot /chemin/du/catalogue build
torrentlinker discogs-catalogue --snapshot /chemin/du/catalogue search release "Stockholm"
torrentlinker discogs-catalogue --snapshot /chemin/du/catalogue lookup release 1
torrentlinker discogs-catalogue --snapshot /chemin/du/catalogue match listings.jsonl --report discogs-audit.jsonl --database editions.sqlite
```

Chaque ligne d’entrée contient le tracker, le hash, le titre, les métadonnées musicales et les chemins des fichiers du torrent. Les champs facultatifs `torrent_name`, `barcodes`, `discogs_release_ids` et `discogs_master_ids` précisent les indices disponibles. Le rapport indique le master si connu, avec une édition de référence dont les pistes correspondent aux fichiers dans l’ordre. Le support de cette édition ne suffit pas à identifier le pressage du torrent.

[Documentation](../../README.md) · [English](../en/development.md)
