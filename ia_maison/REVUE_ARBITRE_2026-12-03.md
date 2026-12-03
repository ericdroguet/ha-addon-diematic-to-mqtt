# Arbitre IA Maison — banc d'essai hors production
**Ne pas installer ni relier à Home Assistant.** Deux fichiers indépendants du pilote installé. Seize tests exécutés et vérifiés. Aucune commande réelle. Actionneur de test en mémoire seulement. Règle d'Eric : un seul pilote actif ; retour signalé pour reprise manuelle si l'arrêt de l'ancien pilote ne peut plus être établi.

## Vérifié
- Données périmées, départ au-dessus de la limite approuvée, ECS en charge, geste manuel, pause ou origine incertaine bloquent toute nouvelle hausse. Au-delà du délai si le retour ne peut être vérifié, une reprise manuelle est requise.
- Déficit validé dans une pièce et circulation chaude : essai local possible uniquement avec l'ancien régulateur du circuit C positivement confirmé à l'arrêt, sans exception même s'il savait distinguer les consignes. Une cible vérifiée de 21,5 °C peut mener à 22, puis 23/24 seulement avec preuve de la dérogation précédente, réponse insuffisante, temps de séjour et plafond. Retour proposé à la consigne de départ à l'atteinte de la cible ou au plus tard au terme du délai de 60 min, sous les protections définies. Pas de cumul de 60 min à chaque palier.
- Débit/distribution : proposition de contrôle, pas d'écriture. Circuit C : proposition uniquement si le déficit est réparti, le débit adéquat et l'apport central insuffisant vérifiés. Un seul levier par décision.
- Essai de commande simulé : confirmation liée à la pièce, au mode, à la valeur précédente et à la révision ; refus d'un conflit, absence de relance si la relecture échoue.

## Résultat de terrain reproduit indépendamment
À cuisine 20,8 °C, le vrai calcul `collect()` du candidat C 0.4.14 lit le champ Danfoss natif : la demande qu'il calcule est 0,7 °C à consigne 21,5; 1,2 à 22; 2,2 à 23; 3,2 à 24. Un boost local polluerait donc la demande centrale si l'ancien régulateur pilotait encore. Eric a arrêté le régulateur 0.4.13 mais son réglage automatique reste actif en configuration. Le Supervisor indique désormais un démarrage manuel : ne pas relancer l'ancien régulateur si l'IA pilote.

## Avant un essai réel
Il manque le raccordement des preuves de terrain, un propriétaire de commande établi, et la preuve d'un retour individuel malgré redémarrage ou perte de communication. Danfoss Link n'offre pas ici le compare-and-set utilisé par le double de test ; relecture de valeur et origine sont deux choses distinctes. Une échéance persistante et une intervention manuelle distincte doivent être traitées avant d'offrir une écriture autonome. L'arbitre n'est pas injecté dans la préversion 0.2.0. Aucun gain confort/fioul n'est démontré.
