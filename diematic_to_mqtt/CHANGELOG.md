# Changelog

## 1.1.25

- Diagnostic A/B et TPC en lecture seule sur Diematic 3 CTRL 1422 avec `diematic3_advanced_read` activé. Lectures 289–292 et 615–617 alternées dans le budget expérimental existant, valeurs brutes conservées, aucune nouvelle commande ni écriture.

## 1.1.24

- Retour manuel de HORS GEL EXT. de +10 à +3 °C sur CTRL 1422 uniquement. Option diematic3_frost_restore désactivée par défaut. Aucun ordre au démarrage. Contrôle avant écriture et relecture sur le cycle complet suivant, sans nouvelle tentative.

## 1.1.23

- Minimum chaudière manuel (677), plage 30 à 50 °C, désactivé par défaut. Prélecture, écriture unique et relecture indépendante.

## 1.1.22 (candidat)

- Commande manuelle facultative de l’influence d’ambiance C (668, 0/1 uniquement pour cet essai), désactivée par défaut. Prélecture concordante, une écriture dans le créneau maître existant, accusé puis relecture ; blocage en cas de doute. Aucun ordre conservé ou rejoué ni réglage automatique. Aucun changement de programme, de protection, de température ni des autres registres.

## 1.1.21

- Protocole d’essai C version 2. Une consigne native contradictoire effectivement lue retire l’attribution, même si le reste du relevé échoue. Le pont conserve cette décision lorsque la valeur antérieure réapparaît. Les valeurs sentinelles signalent une mesure indisponible.
- Le STOP du coordinateur désigne son essai. Un autre ordre garde sa consigne et sa restitution. Le pont enregistre le STOP et son lien avec un retour déjà engagé. L’arrêt du canal reste mémorisé sur disque ; une reprise requiert une demande explicite avec la porte actuelle et une relecture du registre.
- Une dernière lecture du registre et du mode suit le contrôle des pompes, au plus près de l’écriture. Les deux transactions Modbus demeurent séparées.

## 1.1.20

- Support local expérimental d’un seul essai du circuit C. Un bail de 90 minutes au plus autorise le passage du registre jour de 23 à 22,5 °C et demande sa restitution à 23 °C au premier créneau Modbus sûr à échéance. Le reçu distingue le retour par échéance, le STOP et le retour demandé par le contrôleur.
- Un marqueur durable consomme l’essai avant toute écriture. Le pont relit le registre et les gardes natives. Une intervention manuelle en cours d’essai, une écriture sans accusé ou un redémarrage en vol signale une issue non confirmée. Une restitution déjà attestée conserve son reçu daté au redémarrage comme fait historique. Le marqueur interdit un nouvel essai dans les deux cas. Une priorité ECS ou un bus momentanément indisponible laisse la restitution due tant que le pont garde son attribution. Une panne persistante ou un arrêt du pont peut empêcher le retour physique. Après une écriture acquittée, seules les relectures sont réessayées pendant 120 secondes. Une modification locale entre deux lectures qui laisse le registre à la même valeur reste indétectable.
- La durée et l’attribution dépendent du fonctionnement continu du pont ; une perte du stockage des deux composants invalide la garantie d’essai unique. Cette version candidate a été évaluée sur un bus simulé.

## 1.1.19

- Dérogation temporaire ECS facultative, avec échéance locale, journal persistant, priorité à la restitution et contrôle du registre 60 par relecture.
- Reprise bornée d'un retour interrompu sur une dérogation attribuée, retour manuel à 1 et alerte MQTT persistante en cas d'incertitude.

## 1.1.18

- Commande manuelle opt-in de la priorité ECS sur Diematic 3 (0/1), avec relecture avant et après écriture.
- Aucun changement automatique ; validation physique à réaliser avant mise en service.

## 1.1.15

- Republish unchanged temperatures and pump states after 60 seconds on successful live Modbus refreshes only. No extra Modbus requests, no writes, no change to topics or entity IDs.
- Retry queued MQTT publish failures on subsequent callbacks. Regression tests cover heartbeat timing, changed values, invalid values and no unsolicited refresh.

## 1.1.14

- Isolate failed advanced blocks and individual installer reads, retry after 60/120/240/480/900 seconds, keep healthy telemetry and existing MQTT IDs. Normal poll intervals and timeouts unchanged; log register, reason, retry and recovery.
- Expire outstanding manual readback after 150 seconds; never replay a write; lock the affected installer write until restart if confirmation expires or mismatches. Confirmed block failures inhibit installer writes until recovery.
- Prepare physical validation of C slope (669), building inertia (264), minimum burner run (269), and burner delay (271); these remain read-only pending verified manufacturer ranges and write-address confirmation. No automatic tuning.
- No recorder migration, entity deletion, unique ID or MQTT topic change. Regression tests cover recovery, rejection, write expiry and historical sensor IDs.

## 1.1.13

- Manual V3V band register 266 only, 4–16 K in integer steps; no automatic tuning. Ignore retained commands and stale data. Fresh preflight read, one write, independent readback and fail-block on mismatch. Other installer writes unchanged.
- Test readback, invalid input, changed preflight, and mismatch in the image build.

## 1.1.12

- Consolidate Diematic 3 installer settings against the physical panel (CTRL 1422, M2: OUI). Keep legacy object IDs, change discovery labels only. See REGISTER_MAP.md.
- Read 426 (offset readback) and 435 (unidentified diagnostic word) from existing core reads. Keep 438 at historical scaling and label as unverified, not boiler bandwidth. 72 remains unverified.
- Retire 73, 267, 306: no further reads/discovery, invalidate retained availability on reconnect. No automatic deletion of entity registry/history; remove obsolete HA entries separately if desired.
- Stop the raw exploration; retain only seven additional installer reads at the existing one-per-minute maximum. No new writable addresses or commands; 678 stays unchanged.

## 1.1.11

- Diematic 3: log the existing raw register map once after the first successful core refresh (including 73, 426, 435, 436, 438, 454).
- Read eight additional candidate words (265, 274, 277, 278, 604, 622, 623, 625) once per app start, interleaved with existing experimental polling AFTER the first experimental round. The same one-per-minute budget and 0.75 s timeout apply, with confirmed reads taking precedence. Raw values, including 65535, are logged without assigning a meaning.
- Enabled only via the existing advanced-read option; no new controls, no new sensors, no change to existing control or discovery. Existing experimental sensors remain for comparison until the mappings are verified.

## 1.1.10

- Read-only experimental Delta-table candidates on Diematic 3, enabled with the existing advanced-read option. Six candidates reuse core reads; other candidates are probed singly, no more often than once per minute, only between confirmed advanced reads and within the existing master window.
- Candidate meanings are unverified until compared with the physical installer menu; invalid/missing values are unavailable, and failed extra addresses are skipped until restart. The confirmed registers and existing write to 678 are unchanged.
- No new commands or automatic tuning. Delta table: https://community.jeedom.com/uploads/short-url/luej1LlG3Wu6xGjpEOxCXbrPCoq.pdf (pages 1, 4, 6).

## 1.1.8

- Optional `diematic3_advanced_read` (default false): read-only probe for calculated boiler demand (620), C room influence/slope/min/max (668–671), boiler min/max (677–678). Sofrel S500 p.4. No writes or change to existing controls.
- Probe only in existing master windows after core reads, one block every 30 seconds, short timeout and fail-stop on missing responses/alias mismatch. Values outside documented bounds or stale/offline are unavailable. Enable explicitly and validate on the physical controller before exposing any writes.
- No automatic tuning of boiler safety limits, pumps, burner or mixing valve.

## 1.1.7

- Diematic 3: six read-only diagnostic binary sensors from existing registers 427 (stage 1/2 burner commands, burner alarm contact, auxiliary pump command) and 428 (circuit C valve open/close commands), using Sofrel S500 table D1 bit mapping. These are output orders, not measured flame or valve position; verify on the actual boiler before using for control or fuel integration.
- Invalid/missing words and offline regulator mark diagnostics unavailable, not active or zero. Existing entity IDs and control logic unchanged.
- Optional `mqtt_publish_raw_registers` (default false): retained JSON snapshot of registers already polled; no additional Modbus reads, no writes, clears retained snapshot on reconnect/offline/disable. Reuses the existing changed-value MQTT buffer.
- Optional `log_level` (default INFO): DEBUG/INFO/WARNING/ERROR. DEBUG may be verbose; use temporarily.
- Keep existing circuit C, ECS, two-stage counters and fuel monitoring unchanged. No extra register polling in this version.
- Source for bit definitions: https://community.jeedom.com/uploads/short-url/qjNF6pFIcvSXRka7EFug2vIEKZE.pdf (Table D1, p.6).

## 1.1.6

- Fix Diematic 3 circuit C mode control from Home Assistant: process `zoneC/mode/set` commands and write register 38 (`MODE_C`).
- Follow the existing mode A/B remote-control refresh procedure; other temperature and ECS controls are unchanged.


## 1.1.0

- Circuit C support (Diematic 3): mode, day/night/anti-frost setpoints, calculated temperature, departure temperature, pump. New option `enable_circuit_c`.
- Automatic reconnection: waits for the ModBus gateway and restarts the bridge every 30 s instead of stopping.
- Default log level set to INFO.

## 1.0.0

- Home Assistant app packaging of [Benoit3/Diematic_to_MQTT](https://github.com/Benoit3/Diematic_to_MQTT): options configured from the UI.

## 1.1.17 — commande vérifiée de la consigne virtuelle C

Le mode optionnel `diematic3_verified_circuit_c` ajoute au pont Diematic 3
le topic non retenu `<préfixe>/<client>/zoneC/verified/set`. Le message
JSON contient `id`, `gate`, `regime` (`day`), `before` et `target`
en dixièmes de degré, `owner` (dernier identifiant confirmé ou `null`)
et `expires` (époque UTC, au plus 120 secondes à réception).
Le pont compare la valeur du registre 35, le confort continu natif
(PERM JOUR), les pompes et la propriété avant une écriture unique.
L'identifiant de commande n'est confirmé qu'après accusé Modbus et lecture
complète concordante. L'horaire HA et AUTO sont insuffisants pour établir
le registre actif. Une écriture manuelle MQTT du registre révoque la propriété,
même à valeur identique. Un changement constaté au panneau ou le redémarrage
du pont révoque également cette preuve. Un aller-retour entre deux lectures
reste inobservable.

L'opération `stop` annule la file, change l'identifiant de session et bloque
les nouvelles commandes. En cas d'écriture attribuée, le pont tente la
restitution conditionnelle de la valeur initiale, puis publie le résultat
de sa relecture. Une restitution incertaine reste signalée. L'opération
`rearm` exige l'identifiant actuel, le confort continu relu et une valeur
de départ concordante. Elle ouvre une nouvelle session sans écriture de
température ni attribution de la valeur observée.

La demande chaudière et ses limites, ainsi que la limite de départ C,
proviennent des lectures avancées déjà définies (620, 678 et 671).
Valider la correspondance avec le panneau avant activation.
[Table Modbus Sofrel S500](https://community.jeedom.com/uploads/short-url/qjNF6pFIcvSXRka7EFug2vIEKZE.pdf)
