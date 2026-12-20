# IA Maison V2 — observation séparée

Paquet 0.2.4.15-phase.5 issu de 7e72aa8. Ce répertoire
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

## 0.2.4.15-phase.5 — un seul relevé Icon

Base `7e72aa8`. L’application accepte dès le premier relevé natif valide
la température ambiante du salon TV. La fenêtre de fraîcheur est de 15 minutes.
Après une perte de mesure ou d’autorité, le relevé doit être publié après
l’incident. Un saut de plus de 0,6 °C impose six minutes de stabilité entre
publications et une amplitude cohérente. Relire le cache ne prouve aucune
durée de déficit. Le journal conserve les anciens motifs historiques.

La qualification de la sonde ne déclenche aucun ordre à elle seule.
Les critères de confort, de renouvellement des mesures des pièces, de
circulation, de cycles et de priorité sanitaire restent en place.
Les tests synthétiques vérifient le démarrage, la reprise après interruption,
les valeurs incohérentes et les cadences de 305 à 318 secondes.
La première évaluation favorable du scénario stable arrive à 45 minutes.

Mettre à jour l’application Observation en conservant ses options et son
volume. Vérifier la première collecte et `control: false`. Pour revenir
à la phase 3, restaurer uniquement cette application depuis sa sauvegarde.

## Circuit C et ballon électrique indépendant
Le circuit C accepte les cycles de chauffage seul, quel que soit le statut
du ballon électrique séparé, y compris si sa télémétrie manque. Cela concerne
la référence, les interruptions brèves et les comparaisons de fioul. Les
cycles mixtes, sanitaires ou à priorité chaudière inconnue restent exclus.
Aucun ordre au ballon. La télémétrie et les comparaisons Wilo restent inchangées.
Tester avec python -m unittest -v. Mise à jour uniquement au repos après
accord, sauvegarde préalable et repli par restauration de cette application.
