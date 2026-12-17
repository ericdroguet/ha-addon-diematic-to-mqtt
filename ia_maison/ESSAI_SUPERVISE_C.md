# Premier essai supervisé du circuit C

Candidat d’intégration hors production, constitué d’IA Maison 0.2.4.13 et du pont Diematic 1.1.21. Le mode dispose d’une seule autorisation pour abaisser le réglage jour C de 23 à 22,5 °C. Le résultat attendu en fin d’essai est le retour attribué et relu à 23 °C. Le modèle thermique prédictif reste consultatif. L’essai produit des observations de confort et une chronologie, sans tirer de conclusion sur les économies de fioul.

## Préparation et autorisation

1. Après revue du code, demander une décision distincte avant toute installation ou activation. Pour préparer une mise en service future, prévoir une sauvegarde et un créneau où l’état du régulateur pourra être vérifié localement si la communication tombe en panne.
2. Commencer avec `circuit_c_supervised_trial: disarmed`. Dans **Décisions de chauffage**, consulter le journal **local**. Vérifier le réglage jour d’origine de 23 °C, le régime jour natif et son accord avec le planning, les preuves Diematic et Wilo, l’arrêt de la charge ECS et la disponibilité des mesures représentatives des pièces. Le nouveau pont doit annoncer une garde de version 2 à l’état libre (`trial_guard_version: 2`, `trial_guard.state: idle`). Une autre prise de contrôle ou un reçu incertain demande d’abord une vérification de son attribution.
3. Pour un futur essai expressément autorisé, l’opérateur sélectionne `armed` dans les options de l’add-on et applique cette configuration par le mécanisme habituel du Supervisor. Les options de pilotage maison et adaptatif doivent déjà être autorisées. La référence d’ambiance doit être explicitement configurée par `circuit_c_ambient_sources: [salon_tv_eve]`. La sélection n’active aucun de ces prérequis. Le tableau de bord est en lecture seule.
4. La première observation de l’autorisation ouvre une fenêtre maximale de 24 heures. L’écran distingue cette échéance de celle du palier. Avant admission, un retour à `disarmed` annule cette autorisation. Une autorisation expirée ou annulée termine la campagne. Une nouvelle sélection ne permet pas d’enchaîner une deuxième baisse.
5. Une fois tous les critères réunis et relus, l’IA enregistre l’intention sur disque avant de transmettre l’ordre. Le pont vérifie le registre, le propriétaire, le régime et les pompes, réserve durablement l’essai avant écriture et relit le registre. Un seul rapport de la sonde d’ambiance, une mesure périmée, une pièce froide ou un ancien pont empêchent la baisse. La tête Danfoss garde sa consigne et son programme. La sélection du mode suspend les nouvelles corrections locales du coordinateur. Les restitutions déjà attribuées restent prioritaires.

## Pendant l’essai et au retour

Si l’opérateur demande le STOP avant tout envoi, le coordinateur annule le permis sur disque. Après envoi, son STOP désigne l’identifiant de l’essai, sa porte initiale et son échéance. Le pont vérifie ce triplet au traitement du message. Un réglage attribué à un autre pilote conserve sa valeur et sa propre possibilité de restitution. Le journal suit séparément le STOP, la cause qui a engagé le retour et sa relecture physique.

L’IA suit la marge de confort et la fraîcheur des sources dans chaque pièce requise. Une perte de confort ou de preuve, une interruption hydraulique ou une charge ECS font demander le repli. Le créneau protégé peut empêcher son exécution immédiate. L’opérateur peut désarmer avec `disarmed` sans effacer le journal. Un réglage manuel observable retire l’autorité du système.

Un STOP demandé avant la baisse annule l’autorisation. Si la baisse est déjà partie, vérifier au pont l’acceptation du STOP, puis le résultat de sa restitution ou l’absence d’écriture attribuée. Tant que l’acceptation reste inconnue, traiter la baisse et le retour comme incertains. Après un retour déjà engagé, l’arrivée du STOP garde la source initiale de la restitution. Le reçu enregistre aussi l’identifiant du STOP accepté. Une dérogation locale à une tête ou un changement natif observé au tableau conserve sa propre attribution.

L’échéance absolue du palier est fixée au plus tard à 90 minutes de l’intention de baisse. Le coordinateur anticipe le retour d’un intervalle de relève. Le même worker du pont surveille aussi l’échéance de façon autonome. Un seul retour peut être appliqué. La garde native reste requise, y compris si l’essai a expiré. Un envoi MQTT, une réponse positive à l’écriture, une température d’eau ou la seule présence numérique de 23 °C sont insuffisants pour clore l’essai. La clôture associe le reçu du bon essai et de sa restitution à une lecture Diematic fraîche et au réglage observé.

| Situation | Comportement à vérifier sur l’écran |
|---|---|
| IA ou MQTT arrêté, pont et bus encore opérationnels | Le pont demande et relit le retour à l’échéance. L’IA peut rapprocher le reçu lors de sa reprise. |
| Bus inaccessible, charge ECS ou fenêtre Modbus indisponible | Le repli reste dû. La première lecture sûre permet de vérifier le registre et la propriété avant toute restitution. L’heure effective peut dépasser l’échéance. |
| Redémarrage du pont pendant le palier, accusé d’écriture ambigu ou intervention manuelle | L’écran indique un état non confirmé ou une intervention. Aucune seconde écriture fondée sur la seule valeur. 22,5 °C peut rester au registre. |
| Reprise après un retour déjà vérifié | Le reçu historique est distinct de la valeur actuelle. Une consigne manuelle ultérieure conserve la priorité. |
| Essai terminé, option retirée | Les actions locales déjà autorisées peuvent reprendre après une clôture sûre. Le ticket du premier palier C reste consommé. |

En cas d’incertitude persistante, conserver les journaux, relever le réglage au tableau local et respecter le choix manuel éventuel. Effacer le marqueur du pont ou rejouer une intention ancienne supprimerait la protection contre un deuxième essai. Le pont sérialise ses commandes. Les lectures Modbus et l’écriture physique sont des transactions distinctes. Au départ, le pont relit les sorties de pompes puis le registre jour et le régime natif avant et après la réservation durable. Au retour, il relit les pompes, puis le réglage et le régime, avant l’écriture. Une lecture complète postérieure aux dernières opérations sur le bus peut aussi constater une perte de propriété. Un changement de consigne ou de régime ainsi observé est mémorisé même si la lecture des pompes échoue ou si la valeur antérieure réapparaît. Un changement au tableau après la dernière lecture native et avant l’écriture reste possible. Le banc reproduit son écrasement dans cette fenêtre. Un aller-retour entièrement entre deux lectures, ou une saisie de la valeur déjà affichée, peut également passer inaperçu.

## Nouvelle autorisation après expiration sans départ

Sur sélection explicite de la référence Danfoss du Salon TV et après sa
qualification, le champ `circuit_c_retry_expired_unstarted` permet de remplacer une seule
fois une autorisation expirée dont le journal ne porte aucune intention
de départ. Saisir le timestamp exact `armed_at` de cette autorisation sous
forme de chaîne. Vide par défaut, le champ ne désigne aucune autorisation. Elle exige le mode
`armed`, le coordinateur et le circuit adaptatif actifs, aucun ordre, aucun
arrêt et aucune procédure de restitution en cours. L’autorisation précédente
et son remplacement sont écrits ensemble ; la laisser cochée ne permet pas
de réessayer après une deuxième expiration ni après un redémarrage.
Ce mécanisme ne réouvre pas un essai commencé, incertain ou annulé et
ne dispense d’aucune preuve native ou indépendante du pont. Laisser
le mode désarmé pendant l’installation et la vérification de la source.

## Retour à une sauvegarde, y compris IA Maison 0.2.4.11

1. **Avant le premier armement**, ouvrir une fiche de campagne datée hors des deux volumes et du périmètre de la sauvegarde, par exemple sur papier. Y inscrire l’autorisation unique, les versions, le réglage et le régime initiaux. Dès le départ, inscrire « consommée », l’heure, l’identifiant d’essai et l’échéance. À la clôture, y reporter l’identifiant de retour, sa source, l’heure de relecture et le réglage constaté au tableau. Un STOP ou une intervention donne lieu à une ligne distincte. Une fiche absente, une chronologie incomplète ou un identifiant contradictoire maintiennent le désarmement.
2. **Avant d’arrêter le système en service**, relever les dérogations en cours sur C et sur les têtes. Vérifier leurs éventuelles restitutions sous la version qui en détient l’attribution. Si le palier reste engagé, conserver le mécanisme de repli tant qu’il reste opérationnel. À défaut de reçu certain, faire constater localement consigne, régime et choix manuel par l’opérateur. Différer la reconnexion de toute commande. Désactiver un add-on ou restaurer un fichier ne rend pas une consigne au régulateur.
3. **Avant de restaurer**, arrêter les processus concernés une fois ce point réglé, prévenir leur démarrage automatique et leur redémarrage par surveillance, et isoler le chemin de commande de C indépendamment des deux sauvegardes. Maintenir l’isolement si la restauration peut lancer automatiquement un service. Conserver la fiche et les reçus hors des volumes. Restaurer hors connexion de commande. Une double restauration antérieure au départ peut rétablir un journal IA vierge et une garde de pont libre. Ces deux états ne prouvent plus l’historique de la campagne.
4. **Avant tout redémarrage ou toute reconnexion de commande**, vérifier dans le Supervisor la version et les options *effectives restaurées* des deux add-ons. En 0.2.4.13, sélectionner explicitement `circuit_c_supervised_trial: disarmed`. En 0.2.4.11, cette option est absente et le contrôleur adaptatif ordinaire peut demander 23 → 22,5 °C. Dans les deux versions, exiger les options ci-dessous. Vérifier aussi que tout régulateur C indépendant reste arrêté ou en observation et que les automatisations de commande de C sont toujours isolées.

   | Composant | Options à relire |
   |---|---|
   | IA Maison | `house_control_enabled: false`, `circuit_c_adaptive_enabled: false`, `active_circuit_c_enabled: false`, `supervised_pilot_enabled: false` |
   | IA Maison, commandes opérateur après clôture | `circuit_c_stop: false` et `circuit_c_rearm: ""` |
   | Pont Diematic, voie vérifiée de C | `diematic3_verified_circuit_c: false` |

5. **Redémarrer en observation**, chemin de commande toujours isolé. Relire les options après démarrage. Vérifier maison et régulation C désactivées, pilote local arrêté, absence de session ou de dérogation à restituer et réglage natif conforme au relevé de l’opérateur. Surveiller les envois *à la source* ainsi que le registre. Un registre immobile sous isolation peut masquer un ordre tenté. Rechercher aussi le message ordinaire de 0.2.4.11, qui peut omettre le champ `operation` (`step` implicite), en plus de `trial`, `trial_stop`, `stop` ou `rearm`. Une restitution due avant rollback, un réglage manuel et une nouvelle baisse relèvent de trois événements distincts. En cas d’écart, garder les commandes isolées et consigner l’écart sur la fiche indépendante. Après rollback la campagne demeure désarmée.

Le test hors ligne restaure les volumes IA et pont d’avant campagne après un aller-retour synthétique attribué. La sauvegarde contient encore l’option `armed`. Le banc applique le désarmement avant de lancer l’IA et laisse son transport simulé disponible pour détecter tout envoi tenté. Le banc conserve le registre physique simulé et la fiche de campagne hors des volumes restaurés. Il vérifie le candidat désarmé pendant 186 relèves puis, dans un essai distinct, redémarre le véritable `app.main()` de 0.2.4.11 sur deux copies des mêmes données restaurées. Avec le pilotage ordinaire activé, le témoin simulé applique la baisse. Avec les quatre options de pilotage coupées, aucun ordre n’est émis. Cette preuve dépend du désarmement explicite. Les deux volumes rembobinés ne fournissent aucune garantie logicielle d’anti-rejeu.

Le pont conserve le verrou de STOP dans `/data/circuit_c_trial.json.stop`, en plus du marqueur de campagne `/data/circuit_c_trial.json`. Les deux appartiennent au volume restaurable du pont. Un STOP lié à un essai est également inscrit dans son marqueur. Si le journal indique une persistance indisponible, vérifier le verrou après reprise avant toute reconnexion. Un retour à 23 °C effectivement relu et un STOP durable ont chacun leur propre preuve. Quand aucune trace du STOP n’a pu être sauvegardée, le disque ne peut pas en attester après redémarrage.

## Portée de la validation

Le banc reproduit le démarrage par `app.main()`, les messages sur le topic vérifié, le worker du pont, la relecture et l’Ingress. Il remplace le bus, les états HA et le temps par des sources synthétiques. Pour préparer un essai terrain borné, vérifier séparément la construction sur l’architecture cible, la version et la capacité annoncées par le pont, l’inventaire des zones, la cadence réelle des mesures et la disponibilité d’un contrôle au tableau en cas d’incertitude. Une restitution physique garantie sous 90 minutes même en panne du pont ou du bus demanderait une fonction autonome du régulateur validée sur matériel. Cette garantie reste ouverte.

Depuis la racine du candidat, dans un environnement de test équipé des dépendances déclarées de chaque add-on :

```sh
(cd ia_maison && python -m unittest -q)
python -m unittest discover -s diematic_to_mqtt/tests -q
python -m unittest discover -s tests -p 'test_circuit_supervised*.py' -v
python tools/replay_first_supervised_trial.py /tmp/rejeu-premier-essai
```

Le générateur exporte une chronologie synthétique et la vue Ingress marquée **REJEU**. Aucun serveur Home Assistant ou équipement n’est nécessaire.

Pour exécuter le témoin 0.2.4.11, le banc utilise le commit local `db4d313ec3623300e3169b38a30c860a0a50f7fd`. Si un clone superficiel ne contient pas ce commit, fournir le chemin du répertoire `ia_maison` de cette révision via `IA_MAISON_ROLLBACK_02411`. Le banc vérifie les empreintes des points d’entrée et n’effectue aucun téléchargement. Un test indiqué « skipped » ne valide pas le retour à 0.2.4.11.
