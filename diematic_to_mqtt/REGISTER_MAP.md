# Diematic 3 — vérification du 27 novembre 2026

Installation GT226, contrôleur CTRL 1422, M2 : OUI. Comparaison des valeurs Modbus 1.1.10/1.1.11 et des photos du tableau installateur. Une concordance statique confirme le décodage avec la table, pas une autorisation d'écriture ni une preuve d'alias.

| Adresse | Mot brut | Affichage panneau | Statut |
|---|---:|---|---|
| 11 | 4 | TEMPO P.CHAUFF 4 min | concordant |
| 60 | 1 | ECS:RELATIVE | code 1 confirmé ; autres codes non testés |
| 61 | 4 | TEMPO P.ECS 4 min | concordant |
| 264 | 3 | INERTIE BATI 3 | concordant |
| 266 | 120 | LARG.BANDE V3V 12 °C | concordant |
| 268 | 0 | ANTILEG:NON | concordant |
| 269 | 1 | FCT.MIN.BRUL 1 min | concordant |
| 271 | 4 | TEMPO BRULEUR 4 min | concordant |
| 272 | 3 | TEMPO P.CHAUD. 3 min | concordant |
| 273 | 0 | DEL.CHAUD:NON | concordant |
| 426 | 40 | DEC.CHAUD/V3V 4 °C | concordant en lecture seule |
| 72 | 40 | non vérifié | différentiel candidat |
| 435 | 0 | non vérifié | brut, diagnostic candidat |
| 438 | 120 | LARG.B.CHAUD. non retrouvé | fonction non validée, alias possible du 266 ; échelle historique /10 conservée |
| 73,267,306 | 65535 | — | retirés |
| 265,274,277 | 1,0,0 | non vérifié | sondage ponctuel seulement |
| 278,454,604,622,623,625 | 65535 | — | indisponibles |

Autres observations du panneau : NUIT:ABAIS., ECS:CHAUDIERE. Adresses non authentifiées. 436 = 720 lors du sondage ; 620 déjà disponible, pas de nouveau doublon de consigne publié.

## Politique de commande
Aucune nouvelle commande en écriture en 1.1.12. Ne pas déduire l'écriture de la lecture. 678 seul conserve la procédure existante de contrôle. Éventuels réglages futurs à valider individuellement (documentation, lecture avant/après, limites constructeur, retour arrière, validation manuelle) ; aucun réglage automatique des paramètres installateur.

Version 1.1.13: essai manuel du seul registre 266 (4–16 K), lecture fraîche avant écriture unique, contrôle après, blocage en cas de valeur non confirmée. Aucun changement automatique. 438 reste en lecture seule et non identifié.

## 1.1.14 — validation physique à effectuer après installation

Les adresses ci-dessous restent **en lecture seule**. Les bornes de décodage du logiciel ne constituent pas des limites d'écriture validées.

| Paramètre | Adresse lecture | Échelle | Référence observée |
|---|---:|---|---|
| Pente C | 669 | /10 | 1,8 |
| Inertie bâtiment | 264 | entier | 3 |
| Marche minimale brûleur | 269 | min | 1 |
| Temporisation brûleur | 271 | min | 4 |

Procédure : relever la valeur au panneau et via MQTT ; consulter la documentation installateur correspondant au CTRL 1422 ; vérifier la plage admissible ; avec accord de l'utilisateur, modifier **un seul** paramètre au panneau dans une plage autorisée, comparer la lecture, puis restaurer la valeur initiale et vérifier les deux affichages. Ne pas déduire l'adresse d'écriture de cette expérience. Aucune commande MQTT supplémentaire avant validation de l'adresse d'écriture et revue de sécurité. Surveiller température chaudière, consigne calculée, ECS, cycles brûleur et confort. Ne pas modifier les limites de sécurité ni les protections matérielles.

Les identifiants historiques, topics MQTT, unités et échelles sont inchangés. Ne pas supprimer les entités ni purger Recorder pour cette mise à jour.

## Sources
- https://community.jeedom.com/uploads/short-url/luej1LlG3Wu6xGjpEOxCXbrPCoq.pdf
- https://community.jeedom.com/uploads/short-url/qjNF6pFIcvSXRka7EFug2vIEKZE.pdf
- Notice GT120/220 Diematic 3 réf. 300001509.
- Journaux locaux 1.1.11 et photos du panneau du 27 novembre 2026.

## 1.1.18 — commande manuelle expérimentale de priorité ECS

Le code 0 a été observé en lecture après sélection de « ECS TOTALE » au
panneau, et le code 1 correspond à « ECS RELATIVE ». La commande à distance
du registre 60 n'a pas encore été essayée sur la chaudière.

L'option `diematic3_ecs_priority_write` est désactivée par défaut. Si elle est
activée sur Diematic 3, HA découvre `number.ecs_priority_set` : seulement 0
(totale) et 1 (relative), sans changement de la consigne ECS, des protections,
du Wilo ni du mode AUTO. Le code 2 reste en lecture seule. La commande exige
une lecture valide récente, puis une relecture concordante dans la fenêtre
Modbus avant d'écrire. L'état affiché vient d'une lecture, jamais de la simple
réception de la commande. Pas d'ordre conservé ni rejoué. En cas d'écriture
non confirmée, la commande se bloque : vérifier au panneau avant de réarmer
par redémarrage de la passerelle. Comparaison non atomique avec une action
manuelle entre la relecture et l'écriture.

Le changement est persistant côté chaudière. Pour un essai, noter la valeur
initiale, fixer une échéance, puis rétablir la valeur à la fin ou au panneau
si la liaison est indisponible. Cette version ne crée aucune programmation
ni retour automatique, et ne modifie pas les autres applications.

## 1.1.19 — dérogation temporaire de priorité ECS

Le candidat ajoute `diematic3_ecs_priority_temporary`, désactivée par défaut
et indépendante de la commande manuelle. Le pont n'accepte qu'une demande
non retenue et datée sur `<topic_prefix>/advanced/60/temporary/set`, avec
l'identifiant de la charge fourni à la dernière lecture confirmée. Avant
le passage de 1 à 0, il vérifie la pompe ECS, les consignes à 55 °C,
le ballon à 50 °C ou plus, puis relit le registre 60 dans le créneau maître.
Le journal durable attribue la dérogation après accusé et relecture de 0.

Le retour normal attend un OFF de la commande de pompe ECS (427, bit 5)
issu d'une lecture complète plus récente que le dernier ON. Le pont ne
déduit pas l'arrêt de la pompe de la température. À défaut d'OFF, il tente
le retour à l'échéance locale, fixée à 30 minutes après la demande au plus
et bornée à la fin de la plage HP par le régulateur. La restitution est
prioritaire dans le prochain créneau maître disponible. Seule une relecture
à 1 après accusé donne le statut `restored`. Les états `uncertain` et
`relative_observed` distinguent l'absence de preuve d'une lecture à 1
dont l'écriture n'a pas été attribuée. Une modification manuelle détectée
n'est pas écrasée.

Le journal conserve l'attribution initiale. Un retour interrompu avant
l'accusé peut être repris une seule fois après une nouvelle lecture à 0
et une prélecture concordante, si le départ était attribué. Un 1 déjà relu
clôt le retour sans nouvel envoi. Un accusé de retour contredit par la
relecture, un 0 sans journal ou un départ non attribué ouvre une alerte.
Le pont publie cette alerte sur `advanced/60/attention`, avec une action
à effectuer. L'état MQTT est retenu et l'incident est conservé sur disque.

En mode temporaire, la commande HA `number.ecs_priority_set` permet le
retour explicite à 1 après une lecture fraîche à 0, même pendant la
dérogation. La demande manuelle est journalisée, prérelue et confirmée par
lecture. Le passage à 0 sous ce mode passe par la dérogation bornée.

Le pont peut reprendre une restitution attribuée après rétablissement de
la liaison, même si les nouvelles demandes sont désactivées. Un pont arrêté
ou une liaison absente ne permet aucune garantie de restauration autonome.
Le tableau reste disponible pour la reprise en main hors liaison. Modbus
ne fournit ni écriture conditionnelle atomique ni identité de l'auteur
d'un geste au tableau. Un geste de même valeur ou un aller-retour entre
deux acquisitions peut donc passer inaperçu.

## 1.1.22 — candidat influence ambiance C (essai manuel)

Sofrel S500, page 4, Diematic 3/4/M3 : 668 est indiqué en écriture, entier 0–10. La notice Diematic 3 définit 0 = aucune influence, 1 = faible.
Le candidat expose seulement 0 et 1, opt-in `diematic3_room_influence_write` et lecture avancée active. La mesure existante `sensor.zone_c_room_influence` ne change pas. La commande `number.zone_c_room_influence_set` utilise une disponibilité dédiée et n'affiche jamais une valeur optimiste.
Une relecture concordante dans le créneau maître, un envoi unique puis une relecture indépendante sont nécessaires. Ordre retenu, lecture invalide, donnée périmée, conflit, ou absence d'accusé ne déclenchent pas de réessai. Un doute bloque les écritures jusqu'au redémarrage ; consulter le panneau avant de réarmer. Un changement demeure persistant dans la chaudière, même après redémarrage de la passerelle ; rétablir 0 à la fin de l'essai, avec confirmation. La validation sur bus réel et le déploiement restent soumis à l'accord du propriétaire.

## 1.1.23 — MIN.CHAUD.

Diematic 3 GT 120/220, notice 300001509-001-02 p. 26. Registre 677 en dixièmes, 30 à 50 °C par pas de 1. Activer diematic3_advanced_read et diematic3_minimum_write. Commande manuelle advanced/677/set, sans rétention. Aucun ordre au démarrage.


## 1.1.25 — diagnostic A/B et TPC, lecture seule

Table Sofrel S500 page 4 : 289–292, TPC jour/nuit A/B (15–90 °C, /10) et 615/617, températures calculées A/B (/10). Le diagnostic restitue aussi les mots bas déjà lus, notamment modes et commandes de pompe 427/428 bit 4. Les registres bas A/B sont des candidats de comparaison, pas une preuve de configuration physique. Un mot 0 ou 65535 hors plage TPC reste brut ; l'encodage de NON n'est pas affirmé. Deux blocs alternés avec les sondages expérimentaux précédents, au maximum un sondage expérimental toutes les 60 s dans la fenêtre maître existante. Les échecs sont isolés avec recul. La lecture confirmée principale et les écritures existantes ne changent pas. `sensor.diematic_ab_tpc_diagnostic` est une télémétrie sans topic de commande, avec dates séparées des acquisitions.
