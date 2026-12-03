# IA Maison 0.2.1-pilot.3 — protection contre les onglets périmés

Base : 0.2.1-pilot.2, suite à la revue indépendante de Dot le 3 décembre 2026.

- Le GET de l'interface supervisée expose l'identifiant de la session courante. L'interface transmet l'identifiant affiché au moment du clic pour restore, confirm_restore et ack. Aucune actualisation automatique préalable ne substitue une nouvelle session à l'ancienne.
- Le serveur exige cet identifiant dans les requêtes de ces trois actions et vérifie sa concordance sous le verrou du moteur, avant consultation des équipements, modification du journal ou envoi de commande. ID périmé : HTTP 409, stale_session ; ID absent/malformé : HTTP 400. La page affiche le refus et actualise l'état sans réessayer la commande.
- La protection est étendue à la restauration ordinaire et à la clôture pour éviter le même défaut sur ces deux boutons. Le démarrage reste une action explicite qui exige l'absence de session existante. Les retours automatiques internes ne dépendent pas de l'interface web.
- 183 tests locaux sous Python 3.13.5, dont 5 nouveaux tests et adaptation des appels des tests existants au contrat session_id. Scénario de deux sessions successives : la confirmation de la première ne modifie ni le journal ni le thermostat de la seconde ; la confirmation de la seconde fonctionne. Contrôles supplémentaires des actions restore/ack et des requêtes invalides.
- Aucun essai physique, installation, commande HA ni test navigateur réel. L'essai de Dot sous Python 3.12 concernait pilot.2, pas pilot.3.
- Pilotage désactivé par défaut. Périmètre Salon TV seulement, protections existantes inchangées. Ce correctif ciblé ne raccorde pas l'arbitre au moteur, ne généralise pas les commandes et ne résout pas la limite fondamentale d'attribution Danfoss lors d'un changement de contexte ambigu.
