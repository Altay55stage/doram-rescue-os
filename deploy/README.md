# Déploiement local Linux

Le service reste sur l'adresse de boucle locale configurée par l'API. Il n'expose aucun accès réseau par défaut. Le lancement manuel `./doram start` reste recommandé pour la première validation.

Sur Linux avec systemd et les dépendances déjà installées :

```sh
DORAM_PYTHON=/chemin/vers/python3 ./deploy/install-service.sh
systemctl --user status doram
journalctl --user -u doram -f
systemctl --user stop doram
```

L'installateur crée uniquement une unité utilisateur et la démarre. Il ne demande pas sudo et ne modifie pas Conda/UHD. Les chemins contenant des espaces sont échappés dans l'unité. Le service utilise directement `apps/api/server.py` au premier plan, avec redémarrage après erreur, masque de permissions 0077 et plafond mémoire de 768 Mo. Ajuster ce plafond à la machine cible et aux essais réels avec `systemctl --user edit doram`.

La persistance après fermeture de session dépend de la politique systemd de la machine; le mode linger est une décision d'administration distincte. Pour supprimer le service : arrêter, désactiver, puis supprimer `~/.config/systemd/user/doram.service` et recharger les unités. Les captures restent en place.

Le superviseur `services/edge-agent/edge_agent.py --once` vérifie seulement l'API locale. En mode continu il écrit facultativement un fichier de santé, borne les réponses à 4 Mo et s'arrête sur SIGINT/SIGTERM. Il ne constitue pas un test RF.
