# AGENTS.md — IA Maison / Meylan

Instructions permanentes pour Codex, ChatGPT, Dot et tout agent intervenant dans ce dépôt. Répondre au propriétaire en français, sauf demande contraire.

## 1. Mission et responsabilités

Le propriétaire assure la direction technique et fixe les objectifs et les limites d'exploitation. Codex intervient comme ingénieur logiciel, Dot comme ingénieur R&D (recherche, candidats, analyse et revue), ChatGPT comme interlocuteur technique et superviseur de l'installation réelle. IA Maison est le logiciel embarqué autonome sur le Raspberry Pi, pas un modèle de langage distant.

**Objectif prioritaire : réguler automatiquement le chauffage de l'ensemble de la maison, améliorer le confort et réduire la consommation de fioul.** Ne pas imposer de validation manuelle quotidienne, ne pas se limiter à prédire les températures, ne pas confondre une collecte de données avec un résultat de régulation.

Le dépôt contient plusieurs applications Home Assistant. La mission IA Maison concerne d'abord `ia_maison/`. Les autres applications constituent des interfaces et références existantes : ne pas les modifier implicitement.

## 2. Installation de référence

- Maison d'environ 600 m² à Meylan, France (fuseau Europe/Paris), chauffage central par radiateurs, zones d'occupation et usages différents.
- Chaudière fioul De Dietrich GT226 / Diematic 3, communication Modbus via passerelle TCP ; circuit C avec vanne trois voies motorisée. Conserver les protections natives de la chaudière et la régulation de sécurité.
- Circulateur Wilo Stratos du circuit C avec interface RS-485 / Modbus, télémétrie de débit estimé, hauteur manométrique, vitesse, puissance, énergie, mode, défauts et compteur de vie. Le logiciel Wilo est une application distincte ; ses interfaces d'écriture doivent être vérifiées dans sa version réellement installée.
- Thermostats Danfoss Link et Eve, sondes indépendantes, radiateurs manuels dans certaines pièces. Une demande Danfoss ne prouve ni l'ouverture mécanique effective ni un débit de chaleur local.
- Sondes Shelly sur départ et retour du circuit C. Puissance thermique estimée pour l'eau : P(kW) = 1,163 × débit(m³/h) × deltaT(°C). Ce n'est pas une mesure calorimétrique certifiée ni une puissance attribuable directement à chaque pièce.
- Météo, soleil, orientation, profils thermiques des pièces, voisins, combles, climatisations, mémoires RTS des occultations. Un état RTS estimé n'est pas une confirmation physique.
- ECS hybride fioul/électricité, priorité ECS et programme indépendant à préserver ; EDF Tempo. Les estimations de consommation fioul reposent sur les données existantes de fonctionnement du brûleur, pas sur un débitmètre étalonné.
- Home Assistant OS sur Raspberry Pi / SSD ; fonctionnement local, sans dépendance obligatoire à un service d'IA distant. Ne pas augmenter les interrogations directes des services cloud Danfoss, Netatmo, Somfy, etc. Exploiter le cache HA et les lectures confirmées existantes.

Les profils, seuils et états réels doivent être vérifiés dans la configuration et les données de l'installation. Les indications de ce fichier ne remplacent pas une mesure actuelle.

## 3. État de départ — 3 décembre 2026

Référence de code : version 0.2.2, commit 71c5680144147d2b7f534e9b1868a0c4bcca03df. Dot prépare une 2.3 ; vérifier le HEAD et son travail avant toute modification. Ne pas écraser ses changements.

La 0.2.2 a été publiée et installée. Lors de la dernière supervision, le moteur circuit C était activé, l'ancien régulateur C arrêté, le pilote supervisé Salon TV désactivé. Environ 138 Mo d'archives gzip, 2 106 évaluations du modèle initial et des profils de 12 pièces étaient conservés. Le compteur de tests annoncé pour cette version est 197 ; le relancer avant de le considérer vérifié pour un nouveau commit.

Aucune optimisation thermique automatique effective n'a été constatée lors de cette supervision. Le moteur actif est borné à une baisse de la consigne virtuelle jour C de 23 à 22,5 °C et à son retour à 23 °C. Il ne sait pas encore rattraper un déficit au-delà du réglage initial, coordonner les têtes ou commander le Wilo / le maximum chaudière. Il bloque notamment sur la fraîcheur ou la disponibilité des états et du mode maison. **Ne pas présenter cette version comme une solution complète.**

Exemple réel de diagnostic : Salon TV 20,4 °C pour 21,5 °C, cuisine 21,2 pour 21,5, séjour 21,3 pour 21,5 et entrée 21,4 pour 21,5, tous en demande. Départ C 58,1 °C, chaudière 66 °C, débit Wilo estimé 2,4 m³/h, hauteur réelle 3,2 m. Il faut investiguer la délivrance locale et l'hydraulique avant de conclure à un manque de température d'eau. Ce relevé n'est pas une consigne à reproduire.

## 4. Architecture existante : réutiliser, ne pas repartir de zéro

Lire `ia_maison/README.md`, `config.yaml`, `Dockerfile` et les sources avant d'intervenir. Le README contient des descriptions historiques ; l'état courant du code et les mesures réelles priment.

- `app.py` : collecte, archivage, rejeu, modèles, bilans et API de statut.
- `thermal.py`, `inertia.py`, `hydraulic.py`, `thermal_episode.py`, `phase_observer.py` : modèles et observations à auditer et réutiliser.
- `active_control.py` : moteur circuit C 0.2.2 ; `arbiter.py` : arbitrage existant, vérifier son raccordement effectif.
- `supervised_*.py` : transport, session et garde-fous du pilote historique.
- `chauffage_c_regulateur/`, `diematic_to_mqtt/`, `ecs_regulateur/` : références pour les interfaces, registres validés et protections existantes. Ne pas lancer deux régulateurs concurrents.
- Archives horaires `obs-*.jsonl.gz` sous `/data/observation` et checkpoints existants. Préserver les données, annotations, modèles et cumuls ; ne pas réinitialiser les apprentissages sans motif et migration validés.

L'accès à ce dépôt ne donne pas accès à la production, à Dropbox, aux conversations ni aux historiques privés. Demander les données nécessaires sous forme d'extraits autorisés et minimisés si elles ne sont pas disponibles. Ne jamais inventer un résultat de test terrain.

## 5. Cahier des charges du moteur autonome

Concevoir une boucle unique **observer → estimer → décider → agir → vérifier → apprendre**, exploitable sur le Raspberry.

1. Apprendre par pièce les déperditions, l'inertie, le délai de réponse, la chaleur résiduelle des émetteurs et les effets mesurables des réglages. Rejouer les archives chronologiquement, sans fuite d'information future ni mélange des interruptions, comparer à une référence simple.
2. Respecter les objectifs de confort, horaires, présence/absence, vacances, week-end et dérogations manuelles. Prévoir le retour en température avant occupation et limiter la surchauffe après arrêt.
3. Distinguer une demande de thermostat d'un apport thermique réellement délivré. Diagnostiquer les pièces en déficit, une fermeture mécanique, un déséquilibre hydraulique, une mesure biaisée (p. ex. soleil direct) ou une puissance disponible insuffisante. Ne pas supposer que la consigne de vanne constitue une mesure de position.
4. Coordonner les radiateurs, le circuit C, la loi d'eau, les températures de départ, le Wilo et les cycles chaudière. Rechercher la température d'eau et la pression les plus basses compatibles avec le confort, sans sacrifier les pièces défavorisées. Prendre en compte les radiateurs sans tête et les limites de circulation.
5. Intégrer météo, soleil et occultations aux prévisions et décisions seulement lorsque la qualité des données le permet. L'anticipation doit modifier une décision utile, pas seulement produire un graphique.
6. Arbitrer confort et énergie : traiter les déficits persistants, éviter les cycles courts et la surchauffe, comparer les consommations estimées à conditions comparables. Ne pas conclure à un gain causal sur une simple corrélation.
7. Mesurer la réponse après chaque action, avec horizon compatible avec l'inertie, puis ajuster ou revenir au réglage précédent si nécessaire. Définir les critères de succès, les périodes de comparaison et l'incertitude. Tester d'abord les changements isolés ; la coordination de plusieurs actionneurs doit éviter les boucles antagonistes.
8. Maintenir une régulation autonome jour/nuit, y compris si certains capteurs secondaires manquent, en dégradant proprement les fonctionnalités. Un capteur critique manquant doit bloquer seulement les actions dont la sûreté ne peut plus être établie, jamais justifier un contournement des protections.

## 6. Sûreté et contrats de commande

- Aucun accès d'écriture à la production par les agents de développement sans autorisation explicite du propriétaire. Ne pas déployer, modifier le Raspberry, changer les consignes, le mode de la pompe ou des registres Modbus dans une tâche de développement. Une demande de revue ne constitue pas une demande d'installation.
- Le logiciel livré doit pouvoir agir automatiquement après activation explicite de son mode autonome. Ne pas transformer cette activation en validation manuelle de chaque action.
- Garder un seul propriétaire de commande par actionneur ; vérifier que les anciens régulateurs concurrents sont réellement arrêtés, préserver la priorité ECS et les protections du constructeur. Pas de commande directe du brûleur, ni de suppression des sécurités.
- Utiliser exclusivement des interfaces documentées et vérifiées. Vérifier les unités, registres, sens des commandes, limites de température et pression, valeurs de lecture et paramètres installés. Ne jamais déduire une écriture Modbus d'un identifiant de capteur ou d'un nom de registre.
- Exemple d'interface connue : `number.zone_c_temp_day` et service HA `number.set_value` ; une réponse HTTP réussie n'est pas une preuve de modification physique. Vérifier le retour HA et, si possible, la lecture confirmée Diematic. En cas d'incertitude, suspendre, journaliser et ne pas répéter aveuglément.
- Fraîcheur adaptée à la source : Danfoss remonte typiquement à un intervalle proche de cinq minutes, à vérifier. Distinguer `last_changed`, `last_updated`, `last_reported`, preuves de lecture et disponibilité. Une valeur constante n'est pas forcément périmée ; une preuve de vie ne suffit pas à confirmer arbitrairement chaque mesure. Pour Diematic utiliser notamment `sensor.diematic_read_confirmation` si sa sémantique est confirmée. Pour Wilo, vérifier compteur de vie et télémétrie cohérente.
- Limiter amplitude, fréquence et durée des changements, prévoir hystérésis, délai de réponse, arrêt de sécurité et repli natif. Les seuils de la 0.2.2 sont des limites de cette expérimentation, pas des limites universelles. Toute extension de plage doit être justifiée par des données et limites matérielles vérifiées.
- Conserver un journal persistant des intentions, commandes, accusés, lectures, actions concurrentes et effets. Ne pas écraser une intervention utilisateur, ne pas rejouer une écriture incertaine après redémarrage, ne pas prolonger un essai à cause d'une coupure. Prévoir une désactivation claire et une récupération réaliste si le logiciel ou la communication s'arrête.
- Ne pas exporter de secrets, jetons HA/Supervisor, clés, adresses privées, sauvegardes complètes, archives personnelles ni données d'occupation identifiantes dans Git. Utiliser des fixtures synthétiques ou des extraits explicitement autorisés et anonymisés.

## 7. Travail Git et collaboration

- Lire `AGENTS.md` et les éventuelles instructions plus spécifiques du dossier. Vérifier l'état du dépôt, branche et commit de départ.
- Codex : branche indépendante, par exemple `codex/ia-maison-2-3-review`. Dot : sa propre branche de travail. Ne pas modifier `main`, publier une release ou ouvrir un déploiement sans demande explicite ; proposer un diff ou une pull request révisable.
- Préserver les autres applications. Pas de force-push, réécriture d'historique, suppression de données ou écrasement du travail d'un autre agent.
- Préférer des corrections intégrées à l'existant ; une refonte structurelle doit être motivée et ne doit pas perdre les fonctionnalités ou les données déjà acquises.
- Documenter pour chaque candidat le commit, les fichiers modifiés, le comportement avant/après, les hypothèses, les limites, la procédure d'activation, de repli et les données de validation. Toute version doit être distincte et cohérente avec `config.yaml`, les tests et la documentation.
- Ne pas promettre une action future ou un gain non démontré. Distinguer code préparé, tests exécutés, publication, installation, activation, commande confirmée et résultat thermique constaté.

## 8. Validation : une version utile, pas un compteur de tests

Commande de référence, depuis `ia_maison/` :

```sh
python -m py_compile *.py
python -m unittest -v
```

Le Dockerfile utilise Python 3.12 Alpine et exécute ces vérifications lors du build. Tester aussi Python 3.13 si disponible, et vérifier que tous les nouveaux fichiers nécessaires sont copiés dans l'image. Les tests doivent fonctionner hors production, sans jeton réel ni écriture réseau vers HA.

Ajouter des tests de bout en bout avec état simulé réaliste, commande sortante réellement capturée, confirmation de lecture, évaluation de la réponse thermique et repli. Couvrir au minimum :

- Plusieurs pièces en demande et circuit déjà chaud : le moteur identifie le déficit, choisit une action autorisée pertinente ou un diagnostic bloquant explicite, puis vérifie son effet. Il ne se contente pas de conserver indéfiniment la consigne existante.
- Besoin global réellement insuffisant, besoin local isolé, défaut de distribution, pièce en surchauffe, apports solaires, anticipation de l'horaire, période de chauffe faible.
- Valeurs stables mais lectures renouvelées, Danfoss à cinq minutes, une pièce secondaire indisponible, preuve Diematic ou Wilo périmée, capteur ambiant exposé au soleil.
- ECS prioritaire, gel, limites chaudière et pompe, arrêt d'un ancien régulateur, changement manuel concurrent, coupure électrique, redémarrage et perte de communication pendant une commande.
- Réponse HTTP positive sans changement matériel, commande refusée, délai de lecture, intervention externe et restauration sûre.
- Rejeu historique et comparaison aux références simples, biais de sélection, conservation des archives et des modèles, démarrage avec données réelles disponibles.

Critères de réception fonctionnelle : déficit de confort (degrés-heures, par pièce), surchauffe, temps de retour à la cible, cycles et cycles courts, énergie électrique du Wilo, consommation fioul estimée corrigée du contexte météo et des usages ECS, nombre de décisions pertinentes, commandes confirmées, erreurs, délais et replis. Le gain doit être mesuré sur des périodes comparables et distingué d'une simple simulation.

**Une version ne réussit pas parce qu'elle passe davantage de tests ou enregistre davantage de données. Elle réussit lorsqu'elle prend une décision pertinente, sait l'appliquer et en vérifier les conséquences sans compromettre la sécurité ni le confort.** Ne pas forcer une commande inutile pour satisfaire un indicateur. Si une action justifiée est impossible, exposer la cause exacte et la correction nécessaire.

Priorité immédiate pour la 2.3 : supprimer les blocages injustifiés, exploiter les travaux existants et rendre le moteur réellement décisionnel pour toute la maison. Aucun nouveau tableau de bord ou pilote exclusivement manuel comme substitut à cette mission.

## 9. Coordination opérationnelle — 3 décembre 2026

Lire [COORDINATION.md](COORDINATION.md) au début de chaque mission IA Maison. Organisation approuvée par le propriétaire : Codex est responsable unique de l'intégration du code de production ; Dot assure la R&D thermique et hydraulique sur branche indépendante ; ChatGPT assure coordination, diagnostic terrain et revue indépendante. Le propriétaire autorise toute mise en production. Codex poursuit la 0.2.4 sans version concurrente. Les Issues étant désactivées, utiliser le registre COORDINATION.md et les PR pour les missions et confirmations. Chaque agent doit confirmer personnellement son rôle et signaler ses blocages.
