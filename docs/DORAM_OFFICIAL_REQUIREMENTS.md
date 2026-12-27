# DORaM v1.1 · Conformité au sujet de François Spies

Le document Master 2026–2027, *DORaM: Drone for Observation rescue and Monitoring*, introduit la recherche radio dans une mission multisensorielle et demande l’étude de la génération de trafic Wi-Fi, Bluetooth et 4G+, avec réception SDR. Il cite GNU Radio, Aircrack-ng, injectaBLE et srsRAN. Les huit demandes de suivi et les critères de zone progressive complètent le sujet. Le tableau évalue chaque exigence indépendamment du score historique de maturité.

## Matrice et provenance

Les statuts décrivent la meilleure preuve applicable au périmètre de la ligne. Les résultats d’intégration de la nouvelle campagne complètent les preuves existantes. Preuves v1.0 (`validation/release-20261224T152136Z/`, preuve privée) · [Acceptation antérieure](DORAM_FINAL_ACCEPTANCE_REPORT.md) · [Résultats chiffrés](DORAM_SCIENTIFIC_RESULTS.md)

| Exigence | Implémentation et intégration | Test et résultat établi | Limite | Statut |
|---|---|---|---|---|
| 1. Acquisition SDR | `b200mini_backend.py`, `controlled_b200mini.py`, `b200mini_observation.py` et API de recherche | RX2 UHD réel, contrôle des paramètres, réception I/Q et arrêt. API réelle (`validation/operation-unification/live-api.jsonl`, preuve privée) | Stabilité liée au transport, au format et au débit | PASS_REAL_LIVE |
| Observation SDR multifréquence | `spectral_sweep.py` et profils RX. Les observations spectrales et natives gardent leur provenance | 256/256 cases sur la grille Wi-Fi de 20 MHz. Balayage (`validation/antigravity-final-20261223T210210Z/sc8-stability-long-and-real-wifi-sweep.json`, preuve privée) | Couverture séquentielle. Démonstration globale de toutes les bandes d’un smartphone indisponible | PARTIAL |
| 2. Wi-Fi GNU Radio | `b200mini_rx_slice.grc`, `protocol_sensors.py`, relevés natifs et fenêtres SDR dans le moteur | Tranches physiques répétées à 5 220 MHz dont une à 10 Méch/s, et médianes CoreWLAN renouvelées. [Rapport](DORAM_FINAL_ACCEPTANCE_REPORT.md) | Largeurs intégrales simultanées 20/40/80 MHz non démontrées | PARTIAL |
| 3. Caractérisation RF | `rf_characterization.py`, traitements de spectre, waterfall et événements dans Rescue OS | Contrôles sur I/Q physiques et 150 cas synthétiques indépendants. [Résultats](DORAM_SCIENTIFIC_RESULTS.md) | Une largeur tronquée, un niveau relatif et la durée de fenêtre limitent l’interprétation. Pas de métrologie absolue établie | PARTIAL |
| 4. Bluetooth, découverte et connexion | `ble_decoder.py`, `protocol_sensors.py` et qualification des résultats | 72 fenêtres contrôlées et 50 paquets de la balise à CRC valide dans trois campagnes. Le résultat varie par canal et selon la série. [Protocole](B200_BLE_LAB_VALIDATION.md) | États connecté LE et Classic non démontrés. Un témoin endpoint ou HCI autorisé reste nécessaire | PARTIAL |
| 5. Sauts de fréquence | `bt_hopping_analyzer.py` et transitions RF qualifiées par la fenêtre | Analyse sur références et bandes partielles. Les transitions ambiantes restent des candidats, avec abstention sur le saut d’une même liaison. [Rapport](DORAM_FINAL_ACCEPTANCE_REPORT.md) | Pas de suivi physique intégral sur la bande ni d’attribution par le saut seul | PARTIAL |
| 6. Antennes | `antenna_profiles.py`, `antenna_relative.py`, `antenna_coverage.py` et paramètres RX | Port lu, acquisition avec antenne au profil inconnu, essais relatifs et contrôles d’import Touchstone. [Profils](ANTENNA_PROFILES.md) | S11, ROS, gain absolu et diagramme demandent un montage de référence indépendant | BLOCKED_HARDWARE |
| Découverte standard autorisée et étude d’injection | Observations passives et vérification de portée autorisée dans `protocol_sensors.py`. Comparaison des familles ci-dessous | Contrôles logiciels du consentement, de la cible et de l’annulation. Le témoin passif BLE décrit les publicités validées. [Guide labo](B200_BLE_LAB_VALIDATION.md) | Une réponse active exige la configuration explicite d’une cible de laboratoire. L’injection brute n’est pas un parcours livré | BLOCKED_PERMISSION |
| LTE / 4G+ | GNU Radio RX2, mesures spectrales bornées aux allocations descendantes E-UTRA | Quatre tranches physiques répétées à 2 140 et 2 650 MHz, avec fréquence, puissance relative et empreinte. [Résultats](DORAM_SCIENTIFIC_RESULTS.md#v11--réception-gnu-radio-et-énergie-cellulaire-ambiante) | Activité non attribuée. Aucun témoin cellulaire indépendant. Activation d’un mobile, identification du protocole et agrégation 4G+ indéterminées | PARTIAL |
| Première zone circulaire | `search_zones.py`, `search_missions.py` et `rescue-operation.js`. Cercle conditionnel centré au récepteur à partir d’une distance calibrée, avec ancienneté et incertitude contrôlées | Cas positifs et abstentions en tests de référence. L’essai réel sans référence de distance ne dessine aucun cercle d’émetteur. Preuves v1.0 (`validation/release-20261224T152136Z/`, preuve privée) | Secteur compatible au modèle. Aucune couverture de confiance terrain établie | PASS_SYNTHETIC_REFERENCE |
| Affinement progressif | `search_zones.py`, normes de qualité du relevé et positions supplémentaires dans `search_missions.py` | Tests de convergence et de rejet des observations non comparables. [Tests de zones](../tests/test_search_zones.py) | Affinement réel exige une source connue et un parcours indépendant | PASS_SYNTHETIC_REFERENCE |
| 7. Trilatération | Estimateurs métriques de laboratoire et zones cartographiques. Validation des distances, erreurs et de la géométrie | Essais indépendants avec bruit, géométries, couverture et distances contradictoires. [Résultats](DORAM_SCIENTIFIC_RESULTS.md) | Aucune précision métrique terrain démontrée | PASS_SIMULATION |
| 8. Chaud/froid sans GPS | `radio_guidance.py`, `map_warm_cold.py` et moteur de repère local | Progression, recul, changement d’axe et abstention en tests. En direct, des positions stationnaires déclenchent une abstention correcte. [Essais](DORAM_SCIENTIFIC_RESULTS.md) | Parcours métrique avec orientations et vérité terrain à réaliser | PASS_SIMULATION |
| Cartographie et fusion | `search_evidence.py`, `receiver_positioning.py`, API et carte OpenStreetMap | Relevés physiques rattachés au récepteur. Rejet de l’historique, du rejeu et des poses incohérentes en exploitation. Preuve en direct (`validation/operation-unification/live-api.jsonl`, preuve privée) | Attribution de plusieurs capteurs à un même émetteur avec vérité terrain pas encore établie | PASS_REAL_LIVE |

Pour la dernière ligne, le statut porte sur la carte des relevés. L’association indépendante de plusieurs capteurs à un même émetteur reste partielle. Pour la matrice d’antennes, le blocage concerne la métrologie, tandis que les mesures relatives sont exploitables.

## Découverte et méthodes actives

| Approche | Information et témoin envisageables | Limite principale |
|---|---|---|
| Écoute passive SDR ou interface native | Activité spectrale ou annonce reconnue observée. Le contrôle ON/OFF de la balise permet une confusion par fenêtre | Dépend des émissions effectives et de la couverture. Le silence reste indéterminé |
| Découverte standard avec appareil coopératif | Échange natif autorisé et journalisé. L’état connu, la référence réceptrice et l’identification du résultat doivent être indépendants | Réponse possible selon état, service et permissions. Une notification native peut résulter d’une publicité déjà reçue et ne prouve pas une réponse causale |
| Trafic normal généré sur son propre équipement | Horaires imposés et activité observable comparée à des témoins, en contrôle des réglages et des positions | Effets du réseau, du canal et du trafic tiers. Pas de conclusion d’identité sur un pic |
| Émission brute, famille Aircrack-ng côté Wi-Fi et injectaBLE côté BLE | Étude documentaire des mécanismes mentionnés dans le sujet | Exigerait isolation et autorisation spécifiques. Risques de perturbation et de confusion de causalité. Aucun résultat de réveil ou d’émission SDR rapporté |
| LTE en réseau virtuel srsRAN | Échange d’échantillons virtuels entre composants maîtrisés, utilisable pour une étude numérique | Aucune preuve de rayonnement, de réception locale ou d’usage sur un terminal tiers. [Documentation srsRAN](https://docs.srsran.com/projects/4g/en/latest/app_notes/source/zeromq/source/index.html) |

## Étude LTE

L’observation spectrale relève de la chaîne RX. L’attribution d’une émission à un terminal exige une référence de la source. Une session IP via un modem démontre une liaison réseau. Ces preuves sont indépendantes. Pour une expérience physique, le contrôle pertinent utilise un terminal et un réseau autorisés, à géométrie et paramètres RX documentés, avec des intervalles d’activité étiquetés avant l’analyse. Une comparaison porte d’abord sur l’occupation et la répétabilité de la bande observée. Une station factice rayonnante et l’interception de communications privées ne font pas partie de cette expérience. [Sujet et travaux antérieurs](DORAM_PREVIOUS_WORK_COMPARISON.md) · [Manuel UHD](https://uhd.readthedocs.io/en/latest/page_usrp_b200.html)

| État de la cible | Observation possible | Niveau de preuve dans le dossier |
|---|---|---|
| Balise de laboratoire en publicité | Publicité CRC valide et marqueur de référence | Réception physique |
| Balise désactivée pendant un bloc témoin | Absence de marqueur dans certaines fenêtres et estimation des faux positifs | Contrôles de laboratoire précédents |
| Allumé, actif ou connecté | Dépend du produit, du protocole et de ce qu’émet réellement chaque interface | Attribution des états non validée |
| Non découvrable, veille ou interface désactivée | Activité éventuelle d’une autre interface. Absence d’observation possible | Aucun diagnostic universel |
| Extinction apparente avec énergie résiduelle | Activité éventuelle propre à l’appareil | Non validée |
| Extinction électrique complète | Une réponse active du terminal exige de l’énergie | Aucun réveil revendiqué |

## Lecture du score

Le barème historique v1.0 et ses poids sont documentés dans le [rapport d’acceptation précédent](DORAM_FINAL_ACCEPTANCE_REPORT.md). Le résultat précédent était de 77,875 %. La [grille v1.0 actualisée](DORAM_V1_MATURITY.md) atteint 78,475 % après l’essai sur secteur. La conformité universitaire ci-dessus, le nombre d’exigences logicielles exercées et le niveau de validation physique restent indépendants de ce pourcentage.


## Preuve matérielle de la livraison v1.0

L’essai de 30 minutes sur B200mini RX2 (`validation/release-20261224T152136Z-ac/endurance-summary.json`, preuve privée) a enregistré 5 580 fenêtres I/Q, avec une couverture temporelle de 80,13 %. L’intégrité des fichiers (`validation/release-20261224T152136Z-ac/receiver-archive.json`, preuve privée) a été vérifiée. Le BLE a fourni 26 annonces à CRC valide et TorchSig a exécuté 52 inférences sous MPS. Les profils rapides ont produit 18 erreurs journalisées avec repli. La sortie du navigateur confirme l’arrêt de la recherche et la connexion de la SDR. Ces résultats portent sur la réception, le décodage des annonces BLE et l’exécution du modèle. La détection d’une personne, la localisation étalonnée et la classification des états Bluetooth demandent des essais physiques indépendants.


## v1.1 · Références et limites expérimentales

Les observations s’ajoutent aux preuves v1.0, notamment les quatre tranches ambiantes des allocations LTE. Sans contrôle de source, elles ne sont pas incluses dans une fusion spatiale d’émetteur. Pour la découverte, le retour d’une publicité connue indique sa présence à la réception. Le télémètre de callbacks ne démontre ni réponse causale, ni déconnexion, ni réveil. Les méthodes d’injection spécialisée restent étudiées sur la base de leurs familles et préconditions. Aucune émission brute n’a été effectuée pendant cette campagne. [Résultats v1.1](DORAM_SCIENTIFIC_RESULTS.md)

| Validation complémentaire v1.1 | Preuve | Portée |
|---|---|---|
| Acquisition SDR et contrôle des antennes | 1 046 fenêtres vérifiées et arrêt propre avec RX2, sans profil d’antenne sélectionné. 85,81 % de temps échantillonné | Réception relative et paramètres du récepteur. Gain absolu et diagramme inconnus |
| Caractérisation RF et largeur observable | 80 cas numériques par version et huit rejeux réels. Dix abstentions sur DC/hors bande | Les signaux faibles ou tronqués restent susceptibles de provoquer l’abstention ou une erreur |
| Trilatération et zone progressive | 80 cas par géométrie principale, retrait des géométries ambiguës et validité des poses contrôlée | Le gain de précision conditionnelle s’accompagne d’une baisse de couverture globale en géométrie presque alignée |
| Chaud/froid sans GPS | Références numériques en repère local, actions fortes et abstentions exercées | Les petites variations peuvent tromper le guidage. Aucun trajet terrain ajouté |

## État v1.2 par exigence

| Exigence | Niveau établi en v1.2 | Preuve et limite |
|---|---|---|
| 1. Carte SDR et observation passive | Intégrée et validée physiquement sur B200mini | UHD RX2, acquisition en cours vérifiée au navigateur et archivage sélectif. Pluto préservée, test physique indépendant inchangé. Campagne (`validation/v12-20261224T230707Z/`, preuve privée) |
| 2. Wi-Fi et GNU Radio | Intégrés, validation physique partielle | Douze captures GNU Radio et interface native concurrente à 5 220 MHz. La largeur de 80 MHz vient du système et la tranche analysée couvre 785 kHz. Aucune largeur intégrale 20/40/80 MHz mesurée. Contrôles (`validation/v12-wifi/RESULTATS.md`, preuve privée) |
| 3. Largeur, puissance, durée et fréquence | Testé numériquement et validé en rejeu ciblé | Vingt largeurs à 99 % sur paquets BLE marqués. CFO relatif à l’horloge du récepteur. Les valeurs dBm absolues SDR restent indéterminées. Métrologie (`validation/v12-rf/README.md`, preuve privée) |
| 4. Bluetooth annonce, découverte et liaison | Annonces validées physiquement, liaison partielle | 22 paquets physiques de balise et 0 marqueur dans 12 fenêtres OFF. La preuve Classic/LE connecté exige un partenaire et une trace indépendante. |
| 5. Sauts de fréquence | Intégré, preuves numériques et observations spectrales partielles | Les transitions observées restent sans attribution de liaison. Le débit et les profils alternants ne couvrent pas simultanément la bande Bluetooth entière. |
| 6. Antennes et ROS | Intégré pour le profil, validé physiquement au port RX2, métrologie bloquée par matériel | La réception avec profil inconnu est possible. S11, ROS, diagramme et gain absolu restent sans preuve instrumentale. |
| 7. Trilatération et zone progressive | Intégrées et testées numériquement | La carte s’abstient sans distances calibrées. Des positions de terrain mesurées indépendamment et une calibration sont nécessaires. |
| 8. Chaud/froid sans GPS | Intégré et testé numériquement | Acquisition stationnaire avec abstention cohérente. Un trajet contrôlé et une même source identifiable restent nécessaires. |
| Observation LTE et trafic normal | Intégrés au protocole, validation physique spectrale partielle | Quatre tranches nouvelles à 4 Méch/s et corrélation PSS en rejeu. Les quatre restent UNKNOWN. ICMP Freebox réalisé, 72 réponses. La 4G réelle reste à vérifier. |
| Géoréférencement et transmission | Carte et position validées physiquement. Reconnexion testée localement | CoreLocation, HTTPS authentifié de résultats en cours d’acquisition et reprise sur banc. Le test transport de bout en bout sur un autre appareil reste ouvert. |
| Caméra facultative | Intégrée et testée logiciel | Caméra intégrée inventoriée. Une scène autorisée et un déclenchement utilisateur sont nécessaires à la preuve physique. Détection humaine visuelle indisponible. |

## Validation intégrée v1.2

Le B200mini RX2 est resté connecté pendant les 1800,1 s observées. La recherche a publié 6 198 fenêtres réelles et couvert 87,13 % du temps par acquisition I/Q. Les profils de réception alternaient. TorchSig a exécuté 36 inférences MPS et le décodeur a compté 66 annonces BLE à CRC valide. Ces comptages ambiants ne constituent pas une mesure de précision de l’IA, de rappel BLE ou du nombre d’appareils. L’arrêt est confirmé côté navigateur et API. endurance-summary.json (`validation/v12-20261224T230707Z/endurance-summary.json`, preuve privée)

L’intervalle d’archivage, borné par le lancement et le reçu d’arrêt, contient 665 fichiers I/Q à SHA-256 vérifié et 5 534 fenêtres dont seules les mesures dérivées et le reçu sont conservés. Les compteurs du dernier relevé en activité et ceux du manifeste ont des bornes différentes. Les fichiers I/Q retenus représentent 1,39 Go. L’espace libre est passé de 6,50 à 4,52 Gio. La première tentative complète avait atteint le plafond de dossiers après 266 s. La mesure finale utilise un plafond explicite de 22 000 et une rétention de référence à 1/16. receiver-archive.json (`validation/v12-20261224T230707Z/receiver-archive.json`, preuve privée) · iq-manifest.csv (`validation/v12-20261224T230707Z/iq-manifest.csv`, preuve privée)

Score historique de 78,475 %. La longueur de l’essai confirme l’endurance de la version actuelle. Les points relevant d’une vérité terrain indépendante conservent le niveau indiqué dans la matrice.

## DORaM FINAL · clôture par exigence

| Exigence | Preuve retenue | Validation physique restante |
|---|---|---|
| SDR et GNU Radio | REAL, RX2, spectre et waterfall. 30 min d’endurance historique, démarrage et arrêt contrôlés dans FINAL. | Toute nouvelle configuration de récepteur requiert ses propres mesures. |
| Wi-Fi, largeur et puissance | REAL, 72/72 réponses de la passerelle sur essais appariés, observations spectrales partielles et puissance relative. | Acquisition sur toute la bande utile et puissance absolue étalonnée. |
| Bluetooth, annonces et connexion | REAL et REPLAY, balise expérimentale et annonces à CRC vérifié. | Protocole comparatif sur trafic connecté et Bluetooth Classic avec vérité indépendante. |
| LTE et identification | REPLAY, 10/10 blocs PSS sur référence publique et 0/10 sur un témoin BLE. Quatre essais locaux restent UNKNOWN. | Confirmation sur matériel local et références indépendantes. |
| Antennes | Profils, réception RX2 et saisie instrumentale implémentés. | Mesures S11/ROS sur banc et caractérisation par antenne. |
| Chaud/froid sans GPS | Guidage conditionnel implémenté et testé. | Parcours physiques répétés, mesures comparables et vérité métrique. |
| Trilatération et zone | SIMULATED, 768 essais appariés. Incertitude et abstentions quantifiées. | Référence métrique indépendante et propagation réelle. |
| Carte et acquisition autonome | REAL, démarrage sans dessin, B200mini et repérage de planification, Chrome ordinateur et mobile. | Déplacement instrumenté et vérification sur un autre client autorisé. |

La matrice détaillée antérieure et son score de **78,475 %** restent la base de conformité. [Comparaisons, preuves et hypothèses](DORAM_FINAL_CONTRIBUTIONS.md)
