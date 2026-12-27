# DORaM Rescue OS · Rapport scientifique

Master Internet of Things 2026–2027 · UFR STGI, Montbéliard  
Altay Çevik · Encadrement par François Spies

## Résumé

DORaM étudie l’usage d’indices radio pour orienter une recherche de secours. Rescue OS relie réception SDR, observations Wi-Fi et Bluetooth disponibles, analyse du signal et position du récepteur à une carte unique. Le système vérifie la provenance et l’actualité des mesures avant de les associer à une position. Il s’abstient de donner une direction ou une zone d’émetteur quand les observations ne le permettent pas. La réception réelle, les mesures Wi-Fi natives, l’affichage géographique et plusieurs expériences de laboratoire sont documentés indépendamment. Les mesures de terrain de distance et de précision restent à établir.

## Sujet et question de recherche

Le sujet Master 2026–2027 demande d’évaluer la génération de trafic Wi-Fi, Bluetooth et 4G+, ainsi que la réception SDR multifréquence pour compléter les autres capteurs de secours. Les demandes de suivi de François Spies précisent la mesure de largeur et puissance, les états Bluetooth, les transitions fréquentielles, les antennes et deux méthodes de localisation. La question expérimentale de ce travail est la suivante. Avec des fenêtres de réception bornées, quelle information radio peut-on qualifier et associer à l’espace, et sous quelles conditions faut-il s’abstenir ? Les objectifs, résultats et blocages sont distingués dans la [matrice de conformité](DORAM_OFFICIAL_REQUIREMENTS.md).

## État de l’art et contribution

Les travaux de Greder, El Amrani, Chassignol et Yabré couvrent déjà des aspects du problème, notamment observation Wi-Fi/Bluetooth, chaîne embarquée, lien 4G, capteurs optiques et traitement GNU Radio avec carte. DORaM Rescue OS contribue une chaîne de preuves et d’abstention commune, des traitements RF comparables, l’inférence par tuiles documentée et leur articulation avec la localisation. Le projet Wi²SAR illustre une approche spécialisée de recherche Wi-Fi avec drone. Architecture, dispositifs, conditions de mesure et objectifs diffèrent, ce qui exclut de comparer directement les performances. [Travaux antérieurs](DORAM_PREVIOUS_WORK_COMPARISON.md) · [Wi²SAR](https://aiot-lab.github.io/Wi2SAR/)

## Architecture et traitements

```text
B200mini/UHD ou Pluto/GNU Radio ──→ I/Q horodatées ──→ spectre / événements RF
                                         │                    │
                                         └─→ décodeur ou IA si profil compatible
Wi-Fi et Bluetooth système ────────────→ qualifications ─────┤
Position et profil RX ──────────────────→ association contrôlée
                                           │
                                           ├─→ relevés et incertitude sur OpenStreetMap
                                           └─→ modèle spatial seulement si admissible
```

- **SDR et caractérisation.** Les configurations relues, les dates de réception, les empreintes des données et la qualité du flux sont conservées. Une puissance SDR relative est référencée au bruit ou à une échelle numérique. Les réglages de gain de la chaîne influencent cette mesure. Une émission coupée aux bords de la fenêtre a une largeur intégrale indéterminée. La durée décrit le segment effectivement observé. [Caractérisation et essais](DORAM_SCIENTIFIC_RESULTS.md) · [Manuel UHD](https://uhd.readthedocs.io/en/latest/page_usrp_b200.html)
- **Wi-Fi.** CoreWLAN fournit des lectures de la liaison Wi-Fi associée. La médiane, le canal, la dispersion et la stabilité de la même source limitent les comparaisons erronées. Les analyses GNU Radio décrivent la portion spectrale visible et les balayages cumulent des acquisitions successives. La largeur annoncée par le système d’exploitation, la bande utile instantanée et la grille visitée sont trois grandeurs distinctes. [Protocole](WIFI_MEASUREMENT_PROTOCOL.md)
- **Bluetooth.** BLE emploie 40 canaux espacés de 2 MHz et son advertising primaire utilise les canaux 37, 38 et 39. Le Bluetooth Classic BR/EDR emploie 79 canaux de 1 MHz. Une annonce avec CRC et marqueur de laboratoire constitue une preuve pour ce paquet. La confirmation d’une connexion demande une référence synchronisée, par exemple une trace de l’appareil coopératif. Une transition spectrale isolée reste indéterminée. [Expérience BLE](B200_BLE_LAB_VALIDATION.md) · [Bluetooth SIG, LE](https://www.bluetooth.com/bluetooth-le-primer/) · [Bluetooth SIG, BR/EDR](https://www.bluetooth.com/wp-content/uploads/Files/Specification/HTML/Core_v6.3/out/en/br-edr-controller/radio-physical-layer-specification.html)
- **Découverte et LTE.** Les familles de techniques citées au sujet sont examinées au niveau de leurs principes, préconditions, effets et preuves. Le trafic d’un appareil coopératif peut fournir un témoin expérimental. Un signal cellulaire spectral et un accès IP via modem sont deux observations distinctes. Une liaison virtuelle de laboratoire peut rejouer une chaîne LTE sans rayonnement. [Étude de conformité](DORAM_OFFICIAL_REQUIREMENTS.md) · [Radios virtuelles srsRAN 4G](https://docs.srsran.com/projects/4g/en/latest/app_notes/source/zeromq/source/index.html)
- **Antennes.** Un récepteur peut observer avec une antenne compatible au profil inconnu. Le port RX, les paramètres de réception et les mesures relatives sont exploitables. Le gain absolu, la portée, le diagramme et le ROS demandent des mesures indépendantes. [Profils et métrologie](ANTENNA_PROFILES.md)
- **IA et fusion.** TorchSig reçoit des tuiles répondant à son contrat d’entrée. La comparaison DSP/IA utilise les mêmes données et conserve les sorties avec leurs horodatages. La présence d’une région du modèle décrit un résultat algorithmique. Une classe ou une identité terrain exige une référence de validation. La fusion vérifie le temps, la provenance, la position et la qualité. [Preuves TorchSig](DORAM_SCIENTIFIC_RESULTS.md) · [TorchSig](https://github.com/TorchDSP/torchsig) · [Apple, MPS](https://developer.apple.com/metal/pytorch/)
- **Références complémentaires.** NVIDIA Aerial ISAC et NeuralMTI restent associés à des données 5G SRS de rejeu. Les fenêtres Wi-Fi et BLE de la mission opérationnelle servent aux traitements compatibles de DORaM. L’étude Wi²SAR et Lifeseeker documente les principes de localisation et les exigences matérielles des systèmes spécialisés. [Rejeu NVIDIA](NVIDIA_ISAC_REPLAY.md) · [Étude Wi²SAR et Lifeseeker](WI2SAR_LIFESEEKER_REVIEW.md)

## Cartographie et localisation

Le périmètre est une décision de mission. La position du récepteur et les relevés sont dessinés avec leurs limites d’incertitude. Une réception sans estimation de distance justifiée fournit un point de mesure. Une première zone circulaire exige une distance et une erreur traçables. Un estimateur de distance fondé sur la puissance peut ajuster un modèle logarithmique `P(d) = P(1 m) − 10n log10(d/1 m)` à des références indépendantes. Sa validité dépend de la source, du gain, de l’orientation et de l’environnement.

La trilatération estime la position à partir de distances et de leurs incertitudes. Les implémentations de laboratoire filtrent les géométries presque alignées et les résidus incompatibles avec les erreurs déclarées. Sur la carte, le modèle RSSI vérifie la calibration de la source, la configuration, les positions distinctes et la fraîcheur. Une zone conditionnelle et son rayon ne constituent pas une probabilité terrain mesurée. Le chaud/froid de François Spies compare des relevés homogènes successifs après déplacement. Une hausse soutient la poursuite sur l’axe testé, une baisse soutient le retour ou un changement d’axe, et des écarts ambigus conduisent à l’abstention. L’expérience en repère local ne requiert pas de GPS. [Carte et protocole Freebox](SEARCH_MAP_DELIVERY.md) · [Évaluation scientifique](DORAM_SCIENTIFIC_RESULTS.md) · [Attribution OpenStreetMap](https://www.openstreetmap.org/copyright)

Dans la version à distances mesurées, le calcul cherche la position qui réduit les écarts pondérés entre `distance(position, récepteur i)` et `distance mesurée i`. Sur la carte, la variante RSSI ajuste directement `P(distance(position, récepteur i))` aux puissances observées, en divisant chaque résidu par la sensibilité de la mesure. La zone contient les points compatibles avec les intervalles de distance retenus. Le chaud/froid local compare `ΔP = P(mesure suivante) − P(mesure précédente)` à un seuil `max(3 dB, 2 × √(dispersion₁² + dispersion₂²))` après un déplacement suffisant. La puissance et la dispersion sont calculées sur des mesures comparables. [Estimateur cartographique](../services/localization-engine/search_zones.py) · [Guidage expérimental local](../services/localization-engine/radio_guidance.py)

## Méthodologie et résultats

Les preuves distinguent réception physique en direct, rejeu d’I/Q réels et essais numériques. Un essai contrôlé identifie l’unité évaluée, fixe les réglages, alterne les témoins et conserve les résultats négatifs. Pour le BLE, l’unité disponible est la fenêtre, puisque le nombre réel de paquets émis sur un canal n’était pas horodaté indépendamment. Pour la localisation, la vérité terrain doit être mesurée séparément. Les données de calibration ne doivent pas servir de référence d’évaluation.

Le détail des résultats et les comparaisons figurent dans les [résultats scientifiques](DORAM_SCIENTIFIC_RESULTS.md). La [preuve d’acceptation antérieure](DORAM_FINAL_ACCEPTANCE_REPORT.md) conserve le barème historique. La campagne v1.0 (`validation/release-20261224T152136Z/`, preuve privée) regroupe les nouvelles validations. Les [conclusions par exigence](DORAM_OFFICIAL_REQUIREMENTS.md) distinguent préparation logicielle, validation expérimentale et preuve physique.

## Conclusion

DORaM Rescue OS assemble les mesures radio et l’information spatiale dans un outil de recherche exploitable. Sa contribution académique tient autant à la traçabilité et aux conditions d’abstention qu’à l’automatisation. Les valeurs d’erreur mesurées numériquement restent des références algorithmiques. Une campagne indépendante avec cible coopérative et trajectoire mesurée est nécessaire pour établir la précision terrain. Le [dossier de soutenance](DORAM_DEFENSE_PREPARATION.md) propose un scénario réel et les arguments à défendre.

## Bibliographie

- François Spies, *DORaM: Drone for Observation rescue and Monitoring*, projet de Master Internet of Things 2026–2027, sujet universitaire communiqué.
- Guillaume Greder, Lina El Amrani, Ugo Chassignol et Aminata Yabré, rapports de stage consultés. [Références détaillées et contributions](DORAM_PREVIOUS_WORK_COMPARISON.md)
- Hou, Yu et Wu, *Take Me Home, Wi-Fi Drone*, MobiCom 2026. [Page du projet Wi²SAR](https://aiot-lab.github.io/Wi2SAR/)
- Ettus Research, *USRP B2x0 Series*. [Manuel UHD](https://uhd.readthedocs.io/en/latest/page_usrp_b200.html)
- Bluetooth SIG, *The Bluetooth Low Energy Primer*. [Documentation](https://www.bluetooth.com/bluetooth-le-primer/)
- Software Radio Systems, *srsRAN 4G with ZMQ Virtual Radios*. [Documentation](https://docs.srsran.com/projects/4g/en/latest/app_notes/source/zeromq/source/index.html)
- TorchDSP, *TorchSig*. [Dépôt](https://github.com/TorchDSP/torchsig)

## Clôture et maturité

La campagne sous secteur est classée **VALIDÉ RÉEL**. La session enregistre 1800,06 s, 5580 fenêtres, 80,13 % de temps échantillonné, 52 inférences MPS et 26 paquets BLE avec CRC valide. Les annonces ambiantes ne disposent pas de vérité d’identité. Les 647 tests Python et 18 fichiers de tests JavaScript complètent la validation matérielle. [Résultats détaillés](DORAM_SCIENTIFIC_RESULTS.md) · Preuves (`validation/release-20261224T152136Z-ac/README.md`, preuve privée)

Le barème historique conserve les neuf poids et les axes **25 / 15 / 15 / 30 / 15 %**. Le score recalculé est **78,475 %**, indépendant du nombre d’exigences de François Spies validées physiquement. La réception SDR et la projection de relevés sur la carte ont des preuves réelles. La caractérisation, le Wi-Fi intégral, le BLE connecté, les antennes et les essais de localisation gardent leurs statuts dans la matrice. Tout seuil d’exactitude terrain reste soumis à une mesure indépendante. [Barème de clôture](DORAM_V1_MATURITY.md) · [Matrice officielle](DORAM_OFFICIAL_REQUIREMENTS.md)

## Clôture v1.1

L’essai intégré réel sur B200mini RX2 a tenu 300,056 s avec 1 046 fenêtres I/Q, 85,81 % de couverture temporelle et un arrêt propre. Les 22 inférences MPS représentent un débit ×1,35 par rapport au segment initial de v1.0. Les 7 annonces BLE ambiantes à CRC valide et la série indépendante ON/OFF sont décrites séparément. La caractérisation cellulaire est restée spectrale et non attribuée.

Le barème historique reste à 78,475 %. Le Wi-Fi de pleine largeur, des états Bluetooth connectés, une attribution cellulaire, le gain absolu d’antenne et la précision spatiale terrain nécessitent des témoins indépendants. L’essai comparatif n’ajoute pas une validation physique à ces axes. L’endurance de trente minutes demeure attribuée à v1.0. [Exigences mises à jour](DORAM_OFFICIAL_REQUIREMENTS.md) · [Résultats détaillés](DORAM_SCIENTIFIC_RESULTS.md)

## Résultats v1.2

DORaM a éprouvé les observations GNU Radio et le trafic normal sur le réseau de laboratoire avec six paires de fenêtres équilibrées. La puissance mesurée dans la tranche de 785 kHz ne présente pas d’effet détectable lié aux sondes ICMP. L’étude LTE ajoute quatre nouvelles tranches et un test de synchronisation PSS en rejeu qui reste indéterminé. La mesure BLE atteint un niveau de preuve plus précis. Elle relie directement des largeurs mesurées à des paquets de laboratoire avec CRC et marqueur vérifiés. L’estimateur générique s’abstient désormais de produire certaines largeurs instables à 12 dB. [Résultats chiffrés et témoins](DORAM_SCIENTIFIC_RESULTS.md#v12--wi-fi-lte-ble-et-transport)

La connexion HTTPS retrouve l’état courant après une coupure, avec bornes de fraîcheur côté client. Les instants et leur provenance accompagnent les observations. La caméra locale complète le laboratoire sous consentement et reste indépendante de la recherche. Les valeurs de position système n’établissent pas une trajectoire GNSS ou une précision de localisation de source. [Matrice des preuves](DORAM_OFFICIAL_REQUIREMENTS.md#état-v12-par-exigence) · [Comparaison des stages](DORAM_PREVIOUS_WORK_COMPARISON.md#comparaison-v12)

La procédure de validation préserve les anciens fichiers. L’archivage complet reste disponible et la rétention sélective des I/Q identifie chaque fichier permettant un rejeu brut. Le score reste **78,475 %** avec le barème historique. [Maturité et pondérations](DORAM_V1_MATURITY.md#recalcul-v12)

## Endurance et livraison v1.2

Le B200mini RX2 est resté connecté pendant les 1800,1 s observées. La recherche a publié 6 198 fenêtres réelles et couvert 87,13 % du temps par acquisition I/Q. Les profils de réception alternaient. TorchSig a exécuté 36 inférences MPS et le décodeur a compté 66 annonces BLE à CRC valide. Ces comptages ambiants ne constituent pas une mesure de précision de l’IA, de rappel BLE ou du nombre d’appareils. L’arrêt est confirmé côté navigateur et API. endurance-summary.json (`validation/v12-20261224T230707Z/endurance-summary.json`, preuve privée)

L’intervalle d’archivage, borné par le lancement et le reçu d’arrêt, contient 665 fichiers I/Q à SHA-256 vérifié et 5 534 fenêtres dont seules les mesures dérivées et le reçu sont conservés. Les compteurs du dernier relevé en activité et ceux du manifeste ont des bornes différentes. Les fichiers I/Q retenus représentent 1,39 Go. L’espace libre est passé de 6,50 à 4,52 Gio. La première tentative complète avait atteint le plafond de dossiers après 266 s. La mesure finale utilise un plafond explicite de 22 000 et une rétention de référence à 1/16. receiver-archive.json (`validation/v12-20261224T230707Z/receiver-archive.json`, preuve privée) · iq-manifest.csv (`validation/v12-20261224T230707Z/iq-manifest.csv`, preuve privée)

La séparation entre fin de fenêtre SDR et position jointe a une médiane de 1,24 s sur 86 paires, avec une précision horizontale médiane annoncée de 35,0 m par macOS. Les horloges des émetteurs et un GNSS indépendant sont absents de la référence.

12/12 lectures HTTPS authentifiées sur les données en activité, médiane 17,23 ms et P95 29,19 ms en boucle locale. Disponibilité du Bluetooth natif conditionnée à l’action d’autorisation prévue par l’interface. https/live-loopback.json (`validation/v12-20261224T230707Z/https/live-loopback.json`, preuve privée) · charts-validation.json (`validation/v12-20261224T230707Z/charts-validation.json`, preuve privée)

Graphique et relevés (`validation/v12-20261224T230707Z/v12-endurance.png`, preuve privée) · [Comparaison SDR/IA](DORAM_SCIENTIFIC_RESULTS.md#v12--endurance-et-comparaison) · Diaporama (`DORaM_v12/Defense.pdf`, preuve privée) · Oral bilingue (`DORaM_v12/Oral-EN-FR.md`, preuve privée)

## DORaM Rescue OS FINAL

Les résultats appariés, gains, contreparties, reçus et instructions de reproduction figurent dans [Contributions et preuves](DORAM_FINAL_CONTRIBUTIONS.md). La certification matérielle distingue le parcours court FINAL et la campagne réelle de 30 min v1.2. La présentation de 15 diapositives et l’oral bilingue sont disponibles localement. Diaporama (`DORaM_FINAL/Defense.pdf`, preuve privée) · Oral anglais et français (`DORaM_FINAL/Oral-EN-FR.md`, preuve privée)
