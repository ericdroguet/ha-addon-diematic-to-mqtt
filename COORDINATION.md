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
