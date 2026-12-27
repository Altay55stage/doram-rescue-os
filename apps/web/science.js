/* Scientific explanations checked against the implemented Python paths.
 * This module renders reference content only: no capture, network or simulation.
 */
(function (global) {
  'use strict';

  const formula = (label, expression) => `<div class="formula" role="math" aria-label="${label}">${expression}</div>`;
  const tag = (text) => `<span class="evidence-tag">${text}</span>`;

  function render() {
    return `<div class="science-page">
      <section class="science-intro" aria-labelledby="science-purpose">
        <h2 id="science-purpose">Du signal reçu à une zone à vérifier</h2>
        <p>DORaM cherche à aider une équipe de secours à réduire une zone de recherche. Le récepteur écoute l’activité radio. Le logiciel repère des événements, conserve leur contexte et prépare leur rapprochement avec le déplacement du capteur.</p>
        <ol class="research-flow">
          <li><strong>Détecter</strong><span>Repérer une énergie au-dessus du bruit. Réception et traitement implémentés.</span></li>
          <li><strong>Associer</strong><span>Vérifier que plusieurs observations concernent la même source. Une fréquence commune ne suffit pas.</span></li>
          <li><strong>Localiser</strong><span>Croiser des positions et des directions étalonnées. Calcul disponible ; validation terrain à réaliser.</span></li>
          <li><strong>Confirmer</strong><span>Faire vérifier la zone par un moyen indépendant. La radio seule ne confirme aucune personne.</span></li>
        </ol>
        <p class="science-note"><strong>Mesure réelle, calcul et scénario restent distincts.</strong> La démo illustre l’objectif sur un terrain fictif. Elle ne constitue ni une localisation obtenue par le matériel, ni une preuve de performance.</p>
      </section>

      <section class="science-note" aria-labelledby="sector-loop-title">
        <h2 id="sector-loop-title">Écouter, solliciter, revisiter</h2>
        <p>Le scénario visé est une <strong>recherche par secteurs qui se recouvrent</strong>. Le drone parcourt un secteur, écoute et note les événements avec sa position et l’heure. Il passe au secteur voisin, puis revient en priorité là où des indices compatibles se recoupent. Le parcours s’adapte aux observations ; il ne suit pas seulement une ligne vers une cible déjà connue.</p>
        <p><strong>Le recoupement propose une zone à inspecter.</strong> Il ne prouve ni une source unique ni une personne : plusieurs appareils, les réflexions et les périodes de silence peuvent produire des observations proches. Une absence de signal ne permet pas d’exclure une personne. Le temps réellement écouté et les bandes non observées doivent accompagner chaque passage.</p>
        <ul>
          <li><strong>Écoute spontanée :</strong> réception SDR et découverte Bluetooth native disponibles. Les événements conservent leur origine ; l’identité et la distance restent inconnues sans éléments supplémentaires.</li>
          <li><strong>Sollicitation conditionnelle :</strong> un scan BLE actif peut demander une réponse à un appareil qui annonce déjà de manière compatible. La découverte native peut utiliser les requêtes ordinaires de l’OS, mais DORaM ne prouve pas qu’une annonce précise vient d’une de ses requêtes. Un scan Wi-Fi fait surtout répondre les points d’accès ; il ne réveille pas tous les téléphones. La phase active de la démo reste <strong>simulée</strong> et n’ajoute aucune émission radio réelle.</li>
          <li><strong>Revisite et apprentissage :</strong> un premier classificateur léger est implémenté et entraîné sur des signaux <strong>SIMULATED</strong> pour distinguer des événements contrôlés du bruit. Cela ne reconnaît ni les personnes ni un modèle de téléphone et ne remplace pas l’association de source. Cette base doit être comparée au CFAR sur des sessions réelles étiquetées avant tout usage terrain.</li>
        </ul>
        <p>Les dépôts <a href="https://github.com/TorchDSP/torchsig" target="_blank" rel="noopener noreferrer">TorchSig</a> (génération et augmentation de signaux complexes) et <a href="https://github.com/brysef/rfml" target="_blank" rel="noopener noreferrer">RFML</a> (recherche en classification radio) donnent des pistes ; <strong>ils ne sont pas installés ici</strong>. Le décodeur gr-ieee802-11, lui, est installé pour des essais hors ligne, avec ses limites détaillées ci-dessous.</p>
        <p><strong>Modèle préentraîné intégré au backend :</strong> le poids officiel <a href="https://github.com/TorchDSP/torchsig-models/releases/tag/v1.0.0" target="_blank" rel="noopener noreferrer">TorchSig Models YOLO11n wideband v1.0.0</a> est installé et vérifié par empreinte SHA-256. Il analyse les 262 144 premiers échantillons d’une capture enregistrée dans un environnement CPU séparé. Il propose des régions temps/fréquence et un score non calibré ; ce score ne mesure aucune probabilité de présence humaine. Son préentraînement est synthétique et ses performances sur notre récepteur restent à évaluer. L’analyse est accessible dans <a href="#rescue">Carte et secours</a>.</p>
        <p>Références : <a href="https://www.bluetooth.com/bluetooth-le-primer/" target="_blank" rel="noopener noreferrer">Bluetooth SIG : annonces et scan</a>, <a href="https://github.com/bluez/bluez/wiki/MGMT" target="_blank" rel="noopener noreferrer">BlueZ : découverte</a>, <a href="https://www.cisco.com/c/en/us/support/docs/wireless-mobility/80211/200527-Fundamentals-of-802-11-Wireless-Sniffing.html" target="_blank" rel="noopener noreferrer">Cisco : trames et découverte Wi-Fi</a>. Cette boucle est un objectif expérimental, pas encore un pilote automatique DJI validé.</p>
      </section>

      <div class="science-grid">
        <article class="formula-card" aria-labelledby="formula-spectrum">
          ${tag('Traitement des échantillons SDR')}
          <h3 id="formula-spectrum">Retirer le décalage, puis regarder les fréquences</h3>
          <p>Chaque échantillon complexe contient deux composantes : <strong>x[n] = I[n] + jQ[n]</strong>. On retire la moyenne du bloc sur une copie d’analyse, puis on applique une fenêtre de Hann avant la transformée de Fourier.</p>
          ${formula('Soustraction de la moyenne et puissance moyenne par case FFT', 'x<sub>c</sub>[n] = x[n] − (1/N) Σ<sub>m=0…N−1</sub> x[m]<br>P[k] = moyenne<sub>b</sub> {|FFT(w · x<sub>c,b</sub>)[k]|² / (Σ<sub>n</sub> w[n])²}')}
          <details><summary>Paramètres et sens de la formule</summary>
            <p><strong>N = 1 024</strong> par défaut. La fenêtre est w[n] = ½ − ½ cos(2πn/(N−1)). Les blocs complets ne se chevauchent pas ; leur puissance est moyennée selon le principe de Welch. Les I/Q bruts ne sont pas modifiés.</p>
            <p>La normalisation du code est le carré de la somme de la fenêtre. L’axe vertical représente une <strong>puissance numérique relative par case FFT</strong>, pas une densité en dBm/Hz. La largeur d’une case vaut Δf = f<sub>s</sub>/N, soit environ 977 Hz à 1 MS/s.</p>
            <p>Source : <code>services/signal-processing/weak_signals.py</code>. Les petites zones centrales et les bords sont exclus du déclenchement pour limiter certains artefacts du récepteur ; un signal peut donc être manqué dans ces zones.</p>
          </details>
        </article>

        <article class="formula-card" aria-labelledby="formula-power">
          ${tag('Niveau numérique mesuré')}
          <h3 id="formula-power">Lire la puissance sans inventer des mètres</h3>
          <p>Le niveau RMS résume l’énergie des échantillons reçus. Il permet de comparer des captures à configuration identique. Il n’identifie pas leur émetteur.</p>
          ${formula('Puissance relative RMS des échantillons complexes', 'RMS = √[(1/M) Σ<sub>n=0…M−1</sub> |x[n]|²]<br>L<sub>rel</sub> = 20 log<sub>10</sub>(RMS) = 10 log<sub>10</sub>[(1/M) Σ |x[n]|²]')}
          <details><summary>Pourquoi le niveau ne donne pas la distance</summary>
            <p>M est le nombre d’échantillons. Le niveau est référencé à l’échelle numérique du récepteur ; <strong>ce n’est pas une puissance RF étalonnée en dBm</strong>. Un niveau moins négatif correspond à davantage d’énergie numérique reçue à réglages constants.</p>
            <p>Le gain, l’antenne, son orientation, les obstacles, les réflexions et la puissance de l’émetteur modifient le résultat. Augmenter le gain ne prouve pas une meilleure portée.</p>
            <p>Source : <code>continuous_rx.py</code> calcule le RMS ; <code>live_monitor.py</code> expose <code>power_dbfs_rms</code>. Le SDR et la découverte Bluetooth native sont deux capteurs distincts : leurs nombres et leurs unités ne sont pas fusionnés en un compteur de personnes.</p>
          </details>
        </article>

        <article class="formula-card" aria-labelledby="formula-detection">
          ${tag('Détecteur de candidats énergétiques')}
          <h3 id="formula-detection">Comparer au bruit local et conserver les rafales</h3>
          <p>Un pic se compare à ses fréquences voisines, pas à un seuil absolu valable partout. Le détecteur combine moyenne, persistance et maximum bref.</p>
          ${formula('Excès relatif au bruit local et intégration temporelle', 'F<sub>t</sub>[k] = max(médiane<sub>locale</sub>(P<sub>t</sub>)[k], B<sub>t</sub>[k])<br>E<sub>t</sub>[k] = 10 log<sub>10</sub>(P<sub>t</sub>[k] / F<sub>t</sub>[k])<br>J<sub>t</sub> = 0,75 J<sub>t−1</sub> + 0,25 P<sub>t</sub>')}
          <details><summary>Seuils réellement présents dans le code</summary>
            <p>Le CFAR local utilise <strong>48 cases d’apprentissage</strong> : 24 de chaque côté, avec 4 cases de garde par côté. Le bruit historique est B<sub>t</sub> = 0,9 B<sub>t−1</sub> + 0,1 médiane<sub>locale</sub>(P<sub>t</sub>). Il est initialisé avec le premier bloc.</p>
            <ul>
              <li><strong>Moyenne :</strong> excès E ≥ 6 dB.</li>
              <li><strong>Persistance :</strong> score d’évidence au moins 2 ; excès intégré ≥ 4,5 dB à l’entrée, puis ≥ 3,5 dB pour rester actif.</li>
              <li><strong>Rafale :</strong> maximum des fenêtres FFT ≥ 16 dB au-dessus du même plancher.</li>
            </ul>
            <p>Le score monte d’un cran lorsque E ≥ 4,5 dB, sinon il descend d’un cran ; ce n’est pas un compteur de téléphones. Lors d’une discontinuité, les échantillons partiels, le score et l’état actif sont réinitialisés. Les moyennes historiques peuvent rester conservées pour ce canal.</p>
            <p>Les candidats sont limités à 0,02 f<sub>s</sub> &lt; |f − f<sub>c</sub>| &lt; 0,44 f<sub>s</sub>. Ces seuils sont des choix de détection, <strong>pas une probabilité de fausse alerte démontrée sur le terrain</strong>. Les tests de tons faibles et de rafales utilisent des entrées simulées. Source : <code>weak_signals.py</code>.</p>
          </details>
        </article>

        <article class="formula-card" aria-labelledby="formula-location">
          ${tag('Calcul spatial conditionnel · terrain non validé')}
          <h3 id="formula-location">Croiser des directions avec leur incertitude</h3>
          <p>Il faut des positions du récepteur et des relèvements étalonnés associés à une même source. La puissance seule et le cap du drone ne fournissent pas ces directions.</p>
          ${formula('Moindres carrés pondérés pour croiser les relèvements', 'p̂ = (AᵀWA)<sup>−1</sup>AᵀWb<br>W<sub>ii</sub> = 1 / max(d<sub>i</sub> σ<sub>θ,i</sub>, 0,01 m)²<br>a<sub>j</sub> = √(5,991 λ<sub>j</sub>(C))')}
          <details><summary>Géométrie, ellipse et conditions d’utilisation</summary>
            <p>Le repère est local en mètres. Un angle θ se mesure dans le sens horaire depuis le nord. La ligne i de A est (cos θ<sub>i</sub>, −sin θ<sub>i</sub>) et b<sub>i</sub> = A<sub>i</sub> · p<sub>i</sub>, où p<sub>i</sub> est la position du récepteur.</p>
            <p>d<sub>i</sub> est la distance entre p<sub>i</sub> et l’estimation courante ; σ<sub>θ,i</sub> est exprimé en radians. Les poids sont recalculés pendant cinq itérations. Les géométries presque parallèles, les intersections derrière un relèvement et les résidus trop incohérents sont rejetés.</p>
            <p>La covariance initiale est C = (AᵀWA)<sup>−1</sup>, puis elle est multipliée par max(1, χ² réduit). Le module de mission ajoute max(σ<sub>position</sub>²) sur les deux axes. Les λ<sub>j</sub> sont les valeurs propres de cette covariance ; a<sub>j</sub> sont les <strong>demi-axes</strong> de l’ellipse dite à 95 %.</p>
            <p>Cette ellipse est conditionnelle aux erreurs déclarées et au modèle. Sa couverture n’a pas été validée en vol. La mission demande au moins trois positions distinctes, une base d’au moins un mètre et des temps croissants. Une mesure radio n’est associée qu’à une position distante d’au plus une seconde du milieu de sa fenêtre de réception.</p>
            <p>Sources : <code>localization_engine.py → triangulate</code> et <code>mission_evidence.py</code>. Un résultat spatial représente une <strong>zone radio à inspecter</strong>, avec présence humaine inconnue.</p>
          </details>
        </article>

        <article class="formula-card" aria-labelledby="formula-distance">
          ${tag('Étude de référence · modèle soumis à étalonnage')}
          <h3 id="formula-distance">Étudier une tendance, puis seulement une distance conditionnelle</h3>
          <p>Le module d’étude compare un lissage, une pente robuste et un filtre de Kalman scalaire sur les niveaux d’une source témoin. Ce filtre suit une puissance, pas la trajectoire d’une personne.</p>
          ${formula('Lissage du niveau et modèle conditionnel de distance', 'L̄<sub>t</sub> = 0,35 L<sub>t</sub> + 0,65 L̄<sub>t−1</sub><br>d̂ = d<sub>0</sub> · 10<sup>(L<sub>0</sub> − L̂)/(10η)</sup>')}
          <details><summary>Quand la formule de distance est-elle autorisée ?</summary>
            <p>L<sub>0</sub> est un niveau de référence mesuré à la distance d<sub>0</sub>. η est l’exposant de propagation étalonné et L̂ le niveau filtré. Le calcul n’est disponible que pour une <strong>source contrôlée</strong>, avec une calibration complète déclarée dans la même configuration et une incertitude positive.</p>
            <p>Dans le filtre scalaire, V<sup>−</sup> = V + 0,5, K = V<sup>−</sup>/(V<sup>−</sup> + max(σ², 1)), L̂ ← L̂ + K(L − L̂) et V ← (1 − K)V<sup>−</sup>. Les variances sont en dB² ; ce n’est pas un filtre de position.</p>
            <p>La pente robuste est la médiane des pentes entre paires d’observations, sur au plus 100 points récents. Une puissance qui augmente peut venir d’une rotation d’antenne ou d’une réflexion : elle ne prouve pas qu’une personne se rapproche.</p>
            <p>Sans calibration exploitable, la distance reste inconnue. Même avec calibration, l’environnement peut invalider le modèle. Cette relation n’est donc pas utilisée pour placer automatiquement les téléphones inconnus sur la carte. Source : <code>localization_engine.py → track</code>.</p>
          </details>
        </article>
      </div>

      <section class="science-references" aria-labelledby="science-references-title">
        <h2 id="science-references-title">Ce que nous reprenons des rapports et des outils ouverts</h2>
        <p>Les pages ci-dessous sont les pages physiques des PDF. Les rapports donnent des pistes et des limites ; ils ne certifient pas les performances de cette version.</p>
        <ul>
          <li><strong>Guillaume Greder :</strong> <cite>Rapport-Greder-Guillaume.pdf</cite>, p. 33–36 : traitement central, FFT, maximum et moyenne ; p. 37–41 : émissions espacées et limites du RSSI.</li>
          <li><strong>Lina El Amrani :</strong> <cite>Rapport_stage_Lina_EL_AMRANI.pdf</cite>, p. 5–6 : captures et activité LTE, sans identification précise depuis le spectre ; <cite>documentation_stage_lina_el_amrani.pdf</cite>, p. 3–4 : lecture continue d’une capture de trames.</li>
          <li><strong>Ugo Chassignol :</strong> <cite>Chassignol_Ugo_Rapport_de_stage_Final-1.pdf</cite>, p. 6–9 : services automatiques, scans et perspectives GNSS/caméra. Les lignes d’un scan ne comptent pas toutes les personnes.</li>
          <li><a href="https://github.com/Leaflet/Leaflet" target="_blank" rel="noopener noreferrer">Leaflet sur GitHub</a> sert à l’affichage interactif de la carte. La carte ne crée aucune mesure radio.</li>
          <li><a href="https://github.com/bastibl/gr-ieee802-11/tree/maint-3.10" target="_blank" rel="noopener noreferrer">gr-ieee802-11</a> et <a href="https://github.com/bastibl/gr-foo/tree/maint-3.10" target="_blank" rel="noopener noreferrer">gr-foo</a> fournissent le décodeur Wi-Fi local installé. Le graphe a été exécuté hors ligne sur du bruit simulé ; aucune trame réelle positive n’a été validée. Son entrée OFDM complète exige 20 MS/s ; les tranches live de 1 MS/s ne suffisent pas.</li>
        </ul>
        <p class="science-note">Pour les comptes rendus exportables et leurs métadonnées, ouvrir <a href="#reports">l’espace Rapports</a>. La trace de relecture des quatre PDF est conservée dans <code>docs/REPORTS_WEAK_SIGNALS_REVIEW.md</code> du projet.</p>
      </section>
    </div>`;
  }

  global.DoramScience = Object.freeze({ render });
})(window);
