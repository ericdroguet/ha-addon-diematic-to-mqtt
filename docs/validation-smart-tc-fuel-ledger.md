# Validation du prototype fioul

Base de travail `498fb39`, sur la branche de la PR #37. Référence de comparaison sur `main` à `59ec4c0`. La comparaison de l'arbre Git porte sur un prototype autonome, ses exemples et la documentation.

| Vérification | Résultat |
| --- | --- |
| Prototype, Python 3.12.14 et 3.13.5 | 14 tests réussis dans chaque version. Import par CLI, journal persistant, simulation de panne, isolement, conversion, DST, réconciliation et alertes. |
| IA Maison, Python 3.12 | 424 réussis. Les deux tests HTTP ont pu utiliser des sockets de boucle locale. |
| Diematic, Python 3.12 | 62 réussis avec les dépendances du dépôt. |
| ECS, Python 3.12 | 40 réussis. |
| SSD, Python 3.12 | 3 réussis. |
| Chauffage C, Python 3.12 | 47 réussis via `python -m unittest -q`. La commande CI `python -m unittest discover -s tests -q` a 3 échecs et 2 erreurs sur 23, reproduits à l'identique sur `59ec4c0`. |
| Exemples Home Assistant | YAML analysés avec PyYAML. L'intégration et le rendu restent à valider dans une instance HA de laboratoire. |

Les cinq échecs préexistants de Chauffage C touchent l'argument `observer` du contrôleur et les assertions de delta incohérent, de récupération et d'échantillons invalides. Les builds d'images restent hors de cette validation du prototype autonome.

La simulation utilise un inventaire de 2 500 L, une livraison de 400 L et 200 kWh d'entrée répartis sur deux dates. À 10 kWh/L, le résultat est 2 880 L estimés, arrêté au dernier minuit clôturé. Les tests couvrent aussi une origine en cours de journée et l'absence de stock calculable tant que la tranche postérieure à l'inventaire manque. En cas de panne ou de limitation de débit, l'autonomie est indisponible et le stock précédemment calculable reste daté.

L'audit identifie la lecture journalière employée par le client public et les risques liés aux valeurs manquantes et aux bornes UTC. La récupération en réel, l'unité d'entrée fioul, la ventilation chauffage/ECS et la période de publication propre à la PFC 90 restent à confirmer par le propriétaire dans une validation distincte. La collecte en direct et le modèle météo dépendent de ces données.

## Seconde itération après revue

La revue porte sur `b7716988`. Voir le [commentaire de revue](https://github.com/ericdroguet/ha-addon-diematic-to-mqtt/pull/37#issuecomment-7587066892).

| Cas reproduit | Résultat |
| --- | --- |
| Collecteur et diagnostic avec réponses simulées | Deux jours clos lus et rapprochés par usage. Le comparateur signale que le mois et l'année sont incomplets dans cette fixture. Les tests couvrent un mois construit avec deux fenêtres, l'appareil absent, le calendrier incompatible, les zéros non confirmés, le refus d'une observation intersite, le `429` et le `401`. |
| Inventaire de 1 010 L à 15 h | Après réception tardive du jour initial, le solde de 990 à 1 002 L déclenche le seuil de commande à 1 000 L. Une correction relève la borne basse à 1 000 L. Un autre scénario vérifie le passage à un solde unique quand la tranche post-inventaire est mesurée. |
| Source indisponible plusieurs jours | Le rapport produit le 4 avril conserve le solde daté du 31 mars et marque les données périmées. Une nouvelle journée après le trou ne suffit pas à rétablir les prévisions. Le réimport des journées intermédiaires rétablit la continuité et comptabilise la livraison en attente. |
| Réserve, commande et qualité | Le seuil de commande en litres déclenche son alerte sur la borne basse. L'autonomie jusqu'à la réserve et le délai jusqu'au seuil de commande sont des prévisions distinctes suspendues en cas de péremption. |
| Python 3.12.14 et 3.13.5 | 25 tests réussis sous chaque version. Compilation et rejeu du diagnostic effectués localement. Le workflow `Smart TC fuel ledger` reprend ces vérifications sur les deux versions. |

Commande locale reproductible depuis la racine du dépôt.

```sh
python -m compileall -q smart_tc_fuel_ledger
python -m unittest discover -s smart_tc_fuel_ledger/tests -v
python -m smart_tc_fuel_ledger --config smart_tc_fuel_ledger/examples/site.json \
  --as-of 2026-03-30T08:00:00+02:00 probe-fixture smart_tc_fuel_ledger/examples/probe.json
```

Le diagnostic sur compte réel requiert une autorisation distincte et l'accord du fournisseur pour la voie API. Les fenêtres historiques migrées, les nouvelles journées, la sémantique du combustible et le facteur restent à vérifier à partir des données privées du propriétaire. La modélisation météorologique relève d'une phase ultérieure.
