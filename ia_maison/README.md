# IA Maison - Meylan / 0.1.0

Observation locale exclusivement. GET /api/states toutes les 60 s via le cache HA.
Aucune commande, aucun accès Modbus, aucun appel Netatmo, aucune API OpenAI.
Pas de lecture de SQLite Recorder. Archives gzip CRC par membre, segment horaire
et identifiant de démarrage. Réserve disque 5 Gio, quota cible 5 Gio (contrôle
horaire), durée cible 365 jours sous réserve du quota. Aucun accès aux archives
des autres applications. Modèle sauvegardé atomiquement toutes les 5 minutes.
En cas de redémarrage, trou de données, changement de pente ou bande V3V, la
fenêtre d'apprentissage incomplète est abandonnée. Après panne, trois lectures
réussies avant reprise. Valeurs non numériques/états inconnus conservés comme
qualité, pas imputés à zéro. Rapports anciens des thermostats exclus du modèle;
une valeur stable ne prouve pas un capteur figé. Aucun historique Recorder importé.
Découverte à chaque collecte des entités des domaines utiles (y compris nouveaux
capteurs Wilo); pas de texte libre, caméra, coordonnées GPS ni données de secrets.
Les états de présence home/not_home restent locaux. Les attributs non sélectionnés
ne sont pas enregistrés. Le modèle utilise seulement un sous-ensemble thermique.
Prédiction expérimentale à 30 min par zone climate, régression adaptative légère
évaluée sur les observations suivantes contre une prédiction de persistance.
Les prévisions ne sont pas validées et n'ont aucune autorité; les changements de
cible des pièces, sauts aberrants, mesures manquantes et trous invalident les fenêtres.
Pas encore de modèle causal, MPC, prévisions météo intégrées ni optimisation Wilo.
Écran ingress / et /api/status en JSON (état, qualité, prévisions, erreurs).
Stopper l'application suffit pour suspendre la collecte. Ne pas désinstaller
sans sauvegarde de /data si l'on souhaite garder les données.

## 0.1.1 — Supervision visuelle
Interface HTML locale responsive via Ingress, actualisée toutes les 15 s depuis le statut local. Affiche qualité des états, archives, nombre de prédictions évaluées et erreurs par pièce, avec référence de persistance. Aucun changement du modèle ni des permissions. Compteurs de collecte et d'interruptions par session.

## 0.1.2 — Mémoire humaine
Liste des entités non privées par qualité, recherche, rôle et annotation modifiables, journal horodaté des événements manuels. Les notes sont persistées atomiquement dans `/data/observation/human_knowledge.json`, séparées des mesures et du modèle. Écriture locale via Ingress avec jeton CSRF par démarrage ; aucune commande HA. Fichier corrompu conservé et écriture bloquée. Les annotations n'altèrent ni la qualité des capteurs ni les modèles actuels ; elles préparent l'enrichissement futur. Ne pas saisir de secrets. Les 100 derniers événements sont affichés ; 10 000 maximum conservés, suppression individuelle possible. Les entités de présence privées ne figurent pas dans le catalogue.

## 0.1.3 — Préclassification
Suggestions déterministes d'après identifiant, domaine, unité et classe de mesure. Distinctes des annotations humaines et des états physiques. Filtre prioritaire pour les cas sans suggestion ; suggestions préremplies, confirmation individuelle facultative. Aucun changement du modèle, des mesures ou des équipements. Endpoint local de synthèse `/api/knowledge/summary`. Pas encore d'analyse du registre des intégrations.

## 0.1.4 — Accès ciblé à la mémoire
Endpoints Ingress locaux `/api/knowledge/session` et `/api/knowledge/entity?id=...` pour lire le jeton et vérifier une annotation sans transférer le catalogue complet. Les écritures restent protégées par le même jeton CSRF. Aucun changement du modèle ni des permissions.

## 0.1.5 — Modèle thermique parallèle expérimental
Profils structurés locaux versionnés (surface, hauteurs, émetteurs, voisins,
combles, climatisations, ouvrants). Aucune donnée privée incluse dans le dépôt.
GET/POST /api/thermal/profiles via Ingress, même protection CSRF que la mémoire.
POST remplace le profil complet après validation contre le catalogue observé.
Stockage séparé thermal_profiles.json et thermal_shadow.json dans /data/observation.
Une modification du profil réinitialise uniquement le modèle expérimental de la zone.
Surfaces et hauteur moyenne explicitement connue normalisent les termes de chauffage ;
hauteurs min/max et catégorie qualitative d'isolation restent descriptives. Les termes
hydrauliques, échanges voisins, combles, PAC et occultation sont des indicateurs,
pas des puissances ni un bilan causal. Une mesure mappée indisponible exclut la zone
pour cette fenêtre. Le modèle initial reste inchangé. Comparaison sur mêmes instants
avec l'ancien modèle et persistance, validation toujours false ; aucun pilotage.

## 0.1.6 — Soleil et météo locale
Troisième modèle indépendant, comparé au modèle thermique sans solaire sur les mêmes instants. Les profils locaux acceptent solar_surfaces (azimuth en degrés depuis le nord, tilt 0 horizontal/90 vertical, poids relatif optionnel, cover optionnel). Indice géométrique normalisé corrigé de nébulosité, non irradiance mesurée, sans estimation de watts. Sans occultation fiable l'indice est une opportunité solaire, pas un apport réel ; un cover explicitement lié mais périmé exclut la prévision de jour. Les prévisions solaires 6/24/72h déjà présentes dans HA sont affichées en contexte, pas encore injectées comme mesures instantanées. Aucun nouvel appel météo ou cloud. Le modèle 0.1.5 et son fichier restent intacts, les données privées demeurent locales. Aucun pilotage.

## 0.1.7 — Mémoire de commande RTS
Les profils locaux peuvent déclarer solar_cover_memory (liste explicite de input_boolean locaux synchronisés avec les événements des rideaux). Une valeur stable reste exploitable après une heure, sans être assimilée à une mesure physique. L'indice solaire direct est modulé par la fraction de mémoires ouvertes, à poids égaux, approximation non photométrique. Un état absent/invalide exclut le calcul. Ne mapper que les mémoires initialisées et les correspondances confirmées. Le modèle thermique de référence reste indépendant. Aucun appel cloud ni commande d'équipement.

## 0.1.19 — Cycle complet chaudière et apprentissage hydraulique parallèle

### Fonctionnement
- Nouveau module `hydraulic.py`, sans commande et sans accès Modbus, Danfoss,
  Netatmo ou météo externe. Il réutilise le même cache HA que la collecte actuelle.
- Cycle complet = passage arrêt → commande de chauffe (l'un ou l'autre étage),
  coupure, pic de température observé après coupure, refroidissement jusqu'à la
  commande de redémarrage suivante. La frontière de redémarrage n'a pas de durée
  fictive. Les mesures manquantes et l'incertitude d'échantillonnage sont explicites.
- Le bilan associe départ/retour Shelly, débit estimé, vitesse, hauteur, puissance
  électrique Wilo, commandes V3V, consignes chaudière et départ, et événements de
  consigne des pièces mappées. Les commandes V3V ne sont pas une mesure de position.
  Le ratio idéal (départ - retour)/(chaudière - retour) n'est publié que si les
  températures sont cohérentes, la circulation est confirmée par commande et débit,
  et les données de puissance sont valides. La topologie du mélange reste à confirmer.
- Puissance signée estimée = 1,163 × débit (m³/h) × ΔT (°C), en kW.
  Cumuls positifs et nets séparés, kWh et variation du compteur de fioul par phase
  et par cycle, couverture observée, ruptures de compteur exclues. Le fioul est
  une estimation globale et ne peut pas être alloué uniquement au circuit C.
  Le compteur thermique antérieur et tous ses cumuls restent inchangés.
- Le contexte ECS primaire et la résistance électrique sont séparés. Les cycles
  mixtes ou inconnus ne sont pas présentés comme des cycles chauffage seul.
- La fraîcheur Diematic confirmée est conservée. Les valeurs Wilo constantes
  (défaut, erreurs, mode, consigne) peuvent avoir un `last_reported` ancien malgré
  une liaison active : elles sont corroborées, et non individuellement prouvées,
  par le compteur de vie changeant et les mesures dynamiques fraîches. Les âges
  originaux, la qualité et les raisons de blocage sont affichés. Un état indisponible,
  un défaut non nul ou un compteur de vie figé bloque le calcul de puissance.
- Fenêtres hydrauliques distinctes de 1 h et 24 h avec durées valides. Les séries
  et les cycles ne traversent pas les interruptions, redémarrages ou doublons.
  Les durées de cycles sont estimées à la résolution de collecte (60 s par défaut).
  L'option locale `poll_seconds` accepte désormais 30 s; aucune fréquence n'est
  modifiée automatiquement. Au-delà de 60 s le diagnostic signale une résolution
  insuffisante pour les cycles. 30 s augmente l'archivage et les lectures du cache HA.

### Apprentissage, conservation et validation
- Les modèles existants (30 min, thermique, solaire, inertie, 1/3/6 h) restent
  inchangés. Nouveau candidat 30 min avec puissance circuit pondérée par les
  émetteurs déclarés et la demande, sans prétendre mesurer les watts par pièce.
  Les radiateurs manuels participent sans demande de thermostat. Les mémoires
  de chauffe à 5/15/30/60 min ont des coefficients appris, pas de constante physique
  imposée. En complément, réponse nocturne après arrêt de demande : fenêtres
  complètes de 60 min pour pièces sans radiateurs manuels, sans ECS primaire,
  avec climatisation inactive et consigne stable. Les épisodes interrompus sont
  exclus. La température maximale et son délai décrivent une réponse effective,
  pas une mesure isolée de l'inertie des radiateurs.
- Rejeu strict des archives gzip locales fermées, 14 jours / 128 Mio compressés /
  20 000 relevés maximum. Données historiques sans Wilo ou preuves suffisantes
  non imputées. Les doublons d'horodatage sont exclus, les boots séparés. Modèle
  historique évalué chronologiquement, puis modèle parallèle initialisé par ses
  poids et évalué sur les nouveaux relevés avec compteurs de score remis à zéro.
  Aucune fusion des cumuls historiques et courants. Le rejeu Recorder antérieur
  reste inchangé; aucun nouvel accès Recorder ajouté.
- Fichiers nouveaux dans `/data/observation`: `hydraulic_live.json` (checkpoint
  atomique toutes les cinq minutes) et `hydraulic_replay.json` (résultat dérivé).
  Les fichiers existants, profils et archives brutes ne sont ni migrés ni réécrits
  par ce module. Un fichier courant corrompu est conservé sans écrasement.
- Interface et API: `/api/status/hydraulic_analysis` et ses sous-sections
  `instant`, `cycles_24h`, `recent_cycles`, `latest_cycle_trace`, `predictions`,
  `seeded_predictions`, `replay`, `hydraulic_windows_hours`, `physical_model`.
  Les dernières traces détaillées et les résumés sont bornés. Les scores comparés
  sur les mêmes instants ne constituent pas une validation physique ou causale.
- Tests : `python -m py_compile app.py thermal.py inertia.py hydraulic.py` puis
  `python -m unittest -v test_app test_thermal test_hydraulic`. Dockerfile exécute
  aussi ces tests avant le lancement de l'app. Toujours `control: false`.

## 0.1.20 — Cohérence énergétique, sans étalonnage arbitraire
Les bilans appariés 1/6/24 h comparent uniquement les mêmes intervalles valides,
chauffage circuit C actif et pompe primaire ECS arrêtée. Seuil indicatif 10,5 kWh/L
avec couverture et dérive de température chaudière contrôlées : jamais un rendement
mesuré. Données brutes et modèles préexistants conservés, prévision thermique absolue
non exploitable pour optimisation tant que les mesures ne sont pas étalonnées.
Valeurs statiques ECS et maximum chaudière affichées avec âge et provenance, sans
confondre dernier état connu et état confirmé. Tolérance de 0,5 s sur le seuil des
cycles courts. Jauge et stock estimé distingués, aucun recalage automatique.

## 0.2.0 Preview — consultation seule
Journal accessible depuis le tableau de bord historique (lien en bas). Lecture du cache existant, profils et annotations déjà chargés, navigation dans les archives fermées. Pas de migration ni de commande. Le moteur de décision et le cockpit de recherche G restent hors production. Aucune économie attribuée. Même slug, mêmes options et rétention. Retour possible par restauration de la sauvegarde ciblée de l'application.

## 0.2.4 — régulation et apprentissage après commande

Base `b4aca6c` (0.2.3 de Dot). L'option existante `house_control_enabled`
active la même boucle locale. Le journal de la 0.2.3 et les profils sous
`/data/observation` restent compatibles.

- **Disponibilité.** Le mode maison, la présence et les sélecteurs Danfoss
  sont des états de politique relus dans le cache Home Assistant, qui
  peuvent rester stables plusieurs jours. Une valeur indisponible ou un
  programme incompatible produit un motif précis. Les mesures de
  température des thermostats restent bornées à 20 minutes. Diematic
  conserve son horodatage de lecture physique et ses garde-fous ECS,
  circulation et température. Une commande centrale exige aussi que le
  compteur de vie Wilo ait progressé récemment.
- **Confort.** Pour une pièce en demande, la trajectoire observée à
  objectif constant sert à estimer le déficit restant à 30 minutes. Une
  pièce seule en déficit avec de l'eau chaude entraîne un essai local
  borné à +0,5 °C sur sa consigne, sans hausse centrale. En cas de déficit
  partagé avec un départ bas, les règles centrales de la 0.2.3 restent
  applicables. Chaque ouverture d'essai est recalculée sur une nouvelle
  lecture avant l'envoi.
- **Réponse et apprentissage.** Sur un essai continu et une commande
  attribuée dans HA, le coordinateur rapproche l'écart de confort, la
  trajectoire antérieure, le départ et le fioul estimé. Il conserve le
  résultat après confirmation du retour. Une réponse défavorable reporte
  le même essai jusqu'à trois heures sous conditions comparables de
  température extérieure, départ, soleil et consigne. Une autre pièce
  éligible peut être traitée pendant ce délai. Un trou, un redémarrage
  pendant l'essai ou un changement de contexte rend la mesure non
  concluante. Aucun palier supplémentaire après huit minutes. La
  comparaison de trajectoires reste indicative.
- **Optimisation.** Quand l'ensemble des pièces surveillées présente
  une marge et que la météo est favorable, l'essai à 22,5 °C sur la
  consigne virtuelle de jour est conservé. Une perte de confort ou
  de visibilité sur une pièce surveillée déclenche le retour, qui attend
  une preuve Diematic de fin d'ECS. L'écart de départ et le fioul
  estimé sont enregistrés pour l'évaluation, sans attribution causale
  d'une économie.
- **Conservation.** Le programme cesse d'ajouter aux archives si l'espace
  réservé ou le quota est atteint. Les archives présentes sont conservées.
  `retention_days` reste accepté dans les options historiques.

**Vérification terrain.** Dans l'interface existante, contrôler successivement
la décision, la confirmation HA, le retour de consigne et la réponse thermique
mesurée. Le rejeu partiel en lecture seule du Salon TV à 20,7 °C pour 21,5 °C,
départ à 60,1 °C et température ambiante stagnante, propose une correction
locale à 22 °C. Cet épisode rejoué n'envoie aucune commande. La preuve
d'attribution Home Assistant et l'efficacité thermique restent à vérifier
sur des essais réels. Le Wilo reste en lecture seule et les sécurités du
brûleur restent sous la responsabilité de la régulation native.

Si le pilote est arrêté pendant une dérogation active, la restauration
automatique ne peut pas se faire pendant l'arrêt. Vérifier la consigne sur
l'équipement et le journal avant de remettre un autre régulateur en service.

### Contrat REST et attribution des commandes

L'add-on lit `GET /api/states` via le Supervisor. Home Assistant Core 2026.11.3
sert une liste d'états JSON avec `last_changed`, `last_updated`,
`last_reported` et `context`. La sérialisation peut rester en cache pour
un état identique, même quand son horodatage de rapport progresse en interne.
Les états de politique (mode et présence) sont traités comme tels, tandis que
les données thermiques conservent leurs limites de fraîcheur. Voir
[l'implémentation REST](https://github.com/home-assistant/core/blob/2026.11.3/homeassistant/components/api/__init__.py)
et [la sérialisation de l'état](https://github.com/home-assistant/core/blob/2026.11.3/homeassistant/core.py).

Core retourne les changements observés dans le contexte de l'appel de
service pendant son exécution. Une réponse HTTP 200 peut contenir une liste
vide. La 0.2.4 exige le dernier changement pertinent de chaque actionneur
dans cette réponse, puis une relecture avec le même contexte, la consigne
demandée et un `last_updated` postérieur à l'intention. Un résultat
non attribuable reste en attente puis passe en vérification, sans renvoi.
Une reprise après coupure peut restaurer une consigne dont la propriété
reste démontrée. Elle écarte l'épisode interrompu de l'apprentissage.

Le test `python -m unittest -v test_house_control.RESTCycleTest` utilise
les chemins GET et POST de l'application avec des réponses JSON
synthétiques, dont un mode/presence stable, un état retardé, une réponse
de service vide et un redémarrage pendant une dérogation. Le format est
vérifié dans le code de la version Core installée. Les réponses exactes de
la passerelle Supervisor et celles d'une commande Danfoss réelle restent
à relever à Meylan pendant un essai autorisé. La confirmation initiale
garde ce contrat en 0.2.4.1.

### Wilo — contrat de préparation de l'intégration

Le pont **Wilo to MQTT 0.1.8** installé publie le débit estimé, la hauteur,
la puissance, les défauts, le compteur de vie, le mode et les consignes
relatives. Le code publié en 0.1.8 annonce des capteurs MQTT et ne s'abonne à
aucun topic de commande. Il comporte une opération de maintenance à
usage unique, distincte du pilotage, qui synchronise la mémoire de démarrage
et restaure MANUAL. Le pont limite cette opération au profil **4,5 m nominaux
sur pompe 7 m** et conserve la commande ON. Cette condition d'éligibilité
ne fixe pas la plage d'une régulation en service.
[Source du pont 0.1.8](https://github.com/ericdroguet/ha-addon-wilo-to-mqtt/blob/c4b197a7567269975d4e9a647d281c4c555040eb/wilo_to_mqtt/main.py)

Un futur actionneur devra disposer d'un contrat temporaire validé par le
pont, d'une plage de régulation autorisée et vérifiée pour le mode en place,
d'un retour indépendant de la consigne effective et d'un délai de repli
vers la régulation locale même si IA Maison s'arrête. La décision devra
appartenir à un seul pilote et céder la main en cas de défaut, de perte de
liaison ou d'intervention manuelle. L'opération de mémorisation actuelle
n'offre pas ce contrat. La 0.2.4 utilise uniquement la télémétrie Wilo.

## 0.2.4.1 — fraîcheur et restitution Danfoss

Si la réponse REST d'un thermostat participant au pilotage maison paraît
trop ancienne, IA Maison demande en un seul appel au moteur de modèles de
Home Assistant l'horodatage de rapport de son état en mémoire. Ce rendu lit
le cache de Home Assistant, sans interroger les appareils ni appeler un
service de chauffage. L'horodatage n'est repris que si le contexte, le mode
et `last_updated` correspondent exactement à l'état REST initial. Une
mesure réellement ancienne, une réponse indisponible ou un changement
concurrent ne sont pas requalifiés. Les motifs de rejet distinguent
désormais l'âge du rapport, l'indisponibilité, le contexte et le mode.

La limite d'âge des mesures, le seuil de correction de confort et les
protections hydrauliques restent en vigueur. L'absence de correction à un
écart de 0,3 °C est compatible avec une pièce effectivement analysée.

### Restitution Danfoss et reprise du journal

La restitution utilise le service individuel `climate.set_temperature`.
Elle peut avoir lieu avant l'échéance sur un rapport frais lorsque le seuil
de fin est atteint. À l'échéance, elle est évaluée indépendamment du
nombre de rapports thermiques. Dès la fin du créneau, l'add-on laisse le
planning appliquer sa nouvelle cible et attend de la relire dans HA.

Si le contexte a changé après une commande confirmée, la restitution
exige un historique local Recorder qui relie la commande à l'état relu.
La consigne, le mode et les attributs de programmation doivent rester
stables. Seuls la mesure ambiante et l'état de chauffe peuvent varier.
Une nouvelle lecture juste avant l'appel vérifie que le thermostat et
les sélecteurs n'ont pas changé. La confirmation du retour exige
toujours un accusé HA attribuable et une relecture. Une intervention
manuelle observée annule la restitution différée. Un historique absent,
incomplet ou incompatible laisse le retour bloqué. Recorder ne permet
pas de prouver une intervention qui n'a produit aucun état enregistré.

Après autorisation d'installer le candidat, conserver
`/data/house_control.json` et consulter le bloc « Pilotage maison » dans
le statut. Avec le pilotage désarmé, l'add-on reste en lecture seule.
Une fois le pilotage réarmé, il peut reprendre automatiquement une
dérogation Danfoss confirmée dans un journal 0.2.4 en `attention`. Si le
contexte d'origine a disparu, Recorder doit montrer la transition de
la cible initiale vers la dérogation entre l'intention et la
confirmation. La recherche est limitée aux dernières 24 heures. Le
retour automatique reste limité au créneau d'origine. Si le planning a
déjà repris avec une consigne confirmée, la session se clôt sans
écriture. Sinon, le motif du blocage apparaît dans le statut. Garder
le pilotage désarmé si la situation exige une intervention du propriétaire.
Une intention d'écriture incertaine ou un journal illisible reste en
vérification. Conserver le fichier pour le diagnostic.

Sans deux rapports distincts après confirmation de la commande,
l'effet reste `effet_non_mesurable`. Après un retour confirmé, une
observation en mémoire peut continuer jusqu'à dix minutes si les
conditions restent comparables. Ce suivi en lecture seule n'alimente
pas l'apprentissage. Un redémarrage abandonne cette évaluation
en mémoire et conserve le journal.

## Prévisions météo autonomes

IA Maison interroge Open-Meteo avec un travailleur indépendant de la boucle
de pilotage. Il réutilise le contrat horaire du producteur solaire historique
et actualise au plus toutes les 30 minutes. Le cache local horodaté
`weather_forecast.json` survit au redémarrage. En cas d'échec, il reste
utilisable trois heures au maximum. Une donnée absente, périmée ou aux
unités inattendues reste indisponible. Les échéances sont calculées en UTC,
y compris au changement d'heure en France.

Une réponse HTTP tronquée laisse le cache à son âge initial et le
travailleur réessaie au prochain rafraîchissement. Les variables sont
validées séparément. Un trou de rayonnement invalide le cumul solaire
concerné, tandis que les températures disponibles restent utilisables
par les projections d'énergie. Une interpolation exige les deux
valeurs de la variable concernée aux heures adjacentes.

À 30 minutes, température, vent et nébulosité sont interpolés entre
deux échéances horaires du modèle. Le rayonnement conserve la moyenne de
l'heure se terminant à l'horodatage indiqué. Le tableau distingue la
température extérieure mesurée de la température du modèle.

Le contexte météo fournit la température, le rayonnement global en W/m²,
le vent en km/h et la nébulosité en pourcentage. Les cumuls en kWh/m²
sur 6, 24 et 72 heures exigent un horizon complet. Les scénarios
d'inertie, le contexte solaire, l'arbitrage maison et les projections
d'énergie peuvent utiliser le même cache. Les projections d'énergie
utilisent une température par heure si l'horizon est couvert. À défaut,
elles restent conditionnelles à la dernière température extérieure
mesurée. Le réemploi des anciens relevés et prévisions reste possible
si leur provenance et leur fraîcheur sont connues.

Les nouveaux relevés conservent la date de récupération du lot. Cette
date indique quand IA Maison disposait de la prévision. Elle ne prétend
pas être la date de publication du modèle externe. Le rejeu ne peut pas
utiliser un lot récupéré après l'observation. Les fichiers d'historique
existants restent lisibles. Le backtest énergétique conserve sa référence
à dernière température connue et ne réinterprète pas les archives en
prévisions ayant existé à l'époque.

Chaque fichier horaire garde un exemplaire complet par lot de
prévisions. Les lignes suivantes conservent la date de récupération
et leurs cumuls, et le rejeu restaure la série uniquement à partir
d'une ligne précédente du même fichier. Les consommateurs hérités
peuvent toujours lire leurs anciennes entités si elles sont disponibles.
Le nouveau cache n'émet aucune entité MQTT sous les anciens noms.


## 0.2.4.2 — reprise Danfoss et quarantaine locale

Recorder peut omettre `options` sur les sélecteurs et les capacités
`hvac_modes`, `min_temp`, `max_temp` et `target_temp_step` sur Danfoss.
Le rapprochement tolère ces absences précises. Une valeur enregistrée
doit concorder avec la relecture. Les valeurs de consigne et de mode,
la continuité des sélecteurs et les horodatages restent vérifiés.

Le champ `decision.danfoss_history_blocker` dans
`/api/status/house_control` détaille le prédicat qui a bloqué la reprise
sans exposer de valeurs issues du journal ou de Recorder. Si le propriétaire
a lui-même rétabli la consigne attendue, l'add-on peut clôturer la session
après relecture, sans appel au service de chauffage ni effacement du journal.

Une restitution dont l'attribution n'est pas établie est journalisée
pour le thermostat concerné dans `session.danfoss_incidents`. Le pilote
garde les données de l'intention et de son éventuel accusé. Une session
0.2.4 ou 0.2.4.1 confirmée peut encore être restituée avec les preuves
requises. Si elle passe en quarantaine, le pilote attend une consigne de
planning vérifiée par relecture pour clôturer l'incident. Une commande
incertaine n'est pas renvoyée et sa clôture attend aussi l'échéance.
L'ouverture et la clôture figurent dans le journal courant. Le retour
associé à un incident n'alimente pas l'apprentissage.

Une quarantaine maintient l'exclusivité du pilote et bloque les nouvelles
actions sur le circuit C et Ève. L'observation continue. Un seul autre
essai Danfoss peut démarrer lorsque les lectures Diematic et Wilo sont
exploitables et que chaque thermostat en quarantaine est en mode manuel,
inactif du point de vue de la demande HA et réglé au plus à sa consigne
initiale. Deux rapports frais distincts, espacés d'au moins cinq minutes,
doivent confirmer cette situation. La preuve se reconstitue après chaque
redémarrage et est vérifiée avant l'ordre. Si elle disparaît pendant
l'essai, le pilote tente le retour de la dérogation qu'il peut encore
attribuer et abandonne son évaluation. L'état de demande HA ne mesure
pas une position de vanne ni un débit au radiateur.

Pour la validation à Meylan après autorisation, installer avec le
pilotage désarmé et vérifier le journal conservé. Lors du premier
réarmement surveillé, suivre la relecture du retour ou le motif de
quarantaine avant d'évaluer un autre essai. Si la preuve de restitution
manque, conserver le journal et vérifier la cible dans Danfoss. Avant
un retour à une version antérieure, désarmer tous les pilotes pour
conserver l'exclusivité lorsque le journal contient un incident.

## 0.2.4.3 — fraîcheur pendant la quarantaine

Pour les thermostats en quarantaine, la vérification groupée du cache de
Home Assistant utilise le seuil de 420 s exigé par la preuve d'isolement.
Un rapport réellement plus ancien reste insuffisant. Les autres pièces
conservent le seuil de 1 200 s et la vérification ne sollicite pas Danfoss.

## 0.2.4.4 — confirmation Danfoss dès l'accusé

Après avoir journalisé une intention puis un accusé attribuable,
IA Maison relit une fois le cache de Home Assistant via le Supervisor.
Cette lecture bornée à un délai réseau de trois secondes respecte les
mêmes exigences que la confirmation au cycle normal. La consigne et le
contexte doivent correspondre à l'accusé, l'état doit avoir été mis à jour
après l'intention et la politique de la pièce et de la maison doit rester
compatible. Cela réduit le délai pendant lequel un rapport ambiant peut
remplacer le contexte avant confirmation. La restitution suit la même
procédure.

Si la lecture ne confirme pas la commande, le cycle normal reprend
la vérification. La consigne visible seule ne prouve pas l'attribution.
Le journal conserve l'intention et l'accusé même en cas d'interruption,
sans réémission automatique. Le statut peut distinguer un accusé absent,
un état indisponible, une consigne ou un contexte différent, une date
incompatible et un changement de politique.

## 0.2.4.5 — fin de dérogation Ève en mode nuit

Le passage en mode nuit empêche toute nouvelle dérogation Ève. Il permet
de restituer une dérogation existante si l'attribution est toujours établie
sur les deux têtes et si le programme local ainsi que la consigne de confort
sont inchangés. Le régulateur revalide ces conditions avant l'ordre groupé
et attend une confirmation attribuable sur les deux têtes.

Si les deux têtes sont déjà revenues à la consigne initiale, le pilote peut
clore la session, y compris si elle était en `attention`. Ce constat ne
compte pas comme une restitution automatique et n'alimente pas l'apprentissage.
Le journal précise la cause lorsqu'une divergence, une intervention sur une
tête ou un changement du programme empêche le retour.

## 0.2.4.6 — attribution Danfoss et motif par pièce

Chaque dérogation Danfoss et sa restitution utilisent un seul appel
`climate.set_temperature` via le [WebSocket interne du Supervisor](https://developers.home-assistant.io/docs/apps/communication/#home-assistant-core).
IA Maison journalise l'intention, authentifie la connexion avec le jeton
du Supervisor, puis conserve le `context.id` renvoyé par
[Home Assistant Core](https://github.com/home-assistant/core/blob/2026.11.3/homeassistant/components/websocket_api/commands.py).
La relecture REST du cache doit confirmer la consigne, le même contexte,
une mise à jour postérieure à l'intention et la cohérence du programme.
L'accusé du service et la relecture HA ne mesurent pas la réponse thermique.

Si la connexion échoue ou si l'accusé manque, le journal conserve
l'intention et le pilote refuse l'attribution. Aucune réémission ni
bascule vers REST après un résultat incertain. Les vérifications de
priorité manuelle et de récupération après redémarrage restent en place.
La confirmation via le Supervisor et la propagation du contexte par
l'intégration Danfoss restent à vérifier sur l'installation lors d'un
essai autorisé.

Le tableau de bord affiche le motif par pièce à partir de
`/api/status/house_control/decision/room_decisions`. Il indique les exclusions
locales, les blocages communs et la priorité accordée à une autre pièce.
Une correction proposée ou en attente reste distincte d'une dérogation
confirmée.

### 0.2.4.7 — confirmation Danfoss et consigne virtuelle C adaptative

#### Danfoss et Salon TV

Le journal distingue l'échec avant envoi, le résultat perdu après envoi possible,
l'accusé sans contexte et la réponse discordante. Une écriture incertaine reste en
quarantaine. Deux lectures concordantes de l'état Core peuvent clôturer l'incident
si la cible initiale est de nouveau présente. Elles peuvent partager le même état
Core et établissent la cohérence du cache, sans démontrer deux remontées physiques,
l'auteur du retour ou la cause de l'entrée à 22 °C. La reproduction terrain de cet
incident doit être faite séparément sur l'installation autorisée.

Au Salon TV, après six minutes de rapports indépendants stables, une sonde qui
confirme le confort peut opposer un veto à la demande isolée de la tête. Une demande
d'essai local avec cette sonde exige un déficit corroboré par les deux mesures
pendant six minutes supplémentaires, avec renouvellement des deux rapports.
Une divergence reste journalisée si la sonde disparaît ou devient périmée. Le
chauffage natif Danfoss reste autonome. Le circuit C n'obtient aucun vote de marge
chaude de ce veto. Une lecture douteuse est signalée dans la couverture et bloque
les baisses. Lorsque les deux mesures sont cohérentes, la réduction utilise la
plus froide. Les valeurs de stabilité et d'accord de la sonde sont des seuils
de décision à vérifier sur place, notamment lors de changements d'occultation.

Un échec de boost reste associé à l'objectif, à la source de confort, au régime,
à la météo et à la chaleur disponible. Un résultat indéterminé ou non mesurable
laisse cet échec applicable. Le journal distingue la variation de température
observée, l'écart à la tendance attendue et l'incertitude causale. Il conserve
l'attribution et la procédure de restitution indépendamment du verdict thermique.

#### Première réception du circuit C

Une mise à jour conserve les options enregistrées. Pour installer en observation,
appliquer la séquence suivante lors d'une intervention autorisée.

1. Avant l'arrêt des versions en place, vérifier le journal et l'état relu de
   chaque session Danfoss, Ève et C. Attendre la fin de la session ou la
   restitution confirmée d'une dérogation attribuée. Une session en attention
   demande une vérification de la consigne sur l'équipement. Conserver le
   journal, les archives et l'apprentissage.
2. Désarmer les pilotes disponibles dans la version en place. Vérifier les
   valeurs effectives de `house_control_enabled`, `supervised_pilot_enabled`,
   `active_circuit_c_enabled` et `circuit_c_adaptive_enabled` (toutes à
   `false`). Laisser `circuit_c_rearm` vide et `circuit_c_stop` à `false`
   pour l'installation en observation, une fois tout arrêt demandé confirmé.
   Vérifier également l'arrêt du régulateur C externe. Si
   `house_control_enabled` reste actif avec adaptation désactivée et journal
   vide, le pilotage jour historique peut encore commander.
3. Mettre à jour séparément le pont Diematic et IA Maison. Pour la première
   mise en route du pont, garder `diematic3_verified_circuit_c` à `false`.
   Après chaque redémarrage, vérifier les options appliquées, le statut des
   pilotes, la stabilité des consignes relues et l'absence de nouvelle commande.
   Les options de lecture avancée permettent d'examiner les limites d'eau et de
   chaudière. L'ouverture du canal de commande vérifiée est une étape ultérieure.

Avant une activation distincte autorisée, vérifier au panneau **PERM JOUR**
et la valeur jour initiale. Vérifier que le `schedule.*` dédié dans
`circuit_c_schedule` concorde et reste `on` en confort continu. Une borne de
minuit entre deux blocs `on` ne termine pas l'essai. AUTO ou un horaire
discordant suspend les nouveaux essais. Le pont revérifie le mode du panneau
avant toute écriture adaptative. Cette réception couvre uniquement le registre
jour. Sur le Salon TV, observer la cadence, la stabilité et l'accord des deux
mesures. Une divergence persistante suspend les baisses de C ; le chauffage
natif Danfoss reste autonome.

Pour l'activation, vérifier les lectures avancées (`diematic3_advanced_read`),
puis ouvrir `diematic3_verified_circuit_c` sur le pont pendant que les pilotes
IA sont encore désarmés. Vérifier les lectures, le mode et l'identifiant du
pont. N'activer `house_control_enabled` et `circuit_c_adaptive_enabled`
qu'après concordance du registre jour avec `circuit_c_fallback_day` ou la
valeur explicitement réarmée. Conserver la priorité ECS et les limites natives.
L'enveloppe utilisateur de 19–25 °C est resserrable et le pas exploratoire est de
0,5 °C. Une hausse garde 2 K de réserve sous les limites d'eau et chaudière et
au moins 3 K d'allocation par pas. Un départ qui s'écarte de plus de 4 K de sa
demande, le gel ou le débit insuffisant empêchent l'exploration. Ces seuils sont
des paramètres conservateurs de réception.

Le pilote acquiert une référence stable d'au moins 45 minutes, prolongée jusqu'à
trois heures quand trois cycles comparables manquent. Il observe ensuite le palier
pendant 90 minutes au minimum, dans une fenêtre active de trois heures bornée par
le régime. La conservation exige des rapports distincts, le maintien du confort et
une variation corroborée de la consigne d'eau et du départ réellement relu. Le
journal associe une baisse refusée au régime, aux objectifs, à la météo, au soleil,
aux réglages Wilo et aux limites. Une interruption ECS ou des données absentes
n'établissent aucun échec thermique. En cas de déficit dans un nouveau contexte,
le statut expose la réévaluation et maintient l'arbitrage des corrections locales
et du déficit collectif.

Trois cycles comparables avant et après sont requis pour le verdict énergie.
Une hausse du fioul estimé au-delà de 0,05 L/h ou une marche médiane qui perd
plus de 30 s et tombe à quatre minutes ou moins rend la comparaison défavorable.
Un palier confortable avec énergie insuffisamment documentée reste provisoire.
La comparaison passive se poursuit au plus six heures depuis la première lecture
du palier. Les cycles ayant changé de consigne locale ou dépourvus de ce
renseignement sont exclus. Une autre session de régulation ou un changement
de consigne locale relevé dans les cycles interrompt la comparaison. À l'échéance, une couverture insuffisante clôt la comparaison avec le
verdict `non_concluant`. Avant une nouvelle baisse, le pilote doit acquérir au
palier actuel une référence fraîche, avec au moins trois cycles comparables et une
estimation fioul exploitable. Ces mesures servent au prochain essai.

Si la comparaison différée d'une baisse devient défavorable, le journal mémorise
le palier refusé et son contexte. À conditions comparables, le pilote propose
de revenir à la valeur qui précédait cette baisse. La relecture du propriétaire,
de la consigne et du régime, l'absence de priorité ECS, la couverture du confort
et la marge d'eau conditionnent le repli. La confirmation Modbus clôt le retour.
Une correction locale justifiée conserve la priorité. Le statut distingue confort,
énergie défavorable, résultat non concluant et baisse estimée. Toute économie
terrain reste à vérifier sur des périodes comparables.

#### Requalification Wilo et admission à la cible (candidat R&D)

Le pilote distingue l'arrêt de la pompe C confirmé par Diematic, le défaut
Wilo, le débit insuffisant et la perte de preuve de circulation. Si la dernière
relecture révèle l'arrêt, le journal en conserve la date pour le redémarrage.
Un compteur de vie qui cesse de progresser invalide aussi la référence de
circulation. La reprise requiert deux relevés distincts et postérieurs à
l'interruption : lecture Diematic avec pompe C en marche et ECS inactive,
débit Wilo suffisant et progression du compteur de vie. Le pilote reconstitue
ensuite sa référence avant toute nouvelle baisse.

Le débit numérique sert toujours à l’observation. Pour autoriser un nouveau
palier C, IA Maison lit aussi l’état JSON de
`sensor.wilo_circuit_c_preuve_debit`, découvert sur le topic MQTT
`wilo/circuit_c/flow_proof`. Il vérifie la concordance avec le débit numérique
et la date UTC prise par le pont à la fin de la lecture Modbus. Une acquisition
future ou vieille de plus de 120 secondes ne permet pas de lancer l’essai.
Les horloges du pont et d’IA Maison doivent donc être à l’heure.

Après interruption, deux acquisitions doivent appartenir à la même session du
producteur, être postérieures à l’arrêt et progresser en date et en séquence.
Des valeurs numériques identiques peuvent constituer deux acquisitions. La
réémission MQTT d’un paquet déjà reçu conserve son identité et ne fait pas
avancer la reprise. En fonctionnement normal, plusieurs lectures du même
rapport restent utilisables pendant sa fenêtre de validité.
Avec le producteur 0.1.8 d’origine, les observations restent disponibles et
l’absence de la nouvelle preuve bloque l’ouverture d’un palier.

Un essai interrompu garde son échéance. Le repli à la consigne précédente
peut être envoyé avec un débit Wilo indisponible si la relecture Diematic
confirme le régime, les pompes, la valeur et l'attribution de l'ordre. Seule
la confirmation de la valeur et de l'identifiant de retour clôt le repli.

Une zone Ève observée devient une pièce attendue, y compris si elle apparaît
uniquement à la dernière relecture ou lorsque le pilotage est désarmé. Si
elle disparaît ensuite, son absence bloque une nouvelle baisse.

Pour une baisse, deux mesures distinctes par source de confort sont requises
dans les 15 dernières minutes. Au Salon TV, cette condition s'applique à
la tête et à la sonde indépendante. Une baisse d'un demi-degré peut partir
à la cible si toutes les pièces y sont ou la dépassent sur cette fenêtre et
si aucune n'a refroidi de plus de 0,1 K depuis sa mesure la plus chaude.
Hors consigne de repli, cette voie requiert un palier déjà qualifié dans le
même contexte.

Pendant cet essai, un déficit de 0,2 K confirmé pendant 10 minutes par la
même source déclenche le repli. Une perte de plus de 0,3 K sur une mesure
fiable le déclenche immédiatement. Le pilote suit le dernier horodatage de
chaque source, y compris après un retour au confort. Une mesure reçue hors
ordre, ou deux valeurs contradictoires pour un même horodatage, suspendent
la validation jusqu'à une nouvelle mesure de cette source. Si une preuve
manque encore à l'échéance, le pilote demande le repli sans enregistrer
d'échec thermique. Ces critères ont été évalués en simulation.

#### Arrêt et reprise

1. Activer `circuit_c_stop` dans les options IA Maison et appliquer la configuration.
   L'arrêt Circuit C cible à la fois l'adaptation et le pilotage jour historique.
   Le pont invalide les commandes adaptatives en attente, bloque les suivantes
   et tente le retour à la valeur de départ dont il conserve l'attribution.
   La restitution attend une lecture sûre hors ECS. La durée de validité de
   90 secondes limite l'envoi d'un ordre, tandis que le pont confirme séparément
   l'état réellement relu. L'arrêt invalide la file du canal adaptatif vérifié.
   Les commandes manuelles et les anciens canaux MQTT conservent leur propre
   traitement. Après l'arrêt de leurs producteurs, attendre le traitement des
   anciens ordres en file et vérifier la consigne finale relue au panneau.
2. Consulter le statut Circuit C. « Arrêt confirmé, repli relu et confirmé »
   indique un retour vérifié. « Arrêt confirmé, restitution non vérifiée »
   appelle une vérification au panneau. Vérifier également l'arrêt si le pont
   est indisponible et qu'aucune confirmation n'est publiée. Une valeur modifiée
   manuellement ou une écriture incertaine reste préservée. Un ordre en
   attention sur la même session du pont demande explicitement cet arrêt,
   même si la consigne initiale est toujours visible. Cela couvre aussi le
   cas où le pont possède encore le palier précédent. Attendre le nouvel
   identifiant de session émis à l'arrêt confirmé avant le réarmement.
3. Après une coupure du pont ou un arrêt, vérifier physiquement le mode et la
   consigne au panneau, ainsi que l'arrêt des anciens pilotes. Pour reprendre,
   désactiver `circuit_c_stop` et saisir `circuit_c_rearm` sous la forme
   `identifiant_affiché:consigne_jour_vérifiée`, par exemple avec une consigne
   `22.5`. L'identifiant figure dans le statut Circuit C. Deux lectures Modbus
   fraîches distinctes concordant avec HA et une vérification au pont sont
   nécessaires. Le réarmement accepte la valeur observée sans écriture de
   température et sans lui attribuer une commande antérieure. Il préserve
   l'apprentissage et autorise ensuite de nouvelles décisions autonomes.
   L'identifiant change à chaque réarmement, arrêt et redémarrage du pont.
   Après confirmation, effacer la demande de réarmement dans les options.

#### Matrice de réception hors production

| Scénario | Comportement du candidat |
| --- | --- |
| Pic isolé 22 → 26 °C et retour | Couverture signalée, aucune marge supplémentaire, essai en cours rejeté |
| Tête froide seule, deux sondes froides, divergence puis sonde absente | Veto, essai local admissible après confirmation, puis suspension du boost respectivement |
| Baisse refusée, repli puis redémarrage après trois heures | Palier encore exclu à contexte comparable, nouvelle exploration après changement de réglage Wilo |
| Fioul estimé 1,2 → 1,8 L/h et marche 270 → 180 s | Verdict défavorable et repli pendant l'essai |
| Verdict défavorable après conservation d’une baisse | Repli d’un demi-degré confirmé, échec mémorisé et intervention externe préservée |
| Six heures sans référence suffisante ou dérogation locale pendant la comparaison | Résultat non concluant, acquisition d’une nouvelle référence avant la prochaine baisse |
| Cycles longs ou mixtes | Confort et réponse d'eau évalués, énergie provisoire puis comparée sur les cycles admissibles |
| Météo plus froide et réglages Wilo modifiés | Validation existante réévaluée, correction locale préservée |
| Arrêt d'un ordre en file, arrêt après écriture ou changement manuel | File invalidée, confirmation du repli par lecture complète ou état non vérifié |
| Ordre non confirmé sur la même session, avec ou sans palier antérieur attribué | Arrêt préalable demandé, aucun rejeu du palier, réarmement avec le nouvel identifiant |
| Coupure du pont, avec valeur inchangée ou modifiée par un humain | Aucun rejeu, réarmement vérifié sans attribution de l'ancien ordre |
| Minuit et horaire HA discordant | Confort continu maintenu, aucune exploration du registre nuit |
| Boost défavorable puis observation indéterminée | Échec comparable conservé, retour Danfoss traité indépendamment |

### 0.2.4.8 — restitution des dérogations Ève après télémétrie

À la confirmation du boost, le journal conserve l’horodatage de chacune des
deux têtes. Si la télémétrie remplace le contexte d’une tête, le moteur
vérifie dans Recorder la continuité depuis cet ancrage et relit les deux
têtes et le programme avant le retour groupé. La fenêtre de récupération
de cinq minutes après la durée maximale sert uniquement à vérifier un retour.

Un conflit d’attribution observé sur une tête fraîche place la session en
`attention`, même si l’autre tête est indisponible. Cet état survit au
redémarrage. Vérifier alors les consignes sur les deux têtes. Une intervention
entre la dernière relecture et l’exécution du service Home Assistant peut
encore être écrasée.

### 0.2.4.9 — restitution des dérogations Danfoss au passage en nuit

Si la maison passe en nuit après la confirmation d’une dérogation Danfoss,
IA Maison peut rendre la main au programme de la pièce. Recorder doit
confirmer l’heure du passage en nuit et la continuité des modes de
programmation. Le moteur relit le créneau et la consigne avant l’envoi.
Si la consigne prévue a déjà été rétablie à la main, l’incident se clôt
sans nouvelle commande. Le mode nuit seul ne lance aucune dérogation.

Deux limites ont été reproduites en simulation. Un renommage du capteur
avant le passage en nuit peut bloquer le retour. Si la fin du créneau a
été avancée, l’incident peut rester ouvert alors que la nouvelle consigne
est déjà appliquée. Une intervention manuelle entre la dernière relecture
et l’exécution du service Home Assistant reste possible.

### 0.2.4.10 — preuve de débit Wilo pour les nouveaux paliers du circuit C

Avant un nouveau palier, IA Maison vérifie l’acquisition de débit horodatée
publiée par le pont Wilo 0.1.9 et sa concordance avec le débit affiché.
Si cette preuve manque, le repli d’un palier déjà attribué reste possible
après vérification de la consigne au registre et des protections Diematic.

### Candidat 0.2.4.11 — apprentissage des boosts par pièce

L’apprentissage distingue le retour programmé du réduit au confort du redémarrage de la demande dans un créneau inchangé. Chaque reprise se compare à des reprises de même type dans la même pièce. Une reprise suivie sous le programme natif sert de témoin à une reprise avec dérogation puis restitution confirmées. La trajectoire après restitution fait partie de la comparaison. Un retour à la bonne consigne peut ainsi être suivi d’un dépassement tardif. Deux paires distinctes et concordantes sont nécessaires pour ajuster les boosts suivants. Dans ce candidat, la comparaison suit notamment la température 30 et 90 minutes après restitution, avec des témoins alignés sur le même temps écoulé. Le délai de retour durable dans la plage cible, les déficits et les dépassements aident à distinguer ce cas d’une pièce qui se serait réchauffée aussi vite en régime natif.

La décision porte sur le prochain boost qui satisfait déjà les critères du contrôleur. Elle peut en raccourcir la durée ou le laisser au programme natif. Un déficit persistant, accompagné d’une meilleure remontée locale sous boost que chez ses témoins comparables, peut justifier un essai légèrement plus long lorsque la durée précédente laisse de la marge. Le plafond de 20 minutes, l’amplitude de +0,5 °C, la marge avant la fin du créneau et les retours anticipés restent applicables. Aucune annotation par cycle n’est nécessaire.

L’option facultative `inhibited_boost_rooms` accepte les identifiants des zones Danfoss et l’identifiant du groupe Ève. Sa valeur par défaut est une liste vide. Ajouter une zone empêche ses nouveaux boosts IA. Retirer cette zone de la liste rend les prochains boosts de nouveau admissibles selon les critères usuels. Toute restitution déjà engagée suit la procédure d’attribution existante. Une liste invalide suspend les nouveaux boosts locaux et signale l’erreur dans le journal applicatif.

Le journal `house_control.json` conserve jusqu’à huit témoins natifs et huit boosts terminés par pièce, ainsi que les changements de décision. Le dernier bilan comparé apparaît sous `last_boost_evaluation` avec le motif et, si un témoin a pu être apparié, les températures mesurées ou interpolées aux horizons de suivi, le dépassement et le déficit cumulé en °C·h pour les deux trajectoires. L’évaluation courte déjà présente pendant la commande continue de servir aux garde-fous existants. L’option `house_control_enabled` continue de conditionner l’émission des commandes. Une comparaison interrompue par une mesure manquante, un changement manuel ou un redémarrage reste non concluante. Les résultats des rejeux synthétiques décrivent le comportement logiciel. Le bénéfice thermique et la consommation dans la maison restent à mesurer.

### Référence d’ambiance du Circuit C adaptatif (candidat local)

L’option facultative `circuit_c_ambient_sources` utilise une liste vide par défaut.
La valeur historique `[salon_tv_eve]` conserve le comportement précédent. Choisir
`[salon_tv_icon]` seulement après avoir vérifié que le Link CC utilise l’Icon mural
comme référence pour la mesure ambiante du Salon TV. Ce mode utilise le
`current_temperature` de la zone Danfoss, jamais sa consigne ni un capteur HA miroir.
L’installation est configurée en °C. La même entité fournit l’autorité du programme
et la température ; elle ne compte qu’une fois dans les mesures de confort.
L’Ève du Salon TV reste dans les diagnostics, mais ne participe ni au vote du circuit C
ni aux nouvelles corrections locales du Salon TV dans ce mode. Il n’y a pas de repli sur
l’Ève si la donnée Danfoss manque. La tête Danfoss garde sa consigne, son programme,
sa demande et le contrôle du radiateur. La sélection ne démarre aucun essai supervisé.
Les autres pièces gardent leurs règles habituelles.

La baisse du circuit exige des publications HA distinctes sur les sources requises,
une ambiance qualifiée et la satisfaction des critères collectifs, hydrauliques et de
planning. Une relecture du même rapport ne valide aucun délai. Si le confort ou sa
preuve disparaissent pendant la baisse, le retour vérifie le régime, le propriétaire,
la génération du pont et la consigne courante, puis attend confirmation de Diematic.
Une comparaison énergétique sans cycles comparables reste non concluante.

Dans le statut du coordinateur, `decision.circuit_decision_trace` explique le cycle
courant et `session.circuit_decision_history` conserve les changements récents.
`decision.circuit_report_coverage` compte les publications HA réellement observées
des deux sources depuis le démarrage, dans les limites de rétention affichées.
Une pièce à la cible en l'absence de demande peut encore se réchauffer. La cause et la
puissance de cet apport restent inconnues sans mesure indépendante. La position
déclarée d’un volet RTS après commande manuelle ne prouve pas sa position physique.

Après appairage, comparer des relevés contemporains de l’Icon, du Link CC et de Home
Assistant. Vérifier le lieu de mesure en chauffe et au repos. Faire la bascule avec
le circuit C désarmé et sans restitution ni commande en cours. Les publications
identiques comptent seulement si leur `last_reported` avance réellement ; un
rafraîchissement du statut ou un capteur miroir ne fournit pas une nouvelle mesure.
Les garde-fous du circuit C conservent leurs fenêtres existantes. Pour revenir à
l’ancienne référence, désarmer et attendre la fin d’une restitution éventuelle avant
de restaurer `[salon_tv_eve]`. Une liste vide ne retire pas l’Ève de la logique historique.

### Journal du chauffage (prototype V3 hors production)

Dans IA Maison, **Décisions de chauffage** ouvre l’historique local. Le lien **Rejeu synthétique**
consulte un jeu synthétique reproductible. L’instant sélectionné borne les
observations, les décisions et les confirmations affichées. Un ordre envisagé,
une application observée au pont et une restitution confirmée ont des états distincts.

La route de consultation est `GET /api/v3/heating-journal`. Elle accepte `mode=local`
ou `mode=replay` et un instant facultatif `at` (horodatage Unix ou ISO avec fuseau).
L’écran `/chauffage` utilise la même projection. Une base SQLite propre à cet
écran retient les changements de décision et un relevé toutes les cinq minutes,
dans la limite de 24 heures et 512 entrées. Le premier démarrage présente les données
disponibles dans le journal antérieur. La collecte reprend les entrées du cycle
de l’application et enregistre leur heure de publication ou d’acquisition connue.

Les degrés-heures locaux s’additionnent sur les pièces suivies pendant la fenêtre
affichée. Deux rapports d’ambiance distincts et rapprochés encadrent chaque
intervalle intégré. Un changement de consigne, de source ou un trou de mesure
réduit la couverture. Les durées sont cumulées en secondes-pièce. L’index de
fioul issu du temps de brûleur donne un volume estimé sur les seules fenêtres
continues. Une mesure physique et une économie comparable exigent leurs propres
preuves. Une tête au repos peut coexister avec un émetteur non piloté qui chauffe.

Une vérification locale unique peut documenter l’inventaire des émetteurs
dans `heating_emitter_inventory.json` du répertoire de données. Le logiciel
lit ce fichier au démarrage. Chaque entrée de `zones` associe la clé de pièce
à un emplacement (`room` ou `circulation`), un statut confirmé et une date
de vérification avec fuseau. Les mesures et les consignes restent indépendantes
de cette information descriptive. Un inventaire absent garde le statut inconnu.

### Candidat 0.2.4.14 — Icon du Salon TV et un nouvel essai après expiration

Le choix explicite `salon_tv_icon` utilise le rapport d’ambiance natif du
Salon TV. L’Eve ne pilote alors ni le vote de cette pièce pour le circuit C
ni ses boosts ; son historique et ceux des autres pièces restent inchangés.
Le nouvel essai est facultatif, borné comme le premier et ne remplace qu’une
autorisation précise, expirée sans départ. Voir la procédure ci-dessous.

### Candidat 0.2.4.13 — essai supervisé unique du circuit C

L’option `circuit_c_supervised_trial` prend trois valeurs. `disabled` est la
valeur par défaut et conserve le pilotage préexistant tant qu’aucun essai
supervisé n’a été consommé. `disarmed` sélectionne la supervision et bloque
tout nouveau palier. `armed` ouvre une autorisation unique de 24 heures.
Pour une baisse de 23 à 22,5 °C, le coordinateur fixe dès l’intention une
échéance de demande de restitution à 23 °C, au plus tard 90 minutes après cette
intention. La priorité ECS ou l’absence du bus peut différer l’exécution.
Le retour physique est confirmé par la relecture attribuée du registre. Après
une interruption du pont, la propriété peut rester indémontrable.
L’autorisation requiert les options existantes de pilotage
maison, de circuit adaptatif et de sonde d’ambiance, ainsi qu’une lecture
fraîche du pont annonçant `trial_guard_version=2`. Le contrôleur conserve
les gardes de confort, de distribution, de régime natif et de propriété.

Le journal local de la page Chauffage distingue l’autorisation opérateur,
l’ordre, sa confirmation, l’échéance et la restitution relue. Il date aussi
les changements de disponibilité du pont. Une fois l’essai consommé, le
journal bloque tout second essai, y compris après redémarrage ou retrait
de l’option. Une restauration conjointe des deux anciens volumes peut effacer la consommation de l’essai ; la procédure prévoit une trace extérieure et un désarmement vérifié avant reconnexion.

[Procédure du premier essai et limites de la restitution](ESSAI_SUPERVISE_C.md)

### Chambre Valéric : retour aux deux têtes Danfoss

Par défaut (`chambre_valeric_danfoss: false`), la configuration Ève reste
inchangée. Activer explicitement l'option pour utiliser uniquement la pièce
Danfoss `climate.chambre_valeric` et le mode `select.chambre_valeric_mode`.
Les deux têtes sont pilotées ensemble via cette pièce native, non directement.
Les anciennes entités Ève peuvent rester visibles pour diagnostic ; elles ne
sont plus candidates aux commandes, à l'apprentissage en direct ni au vote C.

Avant la bascule, vérifier que les deux têtes sont dans la pièce native, que
la température et la consigne sont cohérentes et que le mode est Programme.
Vérifier l'absence de commande locale ou de palier C en cours. Désactiver
l'ancien programme dédié aux têtes Ève, sans désactiver le mode Absence Link.
L'option ne réarme pas d'essai C et ne change pas sa consigne. Si un ordre
Ève non soldé est encore journalisé, la régulation IA attend une
réconciliation explicite sans écrire sur ces têtes. Pour revenir en arrière,
terminer toute commande ouverte et remettre d'abord le montage et le
programme natif voulus, puis revenir à l'option par défaut.
