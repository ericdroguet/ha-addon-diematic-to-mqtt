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
