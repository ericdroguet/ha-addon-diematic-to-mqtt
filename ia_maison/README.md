# IA Maison V2 — Régulation

## V2.3 candidate · 0.2.7.0-pilot.1

Base de distribution V2.2.1, branche `ia-v2-pilot-1`, commit
`129f78536743222818b88825381bdf41ce12bc74`. Le pilote continu reste
l’unique auteur des ordres. Aucun changement de programme, de plage
configurée, de bus, de circulateur ou de consigne ECS. Les notes des
versions antérieures ci-dessous décrivent leur fonctionnement à la sortie.

### Ce qui change

- **Danfoss.** Une bascule automatique cohérente de `Heating/heating`
  à `Deadband/idle`, ou l’inverse, pouvait être confondue avec une
  intervention. Le contrôle accepte désormais cette télémétrie lorsque
  la consigne et les autres attributs restent inchangés, avec les preuves
  de commande et d’historique habituelles. Un changement utilisateur
  garde la priorité. Un ancien ordre incertain ne part jamais une seconde fois.
- **Correction dans une pièce.** Pour évaluer le confort, le circuit C
  conserve la cible du programme pendant une hausse temporaire attribuée.
  La demande créée par la hausse ne donne pas une voix de plus au collectif.
  Si seul le retour d’une hausse de 0,5 °C dans une chambre secondaire
  ou la buanderie reste litigieux après une transition du thermostat,
  les autres pièces peuvent encore agir sous conditions. Il faut notamment
  une hausse confirmée, le même créneau, une mesure récente et cohérente
  et un confort au moins égal à la cible initiale. La pièce reste signalée,
  sans nouvel ordre local. Une perte de preuve rétablit le veto.
- **Circuit C.** Le calcul s’inspire du programme 0.4.13. Il tient compte
  des trois principaux écarts, du nombre de demandes et de la durée des
  déficits par pièce. L’indice guide des pas de 0,5 °C. La voie ordinaire
  utilise cinq minutes de filtre puis dix minutes de confirmation.
  Deux déficits persistants d’au moins 0,3 °C hors pièces secondaires,
  dont la cuisine ou le séjour, peuvent justifier une hausse même si
  l’indice est bas. Les demandes doivent persister avec des publications
  renouvelées et sans reprise de température. Les protections contre la
  surchauffe, le repli et les cas urgents restent distincts.
- **Horaires et météo.** Jusqu’à deux heures avant le confort ou 45 minutes
  avant la réduction, le programme peut infléchir l’indice. Un confort
  proche peut différer une baisse. La tendance météo sur une à six heures
  vient du cache existant. Son effet est borné à ±1,5 sur l’indice et
  devient nul si les prévisions manquent. Aucune prévision ne suffit à
  déclencher une hausse. Un manque isolé d’ensoleillement ne suspend plus
  à lui seul la régulation thermique.
- **Durées et résultats.** Les trous brefs compatibles sont exclus du temps
  utile. La relecture avant envoi peut annuler la décision. Une correction
  locale ne remet plus à zéro la demande des autres pièces. La fin d’un
  palier C ouvre une nouvelle fenêtre de tendance. Un essai exige toujours
  au moins 90 minutes pour vérifier l’effet sur l’eau et le confort.
  S’il manque seulement des cycles après l’essai, la comparaison énergétique
  peut continuer en arrière-plan et libérer les corrections locales.
  L’absence de preuve thermique peut toujours prolonger l’essai jusqu’à
  son échéance de trois heures. Le verdict différé met à jour le même
  essai dans la mémoire, y compris si le résultat reste non concluant.
- **Journal.** La page locale affiche le nom des pièces et sépare un retour
  Danfoss non confirmé de la décision courante du circuit. La disparition
  d’une alerte ne crée pas de faux accusé. Les exports gardent leurs noms
  génériques.

### Vérification et mise en service

Le calcul et le suivi se trouvent dans `policy_v21.py`,
`circuit_anticipation.py`, `house_control.py` et `circuit_c.py`.
Le journal utilise `heating_local_decision.py`, `heating_history.py`,
`heating_journal.py` et `heating_dashboard_ui.py`. Le `Dockerfile` copie
le nouveau module et les tests. La version de `config.yaml` est contrôlée
par `test_phase_observer.py` et `test_heating_trial_status.py`.

Depuis `ia_maison/`, exécuter `python -m py_compile *.py` puis
`python -m unittest -v` sous Python 3.12 et 3.13. Les scénarios de
`test_house_control.py`, `test_circuit_anticipation.py`,
`test_circuit_policy23.py`, `test_policy_v21.py` et
`test_heating_local_decision.py` vérifient les commandes simulées, leur
confirmation et les refus. Sur le banc, la baisse de 23 à 22,5 °C se
déclenche à 15 minutes, ou 16 avec une minute inconnue. Deux pièces
à 21,1 °C pour 21,5 °C peuvent déclencher 23,5 °C à 15 minutes.
Après validation du premier palier à la minute 106, la hausse ordinaire
suivante attend la minute 121. Ces délais dépendent des conditions simulées.
Ils ne démontrent ni modification physique ni économie de fioul.

Installation uniquement après accord du propriétaire. Reprendre les
vérifications de la V2.2 ci-dessous, sauvegarder les réglages et le journal,
attendre une session au repos sans retour en attente, contrôler la propriété
Diematic et garder un seul pilote. Vérifier la version, les collectes, la
session et les reçus sans ordre forcé. Si un repli est nécessaire, vérifier
les ordres en cours puis revenir à la V2.2.1 avec les données conservées.
Ne pas restaurer une sauvegarde par-dessus les décisions intervenues depuis.

## V2.2.1 · 0.2.6.1-pilot.1

Correctif de la V2.2 au commit `428221eb`. Auparavant une seule lecture
Shelly à l’état « inconnu » pouvait interrompre un palier C déjà confirmé,
même avec un débit Wilo et une lecture Diematic cohérents.

Pendant un essai C actif et attribué, si une seule des deux températures
d’eau Shelly vient de passer à « inconnu » et que les autres vérifications
le permettent, le pilote attend six secondes puis relit une seule fois
le cache complet de Home Assistant. Il exige une mesure nouvellement
publiée. Il ne recopie aucune valeur précédente, ne reporte aucune
échéance et ne recommence jamais une commande. Les journaux de
l’application indiquent si cette mesure est revenue. Une perte de mesure
persistante, un défaut ou une perte de propriété suivent les procédures
de restitution ou de suspension existantes.

La relecture est limitée au mode continu. Elle ne s’applique ni au
lancement d’un essai ni à la confirmation d’une commande ni à une
restitution. Les états indisponibles, les deux sondes perdues ensemble
et les échéances proches ne bénéficient pas de ce délai.

Le correctif touche `app.py`, `pilot.py`, les noms de sondes dans
`house_control.py`, la version et les tests. `test_policy_v21.py`
simule les deux sondes, le retour d’une mesure, son absence persistante,
une valeur restaurée ou ancienne, un changement manuel, l’arrêt, le
défaut et l’échéance. Mêmes options et procédure de mise en service que
ci-dessous. Pour le repli logiciel utiliser la V2.2 au commit indiqué
ci-dessus en conservant les données après vérification de la session.

## V2.2 · 0.2.6.0-pilot.1

Cette mise à jour part de la V2.1 de la branche `ia-v2-pilot-1` au commit
`8bd3bde9`. La version de distribution figure dans `config.yaml`. Le pilote
continu garde la main sur les Danfoss et la consigne de jour C. L’ancien
régulateur C, l’ancien pilote maison et l’application Observation ne doivent
envoyer aucun ordre. Le mode d’essai unique garde ses propres règles.

### Lire une décision

L’accueil de Régulation ouvre directement le journal. La carte du haut
montre la consigne C observée, la pièce concernée, la décision et son motif.
Les relevés, les commandes, les restitutions et les résultats thermiques
ont des heures distinctes. Les détails d’une pièce se déplient sur place.
Les liens du journal ouvrent l’état à l’heure de capture. « Dernier état »
revient au présent. « Actualiser » relit la dernière collecte enregistrée.
Le lien Technique donne accès à l’ancienne console. Aucune commande ne
part de cette nouvelle page. Les données de démonstration sont signalées.

`app.py`, `heating_dashboard_http.py` et `heating_dashboard_ui.py`
assurent l’accès et l’affichage. `heating_local_decision.py`,
`heating_journal.py` et `heating_history.py` projettent les décisions et
leurs reçus dans la base locale existante. Les anciennes lignes restent
lisibles avec les informations réellement enregistrées à l’époque.

### Choisir une seule action

Dans `pilot.py`, `house_control.py` et `policy_v21.py`, le mode continu
évalue le cache de Home Assistant toutes les 30 secondes. Une collecte
supplémentaire ne crée pas de mesure Danfoss. Les objectifs viennent du
programme de chaque pièce. La cuisine et le séjour restent prioritaires.

- Un besoin isolé peut déclencher une correction locale de +0,5 °C
  pendant 20 minutes au maximum. Le pilote demande le retour à la cible
  dès que le confort revient ou que la correction arrive à son terme.
- Le calcul collectif reprend la structure de l’ancien régulateur.
  L’indice vaut 20,5 plus 1,5 fois la moyenne du plus grand déficit et
  de la moyenne des trois plus grands déficits positifs ou nuls (terme
  de déficit plafonné à 2 °C avant multiplication), plus 0,25 par pièce
  en demande (huit au maximum). Une pièce compte avec un déficit
  supérieur à 0,15 °C ou une demande de chauffe à moins de 0,2 °C
  au-dessus de sa cible. Une demande collective soutenue ajoute jusqu’à
  0,8 en deux heures. Un refroidissement prévu à 30 minutes peut ajouter
  jusqu’à 0,5. Chaque échantillon garde sa prévision d’origine.
- L’indice sert à choisir une direction. Un écart d’au moins 0,25 °C
  par rapport à la consigne C ouvre l’examen du pas suivant. On filtre
  par médiane sur cinq minutes puis on demande dix minutes de direction
  stable. La dernière lecture doit encore aller dans le même sens.
  Le seul pas possible vaut 0,5 °C dans la plage 19–24 °C.
- Une hausse collective exige au moins deux pièces en demande avec un
  déficit de 0,3 °C et au moins 0,25 °C après prise en compte de leur
  remontée. Au moins une est hors des trois pièces secondaires. Si l’un
  de ces déficits atteint 1,2 °C, le pilote peut proposer la hausse sans
  attendre le filtre ni l’indice. Les contrôles matériels restent requis.
  Pendant la confirmation d’une hausse collective le pilote suspend la
  proposition locale concurrente. Quand une hausse est écartée, la
  correction locale peut reprendre si elle reste justifiée.
- Une baisse demande au moins 0,3 °C de marge cumulée en cuisine et au
  séjour, les deux à la cible ou au-dessus. Un déficit de 0,2 °C ou une
  baisse menaçant le confort la diffère. Après un bilan énergétique
  comparable non concluant, chacune des deux pièces doit avoir 0,3 °C
  de marge avant une baisse supplémentaire.

Une interruption brève dans un contexte comparable gèle la durée. Les
minutes inconnues ne comptent pas. Une seule publication Icon cohérente
et récente suffit hors anomalie. Si une pièce secondaire devient
ponctuellement périmée, le pilote laisse jusqu’à 90 secondes au retour
de sa mesure avant de réduire la couverture. Un programme différent ou
une interruption de plus de 15 minutes demande une nouvelle référence.
L’intervalle entre deux collectes n’est jamais une preuve de chauffe.

### Vérifier, restituer et apprendre

Le pilote distingue une intention enregistrée, un envoi accepté par
Home Assistant, la confirmation de la consigne et le résultat thermique.
Pour C, seule une relecture Modbus attribuée confirme l’application.
Une température restaurée par HA ou un défaut Wilo explicite interdit
une nouvelle correction sur l’équipement concerné. Ni l’ECS ni la pompe
ne sont commandées. La priorité native sanitaire est respectée. Si C
circule effectivement pendant l’ECS et que les autres preuves sont
valides, la régulation peut continuer. Une intervention manuelle,
l’absence ou un changement de créneau restent prioritaires.

`circuit_c.py` et le coordinateur séparent surchauffe, marge d’eau,
limite chaudière, interruption et perte de confort. La restitution peut
être immédiate. Après un retour C confirmé, une nouvelle évaluation
peut aboutir au bout de 15 minutes de mesures valides, contre une
temporisation de trois heures en V2.1. La temporisation et le filtre
peuvent se dérouler en parallèle. Un échec de confort comparable reste
pris en compte. Si une hausse a aggravé une surchauffe, la même hausse
attend que la pièce ait refroidi dans ce contexte.

La conservation d’un palier requiert toujours au moins 90 minutes
après confirmation et des mesures renouvelées. Le suivi peut durer
jusqu’à trois heures. Le bilan énergétique peut rester non concluant.
Les 24 derniers essais C par régime survivent au retour d’un palier
conservé. Le suivi d’une correction Danfoss peut compléter le bilan
après restitution tant que la situation est comparable.

### Validation, installation et repli

Les tests `test_policy_v21.py` et `test_heating_*.py` couvrent
l’arbitrage, les retours, la mémoire, les états inconnus, le journal
SQLite et la page servie à travers Ingress. Les tests de version sont
alignés dans `test_phase_observer.py` et `test_heating_trial_status.py`.
Sur le scénario synthétique continu à 23 °C, le premier essai à 22,5 °C
part à 15 minutes. Un trou à 14 min 30 s produit 60 secondes inconnues
et un départ à 16 minutes. Un rejeu partiel de relevés historiques permet
de vérifier le sens du calcul. Les publications inchangées absentes de
l’historique ne prouvent ni fraîcheur complète ni économies.

Exécuter `python -m py_compile *.py` et `python -m unittest -v` sous
Python 3.12 et 3.13. Installer uniquement avec l’accord du propriétaire.
Vérifier la sauvegarde, les options et le journal. Attendre la phase
`idle` sans ordre, incident, ni restitution en attente, et vérifier la
concordance du propriétaire du circuit avec Diematic. Conserver
`enabled` et `adaptive_19_24` actifs et `trial` inactif pour le mode
continu déjà autorisé. Vérifier version, collecte, session, consigne,
première décision et prochains reçus. Aucun essai forcé.

Le schéma de session reste à 1. Les options et la structure SQLite
sont inchangées. En cas de retour logiciel, vérifier les ordres et
propriétaires en cours avant de réinstaller le code V2.1 de référence
sous une version de maintenance avec les données en place. Une
restauration de sauvegarde écrase les changements intervenus depuis sa
création et exige un accord distinct. Ne jamais réactiver un autre pilote
pour forcer un retour dont la propriété n’est pas établie.

## Versions antérieures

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
