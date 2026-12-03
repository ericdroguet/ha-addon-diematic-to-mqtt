# IA Maison : candidat de laboratoire 0.2.1-phase.1

**Ne pas installer en production.** Prototype de diagnostic sur copie de la préversion ; aucune commande, aucun changement des modèles historiques ou de leurs fichiers. Pas de nouveau paramètre HA. La section `/api/status/thermal_phases` est isolée et en lecture seule. La classification observe les pièces dotées d'un profil thermique, pas le split cuisine ni l'ECS comme pièces.

## Données distinctes

- Demande Danfoss, cible de confort lorsqu'elle est identifiable indépendamment par le planning, état du circuit avec fraîcheur réelle, puissance globale estimée, comportement thermique observé et preuves locales. Le débit Wilo et le ΔT restent globaux, jamais convertis en watts par pièce.
- Une hausse de température ambiante ne prouve pas l'origine de la chaleur. Une demande durable, un déficit sans progrès et un circuit bien alimenté déclenchent un contrôle de distribution ou de déperditions, sans conclure automatiquement à une vanne fermée. Les sauts suspects sont écartés. Les règles et seuils ne sont pas calibrés.
- Sans capteur local de radiateur ni signaux fiables sur les apports parasites, refroidissement naturel, résiduel et chauffe ne sont pas déclarés certains. Le pilote de terrain reste à préparer : un coup de pouce sur la tête ne doit pas relever la cible confort utilisée par le Circuit C. Aucun droit de modifier une consigne ne découle de ce prototype.

## Rejeu et tests

Archives closes 27–29 novembre : 1 996 relevés et 12 profils. L'ancien modèle strict reconnaît zéro fenêtre complète pour la cuisine ; avec réinterprétation historique de fraîcheur, il reconnaît 25 fenêtres « chauffe » et aucune fenêtre de résiduel/refroidissement. Parmi 941 points cuisine pompe active retenus par cette réinterprétation, 760 étaient en mode thermostat « idle ». Cette qualification peut coexister avec l'émission d'un radiateur manuel : elle n'établit ni l'absence ni la présence de chauffe locale.

Le nouveau diagnostic classifie 1 996 états successifs pour la cuisine (fenêtres glissantes, pas autant d'épisodes indépendants) : 426 indéterminés, 1 420 stables ou sous la résolution, 71 baisses et 79 hausses non attribuées. Zéro estimation de puissance locale et zéro fenêtre éligible à l'apprentissage physique dans ce jeu : pas de débit Wilo validé ni de sonde de radiateur individuelle. Aucun gain de confort ou d'énergie estimé à partir de ces résultats. L'archive est lue en mémoire, n'est pas jointe et son empreinte est inchangée.

Tests sur copie : 77 existants, 24 du classificateur, 4 sur l'intégration dont lecture HTTP sur boucle locale. Construction Docker, Ingress Home Assistant authentifié et comportement sur iPhone non validés. Ce prototype ne corrige pas et ne teste pas le repli du Circuit C ni le retour automatique d'une dérogation.
