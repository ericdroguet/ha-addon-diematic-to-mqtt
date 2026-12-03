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

## 0.2.3-codex.1 — boucle autonome du circuit C

L'option existante `active_circuit_c_enabled` active la boucle périodique
intégrée à `app.py`. Elle reste désactivée par défaut. Le pilote supervisé doit
être désactivé et le Supervisor doit confirmer que l'ancien régulateur du
circuit C est arrêté et en démarrage manuel. L'extension de la limite
de jour à 23,5 °C requiert l'option `circuit_c_allow_boost`, désactivée par
défaut jusqu'à validation de la marge sur l'installation. Cette option
autorise la plage une fois pour toutes. Chaque décision demeure automatique.
Pour retirer l'autorisation de hausse, désactiver cette option en laissant
la boucle active jusqu'à confirmation du retour à 23 °C. Pour arrêter la
boucle alors qu'un essai est en cours, remettre la consigne de référence
via la régulation native après avoir vérifié l'état ECS et le journal.

### Décisions et vérification

- **Déficit réparti.** Après 15 minutes de déficit persistant dans au moins deux
  pièces demandant du chauffage, le moteur peut passer la consigne de jour de
  23 à 23,5 °C. Le Wilo doit fournir des mesures corroborées par son compteur de
  vie, le circuit doit délivrer de la chaleur et le départ doit suivre la
  consigne calculée avec une marge sous le plafond. La correction décale la
  demande transmise à la régulation native du départ, de la V3V et du brûleur.
- **Déficit local ou distribution suspecte.** Une seule pièce froide alors que
  de la chaleur circule, un défaut Wilo ou un débit estimé très faible
  interdisent une hausse centrale. La demande du thermostat, la chaleur
  estimée au circuit et la réponse ambiante restent trois observations
  distinctes. Le code disponible ne fournit ni preuve du débit par radiateur
  ni contrat de commande Wilo avec relecture confirmée.
- **Marge de confort.** Une baisse à 22,5 °C exige une marge présente et
  projetée dans les douze pièces. Une pièce indisponible ne bloque pas une
  correction de confort répartie. Les prévisions issues des modèles thermique
  et solaire pèsent sur la projection lorsque leur erreur historique est
  inférieure à celle de la persistance. Le planning Danfoss, la météo locale
  déjà collectée et les coefficients de refroidissement existants modulent le
  besoin à 30 minutes. Une hausse solaire observée peut aussi apparaître dans
  la trajectoire de température.
- **Autorité et récupération.** La fenêtre de jour, le mode automatique, la
  priorité ECS, les limites de température et l'exclusion entre régulateurs
  restent applicables. Le journal existant mémorise chaque tentative avant
  l'envoi. La consigne et sa révision sont relues via Home Assistant. Une
  écriture ambiguë ne part pas une seconde fois. Une intervention externe
  l'emporte. À expiration, le retour à 23 °C attend la confirmation que
  l'ECS primaire est au repos. Une coupure ne prolonge pas l'essai.
- **Mesure de réponse.** Le journal conserve la variation des températures
  comparables et, lorsque disponible, la variation de l'estimation de fioul.
  Une réponse défavorable allonge l'intervalle avant un nouvel essai du même
  type. Un redémarrage ou un trou de mesures invalide le score. Ces observations
  ne permettent pas d'attribuer une économie de fioul à une décision isolée.

Les thermostats sont considérés selon leur cadence de remontée, avec une
fenêtre maximale d'une heure. Un état Diematic stable peut être corroboré par
une lecture Modbus récente et concordante. La télémétrie hydraulique suit les
fenêtres du module Wilo et des Shelly. Un arrêt de remontées n'est jamais
remplacé par des valeurs fabriquées.

Les fichiers d'apprentissage et le journal utilisent les chemins existants.
Lorsque le quota d'archives ou la réserve disque est atteint, la collecte
arrête d'ajouter des enregistrements bruts et conserve les fichiers présents.
L'option historique `retention_days` reste acceptée pour la compatibilité des
installations. Elle ne déclenche plus de suppression automatique.

### Validation et périmètre matériel

`python -m unittest -v test_active_control` exerce le contrôleur, le journal et
la télémétrie hydraulique sur des scénarios simulés, dont le déficit local
avec départ chaud, le débit insuffisant, le déficit réparti avec récupération,
l'apport solaire et la reprise après coupure avec priorité ECS.

La commande porte sur la consigne de jour du circuit C. La pente, les
temporisations du brûleur, le Wilo, les objectifs Danfoss/Eve et les bascules
Tempo/ECS restent régis par leurs contrôleurs actuels. La mesure indépendante
de l'émission par pièce et la confirmation du contrat d'écriture du Wilo
restent nécessaires pour automatiser la correction hydraulique locale.
Les archives et les profils de l'installation résident sur le Raspberry Pi.
Les scénarios de cette branche ne mesurent ni le confort à Meylan ni la
consommation réelle de fioul.
