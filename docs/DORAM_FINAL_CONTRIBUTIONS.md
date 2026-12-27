# DORaM Rescue OS FINAL

Projet de recherche d’Altay Çevik, supervisé par François Spies à l’UFR STGI de Montbéliard.

## Contributions et résultats

DORaM combine une acquisition horodatée, des règles d’abstention et une carte qui expose l’origine des indices. Les comparaisons ci-dessous isolent quatre choix algorithmiques sur des entrées appariées. Les références numériques sont distinctes des données utilisées pour l’implémentation ou la calibration déclarée. Les conclusions sont limitées aux conditions testées.

| Question | Référence classique | Méthode évaluée | Résultat et contrepartie | Preuve |
|---|---|---|---|---|
| Protéger la continuité d’observation | Rotation fixe entre profils | Repli et temporisation selon la qualité, politique déployée | Sur 16 paires de scénarios de 300 s par condition, +4,35 points de couverture temporelle médiane en panne intermittente et +5,85 en panne prolongée à 10 Méch/s. En panne intermittente, les occasions rapides compatibles passent de 13 à 1 en agrégé. Régime sain équivalent. | SIMULATED, temporisations issues de campagnes réelles. Protocole (`validation/final-scheduling-innovation/README.md`, preuve privée) |
| Limiter les détections RF hors domaine | FFT Hann commune, seuil fixe, largeur à 99 % | Garde-fous de validité et persistance temporelle | 120 entrées appariées sur CW, GFSK, QPSK et OFDM. Largeurs publiées hors domaine de 40 à 0, publications valides de 72/72 à 44/72. Erreur absolue médiane identique de 4,028 kHz sur 44 cas communs. F1 temporel de 0,892 à 0,876. | SIMULATED, quatre familles et quinze conditions. Protocole (`validation/final-rf-innovation/README.md`, preuve privée) |
| Réduire les fausses alertes de l’IA | DSP seul ou TorchSig seul | Accord spatial et temporel DSP–TorchSig | 80 fenêtres annotées. F1 de 31,12 % (DSP), 35,59 % (TorchSig) et 79,49 % (accord). Écart de +48,37 points par rapport au DSP, IC bootstrap descriptif à 95 % [+37,39 ; +56,55]. Faux positifs de 289 à 14, faux négatifs de 12 à 18. Médianes de 9,73, 21,48 et 31,63 ms. | SIMULATED analysé sur MPS réel, deux exécutions. Protocole (`validation/final-ai-innovation/README.md`, preuve privée) |
| Localiser malgré des mesures de qualités différentes | Trilatération par moindres carrés non pondérés | Pondération, propagation de l’incertitude et contrôle d’admissibilité | 768 essais numériques appariés. Dans le cas hétéroscédastique, RMSE de 1,251 à 0,656 m et couverture de 92,19 % à 100 %. Aire médiane de 6,35 à 14,91 m². Dans les 64 cas de forte réflexion, 29 abstentions et 35 zones publiées qui manquent la cible. | SIMULATED, vérité terrain et calibration numériques indépendantes. Protocole (`validation/final-fusion-innovation/README.md`, preuve privée) |

Le modèle TorchSig utilisé classe des régions d’activité. La compatibilité du modèle est vérifiée avec son format d’entrée. L’accord DSP–IA est évalué comme une option de précision, avec perte de rappel et coût supplémentaire. La précision sur des émissions physiques annotées reste ouverte. Les comparaisons d’ordonnancement ne constituent pas une mesure RF appariée. Les résultats identifient un compromis entre continuité et occasions de traitement rapide.

## Validation réelle de l’expérience utilisateur

Sur Chrome 1 440 × 900 et 390 × 844, démarrage d’une mission avec un clic et sans dessin, observations B200mini réelles, périmètre commun de 350 m dans les deux vues, tracé facultatif, restauration du périmètre proposé et arrêt propre avec récepteur connecté. La valeur par défaut est 250 m et l’opérateur peut la régler de 25 à 5 000 m avant le démarrage. La réception peut partir en l’absence de position, auquel cas la proposition attend un point disponible. Le périmètre logistique est indépendant des points mesurés, de la couverture RF et des estimations de source. Reçu du parcours (`validation/final-20261225T134555Z/browser-validation.json`, preuve privée) · Reçu d’arrêt (`validation/final-20261225T134555Z/stopped.json`, preuve privée)

La campagne RF de 30 min antérieure demeure la preuve matérielle d’endurance. Elle compte 6 198 fenêtres publiées à 87,13 % de couverture temporelle, 66 annonces BLE à CRC valide et 36 inférences MPS. Sur 40 fenêtres compatibles TorchSig archivées, quatre ont été supplantées avant traitement. La disponibilité des profils rapides et l’ancienneté des inférences demeurent des limites. Campagne réelle (`validation/v12-20261224T230707Z/endurance-summary.json`, preuve privée)

## Portée de la validation

Conformité pondérée historique de **78,475 %**. Les nouveaux résultats changent la compréhension des compromis et valident le parcours sans dessin. La chaîne physique de localisation étalonnée, le Bluetooth connecté/Classic sur référence et la réponse instrumentale des antennes restent à valider. Le Wi-Fi de référence est partiel en bande instantanée. Ni une fenêtre RF ni un groupe de paquets ne confirme une présence humaine. [Matrice François Spies](DORAM_OFFICIAL_REQUIREMENTS.md) · [Comparaison des travaux](DORAM_PREVIOUS_WORK_COMPARISON.md) · [Rapport scientifique](DORAM_ULTIMATE_FINAL_REPORT.md)

## Reproduction locale

Les scripts pointent vers des jeux numériques déterministes ou vers des données de référence explicites. Les annexes donnent les commandes, les configurations et les reçus de provenance. Les latences dépendent de la machine. L’exécution MPS requiert les poids déjà documentés et un Mac compatible. Les annexes privées conservent les I/Q, les images de carte et les archives nécessaires aux vérifications autorisées. Le dépôt Git et l’archive source sont préparés pour vérification locale.

## Identifier une signature LTE en rejeu

Le corrélateur PSS sur grille fixe n’a retenu aucun candidat sur la demi-seconde publique TDD LTE. La recherche par blocs de 50 ms et grille de décalage de 5 kHz donne **10/10 blocs candidats** avec la même racine 29 et une cohérence médiane par bloc de 0,392 à 0,451. L’essai utilise la première demi-seconde d’un seul enregistrement à 1,92 Méch/s, en I/Q u8 entrelacé. Sur la même durée du témoin BLE B200mini à CRC vérifié, la recherche par blocs donne **0/10 bloc candidat** et la grille fixe ne retient aucun candidat. Les blocs d’une capture sont dépendants. Les pas de grille et la durée sont exploratoires. Des captures indépendantes sont nécessaires pour estimer la sensibilité et le taux de fausses alertes hors de ce jeu. Le statut des quatre tranches LTE locales reste UNKNOWN. Rejeu et empreintes (`validation/final-20261225T134555Z/lte-comparison.json`, preuve privée) · [Capture et code de référence](https://github.com/JiaoXianjun/rtl-sdr-LTE/tree/037a25f164f17b1a1d82e2eb02285550f50af9b9/scan-capture/frequency-2635-2655MHz)

`python experiments/compare_lte_pss_replay.py fichier-u8 dossier-controle-ble` vérifie les empreintes des deux entrées. Le résultat porte sur la synchronisation publique LTE PSS, avec des excursions de fréquence examinées hors ligne. Le dossier du témoin est celui du premier essai ON du canal 37 dans le reçu BLE. Reçu du témoin (`validation/v12-20261224T230707Z/portable-ble-replay/ble-replay.json`, preuve privée)

## Périmètre de l’étude des outils radio

| Outil | Apport à l’étude | Application dans DORaM |
|---|---|---|
| Aircrack-ng | Distinction entre collecte Wi-Fi, tests actifs et analyse de sécurité. | Référence conceptuelle. Expérience DORaM sur le trafic normal du point d’accès de laboratoire. [Projet](https://github.com/aircrack-ng/aircrack-ng) |
| InjectaBLE | Étude d’attaques sur des connexions BLE établies. | Référence des risques. DORaM n’intègre aucune de ces actions. Détection expérimentale limitée aux annonces validées. [Article](https://scispace.com/pdf/injectable-injecting-malicious-traffic-into-established-61bmbf9kla.pdf) |
| GNU Radio | Chaînage de la réception et du traitement spectral. | Flowgraphs RX et export I/Q maintenus. [Documentation](https://wiki.gnuradio.org/index.php/Guided_Tutorial_Introduction) |
| srsRAN | Liaison RF virtuelle sur ZMQ pour un laboratoire cellulaire isolé. | Perspective de vérité numérique contrôlée. Succès actuel en rejeu PSS sur enregistrement public. [Documentation](https://docs.srsran.com/projects/4g/en/latest/app_notes/source/zeromq/source/index.html) |
