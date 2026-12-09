# Régulateur ECS indépendant — 0.1.0

Application Home Assistant Python, **observation stricte** : GET uniquement, aucun MQTT publish, aucune commande physique. N'altère ni Diematic MQTT ni le régulateur C. Installation et démarrage manuels.

## Stratégie validée le 27 novembre 2026

- Bleu/blanc HP et HC : fioul 50 °C, complément électrique jusqu'à 55 °C ou 120 minutes maximum (4,8 kWh théoriques à 2,4 kW).
- Rouge HP : résistance interdite, fioul 55 °C. Rouge HC : complément autorisé.
- Ne pas redémarrer le complément après échéance sans nouveau cycle.
- Arrêt en cas de données invalides, tarif interdit, fin de cible, pompe ECS active pendant complément ou retrait d'autorisation.
- Le délai est un délai mural persistant, pas remis à zéro au redémarrage.
- Réarmement proposé sous 48 °C ; attendre 50 °C et l'arrêt de la pompe ECS (post-circulation comprise). Pas de complément au premier démarrage au milieu d'un cycle. Ce sont des hypothèses de simulation à vérifier, pas des commandes.
- La consigne électrique est une cible logicielle ; la Diematic ne reçoit que 50 ou 55 dans les propositions.
- Garde-fous : mode hiver mixte, automatisme autorisé, boost manuel inactif, protection de chauffe inefficace inactive, fraîcheur de la sonde.

## Fichiers

- policy.py : machine d'états pure, facilement testable.
- app.py : acquisition HA, persistance atomique et logs.
- test_policy.py : tests du tarif, des durées, de la reprise et des sécurités.
- config.yaml : paramètres dans l'UI de l'application, aucun YAML utilisateur à éditer.
- /data/cycle.json : état simulé durable ; /data/events.jsonl : décisions et mesures observées, rotation à 2 Mo.

## Limites et prochaines étapes

Les propositions ne sont PAS appliquées. Le fioul actuel peut encore être à 55 °C ; le complément simulé ne sera donc pas forcément déclenché. Les 4,8 kWh sont un plafond théorique, pas une consommation mesurée. Les statistiques de coût réel par cycle nécessitent un compteur de résistance ou une estimation explicitement identifiée, et l'intégration du suivi fioul. Pas encore de capteurs HA dédiés, ni de tableau de bord ECS supplémentaire.

Avant tout pilotage : auditer les automatisations existantes, vérifier les seuils de reprise et la priorité ECS, le thermostat physique, la température de retour du bouclage, le volume et la sécurité sanitaire ; valider une stratégie de rattrapage en cas de timeout. Prévoir un mécanisme indépendant de coupure de la résistance en cas de perte HA ou arrêt du programme. Ne pas se contenter d'une minuterie Python comme sécurité physique. Prévoir une procédure de retour au fonctionnement fioul normal. Ne jamais modifier la sécurité constructeur. Le contrôleur actif fera l'objet d'une version distincte et d'une autorisation explicite.

Tests : python -m unittest -v test_policy (également lors de la construction de l'image).

## 0.1.1 – pilotage réel

Autorisation explicite input_boolean.ecs_hybride_actif. Minuterie restaurable timer.ecs_hybride_limite et automatisation de coupure seule automation.ecs_hybride_parachute_electrique obligatoires. Coupure 119 min maximum, retour fioul 55 °C sur échec ou désactivation. Pas de reprise électrique après arrêt externe ou redémarrage. Anciennes commandes automatiques et boost manuel 3h désactivés. La sécurité HA n'est pas indépendante d'une panne HA ou Netatmo ; le thermostat matériel reste indispensable. Pas de changement du bouclage.

### 0.1.2

Une recharge fioul n'ayant pas encore demandé de complément peut reprendre après une interruption, même au-dessus de 50 °C et sous 55 °C. Migration unique du verrouillage 0.1.1 uniquement sur preuve de température sous 48 °C postérieure à la dernière transition du contacteur (arrêt) et du minuteur (idle). Attendre les deux consignes réelles à 50 °C et la pompe arrêtée. Aucun redémarrage d'un complément déjà tenté.

### 0.1.3

La fraîcheur ECS est vérifiée via l'horloge de la même trame Diematic (120 s max depuis sa publication et heure cohérente), pas via une variation obligatoire de la température. Les valeurs indisponibles restent invalides.

### 0.1.4

Les lectures restent locales. Une seule tentative ON par complément, avec confirmation locale jusqu'à 45 s. Une tentative ON ambiguë ou refusée laisse une pause persistante de 60 min et un cycle verrouillé ; pas de reprise automatique du même complément. Toute coupure passe par script.ecs_netatmo_coupure, partagé avec le parachute HA, qui ne commande que sur état ON connu et démarre timer.ecs_netatmo_pause_coupure (120 s restaurables) avant la commande. Pas de commande pour un état indisponible. Une coupure non confirmée déclenche une notification locale ; le secours fioul est indépendant. Le thermostat matériel demeure indispensable, car aucune commande cloud ne garantit la coupure en cas de panne.

### 0.2.2 – fraîcheur des états électriques

Avant d'armer la minuterie, puis avant d'envoyer l'ordre ON, le régulateur demande à Home Assistant de rendre un template fixe en lecture seule. Il obtient ensemble les états et les `last_reported` du contacteur et du capteur de puissance dans le cache Core, sans sollicitation directe de Netatmo. Les valeurs doivent être cohérentes avec la relecture des états, indiquer OFF et 0 W, et dater chacune de 180 s au plus. Une preuve invalide ou un rendu indisponible bloque le départ.

Le journal indique le premier blocage dans `electric_start_blocker` et, si la lecture a été tentée, sa source et les âges dans `electric_proof`. Une validation qui échoue après armement laisse la coupure de sécurité disponible tant que l'arrêt du contacteur reste incertain. L'échéance du budget et la pause de reprise restent persistantes.

### 0.2.3 — issue de recharge mémorisée

Une recharge qui a atteint la cible est conservée à la cible fioul normale
après l'échéance, même si le ballon refroidit et après redémarrage de l'add-on.
Le budget persiste le succès ou l'expiration. Un ancien journal sans issue ne
prouve pas une chauffe réussie. Le réarmement, la coupure de la résistance,
les garde-fous Tempo et le secours à l'arrêt conservent leur priorité.

### 0.2.4 — dérogation de priorité en rouge HP

`red_peak_priority` est désactivée par défaut. La fonction utilise le pont
Diematic 1.1.19 avec sa dérogation temporaire activée. En rouge HP, le
thermostat garde les deux consignes fioul à 55 °C. À partir de 50 °C,
pendant une charge confirmée, le régulateur enregistre puis transmet
une seule demande de priorité totale par charge. Le pont gère l'échéance
et le retour à la priorité relative dans sa propre boucle Modbus.
Le journal du régulateur distingue l'heure de la demande de celle du
dernier ON de pompe. Il relit aussi les journaux antérieurs en conservant
l'échéance déjà enregistrée.

Au passage en HC, l'OFF confirmé de la pompe ECS ou l'échéance locale
met fin au maintien à 55 °C. Le repli fioul utilise 50 °C et suspend la
résistance si la priorité relative ou la fin de charge n'est pas confirmée.
La reprise du mixte exige une lecture fraîche de 1 et un nouveau soutirage
froid ou un nouveau cycle de pompe. La charge rouge terminée ne déclenche
donc pas une nouvelle chauffe électrique. La priorité relative et l'arrêt
de la pompe sont revérifiés avant la minuterie puis avant l'ordre ON.

Le candidat a été vérifié sur bus et transport HA simulés. Le registre
60 et le signal de fin de post-circulation restent à confirmer sur matériel
avant toute activation. Pour un repli ultérieur autorisé, désactiver les
nouvelles demandes et conserver les deux journaux. Vérifier la priorité au
panneau si le pont signale une restitution incertaine.
