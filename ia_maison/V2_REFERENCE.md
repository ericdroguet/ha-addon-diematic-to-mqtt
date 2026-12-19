# IA Maison V2 — reprise de l’évaluation du circuit C

## Candidat 0.2.4.15-phase.2 — comparaison en lecture seule

Codex, intégration du 19 décembre 2026 sur la branche `codex/ia-maison-v2-reprise`.
Base auditée `12379d154f13d073c15a6f8c68bce5a6448b8756`. Les sections historiques
qui suivent décrivent les prototypes successifs et leur périmètre à chaque étape.
Ce candidat ajoute le comparateur au paquet et le laisse désactivé par défaut.
Il ne constitue ni une mise en service ni une mesure d'économie.

### Ce que voit le propriétaire

La page principale de l'application distingue la consigne jour C confirmée par
Diematic, la situation du pilote installé et la proposition de la V2. Une
autorisation expirée interdit toujours un nouvel essai du pilote supervisé.
Elle ne prouve aucun besoin thermique à 23 °C. La V2 peut donc expliquer
pourquoi une baisse serait envisageable alors que le pilote garde son réglage.

Le panneau indique les minutes valides, le temps inconnu, la requalification
restante, les cycles complets, les zones dont la publication manque et les
déficits mesurés. Il présente les six derniers changements d'évaluation et
le résultat d'un essai antérieur comparable quand il existe. La perte de
connexion ou un état périmé retire la proposition de l'affichage.
La page du journal de chauffage conserve son périmètre actuel.

### Correction et scénarios reproductibles

| Scénario synthétique | Avant | Candidat |
|---|---|---|
| Publications toutes les cinq minutes, cycles de dix minutes, aucune perte | 55 min | 55 min |
| Une date de publication manque à la minute 50, 51, 52 ou 53, essais séparés | 100 min | 70 min |
| Une date manque à la minute 54 | 70 min | 70 min |
| Une date manque à la minute 55 | 105 min | 75 min |
| Icon perd sa date à la minute 55 | Référence perdue | 85 min, après la nouvelle paire de lectures |
| Priorité sanitaire à la minute 31, fin à 32 | Relance abandonnée | Reprise virtuelle à 34 |
| Départ à 42 °C à la minute 31, retour à la normale à 32 | Relance abandonnée | Reprise virtuelle à 33 avec relevés chaque minute, à 40 avec Danfoss toutes les cinq minutes |

Les premières lignes mesurent la première commande **fictive** sur le banc.
Autre scénario, dans `app.main` avec le pilote désarmé et les relevés à
la minute, la première **proposition** de baisse est à 51 min en continu.
Si la date manque à 50, les 43 min valides acquises à 49 restent disponibles
à 51. Les deux minutes intermédiaires sont inconnues. Après 15 min fraîches,
la V2 propose 22,5 °C à 66 min. Aucun ordre. Le scénario historique de
perte de débit Wilo et cycles de 17 min figure séparément ci-dessous.

Le seuil de publication reste fixé à l'incident initial. Le retour doit être
observé dans les six minutes suivant le dernier point valide. Une nouvelle
paire Icon peut demander du temps supplémentaire, également exclu avec
les cycles qui traversent la coupure. Le programme, l'autorité, la consigne,
l'hydraulique et le contexte doivent rester compatibles. Une contradiction,
une intervention ou une coupure longue invalide la référence. Après une
collecte entièrement perdue, seule la référence de jour peut survivre à
la requalification. Un redémarrage du processus impose une nouvelle référence.

Le matin, une seule reprise est possible, avant 30 minutes de pause et
avec au moins cinq minutes utiles avant l'heure prévue. Deux publications
de pièce et deux lectures Diematic et Wilo renouvelées sont requises.
Le lever du soleil impose de réévaluer le besoin et la tendance. Absence,
gel, dérogation ou seconde panne entraînent l'arrêt. Un créneau utilisé
reste réservé jusqu'à son échéance, même si le processus redémarre.

### Intégration et repli

- `Dockerfile`, `config.yaml`, `app.py`, `shadow_observation.py` et
  `dashboard.html` embarquent la comparaison. Une file bornée transmet une
  copie filtrée du cache existant au calcul séparé. Aucun jeton ni transport
  de commande n'est donné au planificateur. Il ne lance jamais la boucle de
  commande. L'API existante expose `/api/status/v2_observation`.
- `circuit_shadow.py`, `shadow_autonomy.py` et `shadow_reports.py` traitent
  la continuité et la fraîcheur. `shadow_morning.py` évalue la pause.
  `shadow_morning_log.py` mesure les durées des remontées observées.
- Après accord du propriétaire et vérification du paquet construit, la seule
  option à activer pour la comparaison est `v2_observation_enabled`. Elle
  nécessite le circuit adaptatif déjà configuré, la collecte à 60 secondes,
  la source Icon et le remplacement Danfoss déjà sélectionnés. En cas
  d'incompatibilité, la comparaison signale son indisponibilité. Ne modifier
  aucune autorisation, borne ou source pour la faire démarrer.
- `v2_secondary_rooms` est une liste locale vide par défaut. Y sélectionner
  uniquement les identifiants Danfoss des pièces secondaires vérifiées.
  L'exception de dépassement stable concerne uniquement la hausse simulée.
  Une demande, un réchauffement excessif ou une mesure insuffisante la retirent.
  Les profils thermiques sont ceux du démarrage. Les hypothèses du circuit
  portent sur 22,5 à 23,5 °C en journée. Les programmes de pièces restent
  intacts. Le Wilo fournit des preuves de circulation, sans commande.
- Repli après un essai d'observation autorisé, remettre
  `v2_observation_enabled` à `false` et redémarrer l'application. Conserver
  les journaux. Le pilote installé reste le seul chargé des ordres et retours
  qui lui appartiennent. Ne jamais réarmer automatiquement l'essai supervisé.

### Preuves conservées et limites

Le journal privé `/data/observation/v2_observation/comparison.sqlite3`
conserve les observations et changements pendant 14 jours, les remontées
terminées pendant 30 jours et les résultats des essais jour clos de 23 à
22,5 °C transmis par le pilote. Un résultat non concluant conserve son
motif. Un simple avis de la V2 ne crée aucun résultat thermique. Le rappel
exige un contexte comparable, y compris les limites de fonctionnement.
Une configuration du pilote différente peut donc empêcher le rapprochement.

Trois matinées comparables et terminées sont nécessaires à l'estimation.
Une seule est retenue par pièce et par date locale. Les épisodes interrompus
sont écartés. La médiane peut ainsi sous-estimer les délais les plus longs.
Une température mesurée à l'heure prévue ne démontre pas l'effet d'une
anticipation virtuelle. Aucune conclusion de terrain avant comparaison
sur plusieurs journées de semaine et de week-end.

Vérification depuis `ia_maison`, sous Python 3.12 et 3.13.

```sh
python -m py_compile *.py
python -m unittest -v
python -m unittest -v test_shadow_reports test_shadow_morning test_shadow_morning_log test_shadow_observation test_shadow_observation_main
```

Le test d'intégration compare les requêtes de lecture, messages MQTT,
horodatages et permis avec et sans observation. Son calcul est synchrone
pour fixer les horloges. Les tests du traitement en arrière-plan vérifient
la saturation, les erreurs de stockage, la perte de données et la reprise.
Les tests de version sont dans `test_heating_trial_status.py` et
`test_phase_observer.py`. La sélection des fichiers par les directives
`COPY` a été reproduite dans un répertoire neuf. La construction de l'image
Alpine et son exécution sur ARM restent à valider avant toute installation.

## Historique des prototypes

Base 0.2.4.15, branche ia-maison-v2, commit ef0181f3aa8bfc885333bf9eb8484b510b5bac3f.
Le prototype compare uniquement le palier jour de 23 à 22,5 °C. Il ne commande rien.
Le coordinateur existant utilise un pont simulé dans les tests. Le module de comparaison
reste hors de la boucle de production et de l’image Docker. Aucun réglage à activer
ou à restaurer sur la maison. Pour retrouver le prototype initial, utiliser la branche de base.

Depuis le répertoire `ia_maison`, lancer `python -m unittest -v test_shadow_reference`
puis `python -m py_compile *.py` et `python -m unittest -v`.

## Rejeu synthétique

Les temps indiquent la première commande simulée de la version de base et la première
proposition du prototype. Le confort et la météo sont stables dans ces scénarios.

| Durée du cycle | Preuve de débit absente | Base | Prototype |
|---|---|---|---|
| 17 min | aucune | 51 min | 51 min |
| 17 min | minute 49 | 102 min | 68 min |
| 10 min | minute 15 | 62 min | 48 min |

Avec la perte à la minute 49, le dernier point valide est à 48 et la requalification
Wilo se termine à 51. Les trois minutes restent inconnues. À 66, les 15 minutes
fraîches sont acquises. Seuls deux cycles sont utilisables car celui de 34 à 51
chevauche le trou. À 68, le troisième cycle complet permet au planificateur
de proposer 22,5 °C avec 65 minutes observées. Les 34 minutes gagnées portent
sur le délai simulé. La consommation réelle reste à mesurer.

## Éléments de décision

- Le rapport de comparaison expose le motif, la proposition éventuelle, les secondes
  observées, inconnues et encore nécessaires, ainsi que les cycles admis et requis.
  Le banc transmet le motif du planificateur pour distinguer une priorité ECS d’une perte de preuve.
- Hypothèses à valider sur archives anonymisées avant intégration — deux interruptions
  de six minutes chacune au maximum, 15 minutes fraîches, 45 minutes observées, trois cycles
  complets. Une priorité connue ou un changement de contexte
  invalide la référence. Un cycle révélant après coup une dérogation, une intervention
  Wilo ou une production ECS pendant le trou invalide aussi la reprise.
- Le journal persistant du coordinateur conserve le dernier résultat et sa cause.
  Le prototype les rapporte pour un contexte comparable. Une comparaison non concluante
  impose de compter depuis sa clôture, sans effacer à nouveau la référence une fois
  reconstruite. Une clôture requise mais mal datée bloque la proposition.
- Le prototype ne crée ni historique permanent de toutes les situations, ni journal
  de production supplémentaire. Des changements invisibles aux capteurs restent possibles.
  Les données réelles et la réaction thermique de la maison restent à vérifier.

## Mémoire locale des essais comparables

Le banc ouvre `TrialMemory(path)` dans un répertoire temporaire privé et la passe
à `Reference(memory=...)`. Réutiliser le même fichier SQLite pour poursuivre un
rejeu chronologique sur plusieurs sessions. Fermer la connexion avec `close()`.
Garder le fichier hors du dépôt. Un nouveau chemin isole un autre scénario.
Sans mémoire fournie, seule la dernière validation du coordinateur est disponible.

La mémoire reprend les résultats finalisés du coordinateur avec un passage
confirmé de 23 à 22,5 °C en régime jour. L'heure de début identifie l'essai.
Les propositions, les verdicts provisoires et les résultats futurs ne comptent pas.
Les métriques disponibles sont conservées avec le contexte et le motif de clôture.
Les échecs suivis d'un retour immédiat restent dans le registre des refus du
coordinateur. Ils ne sont pas assimilés à une validation énergétique.

La recherche remonte au dernier essai comparable déjà terminé. Elle reprend la
tolérance extérieure de 2 °C et exige les mêmes consignes, sources d'ambiance,
régime, ensoleillement catégorisé, paramètres hydrauliques, mode et limites.
Une estimation favorable ne dispense d'aucune vérification actuelle. Un verdict
non concluant requiert une nouvelle référence mesurée avec une estimation de fioul
disponible. Pour un bilan énergétique défavorable comparable, le prototype reprend
à titre expérimental le délai de trois heures du coordinateur. Son expiration ne
lève jamais un refus natif. Les tests couvrent notamment un contexte intermédiaire
différent, la persistance après réouverture et l'absence de double comptage.

Aucun stockage n'est ajouté au Raspberry Pi. La comparaison fonctionne hors ligne
uniquement. Le seuil de six minutes comprend la requalification.

## Interruptions rapprochées et autorisation

Le prototype conserve au maximum deux intervalles inconnus, soit douze minutes
au plus. À la troisième interruption brève, il retire seulement les observations
antérieures à la première reprise. Chaque intervalle est déduit du temps observé.
Tous les cycles qui touchent un intervalle inconnu sont écartés. Le délai de
quinze minutes fraîches repart de la dernière reprise. Une coupure de plus
de six minutes invalide toujours la référence.

Dans le scénario synthétique à cycles de dix minutes, les pertes aux minutes
15 et 25 représentent six minutes inconnues. À 50 minutes, trois cycles sont
admissibles mais il manque une minute observée. La proposition arrive à 51
minutes si tous les autres contrôles passent.

En mode supervisé, le rapport distingue le mode configuré, l'état enregistré,
l'échéance et la validité temporelle du permis. Il conserve le motif thermique
et applique le filtre du coordinateur avant d'afficher une proposition. Le
simulateur ne renouvelle aucune autorisation. Il ne valide ni la relecture
finale avant écriture ni l'effet réel du palier.

## Candidat 0.2.4.15-phase.1 — autonomie hors ligne

Base Git 0d92f4e19d53b13946a99b5956b3db0f8cf101b6. Le journal de cette branche
identifie désormais le Danfoss Icon du salon TV. Le coordinateur de simulation
reste exclu de l'image de l'add-on. Aucun nouvel accès réseau ou service HA.

Depuis `ia_maison`, lancer `python -m unittest -v test_shadow_autonomy test_shadow_reference`.
Le banc utilise un répertoire temporaire, une horloge simulée et un pont qui ne fait
qu'enregistrer les commandes en mémoire. Il ne faut jamais y copier un journal réel.

- `AutonomousReplay` démarre en observation. `activate(now)` inscrit le choix dans
  son journal privé. Une autorisation supervisée expirée ne peut pas le remplacer.
- Le test passe par un redémarrage, avance l'horloge de 26 heures, puis exige une
  nouvelle référence avant la première commande. Aucun renouvellement journalier.
- Les limites expérimentales concernent exclusivement le registre jour du circuit C
  entre 22,5 et 23 °C. La simulation ne change aucune cible de pièce. La stabilité
  et la fraîcheur de l'Icon sont vérifiées par le coordinateur. Avec les deux pertes
  aux minutes 15 et 25 et des cycles de dix minutes, la première commande simulée
  arrive à 60 minutes. La qualification initiale de l'Icon exclut le premier cycle.
- Le test vérifie l'attribution de la commande, la relecture, la baisse de confort
  et la restitution confirmée à 23 °C. La priorité sanitaire diffère la restitution.
  Une intervention externe ou une commande incertaine suspend le pilotage.
- `deactivate(now)` interdit une nouvelle baisse et conserve le suivi d'un retour dû.
  Le banc ne garantit pas de repli physique en cas de panne du Raspberry Pi.
  Le traitement d'une coupure pendant un palier devra être validé avec le pont avant
  toute intégration. L'autorisation unique de la version installée reste indépendante.

La correction du journal est testée avec une valeur Ève contradictoire et une
source Icon absente, périmée ou invalide. Une température affichable ne suffit
pas à établir les deux rapports indépendants requis pour la décision.

## Rejeu des prochaines plages de confort

Base c2766232be35d1a6b5b961a8b23de2d204cc9da8. Ajout limité au simulateur.
Les fichiers privés et les historiques restent hors du dépôt. Depuis `ia_maison`,
lancer `python -m unittest -v test_shadow_schedule test_shadow_autonomy`.

Le paramètre facultatif `inventory` de `AutonomousReplay` reçoit un dictionnaire de
schéma 1. Sa section `rooms` contient les identifiants Danfoss et les nombres
`manual_emitters` et `controlled_emitters` connus. Les notes descriptives et les
autres zones ne sont jamais interprétées comme des puissances.

La présence d'un émetteur manuel et la circulation confirmée indiquent seulement
une émission possible. Un nombre inconnu ne vaut pas zéro. Le programme Danfoss est lu séparément pour chaque zone.
La projection par pièce est accessible dans `outlook` et les pièces qui motivent
le maintien du palier dans `explanation["upcoming"]`.

Hypothèse à évaluer sur davantage de journées : si la température est inférieure
à la prochaine cible et que la plage commence dans les 90 minutes de l'essai,
le simulateur évite une nouvelle baisse. Il peut aussi demander le retour du
palier dont il détient la commande en respectant les contrôles du coordinateur.
À cible déjà atteinte, cette règle ne s'oppose plus à une baisse. Les autres
contrôles restent nécessaires, y compris à la dernière relecture.

La nuit, avec au moins trois fenêtres de chauffe du modèle d'inertie, le délai
indicatif est le déficit divisé par la vitesse moyenne positive de remontée.
Il peut étendre la protection jusqu'à trois heures. Le modèle apprend uniquement
à partir de données nettoyées fournies au fil du rejeu. Sa vitesse n'est ni
validée pour la journée, ni une garantie de confort. La version actuelle ne
commande pas les têtes, ne change pas les horaires et ne relève pas la consigne
du circuit au-dessus de 23 °C. Pour revenir au comportement antérieur dans le
banc, utiliser le commit de base avec un nouveau répertoire de simulation.

## Coordination en simulation

Base a1201001e0b2c141df1a99fedd1db31fd17e6876. Depuis `ia_maison`, lancer
`python -m unittest -v test_shadow_coordination test_shadow_autonomy`.
Extension hors image Docker, sans accès à HA. Aucun changement de version
de l'add-on. Revenir au commit de base pour reproduire le banc précédent.

Le banc reprend l'ordre choisi par le coordinateur existant et filtre les
propositions avant la relecture. Le suivi d'une commande en cours et les
restitutions attribuées passent avant une nouvelle correction.

- Danfoss. Si le départ atteint 43 °C et que les contrôles du coordinateur
  autorisent une correction locale, une seule zone peut recevoir un essai
  de +0,5 °C, limité à 20 minutes et à la fin de la plage de confort. La cible
  de confort reste celle du programme. Une réponse simulée au service ne prouve
  pas le changement. Le relevé suivant doit confirmer la valeur, son horodatage
  et le contexte. Un retour manuel est préservé. En l'absence de confirmation,
  le coordinateur conserve l'incident après redémarrage.
- Circuit C. L'essai de baisse reste borné à 23 vers 22,5 °C et à la
  restitution correspondante. Trois zones en demande et en déficit d'au
  moins 0,45 °C avec un départ sous 43 °C motivent un diagnostic du circuit.
  Il ne s'agit pas d'une autorisation de dépasser 23 °C.
- Wilo. Le test recherche un débit quasi nul (au plus 0,15 m³/h) ou un débit
  sous 1,3 m³/h avec au moins trois zones en déficit et un écart départ-retour
  d'au moins 5 °C. Trois acquisitions distinctes sur au moins 90 secondes
  avec un compteur de vie qui progresse motivent une vérification de la
  distribution. Ces seuils sont expérimentaux. La signature ne prouve pas
  un défaut du circulateur et ne modifie aucun réglage de pompe.

Le journal privé `offline_decisions` conserve les 120 dernières transitions,
les propositions et les commandes envoyées au pont fictif. La phase indique
si une relecture est attendue. Une confirmation de consigne ne prouve pas
l'ouverture mécanique de la vanne ou une économie. Le banc ne fabrique pas
d'historique Danfoss pour récupérer une commande dont la propriété est perdue.

## Expériences de hausse collective et de réduction de circulation

Base 91cfcd327ebf8a31b16b2c1f3cf0ba5379d9ee6c. Les diagnostics précédents
restent le comportement par défaut. Les deux options de `AutonomousReplay`
sont réservées à un répertoire neuf de simulation, après `activate(now)`.
Aucun changement du conteneur, de sa configuration ou des interfaces réelles.

- `collective=True` dans `shadow_autonomy.py` et `circuit_shadow.py` ouvre
  uniquement le demi-degré supplémentaire de jour de 23 à 23,5 °C sur le
  pont fictif. La consigne des pièces reste celle de leur programme.
  La référence impose 45 minutes observées, trois cycles admissibles et
  la reprise après interruption. Le coordinateur exige trois demandes
  persistantes avec déficit d'au moins 0,45 °C, sans surchauffe au-delà
  de 0,35 °C, avec marge chaudière et circuit. Un départ déjà chaud donne
  priorité à la distribution locale sauf échecs locaux documentés.
  Le délai après une baisse défavorable concerne seulement cette baisse.
  Les contrôles natifs de relecture, propriété, effet et repli restent actifs.
- `pump=True` et `step(..., pump_level="base")` alimentent `shadow_pump.py`.
  Un niveau inférieur abstrait est proposé dans `pump.commands` après
  30 minutes à 23 °C avec au moins 0,2 °C de marge partout et 2 m³/h.
  Fournir le niveau simulé observé à chaque acquisition. Aucun lien entre
  `lower` et une valeur Modbus, une hauteur en mètres ou un mode matériel.
  Le réglage bus doit rester inchangé dans le jeu de données. Le banc
  compare deux séries d'entrée, il ne modélise pas la réponse de la pompe.
  Les autres essais sont suspendus pendant la comparaison.
- Après 45 minutes confirmées à `lower`, le banc demande toujours `base`.
  Une baisse d'au moins 5 % de la puissance électrique moyenne pondérée par
  la durée est favorable si les cibles restent atteintes et le débit atteint
  au moins 1,3 m³/h. Une perte de confort ou de débit interrompt l'essai.
  Une priorité sanitaire, un changement de contexte ou une preuve manquante
  empêchent de conclure. Ces seuils sont des hypothèses de simulation.
  Aucun gain de fioul ne peut en être déduit.
- Un seul essai de pompe par journal. Voir `pump_experiment` pour le résultat
  et la confirmation de retour. En cas d'incertitude, aucun renvoi aveugle.
  Conserver le journal et reprendre dans un nouveau répertoire pour un autre
  scénario. Pour le repli logiciel utiliser la base ci-dessus ou une instance
  neuve sans les options. Aucune opération sur la maison.

Validation synthétique avec `python -m unittest test_shadow_collective test_shadow_pump`.
Le premier scénario propose 23,5 °C à la minute 51, vérifie la hausse puis
la conserve après amélioration collective ou revient à 23 °C sans réponse.
Le second compare des entrées fictives de 37 W et 30 W puis confirme le
retour. Les tests couvrent aussi deux votes, la surchauffe, la réserve,
les données manquantes, l'arrêt pour inconfort, un gain nul et le redémarrage.

## Chambre secondaire déjà au-dessus de sa cible

Base b349aa910102e5448a693abbcf7bde4b793cc81d. Auparavant un excédent
de plus de 0,35 °C suffisait à bloquer une hausse collective. Dans le
simulateur uniquement, passer `collective=True, secondary=[...]` à
`AutonomousReplay` avec les identifiants locaux explicitement choisis.
La liste est vide par défaut. La source principale reste exclue. Utiliser
un nouveau répertoire de simulation sans ces options pour le repli.

`shadow_autonomy.py` vérifie le programme, l'absence de demande et une
consigne de 16 à 19 °C, sans émetteur manuel connu dans la zone. Il faut
15 minutes de suivi continu (90 secondes maximum entre observations),
au moins deux rapports distincts dans les 15 dernières minutes et une
température au plus égale à 20 °C, au plus 0,1 °C au-dessus du minimum
récent. Ce plafond et cette tolérance sont expérimentaux. La chaleur
peut provenir d'autres pièces. La cause reste indéterminée.

`house_control.py` et `circuit_c.py` consultent le même contrôle au départ,
pendant l'essai et à la relecture. Seul le simulateur fournit l'exception.
La température et l'écart réels restent utilisés, notamment pour la baisse,
les demandes et les bilans. Une pièce encore en excédent qui perd son
exception pendant l'essai reprend son veto. La hausse de température est
aussi limitée à 0,1 °C par rapport au début de l'essai. Les autres critères
de hausse restent nécessaires. Le journal indique `stable_idle` et
`excess_veto`. Aucune dérogation liée au seul nom d'une pièce.

`python -m unittest test_shadow_collective` vérifie notamment un excédent
stable de 0,6 °C, le maintien du vrai écart, la demande à la relecture,
le dépassement du plafond, la perte de stabilité et un horodatage figé.
Les scénarios sont synthétiques. Aucun changement de programme, d'image
installée ou d'autorisation sur la maison.

## Publications Danfoss à température constante

Base 63c216b845e3903f4910a14dd97404bc6be6966e. La collecte de
`house_control.py` récupérait déjà des heures de publication dans le cache
Home Assistant. Une date de changement récente pouvait cependant empêcher
cette récupération lorsque la réponse REST omettait `last_reported`.
Dans la configuration Danfoss avec Icon et remplacement des anciennes têtes,
les horloges absentes sont désormais demandées ensemble dans le même rendu
local, même si `last_updated` est récent. Aucune interrogation directe des
thermostats. Le contexte, la valeur d'état et la date de mise à jour doivent
correspondre exactement, sans doublon ni date future. Dans `app.py`, les
nouvelles observations distinguent la source et gardent les deux dates
en secondes Unix, sans déduire une publication de l'âge arrondi. Les
anciennes archives restent inchangées.

Dans `shadow_autonomy.py`, le simulateur vérifie les horloges par zone
avec `shadow_reports.py`. Le nombre de publications distinctes sur 15 minutes,
leur provenance, leur âge et les anomalies sont dans `explanation["publications"]`.
Les transitions de blocage figurent dans `offline_decisions`. Les relectures
ne créent aucune preuve supplémentaire. Un changement de valeur sous le
même horodatage ou un retour en arrière invalide la série. Une date de
changement seule ne suffit pas à autoriser un nouvel ordre sur la pièce
concernée ou un palier collectif. Les restitutions restent sous contrôle
du coordinateur. Une interruption brève compatible suit la même règle de
reprise que la référence du circuit. La durée inconnue et les cycles qui
la traversent sont exclus.

Lancer `python -m unittest test_shadow_reports`. Avec des publications toutes
les cinq minutes et des cycles de dix minutes, l'essai synthétique démarre
à 55 minutes. Une date absente au passage de la minute 54 donne deux minutes
inconnues et une décision à 70 minutes. Une horloge figée interdit le départ.
Ces cas diffèrent du scénario à cycles de 17 minutes. Une publication HA
atteste l'activité de l'intégration, sans certifier une acquisition physique
indépendante. Le simulateur reste hors image. Les changements de collecte et
d'archivage nécessiteraient une construction et une installation distinctes.
Pour comparer au comportement antérieur, rejouer depuis la base indiquée
avec un répertoire séparé. Aucun déploiement associé.

## Anticipation du confort du matin en simulation

Base 718d56041c3ff57bf17bf3bb8b7f1bf17a05442b. La prévision existante protège
la remontée en refusant certaines baisses du circuit. Dans `shadow_autonomy.py`,
une option ajoute une cible locale virtuelle avant le début du programme.
Pour chaque zone choisie, passer ses changements HA ordonnés à
`shadow_morning.mornings(events)`, puis le dictionnaire des séries par entité à
`AutonomousReplay(..., mornings=series)`. Utiliser un répertoire de simulation
séparé et activer le rejeu. Omettre cette option sur un nouveau rejeu pour
retrouver le comportement précédent. Aucun transport ni modification HA.

`shadow_morning.py` retient les reprises automatiques du matin entre 4 h et
10 h proches du début déclaré, sans changement de consigne avant le premier
relevé à la cible. Une montée inachevée ne fournit pas de durée. Comparer
uniquement les matins terminés avant la décision dans les 30 jours précédents,
à consignes identiques et température initiale à 0,3 °C près. Trois jours
distincts au minimum, médiane plafonnée à trois heures. Le nombre de jours,
la médiane et le plafonnement figurent dans `explanation["morning"]`.
Les matinées sans atteinte sont exclues, ce qui peut sous-estimer le délai.
La météo, le soleil et les apports internes des jours passés ne sont pas
normalisés. L'heure calculée est une hypothèse à évaluer.

Le banc exige notamment des publications fraîches, une tendance sur au
moins 15 minutes, la nuit, la circulation confirmée et un départ d'au moins
43 °C. Une montée spontanée d'au moins 0,2 °C diffère le départ sauf dans
les 15 dernières minutes. La cible virtuelle est celle du programme dans
la limite de 21,5 °C. Elle cesse à l'atteinte de la cible, à la transition
horaire ou sur perte des conditions. Une dérogation est prioritaire.
Le banc ne relance pas le même créneau et suspend les autres essais pendant
la cible virtuelle. `morning_replay` conserve les 100 derniers événements
et l'écart sur la première publication admissible dans les dix minutes
suivant l'horaire, ou un constat non concluant. `virtual_targets` est une
sortie de simulation. Le banc ne fabrique aucune réponse thermique et ne
déduit aucun gain de l'évolution historique observée.

Exécuter `python -m unittest test_shadow_morning` pour vérifier départ,
interruption, relais du programme, données futures et plafonnement.

## Météo avant le créneau du matin

Base 46c67756a523715ca61a7e1c0a28f6d6e6d314d4. Modification du banc
`shadow_autonomy.py` et de `shadow_morning.py`. Aucun changement de programme
ou de transport. Les délais issus des matins comparables restent la référence.
`shadow_morning_weather.py` lit uniquement les prévisions locales du cache
existant. Aucun appel réseau. Pour reproduire la référence, omettre les
archives météo ou utiliser le commit de base dans un autre répertoire.

Passer à `mornings(events, forecasts=snapshots)` des couples chronologiques
(instant Unix, entités nettoyées) issus des archives du simulateur. Le banc
reconstitue les séries compactées et associe à chaque démarrage prévu le
dernier instant observé entre 3 h 30 et 3 h avant le créneau. En rejeu,
fournir la prévision connue à cet instant dans `clean` et le prochain lever
de soleil dans l'état HA brut. Une prévision future, trop ancienne ou absente
laisse le délai de base en place. Les observations météo réalisées après
la décision ne remplacent jamais une prévision manquante.

- À température prévue à l'heure cible comparable à 2 °C près, trois jours
  distincts au minimum permettent d'avancer de 30 minutes au plus si la
  médiane de la pièce le justifie. Le plafond de trois heures reste en place.
- Le rayonnement moyen de l'heure se terminant à la cible peut différer le
  départ de 15 minutes au plus. Pas de report solaire pour un créneau hors
  heure ronde. Le lever doit être connu, encore à venir et précéder la cible
  d'au moins 30 minutes. Le calcul demande une hausse intérieure d'au moins
  0,1 °C et trois matins lumineux (au moins 150 W/m²) et trois peu lumineux
  (au plus 50 W/m²) avec une remontée plus rapide les matins lumineux.
  Ces seuils sont expérimentaux. La corrélation ne prouve aucun apport
  physique dans la pièce. Aucune position de volet n'est supposée.
- La tendance spontanée et les conditions du banc restent prioritaires.
  En particulier, une prévision de gel peut avancer une proposition mais
  un gel constaté maintient l'interdiction existante. Les cibles virtuelles
  restent limitées à la nuit. Voir `explanation["morning"][eid]["weather"]`
  pour les ajustements avant plafonnement et `virtual_targets` pour l'effet.

Exécuter `python -m unittest test_shadow_morning_weather test_shadow_morning`.
Les tests utilisent des prévisions synthétiques, avec reprise sans météo,
report solaire limité, priorité au gel et exclusion des données ultérieures.
