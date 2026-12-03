# Wilo · comparaison en observation

Le suivi hydraulique existant produit les cycles brûleur complets et les
archivages. Le rapport `hydraulic_analysis.wilo_comparison` recherche des
paires parmi les 72 derniers cycles mémorisés. Il exige le même mode Wilo
et des consignes bus observées différentes, stables dans chaque cycle.
Le circulateur doit fonctionner avec un compteur de vie qui progresse.
Les deux cycles doivent être hors ECS primaire et électrique, avec au
moins 90 % de couverture thermique et fioul, des consignes et demandes
comparables dans les pièces suivies et au moins 80 % des pièces du profil
présentes. L'appariement borne les écarts de température extérieure, de
départ mesuré et demandé à 2, 3 et 2 °C. Il borne aussi à 3 °C les
écarts de température chaudière au début et à la fin des deux cycles.
Un cycle ne sert qu'une fois. Le rejeu hydraulique produit la même
comparaison à partir des archives horaires, avec ses propres limites.

L'état initial des pièces est comparé sur le déficit et l'évolution
de température observée pendant les cinq à dix minutes précédentes.
Les apports solaires sont rapprochés par la période jour/nuit,
l'élévation du soleil et la nébulosité disponibles dans Home Assistant.
Les cycles qui chevauchent la transition jour/nuit, manquent de
relevés ou présentent un rapport de durée supérieur à deux sont
écartés. La durée reste affichée comme variable observée.

Le rapport compare le débit estimé, le ΔT, la puissance thermique estimée,
la puissance électrique Wilo, la hauteur, les tours moteur, le déficit
moyen des pièces observées et le fioul estimé par heure. Le statut
hydraulique conserve déjà le contexte brûleur, les mesures départ/retour
et les preuves de vie. Les anciens cycles restent lisibles. Un cycle
ancien dépourvu des preuves requises contribue au nombre de cycles
examinés et ne participe pas aux paires.

Une différence entre réglages observés peut tenir au bâtiment, à la
chaudière, aux têtes ou à la météo. La demande HA ne mesure pas
l'ouverture d'une vanne. Le débit et le fioul sont des estimations et
ne permettent pas de calculer un rendement étalonné. Le tableau indique
le nombre de paires, y compris zéro si aucun régime comparable n'a été
observé.

## Contrat à vérifier avant un essai d'écriture

Le pont Wilo 0.1.8 ne fournit aujourd'hui aucune interface de commande
temporaire documentée. Sa procédure de mémorisation est une opération de
maintenance distincte. Une proposition de commande volatile doit être
vérifiée sur la version réellement installée, avec retour indépendant du
mode et de la consigne effectivement acceptés, puis retour au réglage
initial confirmé par relecture. Le minimum hydraulique doit être mesuré
et validé sur site avant de fixer une plage d'essai.

Le pilote d'un futur essai doit journaliser l'intention et la référence
avant l'envoi, garder un propriétaire unique, respecter une intervention
humaine et éviter tout autre essai simultané de thermostat ou de loi d'eau.
La priorité ECS, une perte de preuve, un défaut ou une coupure entraînent
la suspension. Après redémarrage, lire l'état réel et conserver le journal
en cas d'attribution incertaine. Cette PR ajoute uniquement des observations
et des tests synthétiques.
