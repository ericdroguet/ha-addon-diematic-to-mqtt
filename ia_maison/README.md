# IA Maison V2 — Régulation
Version 0.2.4.15-pilot.1 issue de la branche d’observation 7e72aa8.
Le démarrage est manuel et les deux autorisations sont désactivées par défaut.
Le point d’entrée pilot.py utilise le coordinateur réel, son journal persistant
et le contrôle de propriété avant restitution. Les modules de simulation restent
hors du chemin de commande. La source Icon conserve sa qualification en régime
stable et requiert de nouvelles preuves après une anomalie.

## Mise en service
Configurer le programme de jour continu et les profils thermiques Danfoss locaux
au format JSON dans profile_seed pour le premier démarrage. Aucun secret.
Vérifier que les deux anciens pilotes sont au repos, arrêtés et en démarrage
manuel. enabled permet les corrections locales de 0,5 °C sur le créneau courant,
pour 20 minutes au maximum avant demande de restitution. trial permet une seule
baisse du circuit de 23 à 22,5 °C dans les 24 heures suivant activation.
Le pont doit annoncer une garde version 2. Il demande le retour à 23 °C
au plus tard après 90 minutes. Bus, régime et priorité sanitaire peuvent
différer l'exécution. Aucun pilotage du Wilo, de l’ECS, des têtes retirées
ou de la chaudière en dehors de la consigne de jour C.
Vérifier les lectures, la session et les reçus via /api/status/house_control.

## Repli
Laisser les anciens pilotes arrêtés. Mettre enabled et trial à false puis
redémarrer ce pilote. Vérifier la restitution des dérogations et du circuit,
la session idle, les incidents et les propriétaires avant de l’arrêter.
Un arrêt brutal ne garantit pas la restitution des dérogations locales.
Ne jamais effacer le journal pour renouveler un essai. Les historiques
des anciennes applications restent dans leurs volumes propres.
Validation locale par python -m py_compile *.py et python -m unittest -v.
