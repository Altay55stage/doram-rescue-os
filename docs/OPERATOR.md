# Guide opérateur

1. Lancez `./doram start`, puis ouvrez `/rescue-os.html`.
2. Consultez les six états en haut de la carte. Vérifiez le SDR et la position. Un profil d’antenne connu améliore l’interprétation et reste facultatif pour une observation générale.
3. Définissez un périmètre si la mission l’exige. Il représente la zone choisie par l’opérateur.
4. Cliquez sur **Démarrer la recherche**. Les observations admissibles s’affichent lorsque les capteurs fournissent les données requises.
5. Ouvrez un relevé pour consulter sa provenance. La position et la précision affichées décrivent le récepteur pendant la fenêtre associée.
6. Ouvrez **Réglages** pour le spectre et le waterfall. Une source identifiable et des mesures comparables à des positions distinctes sont nécessaires au **Chaud/froid**. Une estimation de distance demande un étalonnage ou une référence justifiée.
7. Cliquez sur **Arrêter**. Le serveur peut rester joignable pour les diagnostics. Fermez-le avec `./doram stop` après la session.

Une observation d’énergie, un paquet vérifié et une estimation spatiale représentent trois niveaux d’information distincts. La carte ne compte pas les personnes. Une absence de données peut venir de la radio, de la permission, du transport, de la position ou d’une source silencieuse.

Le serveur écoute sur `127.0.0.1` par défaut. Les petites cartes de fond viennent d’OpenStreetMap. L’affichage distant et les services de routage impliquent des conditions d’accès et de confidentialité distinctes.
