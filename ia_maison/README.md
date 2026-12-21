# IA Maison V2 — Régulation
Mode historique 0.2.4.15-pilot.1 issu de la branche d’observation 7e72aa8.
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

## 0.2.4.15-pilot.2 — mode adaptatif permanent

Avec enabled et adaptive_19_24 activés, trial désactivé, le pilote applique
la régulation adaptative au circuit C de jour. Plage de 19 à 24 °C,
pas de 0,5 °C, référence initiale de 23 °C. Ces valeurs ne changent pas
les objectifs des pièces. Les autorisations de ce mode ne sont pas temporisées.
Le mode historique décrit plus haut reste disponible sur une installation
distincte ou vierge. Ne jamais associer les deux modes.

Le pilote reprend uniquement une autorisation antérieure inutilisée, au repos.
Les ordres step du pont sont relus et attribués. La perte de confort en essai
déclenche une demande de retour au palier précédent. Le programme natif, les
changements manuels et la priorité sanitaire restent prioritaires. Le pont
ne programme pas de restitution indépendante pour step. En cas d'arrêt du
pilote, la dernière consigne peut persister. Après reprise, le journal permet
le repli des essais interrompus sous réserve de propriété confirmée.
En cas de perte du pont, vérifier sur place avant toute reprise.
Pour retirer le mode, attendre la fin de toute action et des retours locaux,
vérifier la consigne physique, arrêter le pilote puis rétablir manuellement
la référence 23 °C si nécessaire. Conserver les journaux. Ne pas réactiver
l'ancien pilote sur un palier détenu par la V2.

## 0.2.4.15-pilot.3 — un seul relevé Icon

Base `0d5af5b`. L’application accepte dès le premier relevé natif valide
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

Mettre à jour au repos, sans commande ou restitution en cours et sans
palier détenu. Conserver les options et le journal. Vérifier la session,
la consigne lue et `adaptive_circuit.ambient_source_status` dans la décision.
Pour revenir à pilot.2, attendre aussi le repos complet et restaurer cette
application seule depuis sa sauvegarde. Ne jamais restaurer un journal
ancien sur une action en cours.

## 0.2.4.15-pilot.4 — affichage de l’évaluation
Base dded193. La carte et le journal affichent « Évaluation en cours »
pendant la constitution de la référence du circuit C. Les délais indiqués
sont les critères du moteur, sans estimation du temps restant. La décision
brute, les protections et les ordres restent inchangés. Tester avec
`python -m unittest -v`. Mettre à jour au repos après autorisation.
Repli au repos vers la sauvegarde pilot.3 en conservant les journaux.

## Circuit C et ballon électrique indépendant
Le circuit C accepte les cycles de chauffage seul, quel que soit le statut
du ballon électrique séparé, y compris si sa télémétrie manque. Cela concerne
la référence, les interruptions brèves et les comparaisons de fioul. Les
cycles mixtes, sanitaires ou à priorité chaudière inconnue restent exclus.
Aucun ordre au ballon. La télémétrie et les comparaisons Wilo restent inchangées.
Tester avec python -m unittest -v. Mise à jour uniquement au repos après
accord, sauvegarde préalable et repli par restauration de cette application.

## 0.2.4.15-pilot.6 — reprise du circuit C en mode continu

Base GitHub 2b8f7492. Le pilote continu Icon/Danfoss évalue la circulation C
pendant la charge sanitaire, sans agir sur la priorité Diematic. Il exige
l'état connu de la pompe ECS, une pompe C active, un débit validé, une
température de départ suivant sa cible et une relecture avant tout nouvel
ordre. Les cycles mixtes restent exclus de la comparaison énergétique.
Les autorisations d'essai supervisé historiques ne changent pas.

Une interruption brève suspend la référence au lieu de l'effacer. Dans
la fenêtre de confort existante de 15 minutes entre observations valides,
le pilote conserve les points de contexte comparable. Le temps sans preuve
ne compte ni pour les 45 minutes ni pour le délai de trois heures. Le
journal expose la durée valide, la durée inconnue et les cycles. Après
une interruption plus longue ou un changement de contexte, il reconstruit
la référence. Le redémarrage ne restaure pas cette fenêtre en mémoire.
Aucun délai d'essai actif n'est prolongé.

Validation hors production avec python -m unittest -v, notamment test_pilot.Range.
Sur un scénario synthétique confortable avec trois cycles comparables,
l'ordre de 22,5 °C part à 45 min en parallèle de l'ECS, à 47 min avec
un sondage manquant et à 54 min après sept minutes d'arrêt. Le test de
repli confirme 23 °C après perte de confort. Ces résultats ne démontrent
aucune économie réelle. Installer après accord, sauvegarde et vérification
du repos du pilote. Garder les options. Pour revenir en arrière, attendre
la restitution des ordres et restaurer la sauvegarde pilot.5 au repos.

## V2.1 candidate · 0.2.5.0-pilot.1

Base de développement `ia-v2-pilot-1` au commit `4bfe7032`.
Le mode continu utilise AdaptivePilot dans pilot.py. Le pilote supervisé
garde ses règles. Le tableau Observation est une application distincte.

### Décision

Dans house_control.py et policy_v21.py, une mesure récente et cohérente par
pièce requise suffit pour envisager un palier. On conserve les intervalles
inconnus, le contrôle de l'Icon après anomalie et la relecture finale.
Un relevé ancien de la buanderie, de la chambre invités ou de la chambre
Monique peut être écarté si son dernier état était automatique et reste
conforme au programme. Les dérogations demeurent prioritaires. La couverture
de référence doit rester comparable pendant l'essai.

* Une demande locale avec au moins 0,3 °C de déficit peut justifier une
  correction Danfoss de +0,5 °C pendant au plus 20 minutes, y compris
  pendant le sommeil si le programme de confort de la pièce est actif.
  La remontée spontanée réduit le besoin. La temporisation entre corrections
  varie de 15 à 35 minutes selon la pente et le déficit. La cuisine et le
  séjour ont une priorité de 0,15 °C en cas de concurrence.
* Deux demandes avec déficit de 0,3 °C ou plus, dont une hors des trois
  pièces secondaires, peuvent justifier +0,5 °C sur C si le déficit estimé
  reste d'au moins 0,25 °C. Un excédent dans une pièce au repos ne suffit
  plus à empêcher cette hausse. Une surchauffe qui s'aggrave reste surveillée.
* Pour envisager −0,5 °C, la cuisine et le séjour doivent ensemble avoir
  au moins 0,3 °C de marge et chacun atteindre la cible, tendance comprise.
  Un déficit de 0,2 °C ou une baisse menaçant le confort diffère l'essai.
  Après un résultat énergétique non concluant comparable, la baisse suivante
  demande 0,3 °C dans chacune des deux pièces.

Ces valeurs sont des hypothèses à valider sur site. Le seuil de départ
à 43 °C, les 45 minutes et les trois cycles préalables disparaissent de
cet arbitrage. Le programme, l'absence, le régime jour natif, les limites
19–24 °C, la disponibilité hydraulique, la priorité constructeur et la
propriété des ordres continuent de s'appliquer. Aucune commande ECS ou Wilo.
Une proposition est distincte d'un envoi et de sa confirmation.

### Vérification et repli

circuit_c.py évalue le confort pendant l'essai. Le repli peut être immédiat.
La conservation exige encore 90 minutes et des mesures renouvelées après
l'ordre. Si la référence énergétique initiale est trop courte, le résultat
énergétique reste non concluant. La régulation conserve les 24 derniers
résultats C par régime et distingue un effet Danfoss non mesurable d'un échec.
heating_local_decision.py et heating_dashboard_ui.py distinguent maintien
et veto. Le Dockerfile inclut la politique et test_policy_v21.py.

Lancer `python -m py_compile *.py` puis `python -m unittest -v` avec
les dépendances de requirements.txt. Les scénarios synthétiques couvrent
baisse, confirmation, repli, hausse, confort, fraîcheur, sommeil, absence,
dérogation, débit et mémoire. Le rejeu partiel de relevés historiques
ne prouve ni l'exécution des ordres ni un gain de combustible.

Après validation et accord de mise en service, attendre le repos des
actionneurs, vérifier l'absence de restitution en attente, sauvegarder
l'application, les options et les données, puis installer sur la branche
de distribution validée. Conserver les options du mode continu
(`enabled` et `adaptive_19_24` actifs, `trial` inactif). Vérifier la
version, les lectures et la première restitution. Pour revenir en arrière,
attendre le retour confirmé des commandes puis restaurer la sauvegarde
cohérente du pilote précédent. En cas de propriété incertaine, réconcilier
les valeurs réelles avant toute reprise.
