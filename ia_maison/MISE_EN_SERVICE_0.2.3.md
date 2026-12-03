# IA Maison 0.2.3 — candidat hors production

Base : exact commit 0.2.2 `71c5680144147d2b7f534e9b1868a0c4bcca03df`. Aucun fichier publié sur GitHub, aucun changement Home Assistant. Conserver intégralement le répertoire de données de l’add-on à l’installation future.

## Ce que le candidat fait

- Un arbitre unique. Le pilote maison remplace les deux anciens modes IA quand il est activé. Si un ancien journal signale une dérogation non résolue, il n’envoie rien. Il vérifie aussi que l’add-on régulateur C indépendant est arrêté et en démarrage manuel. Il ne suspend pas la régulation interne Diematic.
- Toutes les zones Danfoss identifiées (11) peuvent être choisies quand elles disposent d'un programme automatique confirmé et d'une mesure fraîche. Il ne commande ni les pièces en manuel, ni le split cuisine, ni l'ancienne entité Valeric remplacée par Ève. La chambre Ève est une zone : même consigne aux deux têtes par un seul appel Home Assistant, comme le programme HA de la chambre, avec confirmation distincte des deux.
- Une pièce chauffe insuffisamment alors que l’eau est chaude : +0,5 °C sur sa consigne temporaire. Après 8 minutes sans réponse suffisante, un seul palier supplémentaire (+1,5 °C au total, maximum 24 °C). L’objectif de confort ne change pas. Retour anticipé près de l’objectif ou au plus tard à l’échéance visée (20 min) si les confirmations le permettent. Les changements manuels et les transitions de programme priment.
- Plusieurs pièces en déficit, débit disponible mais départ bas : variation de la seule consigne **virtuelle de jour** du circuit C. Bornée à 22,5 / 23 / 23,5 °C, sans réglage de pente, température maximale, brûleur ni protections. Pour réduire (22,5 °C) : marge de confort, tendance locale et météo/soleil favorables. Pour augmenter (23,5 °C) : déficit collectif et trajectoires observées. Pas d’augmentation commune pour une seule pièce froide. Les commandes locales n’augmentent pas le départ.
- Wilo : le débit, le ΔT signé, la puissance estimée et le compteur de vie servent à distinguer un cas local d’un manque de débit commun. Le pont Wilo déployé n’expose pas de commande temporaire à céder automatiquement. Son mode de mémorisation ponctuelle n’est pas utilisé comme actionneur. Pas d’écriture de registre ni de changement de mode de pompe. ECS en lecture uniquement et prioritaire.
- La tendance par zone s’amorce sur la dernière tranche récente et continue des archives existantes. On ne traite jamais une vieille archive comme autorisation de commande. Les modèles et historiques précédents restent dans leurs fichiers d’origine.
- Le tableau de bord affiche la décision, les pièces exclues et leur motif, la consigne temporaire, la confirmation et la température avant/après lorsque disponible. Un écart avant/après ne démontre ni causalité, ni économies de fioul.

## Activation future et limites

Option `house_control_enabled` désactivée par défaut. Ne pas l’activer sur la seule foi des tests logiciels : la confirmation Home Assistant doit être effectivement attribuable sur le Raspberry (contexte exact de chaque commande, notamment retour MQTT Diematic et deux réponses Ève). HTTP accepté seul ne suffit pas. Si l’envoi ou le retour est ambigu : pas de relance et état « vérification manuelle ». L’IA ne peut pas garantir un retour à échéance pendant une coupure, si le programme change ou si l’on arrête l’application en pleine dérogation. Ne pas redémarrer l’ancien régulateur pour « débloquer » un ordre.

Vérifications : `python -m py_compile *.py` et `python -m unittest -q`. Testée hors production seulement, y compris simulations des commandes et rejouage d’un relevé réel en lecture seule. Pas de preuve de gains à météo comparable ni de commande de production sur cette version.

### Bilan de la revue locale

- 197 tests hérités réussis avant changement. 225 tests réussis après changement, sous Python 3.12 et 3.13 (28 validations supplémentaires), syntaxe Python et JavaScript vérifiée.
- Relevé réel lu chez Eric : six zones éligibles à cet instant, Salon TV à 20,4 °C pour 21,5 °C, départ Diematic 59,2 °C, Wilo 2,5 m³/h, écart signé Shelly +8,5 °C. Décision rejouée : dérogation locale du Salon TV vers 22 °C, aucune commande du circuit C. Aucun ordre réel envoyé ; pas de résultat physique.
- Les simulations vérifient la sélection indépendante de chaque zone Danfoss connue, la commande Ève à deux têtes, le circuit C en hausse ou baisse suivant le motif, la protection de la main de l’utilisateur, l’absence de renvoi après confirmation ambiguë et le défaut de canal de commande Wilo.
