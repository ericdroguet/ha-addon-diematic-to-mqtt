# IA Maison V2 — reprise de l’évaluation du circuit C

Base 0.2.4.15, branche ia-maison-v2, commit ef0181f3aa8bfc885333bf9eb8484b510b5bac3f.
Le prototype compare uniquement le palier jour de 23 à 22,5 °C. Il ne commande rien.
Le coordinateur existant utilise un pont simulé dans les tests. Le module de comparaison
reste hors de la boucle de production et de l’image Docker. Aucun réglage à activer
ou à restaurer sur la maison. Pour retrouver le prototype initial, utiliser la branche de base.

Depuis le répertoire `ia_maison`, lancer `python -m unittest -v test_shadow_reference`
puis `python -m py_compile *.py` et `python -m unittest -v`.

## Rejeu synthétique

Les temps indiquent la première commande simulée de la version de base et la première
proposition du prototype. Le confort et la météo sont stables dans ces scénarios.

| Durée du cycle | Preuve de débit absente | Base | Prototype |
|---|---|---|---|
| 17 min | aucune | 51 min | 51 min |
| 17 min | minute 49 | 102 min | 68 min |
| 10 min | minute 15 | 62 min | 48 min |

Avec la perte à la minute 49, le dernier point valide est à 48 et la requalification
Wilo se termine à 51. Les trois minutes restent inconnues. À 66, les 15 minutes
fraîches sont acquises. Seuls deux cycles sont utilisables car celui de 34 à 51
chevauche le trou. À 68, le troisième cycle complet permet au planificateur
de proposer 22,5 °C avec 65 minutes observées. Les 34 minutes gagnées portent
sur le délai simulé. La consommation réelle reste à mesurer.

## Éléments de décision

- Le rapport de comparaison expose le motif, la proposition éventuelle, les secondes
  observées, inconnues et encore nécessaires, ainsi que les cycles admis et requis.
  Le banc transmet le motif du planificateur pour distinguer une priorité ECS d’une perte de preuve.
- Hypothèses à valider sur archives anonymisées avant intégration — une interruption
  de six minutes au maximum, 15 minutes fraîches, 45 minutes observées, trois cycles
  complets. Une deuxième interruption, une priorité connue ou un changement de contexte
  invalide la référence. Un cycle révélant après coup une dérogation, une intervention
  Wilo ou une production ECS pendant le trou invalide aussi la reprise.
- Le journal persistant du coordinateur conserve le dernier résultat et sa cause.
  Le prototype les rapporte pour un contexte comparable. Une comparaison non concluante
  impose de compter depuis sa clôture, sans effacer à nouveau la référence une fois
  reconstruite. Une clôture requise mais mal datée bloque la proposition.
- Le prototype ne crée ni historique permanent de toutes les situations, ni journal
  de production supplémentaire. Des changements invisibles aux capteurs restent possibles.
  Les données réelles et la réaction thermique de la maison restent à vérifier.
