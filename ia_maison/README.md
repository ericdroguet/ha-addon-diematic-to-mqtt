# IA Maison V2 — observation séparée

Paquet 0.2.4.15-phase.3 préparé à partir du candidat 8961d979. Ce répertoire
contient le code du coordinateur nécessaire aux calculs et aux tests. L'unique
point d'entrée du conteneur est `observer_only.py`. Il ne lance jamais le
pilote. Le démarrage de l'application et l'activation de l'observation sont
distincts. Les deux sont désactivés à l'installation.

## Fonctionnement

Configurer localement `circuit_c_schedule` avec le programme C existant,
`v2_secondary_rooms` avec les seules pièces secondaires validées et
`inhibited_boost_rooms` avec les exclusions locales. Choisir
`v2_observation_enabled: true`, puis démarrer l'application. Aucun paramètre
ne permet une écriture de chauffage ou un réarmement.

L'observateur lit le cache de Home Assistant toutes les 60 secondes et
récupère les dates de publication manquantes via un seul rendu local si
nécessaire. Il utilise Danfoss et Icon. Les prévisions de zone Open-Meteo
sont actualisées au plus une fois toutes les 30 minutes en fonctionnement
continu, sans télétransmission de mesures de la maison. Les cycles observés
et les matinées se construisent à partir du démarrage.

L'interface Ingress expose la page de comparaison et les états en lecture
seule. Vérifier `/api/status` et la progression de `samples`. Une proposition
reste une hypothèse. Le résultat réel et les autorisations de l'autre
application ne sont pas accessibles à travers le cache HA. Aucun résultat
n'est déduit d'un simple changement de consigne. Lorsqu'une intervention
du pont est observée, la comparaison se suspend. Les observations et le
journal des transitions restent locaux à cette application.

## Validation et arrêt

`python -m py_compile *.py` puis `python -m unittest -v`. Les tests du
coordinateur historique s'exécutent exclusivement sur des fixtures.
Les tests `test_observer_only*.py` vérifient l'absence de transport de
commande et la séparation des API. Construire depuis ce répertoire avec
`docker build .`. L'arrêt de cette application suffit pour mettre fin à
l'observation, sans redémarrage du pilote. Conserver ses données pour
retrouver l'historique lors de la prochaine session.
