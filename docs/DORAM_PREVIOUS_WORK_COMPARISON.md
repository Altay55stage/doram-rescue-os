# DORaM · Travaux antérieurs et contributions

Le rapprochement repose sur les cinq rapports et documents techniques locaux ainsi que le sujet de Master communiqués. Les observations des stages conservent leurs conditions et leur attribution. Les fichiers d’origine, les figures, les captures et le code des rapports ne sont pas redistribués dans ce document.

| Travaux consultés | Preuve décrite et limite de la campagne | Lien avec Rescue OS v1.0 |
|---|---|---|
| **Guillaume Greder, 2024.** *Mon expérience dans le développement de solution de sauvetage*, rapport, parties II à IV. | OpenTopoData, essais Wi-Fi et Bluetooth, traitement statistique et réception GNU Radio/B200mini. Le rapport constate de fortes variations de puissance Bluetooth à courte distance et la difficulté de retrouver des appareils déjà appairés avec le montage de capture. | Reprend les questions de propagation et de couverture. Ajoute la traçabilité des conditions de mesure et l’abstention en cas de comparaison invalide. Le relevé n’est jamais converti seul en distance. |
| **Lina El Amrani, 2025.** Rapport de stage, §3.1–3.8 et §5, avec documentation technique jointe. | Prototype Flask embarqué, relevés RSSI, accès distant et interface 4G du Raspberry Pi. L’observation spectrale cellulaire décrit une activité, avec attribution de l’émetteur limitée. La localisation multi-capteurs demeure une perspective. | Reprend la séparation des interfaces radio et du transport réseau. Unifie les traces côté logiciel et sépare observations spatiales et identité d’émetteur. Le Mac ne valide pas le déploiement 4G de ce stage. |
| **Ugo Chassignol, 2026.** *Mon expérience dans le développement de solution de sauvetage*, rapport, parties capteurs et conclusion. | Automatisation des services, Wi-Fi/Bluetooth, transmission 4G, position GPS et acquisition thermique/visuelle. Le scan cellulaire et la connexion automatique des appareils environnants restent ouverts dans le rapport. | Reprend la question d’orchestration et l’association au temps et à la position. La réception et la preuve radio sont la contribution v1.0. Les caméras et le vol ne font pas partie de cette validation. |
| **Aminata Yabré, 2026.** Rapport de stage, sections 4–6 et 8. | B200mini/GNU Radio, bloc Python de détection, UDP et carte OpenStreetMap avec position GPS SIM7600G-H. Trois sources LoRa de référence ont été réglées à 125, 500 et 250 kHz, avec des largeurs mesurées d’environ 133, 480 et 240 kHz. Les fréquences réglées et observées sont consignées dans le rapport. | Reprend la démarche référence/mesure, l’affichage des observations RF sur la carte et la séparation réception/analyse. Ajoute des règles explicites de provenance, de bande tronquée et d’incertitude. Le résultat LoRa demeure une preuve du stage Yabré. |

## Contribution propre défendable

- Une recherche commande la réception, les observations système et les traitements compatibles. Une carte unique distingue périmètre déclaré, position du récepteur, relevé et zone d’émetteur justifiée.
- Des fenêtres I/Q et des mesures natives horodatées font l’objet de contrôles différents. Une observation ancienne, une position non valable et une association non prouvée restent distinctes.
- L’analyse DSP et l’IA RF sont comparées sur les mêmes données lorsque leur contrat d’entrée le permet, avec latence, pertes et provenance. Des preuves séparées mesurent la chaîne algorithmique et la réception physique.
- La trilatération et le chaud/froid comprennent des cas d’abstention testés. La validation indépendante sur parcours reste ouverte. [Résultats et limites](DORAM_SCIENTIFIC_RESULTS.md)

La comparaison n’établit aucun classement global. Les anciens stages répondent à des objectifs et des montages différents. La contribution porte sur l’unification et la preuve de ce que chaque capteur permet effectivement de conclure.


## Extension v1.1

| Stage | Prolongement vérifié | Niveau | Limite de la comparaison |
|---|---|---|---|
| Guillaume Greder | Répétition équilibrée par canal BLE et contrôle du marqueur de référence en présence d’annonces ambiantes | Physique | La preuve porte sur les publicités de la balise. Les liaisons appairées restent ouvertes |
| Lina El Amrani | Deux allocations descendantes échantillonnées sur B200mini en RX et niveaux relatifs reproductibles dans les répétitions courtes | Physique, spectral non attribué | Le terminal coopératif et le banc réseau demandent des références séparées |
| Ugo Chassignol | Journal de campagne reliant captures RX, reprises, inférences, observations Wi-Fi/BLE et carte unique | Physique, opération au sol | Le vol et les capteurs visuels du stage restent hors de l’essai |
| Aminata Yabré | Comparaison quantitative des filtres d’abstention sur I/Q indépendantes et contrôles d’écrêtage, de tronquage et d’artefact DC | Référence numérique et rejeu RF | Les trois mesures LoRa étalonnées demeurent propres à son montage |

## Comparaison v1.2

| Étudiant | Avantage expérimental initial | Nouvelle contribution DORaM | Résultat mesuré | Niveau de preuve | Limite restante |
|---|---|---|---|---|---|
| Guillaume Greder | Expériences Wi-Fi et Bluetooth, statistiques de puissance | Essai Wi-Fi équilibré sur notre passerelle et qualification BLE par marqueur | Six paires Wi-Fi, Δ moyen P90 −0,108 dB, p = 0,60. Deux canaux BLE de la balise caractérisés | Wi-Fi physique. Caractérisation BLE en rejeu d’I/Q réels | Les communications ICMP et une tranche de 785 kHz ne prouvent pas un effet sur le canal entier. Wi-Fi (`validation/v12-wifi/RESULTATS.md`, preuve privée) |
| Lina El Amrani | Chaîne embarquée et accès distant 4G, observation LTE | HTTPS authentifié, reprise de vues, répétitions GNU Radio et test public PSS | 42 lectures du banc et 12 lectures d’une recherche en cours via HTTPS local. Quatre captures à 4 Méch/s, PSS indéterminé sur les centres testés | Transport local, données RF réelles et rejeu | Un appareil distant, le transport 4G, un terminal LTE coopératif et l’attribution de protocole restent ouverts. Transport (`validation/v12-remote/`, preuve privée) |
| Ugo Chassignol | GPS et caméras intégrés, chaîne automatisée | Horodatages position/RF et aperçu caméra facultatif | CoreLocation avec précision annoncée de 35 m dans l’essai intérieur. Aperçu et cycle des permissions testés avec un flux de test | Position physique, caméra logicielle | Webcam réelle sous consentement, absence de référence GNSS indépendante et de validation en vol |
| Aminata Yabré | Caractérisation instrumentale LoRa et cartographie SDR/GPS | Caractérisation sur balise BLE connue, écarts de fréquence relatifs et validation des abstentions sur mêmes entrées | 22 paquets CRC alignés, 20 largeurs estimées. Médianes 1,054 et 1,034 MHz. Trois surestimations de référence éliminées par abstention | Rejeu d’I/Q physiques et 108 cas numériques par version | Les protocoles et montages diffèrent. Gain absolu et mesure LoRa restent des expériences distinctes. Données et méthode (`validation/v12-rf/README.md`, preuve privée) |

## Mesures opérationnelles v1.2

Le B200mini RX2 est resté connecté pendant les 1800,1 s observées. La recherche a publié 6 198 fenêtres réelles et couvert 87,13 % du temps par acquisition I/Q. Les profils de réception alternaient. TorchSig a exécuté 36 inférences MPS et le décodeur a compté 66 annonces BLE à CRC valide. Ces comptages ambiants ne constituent pas une mesure de précision de l’IA, de rappel BLE ou du nombre d’appareils. L’arrêt est confirmé côté navigateur et API. endurance-summary.json (`validation/v12-20261224T230707Z/endurance-summary.json`, preuve privée)

La séparation entre fin de fenêtre SDR et position jointe a une médiane de 1,24 s sur 86 paires, avec une précision horizontale médiane annoncée de 35,0 m par macOS. Les horloges des émetteurs et un GNSS indépendant sont absents de la référence.

12/12 lectures HTTPS authentifiées sur les données en activité, médiane 17,23 ms et P95 29,19 ms en boucle locale. Disponibilité du Bluetooth natif conditionnée à l’action d’autorisation prévue par l’interface. https/live-loopback.json (`validation/v12-20261224T230707Z/https/live-loopback.json`, preuve privée) · charts-validation.json (`validation/v12-20261224T230707Z/charts-validation.json`, preuve privée)

Les mesures renforcent la preuve d’intégration de DORaM. La chaîne matérielle 4G, les caméras en vol, la référence LoRa en laboratoire et les essais Wi-Fi perturbateurs relèvent de protocoles différents. Les preuves correspondantes restent attribuées aux projets qui les ont réalisées.

## Apports spécifiques de DORaM FINAL

| Référence | Point de comparaison apporté par FINAL |
|---|---|
| Guillaume Greder | Les effets de propagation évoqués dans son rapport sont isolés dans un banc apparié. Sous forte réflexion, aucune des 35 zones robustes publiées ne couvre la cible, et 29 essais donnent une abstention. |
| Lina El Amrani | Le prototype associe de façon traçable mesures et positions. En simulation de qualité hétérogène, la RMSE passe de 1,251 à 0,656 m. La validation de sa liaison 4G embarquée reste attribuée à son travail. |
| Ugo Chassignol | La mise en route et l’intégration des capteurs sont prolongées par un parcours B200mini et carte sans tracé obligatoire, validé dans Chrome. Ses résultats en vidéo, thermique et vol conservent leur attribution. |
| Aminata Yabre | La caractérisation radio est comparée sur 120 fenêtres et quatre familles. Les largeurs hors domaine passent de 40 à 0 au prix d’une baisse des publications valides. Une signature LTE PSS est observée en rejeu public. Les expériences matérielles et LoRa de son rapport restent propres à son protocole. |

Les bancs de DORaM comparent des méthodes sur les mêmes données. Les quatre travaux antérieurs et la plateforme finale ne disposent pas d’un protocole commun permettant de classer leurs performances. [Conditions et preuves](DORAM_FINAL_CONTRIBUTIONS.md)
