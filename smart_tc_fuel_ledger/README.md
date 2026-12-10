# Historique Smart TC et stock de fioul estimé

Ce prototype Python 3.12+ tient un journal SQLite d'un site secondaire à partir d'extractions JSON normalisées. Il utilise la bibliothèque standard et les données de fuseaux IANA du système. La [note d'audit](../docs/audit-smart-tc-fuel-ledger.md) fixe les preuves à recueillir avant de relier un collecteur à la chaudière PFC 90.

## Simulation locale

Depuis la racine du dépôt, ces commandes utilisent uniquement des exemples synthétiques. `--as-of` fige l'horloge de la simulation.

```sh
ledger_tmp=$(mktemp -d)
fixture_dir=smart_tc_fuel_ledger/examples

python -m smart_tc_fuel_ledger --config "$fixture_dir/site.json" \
  --as-of 2026-03-30T08:00:00+02:00 diagnose "$fixture_dir/history.json"
python -m smart_tc_fuel_ledger --config "$fixture_dir/site.json" --db "$ledger_tmp/fuel.sqlite" \
  --as-of 2026-03-30T08:00:00+02:00 import "$fixture_dir/history.json"
python -m smart_tc_fuel_ledger --config "$fixture_dir/site.json" --db "$ledger_tmp/fuel.sqlite" \
  --as-of 2026-03-30T08:00:00+02:00 delivery "$fixture_dir/delivery.json"
python -m smart_tc_fuel_ledger --config "$fixture_dir/site.json" --db "$ledger_tmp/fuel.sqlite" \
  --as-of 2026-03-30T08:00:00+02:00 report
```

Le rapport doit donner 200 kWh sur les deux journées, soit 20 L estimés. Le stock à la clôture est de 2 880 L avec la livraison de 400 L, et l'autonomie de 238 jours au-dessus de la réserve de 500 L. Ces résultats viennent d'un scénario synthétique à deux jours. Importer ensuite `unavailable.json` avec la même commande `import` simule une limitation de débit. Le dernier stock calculable reste visible avec sa date de clôture, la qualité devient dégradée et l'autonomie est indisponible.

## Contrat et comptabilité

- Utiliser un fichier de configuration, une base, des fichiers d'entrée et des alias propres à chaque site. Le nom du site commence par `secondary-`. Le premier import lie la base au site, à la source, au calendrier, à l'instant d'inventaire et au stock initial. Une modification de l'origine de stock exige une nouvelle base et un rejeu maîtrisé. Une modification du facteur kWh/L recalcule tout l'historique estimé.
- `site.json` spécifie les litres initiaux, le seuil de commande, le seuil critique et la réserve. `average_days` fixe la fenêtre glissante et `alert_days` le nombre de jours déclenchant l'alerte d'autonomie. Le facteur initial de 10 kWh/L et le délai de publication de trois heures sont des hypothèses de démonstration. Ajuster `publication_delay_hours` et `max_age_hours` après validation de la source.
- N'importer `basis: "oil_input_kwh"` que si l'énergie d'entrée fioul a été confirmée pour chacun des usages. Les timestamps contiennent un décalage explicite. Pour chaque ligne, `start` est inclusif et `end` exclusif. Les lignes doivent couvrir des journées déjà closes selon `day_zone` (`UTC` ou `Europe/Paris`). En UTC, les périodes énergétiques suivent le calendrier UTC. Les livraisons et la clôture du stock sont affichées en Europe/Paris. Des totaux UTC ne peuvent être ventilés en jours civils français sans historique plus fin.
- Fournir `null` pour une valeur inconnue et `zero_confirmed: true` uniquement lorsque les valeurs à zéro de cette ligne ont été vérifiées. `observed_at` représente l'heure de lecture, distincte du jour consommé. Réimporter les dernières journées pour incorporer les corrections tardives. Les révisions plus anciennes sont ignorées et une contradiction à horodatage égal rejette l'import entier. Omettre une ligne conserve l'observation précédente. Un `null` explicite d'une lecture plus récente la retire du calcul. Les index cumulatifs, remises à zéro de compteurs et totaux de granularités différentes ne sont pas des entrées admissibles.
- Le journal commence après l'instant où le stock initial était connu. Si l'inventaire commence au milieu d'une journée, fournir une ligne supplémentaire de cet instant à minuit, étayée par une mesure couvrant précisément cette tranche. Le prototype garde séparément la journée complète pour les bilans. Si la tranche est inconnue, le stock reste indisponible. Une livraison ultérieure horodatée à l'intérieur d'une journée est comptabilisée lorsque la clôture atteint son instant. Toute livraison utilise un identifiant local stable. Sa répétition est idempotente et une réutilisation conflictuelle est rejetée.
- Stock estimé à la clôture = stock initial + livraisons reçues à la clôture − consommation couvrant la période. Le rapport indique la couverture, la fraîcheur, le facteur et la base calendaire. Les bilans mensuel et annuel portent sur la dernière période entamée contenant au moins une journée clôturée. Les valeurs d'un usage deviennent indisponibles si sa couverture est incomplète. Le stock requiert les deux usages sur toute la période comptable.
- L'autonomie jusqu'à la réserve utilise la moyenne des journées complètes et consécutives après l'inventaire. Elle devient indisponible lorsque la source est dégradée, le solde négatif, la fenêtre incomplète ou la moyenne nulle. Elle suppose une consommation future similaire et ne comporte pas de modèle météo, faute d'historique de calibration propre au site. Le solde est une estimation comptable, avec une incertitude liée à l'inventaire, au fabricant et au facteur de conversion. Aucune commande automatique de fioul n'est générée.
- Un import d'incident contient les alias, `observed_at` et un statut `unavailable`, `unverified`, `rate_limited` ou `reauth_required`. `retry_at` est facultatif pour une limitation de débit. Les lectures échouées préservent les observations historiques et déclenchent l'alerte. Le collecteur autorisé reste à réaliser après la validation du contrat constructeur.

Sauvegarder la base via l'API de sauvegarde SQLite ou à l'arrêt des imports. Pour revenir en arrière en laboratoire, retirer le package et le tableau de bord de l'instance d'essai et conserver la base pour la revue. Les fichiers d'entrée réels, secrets, captures et base restent hors Git.

## Exemple Home Assistant

[Le package](examples/ha-package.yaml) et [le tableau de bord](examples/ha-dashboard.yaml) sont destinés à une instance de laboratoire ou dédiée au site secondaire. Les chemins d'exemple supposent le code sous `/config/fuel-ledger-prototype` et la configuration et la base sous `/config/fuel-ledger-secondary`. `python3` doit être disponible pour `command_line` dans le même environnement que Home Assistant. Le package lit le rapport en ouvrant la base en lecture seule. La saisie des livraisons reste locale via la CLI. Les capteurs n'ont pas de classe statistique pour le tableau de bord Énergie. Vérifier les identifiants générés par Home Assistant lors d'un essai isolé, notamment en cas de doublon.

Pour vérifier les fichiers avec des données synthétiques, exécuter `python -m unittest discover -s smart_tc_fuel_ledger/tests -v`. Les résultats de cette livraison sont dans le [rapport de validation](../docs/validation-smart-tc-fuel-ledger.md).
