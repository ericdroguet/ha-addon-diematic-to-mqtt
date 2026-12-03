# IA Maison 0.2.1-pilot.2 — correctif ChatGPT, 3 décembre 2026

## Périmètre
Base exacte : archive Dot `IA_Maison_0.2.1-pilot.1_code_pour_revue.zip` (34 fichiers). Correctif candidat, non publié, non installé. Aucun appel à Home Assistant et aucune commande réelle pendant les tests. Configuration de pilotage désactivée par défaut. Archives de données et modèles de production non manipulés.

## Correctifs
- Une évolution monotone de `last_updated` avec le même contexte et les mêmes champs de commande ne suffit plus à interrompre une dérogation confirmée. Le journal enregistre la preuve actualisée avant de délivrer le ticket de retour ; la vérification pré-envoi reste exacte.
- Un contexte différent reste ambigu : le REST de HA ne prouve pas qu'il s'agit d'une simple actualisation de mesure plutôt que d'une consigne externe de même valeur. Pas de retour automatique aveugle. Nouveau bouton de retour explicitement confirmé par l'opérateur, limité à la session en cours, avant son échéance, avec consigne 22 °C encore présente, programme identique, données fraîches, ancien régulateur confirmé arrêté et mode natif vérifié. Nouvelle preuve relue avant l'envoi. Ce n'est pas une attribution de l'ancienne commande.
- Refus après redémarrage, expiration, changement de valeur ou de mode, perte de preuve, ou échec de confirmation de retour. Aucun nouvel essai automatique après un résultat incertain. Reprise dans Danfoss si nécessaire.
- Statut d'ensemble : `control` et `supervised_pilot_enabled` indiquent si le pilote est disponible ; `supervised_pilot_state` renseigne son état lors des cycles de surveillance ; `autonomous_control=false` rappelle qu'il ne s'agit pas d'un arbitre autonome.
- Version du manifeste 0.2.1-pilot.2 ; transport à liste blanche et paramètres de sécurité inchangés.

## Tests
`python -m py_compile *.py` puis `python -m unittest -q` : 178/178 (170 existants, dont assertion de version actualisée, + 8 nouveaux). Voir RESULTATS_TESTS.txt. Tests réalisés localement sur doubles, pas dans HA, Docker ou sur le matériel.

## Limites / suite nécessaire
Ce correctif traite le repli du pilote supervisé Salon TV, pas le pilotage global. Le retour automatique après un nouveau contexte non attribuable n'est pas garanti, et la perte de communication ou l'arrêt du processus peut nécessiter une reprise manuelle. Ni la commande native avec échéance ni une trace continue permettant de différencier une commande humaine d'une mesure n'ont été validées. Le bouton de reprise suppose une intervention explicite du propriétaire. Ne pas élargir la liste blanche sans valider le routage, les consignes, le mode et les protections de chaque pièce. L'arbitre multilevier reste simulé, le raccordement des classificateurs aux modèles d'inertie et la séparation des cibles pendant le pilotage restent à terminer. Pas de changement de chaudière, Wilo, ECS ni régulateur C. Ne pas remplacer un travail plus récent de Dot sans fusion/revue croisée.
