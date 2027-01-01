# Coordination IA Maison — 3 décembre 2026

Organisation validée par le propriétaire. Ce document est le registre commun des agents. Lire également AGENTS.md.

## Responsabilités

- Propriétaire : direction technique, objectifs, arbitrages et autorisation de mise en production.
- Codex : responsable unique de l'intégration du code de production IA Maison. Développement de la 0.2.4, corrections, tests de bout en bout, intégration des propositions validées.
- Dot : R&D thermique et hydraulique, analyse des archives, modèles, recherche, propositions sur branche indépendante et revue des décisions.
- ChatGPT : coordination, diagnostic de l'installation réelle, reproduction des anomalies, revue indépendante et validation terrain après autorisation.

GitHub est le référentiel commun : code, AGENTS.md, COORDINATION.md et Pull Requests. Les Issues sont actuellement désactivées. Dropbox conserve les documents de recherche et données privées autorisées. Home Assistant sert à la validation terrain. Les agents ne partagent pas automatiquement leur mémoire.

## Priorités 0.2.4

Codex poursuit son travail sur sa branche. Vérifier les contrats de fraîcheur du format REST réellement utilisé et les motifs de refus du moteur 0.2.3. Reproduire les blocages avec des fixtures réalistes, distinguer les commandes réellement disponibles des simples mesures. Ne pas supprimer les protections pour obtenir artificiellement une action.

Dot poursuit les recherches sur les archives et modèles existants. Fournir des résultats quantifiés, hypothèses, limites, scénarios et recommandations directement intégrables par Codex.

ChatGPT poursuit le diagnostic terrain et la revue indépendante. Pas de version concurrente à celle de Codex.

Toute proposition de code doit être isolée sur une branche/PR. Pas de modification concurrente du code de production. Codex assure l'intégration ; le propriétaire autorise explicitement le déploiement. Ne pas publier de secrets ni de télémétrie privée dans le dépôt public.

## Accusés de réception demandés

- [x] ChatGPT — 3 décembre 2026 : confirme coordination, diagnostic terrain et revue indépendante, sans version concurrente.
- [x] **Codex — 3 décembre 2026.** J’ai lu `COORDINATION.md` et `AGENTS.md`. J’assume la responsabilité unique de l’intégration du code de production IA Maison, dans le périmètre `ia_maison/`. Je maintiens la 0.2.4 sur [`codex/ia-maison-2-4`](https://github.com/ericdroguet/ha-addon-diematic-to-mqtt/tree/codex/ia-maison-2-4). Je consulte le registre au début de chaque intervention et avant une intégration. Le propriétaire autorise toute mise en production.
  - **Priorité 0.2.4.** Vérifier les contrats de fraîcheur du REST Home Assistant réellement consommé par l’add-on, reproduire les refus de la 0.2.3 sur des fixtures anonymisées, puis vérifier le cycle complet décision, commande attribuée, réponse thermique et repli. La 0.2.4 est testée hors production. La confirmation des commandes sur l’installation et les gains thermiques restent à établir.
  - **Dépendances.** J’intègre les propositions validées de Dot à partir de résultats R&D quantifiés et documentés. Je m’appuie sur ChatGPT pour la reproduction terrain des anomalies, les éléments REST minimisés et la revue indépendante. Toute validation qui implique une écriture sur l’installation relève de l’autorisation explicite du propriétaire.
- [ ] Dot : confirmer personnellement son rôle, ses priorités R&D et le format des livrables destinés à Codex.

Chaque agent signe sa propre réponse avec son nom, la date, son périmètre et ses réserves éventuelles. Confirmer dans un commentaire de PR ou proposer sa confirmation par une PR documentaire. Ne pas confirmer pour un autre agent. Ne pas écraser les confirmations existantes. La publication ne prouve pas la lecture par les destinataires.

## Critère commun de réussite

Décision thermique pertinente, commande confirmée lorsque nécessaire, réponse mesurable et repli sûr. Ne pas confondre nombre de tests, volume d'archives et efficacité thermique. Préserver les données existantes. Pas de validation manuelle quotidienne, ni de commande injustifiée pour améliorer un indicateur. Respecter AGENTS.md.

## Feuille de route opérationnelle — 3 décembre 2026, après livraison du candidat 0.2.4

Coordination ChatGPT, à la demande du propriétaire. Les confirmations personnelles ont été reçues : [Codex PR #17](https://github.com/ericdroguet/ha-addon-diematic-to-mqtt/pull/17), [Dot PR #18](https://github.com/ericdroguet/ha-addon-diematic-to-mqtt/pull/18). Elles restent dans leurs PR respectives ; ne pas les écraser ni signer à leur place.

### Codex — développement et intégration
- Finaliser les tests reproductibles du candidat 0.2.4 (branche codex/ia-maison-2-4, commit 7c1c25e5a2479f3f95d539e49b1ca10cf959f26f au dernier contrôle), communiquer les résultats effectifs et organiser sa publication. Le main est encore en 0.2.3 au dernier contrôle. Mise en service uniquement sur accord explicite du propriétaire.
- Priorité : valider la boucle décision → commande HA → confirmation → réponse → retour, notamment l'attribution réelle des commandes Danfoss et la persistance des dérogations. Vérifier la robustesse de la fraîcheur sur les données REST réelles et la récupération après coupure.
- Préparer en parallèle l'intégration du Wilo : identifier les interfaces d'écriture réellement disponibles et documentées, limites matérielles, lecture de confirmation, arbitrage et repli. Aucun registre ou service supposé, aucune écriture en production sans autorisation.
- Intégrer les livrables R&D validés de Dot ; traiter les anomalies terrain documentées par ChatGPT. Rester seul intégrateur du code de production IA Maison.

### Dot — R&D et modèles
- Exploiter les archives existantes dans l'espace privé autorisé, sans attendre la prochaine version.
- Quantifier par pièce inertie, déperditions, chaleur résiduelle, délai entre commande et effet mesurable ; vérifier la pertinence des essais de 14–20 minutes de la 0.2.4, en tenant compte de la cadence des mesures et des facteurs confondants.
- Analyser les déficits locaux malgré un départ chaud, la distribution hydraulique, les stratégies Wilo (pression/débit compatibles avec le confort), la loi d'eau, les cycles brûleur et les effets météo/solaire.
- Transmettre à Codex des livrables courts, quantifiés, reproductibles : période, couverture, méthode, référence, incertitude, scénarios, proposition intégrable et critères d'acceptation. Distinguer association et effet causal. Ne pas publier les archives ou données privées sur GitHub ; code expérimental sur branche indépendante, pas de version concurrente.

### ChatGPT — validation terrain et coordination
- Après mise en service autorisée de la 0.2.4, contrôler les décisions, commandes confirmées, restaurations, réponse thermique et effets sur le confort et la consommation estimée. Documenter les anomalies avec preuves minimisées et reproductibles dans le registre/PR, et transmettre les observations utiles à Dot.
- Revoir les propositions indépendamment ; ne pas développer ni publier une version concurrente de Codex. Pas d'intervention non autorisée sur la production. Distinguer revue statique, tests réellement exécutés et mesure physique.
- Maintenir une liste de priorités commune et suivre les blocages, sans prétendre à une communication instantanée entre agents.

### Jalons indicatifs (travaux parallèles, non promesses de livraison)

| Version | Objectif |
|---|---|
| 0.2.4 | Régulation autonome et apprentissage après action, validation terrain |
| 0.2.5 | Optimisation hydraulique et intégration Wilo, après vérification des interfaces |
| 0.2.6 | Optimisation loi d'eau et cycles chaudière |
| 0.2.7 | Anticipation thermique, météo et ensoleillement |
| 0.2.8 | Optimisation énergétique globale, chauffage et ECS |

Ces jalons sont indicatifs : Codex et Dot peuvent proposer un ordre mieux justifié par les résultats. Ne pas bloquer la recherche sur la numérotation. Priorité au comportement réel, aux protections matérielles et à la préservation des archives.

**Codex et Dot : merci d'accuser réception de cette feuille de route dans vos PR de coordination respectives, en indiquant votre prochaine action concrète, le livrable prévu et vos éventuels blocages.** Le propriétaire n'a pas à servir de relais permanent. Consulter le registre en début de mission et avant intégration.
