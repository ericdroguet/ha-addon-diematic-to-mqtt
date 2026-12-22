# Mission Codex — Smart TC / Remeha Home et suivi du fioul

## Objectif

Sur un site secondaire équipé d'une De Dietrich PFC 90 / Diematic Evolution et de Smart TC, l'application constructeur affiche des historiques de consommation séparant chauffage et ECS. L'ancienne application pouvait présenter des litres ; la nouvelle affiche des kWh. L'intégration Remeha Home v0.1.18 expose des compteurs qui peuvent rester à zéro alors que l'historique constructeur est renseigné.

Développer une solution de lecture fiable des historiques, puis un suivi du stock de fioul estimé et de l'autonomie. Le projet est multisite ; le site principal existant ne doit subir aucune modification fonctionnelle.

## Phase 1 — audit et preuve de faisabilité

- Auditer https://github.com/msvisser/remeha_home et sa dépendance API, vérifier les versions, les méthodes documentées/autorisées, les correctifs relatifs au fioul, leur licence et leur applicabilité.
- Identifier les historiques journaliers, mensuels et annuels, par usage chauffage/ECS ; distinguer historique, compteur instantané et cumul.
- Vérifier le type de générateur, la sémantique et l'unité des valeurs, la conversion éventuelle litres/kWh, le fuseau, la granularité, les retards de publication et les limitations API.
- Distinguer énergie du combustible consommé et chaleur produite. Un zéro n'est pas nécessairement une consommation nulle.
- Fournir une procédure de diagnostic en lecture seule et d'anonymisation des résultats ; validation réelle par le propriétaire sur son propre compte. Aucun token, identifiant de compte, UUID privé, adresse ou donnée personnelle dans le dépôt, les logs ou les fixtures.
- Comparer un adaptateur local isolé, un fork minimal et une contribution upstream ; ne pas remplacer Remeha Home en production.

## Phase 2 — comptabilité énergétique et stock

- Consommation chauffage, ECS et total en kWh et litres estimés. Utiliser uniquement l'énergie combustible consommée ; facteur configurable, hypothèse initiale 10 kWh/L à valider. Ne pas appliquer de rendement à une énergie d'entrée déjà mesurée. Si seules les énergies utiles sont disponibles, ne pas les présenter comme du fioul mesuré.
- Journal des livraisons horodatées, stock initial configurable. Exemple synthétique de tests : stock initial 2 500 L, seuil de commande 1 000 L, seuil critique 500 L.
- Stock comptable = stock initial + livraisons ultérieures - consommation depuis le point de départ. Traiter les journées partielles explicitement ; ne pas soustraire la consommation antérieure à la livraison initiale.
- Éviter les doubles comptes entre usages, totaux, granularités, réimports et livraisons.
- Persistance, réconciliation des historiques tardifs/corrigés, redémarrages, remises à zéro, heure locale Europe/Paris et changement d'heure, jours manquants, déconnexions, erreurs API, limites de débit et réauthentification.
- Afficher fraîcheur, couverture et incertitude. Ne jamais présenter un stock estimé comme une mesure de jauge, ni une autonomie infinie en cas de donnée manquante. Prévoir un état dégradé et une alerte de données indisponibles.
- Autonomie prévisionnelle à partir de la moyenne glissante ; ensuite modèle météorologique calibré par site. Seuil de réserve et seuil en jours configurables. Ne jamais commander automatiquement de fioul.
- Prévoir entités HA et tableau de bord séparé : consommation quotidienne chauffage/ECS, mensuelle, annuelle, stock estimé, livraisons, autonomie, alertes et qualité de données. Ne pas intégrer les compteurs au bilan énergétique du site principal.

## Isolation et sécurité — impératif

- Site secondaire explicitement identifié ; configuration, stockage, météo, entités et historiques propres. Refus des références intersites. Ne pas réutiliser les paramètres énergétiques du site principal.
- Lecture seule des équipements : aucune commande chauffage/ECS, modification de consigne, mode, loi d'eau, ni automatisme de chauffage.
- Aucune modification du moteur existant du site principal. Aucun déploiement, redémarrage, activation ou fusion. Toute validation réelle requiert une autorisation distincte.

## Livrables attendus

1. Note d'audit sourcée : méthodes API, sémantique, compatibilité, correctifs existants, limites.
2. Prototype sur la branche dédiée, documentation de configuration et exemple d'intégration HA isolée.
3. Tests unitaires et simulations avec fixtures synthétiques : conversion, séparation usages/sites, historique avant/après livraison, livraison au milieu d'une journée, données manquantes/zéros, doublons, corrections tardives, redémarrages, changement d'heure, panne API et alertes ; non-régression des tests existants.
4. Rapport des tests, hypothèses, points bloquants et PR maintenue en brouillon pour revue indépendante.

**Critère de réussite :** démontrer une récupération fiable de l'historique et une comptabilité prudente et reproductible du stock. Si les données constructeur ne suffisent pas, documenter le blocage et ne pas inventer de consommation.

## Résultats de la mission

- [Audit des sources et diagnostic en lecture seule](audit-smart-tc-fuel-ledger.md)
- [Prototype, simulation et exemple Home Assistant](../smart_tc_fuel_ledger/README.md)
- [Rapport de validation](validation-smart-tc-fuel-ledger.md)
