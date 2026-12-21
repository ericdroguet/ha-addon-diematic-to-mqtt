"""French, read-only HTML view of the heating-journal projection."""
from datetime import datetime, timezone
from html import escape
from math import isfinite
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

try:
    PARIS = ZoneInfo("Europe/Paris")
except ZoneInfoNotFoundError:
    PARIS = None


ACTIONS = {
    "observe": "Observation", "hold": "Maintien de la consigne",
    "veto": "Décision bloquée", "propose": "Modification proposée",
    "apply": "Commande émise", "applied": "Commande appliquée", "confirmed": "Commande confirmée",
    "restore": "Restitution engagée", "restored": "Restitution confirmée",
    "manual": "Intervention manuelle", "unknown": "Décision inconnue",
}
REFERENCE_WAIT = "attente_reference_confort_eau_et_cycles"
REASONS = {
    "marge_apres_essai_non_concluant": "Gain non établi. Avant une autre baisse, il faut 0,3 °C de marge en cuisine et au séjour.",
    "confort_fragile": "Une pièce est sous sa cible ou se refroidit. La baisse est différée.",
    "marge_pieces_de_vie_insuffisante": "La cuisine et le séjour ont trop peu de marge pour baisser le circuit.",
    "surchauffe_en_demande": "Une pièce déjà chaude demande encore du chauffage. Vérifier la répartition.",
    "marge_chaudiere_insuffisante": "La marge disponible ne permet pas une hausse du circuit.",
    "marge_confort": "La marge de confort permet un essai de baisse de 0,5 °C.",
    "deficit_collectif_confirme": "Plusieurs pièces demandent de la chaleur et restent sous leur cible.",
    REFERENCE_WAIT: "La régulation vérifie le confort, la température de l’eau et les cycles de chauffe avant de choisir un palier.",
    "confort_degrade": "Le confort s’est dégradé.",
    "nouveau_releve_icon_attendu": "Attendre un relevé Icon publié après l’interruption.",
    "variation_icon_a_confirmer": "Variation Icon inhabituelle. Attendre des relevés stables sur six minutes.",
    "deux_rapports_ambiants_attendus": "Deux relevés de température ambiante sont attendus.",
    "incident_ou_delai_entre_paliers": "Incident ou délai entre deux paliers.",
    "intention_palier_circuit": "Changement de palier envisagé sur le circuit.",
    "palier_circuit_confirme_modbus": "Palier du circuit confirmé par relecture Modbus.",
    "registre_relu_au_pont_simule": "Le pont simulé a relu son registre.",
    "repli_circuit_confirme": "La restitution du circuit est confirmée.",
    "essai_unique_bail_pont_indisponible": "Le pont ne confirme pas sa capacité de restitution autonome.",
    "essai_unique_source_ou_circuit_non_configure": "La source d’ambiance ou le circuit adaptatif reste à configurer.",
    "essai_unique_suspend_corrections_locales": "L’essai unique suspend les nouvelles corrections locales.",
    "essai_unique_deja_consomme": "L’autorisation ne permet plus de nouveau palier.",
    "essai_unique_confirmation_incertaine": "La confirmation de l’essai manque.",
    "essai_unique_echeance": "L’échéance du palier est atteinte.",
    "essai_unique_desarme": "L’essai est désarmé.",
    "essai_unique_redemarre": "Le coordinateur a redémarré.",
    "essai_unique_preuves_perdues": "Les preuves requises pour poursuivre l’essai manquent.",
    "essai_unique_restitue_par_le_pont": "Le pont a confirmé la restitution autonome.",
    "essai_unique_annule_par_arret_operateur": "L’arrêt opérateur a annulé le ticket avant l’application du palier.",
    "essai_unique_arret_operateur_demande": "Arrêt opérateur demandé. L’accord du pont reste attendu.",
    "essai_unique_arret_operateur_accepte": "Le pont a accepté l’arrêt. La restitution reste à vérifier.",
    "essai_unique_arret_operateur_confirme": "Restitution relue et attribuée pendant l’arrêt opérateur.",
    "essai_unique_arret_operateur_historique": "Le reçu conservé atteste une restitution antérieure pendant l’arrêt opérateur.",
    "essai_unique_arret_sans_restitution_attribuee": "La preuve du pont ne permet pas d’attribuer la restitution de cet essai.",
    "essai_unique_arrete_au_pont": "Le pont a confirmé la restitution après l’arrêt opérateur.",
    "essai_unique_restitution_historique_confirmee": "Le pont conserve la preuve datée d’une restitution antérieure.",
    "lecture_ha_indisponible": "La lecture des états Home Assistant est indisponible.",
}
ORIGINS = {
    "measured": "mesurée", "estimated": "estimée", "derived": "calculée", "unknown": "inconnue",
}
CONFIDENCE = {"high": "élevée", "medium": "moyenne", "low": "faible", "unknown": "inconnue"}
MISSING = "Non renseigné"
SOURCES = {
    "thermostatic_head": "Tête thermostatique", "thermostat_group": "Groupe de thermostats",
    "danfoss_icon": "Danfoss Icon", "room_probe": "Sonde d’ambiance", "diematic": "Diematic", "open_meteo": "Open-Meteo",
    "wilo": "Wilo", "fuel_counter": "Compteur de fioul", "room_schedule": "Planning de la pièce",
    "thermal_model": "Modèle thermique", "synthetic": "Source synthétique",
}
CLOCKS = {
    "last_reported": "dernier rapport", "last_updated": "dernière mise à jour",
    "acquired_at": "acquisition", "issued_at": "émission", "computed_at": "calcul",
    "retrieved_at": "récupération",
}

CSS = """
:root{color-scheme:light;--ink:#182d33;--secondary:#435e65;--paper:#f4f6f3;--surface:#fff;
--border:#c8d4ce;--accent:#006554;--night:#143b3a;--amber:#ffdd8b}
*{box-sizing:border-box}html{scroll-behavior:auto}body{margin:0;background:var(--paper);
font:1rem/1.5 "Source Sans 3",system-ui,sans-serif;color:var(--ink)}
main,header>div,nav>div{max-width:78rem;margin:auto;padding-inline:clamp(1rem,4vw,3.5rem)}
header{background:var(--night);color:white}header>div{padding-block:2rem 1.6rem}
header .mode{font-weight:800;display:inline-block;padding:.28rem .68rem;border:1px solid
#96beb2;border-radius:.25rem}.mode.replay{background:var(--amber);border-color:var(--amber);color:#483000}
h1,h2,h3,p,dl,dd,figure{margin:0}h1{font-size:clamp(2rem,5vw,3.25rem);line-height:1.12;margin:.65rem 0 .4rem}
h2{font-size:clamp(1.4rem,2.7vw,1.9rem);line-height:1.18;margin-bottom:.85rem}
h3{font-size:1.02rem;line-height:1.25}header p{color:#dbede7}header a{color:#fff}header .switch{margin-top:.65rem}
nav{background:var(--surface);border-bottom:1px solid var(--border)}nav>div{display:flex;flex-wrap:wrap;gap:.4rem 1.4rem}
a{color:var(--accent);text-underline-offset:.17em}nav a{padding:.55rem 0;font-weight:650}
a:focus-visible,summary:focus-visible{outline:3px solid #a65406;outline-offset:2px}
.skip{position:absolute;left:1rem;top:-5rem;padding:.4rem;background:#fff}.skip:focus{top:.3rem}
main{padding-block:1.25rem 3rem;display:grid;gap:1rem}.card{background:var(--surface);
border:1px solid var(--border);border-radius:.55rem;padding:clamp(1rem,2.4vw,1.6rem);min-width:0}
.decision{border-top:4px solid var(--accent)}.decision h3.action{font-size:clamp(1.45rem,3vw,2rem)}
.meta,.empty,.reading small,dt{color:var(--secondary)}.meta,small{font-size:.9rem}.reason{margin:.35rem 0}
.facts,.measures,.split,.charts{display:grid;gap:1rem}.facts,.measures{grid-template-columns:repeat(auto-fit,minmax(min(100%,12rem),1fr))}
.facts{margin:1rem 0}.facts div{border-left:2px solid var(--border);padding-left:.75rem}
dt{font-weight:600}.facts dd{margin-top:.2rem}.measures{padding-top:.8rem;border-top:1px solid var(--border)}
.reading{display:flex;flex-direction:column;gap:.22rem;min-width:0}.reading dd small{display:block}.value{font-size:1.33rem;font-weight:700;font-variant-numeric:tabular-nums}
.split,.charts{grid-template-columns:repeat(2,minmax(0,1fr))}.subhead{margin:1rem 0 .4rem}.numbers{font-variant-numeric:tabular-nums}
h3,dd,p,.table-wrap,td,th{overflow-wrap:anywhere}.table-wrap{max-width:100%;overflow-x:auto}table{border-collapse:collapse;width:100%;text-align:left}
th,td{vertical-align:top;padding:.5rem .6rem;border-bottom:1px solid var(--border)}th:first-child,td:first-child{padding-left:0}
thead{font-size:.88rem;color:var(--secondary)}ul.timeline{list-style:none;padding:0;margin:0}
.timeline li{display:grid;grid-template-columns:minmax(8rem,12rem) minmax(0,1fr);gap:.3rem 1rem;padding:.65rem 0;border-top:1px solid var(--border)}
.confirm{color:var(--accent);font-weight:750}.extra{margin-top:1rem}.passive{margin-top:.6rem}.chart{padding:1rem;border:1px solid var(--border);border-radius:.35rem}
.chart svg{width:100%;height:auto;display:block}.chart text{fill:var(--secondary);font:11px system-ui,sans-serif}
.chart .axis{stroke:var(--border)}.legend{display:flex;flex-wrap:wrap;gap:.25rem 1.1rem;padding:0;margin:.55rem 0;list-style:none;font-size:.9rem}.legend .track-0{color:var(--accent)}.legend .track-1{color:#9b4a18}.chart svg .track-1{stroke:#9b4a18}.chart svg .line.track-1{stroke-dasharray:5 3}.line{fill:none;stroke:var(--accent);stroke-width:2}.dot{stroke:var(--accent);fill:white;stroke-width:2}
summary{cursor:pointer;color:var(--accent);font-weight:600;padding-block:.4rem}
@media(max-width:44rem){.split,.charts{grid-template-columns:1fr}.timeline li{grid-template-columns:1fr}}
@media print{body{background:white}header{color:var(--ink);background:white}header p{color:var(--secondary)}nav,.skip{display:none}.card{break-inside:avoid}}
"""


def _mapping(value):
    return value if isinstance(value, dict) else {}


def _rows(value):
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def _text(value, default=MISSING):
    return escape(value.strip()) if isinstance(value, str) and value.strip() else default


def _number(value):
    if isinstance(value, (int, float)) and not isinstance(value, bool) and isfinite(value):
        return value
    return None


def _formatted(value):
    return format(value, ".10g").replace(".", ",")


def _instant(raw):
    if not isinstance(raw, str):
        return None
    try:
        instant = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        return instant.astimezone(timezone.utc) if instant.tzinfo is not None else None
    except (ValueError, OverflowError):
        return None


def _time(raw):
    instant = _instant(raw)
    if instant is None:
        return "Horodatage inconnu"
    if PARIS is None:
        return f'<time datetime="{instant.isoformat()}">{instant:%d/%m/%Y %H:%M:%S} UTC</time>'
    local = instant.astimezone(PARIS)
    utc = instant.strftime("%d/%m %H:%M:%S") if local.date() != instant.date() else instant.strftime("%H:%M:%S")
    return f'<time datetime="{instant.isoformat()}">{local:%d/%m/%Y %H:%M:%S} Paris</time> <small>({utc} UTC)</small>'


def _action(raw):
    return ACTIONS.get(raw, _text(raw, "Décision inconnue")) if isinstance(raw, str) else "Décision inconnue"


def _reason(raw, default=MISSING):
    if isinstance(raw, str) and raw in REASONS:
        return REASONS[raw]
    return _text(raw, default)


def _confidence(raw):
    return CONFIDENCE.get(raw, "inconnue") if isinstance(raw, str) else "inconnue"


def _origin(raw):
    return ORIGINS.get(raw, "inconnue") if isinstance(raw, str) else "inconnue"


def _value(obj):
    value = _number(obj.get("value"))
    if value is None:
        return "Inconnu"
    return f'{_formatted(value)} {_text(obj.get("unit"), "")}'.rstrip()


def _reading(title, raw):
    obj = _mapping(raw)
    meta = ""
    if _number(obj.get("value")) is not None:
        meta = (f'<small>Valeur {_origin(obj.get("origin"))} · confiance {_confidence(obj.get("confidence"))}'
                f'<br>{_time(obj.get("at"))}')
        if obj.get("valid_at"):
            meta += f'<br>Valable au {_time(obj["valid_at"])}'
        meta += '</small>'
    return f'<div class="reading"><dt>{title}</dt><dd><span class="value">{_value(obj)}</span>{meta}</dd></div>'


def _evaluating(obj):
    return (obj.get("action") in ("veto", "observe") and obj.get("reason") == REFERENCE_WAIT
            and obj.get("first_veto") in (None, REFERENCE_WAIT))


def _decision(raw):
    obj = _mapping(raw)
    if _evaluating(obj):
        valid, unknown, cycles = (obj.get(k) for k in
                                 ("reference_valid_s","reference_unknown_s","reference_cycles"))
        progress = ""
        if all(type(v) is int and 0 <= v <= 86400 for v in (valid,unknown,cycles)):
            progress = (f"<p>Durée validée · {valid//60} min {valid%60} s<br>"
                        f"Durée inconnue · {unknown//60} min {unknown%60} s<br>"
                        f"Cycles comparables · {cycles} / 3</p>")
        return (f'<section id="decision" class="card decision"><h2>Décision</h2>'
                f'<h3 class="action">Évaluation en cours</h3><p class="reason">{_reason(REFERENCE_WAIT, MISSING)}</p>'
                f'<p class="meta">Circuit C · {_time(obj.get("at"))}</p>'
                f'{progress}'
                '<p>La régulation a besoin d’au moins 45 minutes de mesures. '
                'Si elle compte moins de trois cycles comparables, cette attente peut durer jusqu’à trois heures.</p>'
                f'<dl class="measures">{_reading("Consigne observée", obj.get("observed_setting"))}</dl></section>')
    room = _text(obj.get("room"), "Pièce non renseignée")
    facts = "".join(f'<div><dt>{title}</dt><dd>{_reason(obj.get(key), "Alternative non évaluée" if key == "alternative" else MISSING)}</dd></div>'
                    for key, title in (("first_veto", "Premier veto"), ("resume_condition", "Condition de reprise"),
                                       ("alternative", "Alternative consignée")))
    readings = _reading("Consigne observée", obj.get("observed_setting")) + _reading("Consigne envisagée", obj.get("candidate_setting"))
    return (f'<section id="decision" class="card decision"><h2>Décision</h2>'
            f'<h3 class="action">{_action(obj.get("action"))}</h3><p class="reason">{_reason(obj.get("reason"), "Motif non renseigné")}</p>'
            f'<p class="meta">{room} · {_time(obj.get("at"))} · Confiance {_confidence(obj.get("confidence"))}</p>'
            f'<dl class="facts">{facts}</dl><dl class="measures">{readings}</dl></section>')


def _room_measurements(row):
    obj = _mapping(row.get("temperature"))
    target = _mapping(row.get("target"))
    source = SOURCES.get(obj.get("source"), "Source inconnue")
    clock = CLOCKS.get(obj.get("clock"), "nature de l’horodatage inconnue")
    seconds = _number(row.get("source_age_s"))
    age = "Âge inconnu"
    if seconds is not None and seconds >= 0 and _number(obj.get("value")) is not None:
        age = f'Âge du relevé {_formatted(seconds)} s'
    return (f'<b>{_value(obj)}</b> · {source}<br><small>{age} · {clock} · confiance {_confidence(obj.get("confidence"))}</small>'
            f'<br><small>Consigne {_value(target)}</small>')


def _rooms(snapshot):
    rows = _rows(snapshot.get("rooms"))
    decision = _mapping(snapshot.get("decision"))
    if not rows and decision.get("room"):
        rows = [decision]
    if rows:
        body = []
        inventories = {"confirmed_present": "Radiateur non piloté présent", "confirmed_absent": "Absence de radiateur non piloté confirmée"}
        emissions = {"possible": "Émission passive possible", "inactive": "Émission passive inactive"}
        demands = {"heating": "Demande de chauffe", "idle": "Aucune demande de la tête"}
        for row in rows:
            margin = _mapping(row.get("comfort_margin"))
            source = _origin(margin.get("origin")) if _number(margin.get("value")) is not None else "inconnue"
            inventory = inventories.get(row.get("inventory_passive"), "Inventaire inconnu")
            emission = emissions.get(row.get("passive_emission"), "Émission passive inconnue")
            demand = demands.get(row.get("local_demand"), "Demande inconnue")
            verified = row.get("inventory_verified_at")
            recorded = f'<br><small>Inventaire vérifié le {_time(verified)}</small>' if _instant(verified) else ""
            adjacent = inventories.get(row.get("circulation_inventory"), "Inventaire inconnu")
            adjacent_emission = emissions.get(row.get("circulation_emission"), "Émission passive inconnue")
            adjacent_verified = row.get("circulation_verified_at")
            adjacent_date = f'<br>Inventaire vérifié le {_time(adjacent_verified)}' if _instant(adjacent_verified) else ""
            circulation = (f'<details><summary>Circulation associée</summary><small>{adjacent}<br>{adjacent_emission}'
                           f'{adjacent_date}</small></details>')
            body.append(f'<tr><th scope="row">{_text(row.get("label") or row.get("room"))}</th>'
                        f'<td>{_room_measurements(row)}</td><td><b>{_value(margin)}</b><br><small>Origine {source} · confiance {_confidence(row.get("confidence"))}</small></td>'
                        f'<td>{demand}</td><td>{inventory}<br><small>{emission}</small>{recorded}{circulation}</td></tr>')
        content = ('<div class="table-wrap"><table><thead><tr><th scope="col">Pièce</th><th scope="col">Température retenue</th><th scope="col">Marge de confort</th>'
                   '<th scope="col">Demande de la tête</th><th scope="col">Radiateurs non pilotés</th></tr></thead>'
                   f'<tbody>{"".join(body)}</tbody></table></div>'
                   '<p class="meta passive">Débit par radiateur et émission totale de la pièce inconnus.</p>')
    else:
        content = '<p class="empty">Aucune pièce renseignée dans le journal.</p>'
    return f'<section id="pieces" class="card"><h2>Confort par pièce</h2>{content}</section>'


def _context(snapshot):
    weather = _mapping(snapshot.get("weather"))
    energy = _mapping(snapshot.get("energy"))
    deficit = energy.get("deficit_degree_hours", energy.get("degree_hours"))
    return ('<div class="split"><section class="card" id="meteo"><h2>Météo</h2><h3 class="subhead">Température extérieure</h3><dl class="measures">'
            + _reading("Mesure extérieure", weather.get("measured_outside"))
            + _reading("Estimation extérieure", weather.get("estimated_outside"))
            + '</dl><h3 class="subhead">Rayonnement solaire horizontal</h3><dl class="measures">'
            + _reading("Rayonnement mesuré", weather.get("measured_ghi")) + _reading("Rayonnement estimé", weather.get("estimated_ghi"))
            + '</dl></section><section class="card" id="energie"><h2>Degrés-heures et fioul</h2><dl class="measures">'
            + _reading("Déficit de confort", deficit) + _reading("Dépassement de la cible", energy.get("excess_degree_hours"))
            + _reading("Durée observée", energy.get("observed_duration")) + _reading("Durée inconnue", energy.get("unknown_duration"))
            + '</dl><h3 class="subhead">Volume de fioul</h3><dl class="measures">'
            + _reading("Volume mesuré", energy.get("measured_litres")) + _reading("Volume estimé", energy.get("estimated_litres"))
            + '</dl></section></div>')


def _points(series):
    result = []
    for obj in _rows(series.get("points")):
        instant = _instant(obj.get("at"))
        if instant is not None:
            result.append((instant, _number(obj.get("value")), obj))
    for raw in series.get("gaps", []):
        instant = _instant(raw.get("at") if isinstance(raw, dict) else raw)
        if instant is not None:
            result.append((instant, None, {}))
    return sorted(result, key=lambda item: item[0])


MAX_SEGMENT_SECONDS = 15 * 60


def _chart(title, unit, tracks):
    """All traces in one plot share the extrema of their known observations."""
    series = [(name, _points(row)) for name, row in tracks]
    points = [(at, value) for _, rows in series for at, value, _ in rows if value is not None]
    caption = f'<figcaption><h3>{title}</h3></figcaption>'
    if not points:
        return f'<figure class="chart">{caption}<p class="empty">Aucune valeur horodatée.</p></figure>'

    start, end = min(at for at, _ in points), max(at for at, _ in points)
    bottom, top = min(v for _, v in points), max(v for _, v in points)
    span = (end - start).total_seconds()
    legend, paths, markers, table = [], [], [], []
    for index, (label, rows) in enumerate(series):
        track = f'track-{index}'
        known = sum(v is not None for _, v, _ in rows)
        extra = "" if known else " · aucune valeur"
        legend.append(f'<li><b aria-hidden="true" class="{track}">{"●" if not index else "◆"}</b> {label}{extra}</li>')
        previous = None
        for instant, value, obj in rows:
            if value is None:
                previous = None
                continue
            x = 60 + 390 * (instant - start).total_seconds() / span if span else 255
            y = 104 - 72 * (value - bottom) / (top - bottom) if top != bottom else 68
            if previous is not None and (instant - previous[2]).total_seconds() <= MAX_SEGMENT_SECONDS and unit != "0/1":
                paths.append(f'<path class="line {track}" d="M {previous[0]:.2f} {previous[1]:.2f} L {x:.2f} {y:.2f}"/>')
            if index == 0:
                markers.append(f'<circle class="dot {track}" cx="{x:.2f}" cy="{y:.2f}" r="3"/>')
            else:
                markers.append(f'<rect class="dot {track}" x="{x-2.6:.2f}" y="{y-2.6:.2f}" width="5.2" height="5.2" transform="rotate(45 {x:.2f} {y:.2f})"/>')
            table.append((instant, f'<tr><td>{_time(obj.get("at"))}</td><td>{label}</td><td>{_formatted(value)} {unit}</td>'
                                   f'<td>{_origin(obj.get("origin"))}</td><td>{_confidence(obj.get("confidence"))}</td></tr>'))
            previous = x, y, instant
    ticks = [(32, top), (104, bottom)] if top != bottom else [(68, top)]
    guides = "".join(f'<line class="axis" x1="58" y1="{y}" x2="452" y2="{y}"/><text x="53" y="{y+4}" text-anchor="end">{_formatted(v)}</text>' for y, v in ticks)
    shown_start = start.astimezone(PARIS) if PARIS else start
    shown_end = end.astimezone(PARIS) if PARIS else end
    axis_zone = "Paris" if PARIS else "UTC"
    dates = (f'<text x="60" y="130">{shown_start:%d/%m %H:%M}</text><text x="450" y="130" text-anchor="end">{shown_end:%d/%m %H:%M}</text>'
             if start != end else f'<text x="255" y="130" text-anchor="middle">{shown_start:%d/%m %H:%M}</text>')
    table.sort(key=lambda item: item[0])
    return (f'<figure class="chart">{caption}<ul class="legend">{"".join(legend)}</ul>'
            f'<svg viewBox="0 0 480 140" role="img" aria-label="{title} — {len(points)} valeurs horodatées, heure de référence {axis_zone}">'
            f'{guides}{"".join(paths)}{"".join(markers)}{dates}</svg><small>Heure {axis_zone} · {unit}</small>'
            f'<details><summary>Valeurs et sources ({len(points)})</summary><div class="table-wrap"><table>'
            '<thead><tr><th scope="col">Instant</th><th scope="col">Série</th><th scope="col">Valeur</th>'
            '<th scope="col">Origine</th><th scope="col">Confiance</th></tr></thead>'
            f'<tbody>{"".join(html for _, html in table)}</tbody></table></div></details></figure>')


def _charts(snapshot):
    curves = _rows(snapshot.get("curves"))
    lookup = {(row.get("id"), row.get("room")): row for row in curves if row.get("unit") == "°C"}
    rooms = list(dict.fromkeys(room for (name, room) in lookup if name in ("room_temperature", "room_target")))
    preferred_room = _mapping(snapshot.get("decision")).get("room")
    if preferred_room in rooms:
        rooms.insert(0, rooms.pop(rooms.index(preferred_room)))

    def room_plot(room):
        name = _text(room, "Pièce non renseignée")
        return _chart(f'Ambiance et consigne · {name}', "°C",
                      [("Ambiance", lookup.get(("room_temperature", room), {})),
                       ("Consigne", lookup.get(("room_target", room), {}))])

    room = rooms[0] if rooms else None
    flow = _chart("Circuit C · départ et cible d’eau", "°C",
                  [("Température de départ", lookup.get(("flow_temperature", None), {})),
                   ("Cible d’eau", lookup.get(("flow_target", None), {}))])
    main = (f'<div class="charts">{room_plot(room)}{flow}</div>'
            '<p class="meta">Les points marquent les relevés. Un segment relie deux valeurs espacées de 15 minutes au plus.</p>')
    extras = [room_plot(other) for other in rooms[1:]]
    for row in curves:
        name, room = row.get("id"), row.get("room")
        if (name, room) in lookup and (name in ("room_temperature", "room_target")
                                      or name in ("flow_temperature", "flow_target") and room is None):
            continue
        label, unit = _text(row.get("label"), "Série sans nom"), _text(row.get("unit"), "")
        if room:
            label += f' · {_text(room)}'
        extras.append(_chart(label, unit, [(label, row)]))
    if extras:
        main += (f'<details class="extra"><summary>Autres pièces et séries ({len(extras)})</summary><div class="charts">'
                 + "".join(extras) + '</div></details>')
    return main


def _receipt(raw):
    info = _mapping(raw)
    before, target = _number(info.get("before_c")), _number(info.get("target_c"))
    if before is None or target is None or info.get("status") not in ("confirmed", "applied"):
        return ""
    kind = "Restitution" if info.get("kind") == "return" else "Commande"
    status = "confirmée" if info["status"] == "confirmed" else "appliquée"
    return (f'<p class="confirm">{kind} {status} · {_formatted(before)} → {_formatted(target)} °C</p>'
            f'<small>Commande du {_time(info.get("command_at"))}</small>')


def _timeline(snapshot):
    rows = _rows(snapshot.get("timeline"))
    items = []
    for row in rows:
        action = row.get("action")
        label = "Évaluation en cours" if _evaluating(row) else _action(action)
        style = ' class="confirm"' if action in ("confirmed", "restored") else ""
        reason = _reason(row.get("reason"), "Motif non renseigné")
        when = _time(row.get("at"))
        instant = _instant(row.get("at"))
        mode = snapshot.get("mode")
        if instant is not None and mode in ("replay", "local"):
            epoch = f"{instant.timestamp():.6f}".rstrip("0").rstrip(".")
            when = f'<a href="?mode={mode}&amp;at={epoch}">{when}</a>'
        items.append(f'<li><div class="meta">{when}</div><div><strong{style}>{label}</strong>'
                     f'<p>{reason}</p>{_receipt(row.get("confirmation"))}<div><small>Origine {_origin(row.get("origin"))}</small></div></div></li>')
    content = '<ul class="timeline">' + "".join(items) + '</ul>' if items else '<p class="empty">Aucun événement horodaté à afficher.</p>'
    return f'<section id="journal" class="card"><h2>Journal des décisions et confirmations</h2>{content}</section>'


def _supervised_trial(snapshot):
    trial = _mapping(snapshot.get("supervised_trial"))
    if not trial or trial.get("state") == "not_selected" and trial.get("enabled_mode") == "disabled":
        return ""
    modes = {"disabled": "Mode supervisé désactivé", "disarmed": "Essai désarmé", "armed": "Essai autorisé"}
    states = {"armed": "En attente des conditions", "disarmed": "Désarmé", "pending": "Ordre consigné, confirmation attendue",
              "active": "Palier confirmé", "returning": "Restitution en attente de confirmation", "restored": "Restitution confirmée",
              "uncertain": "État à vérifier", "manual": "Intervention externe", "not_selected": "Non sélectionné",
              "cancelled": "Autorisation annulée", "expired": "Autorisation expirée",
              "restored_history": "Restitution antérieure prouvée par le pont"}
    bridges = {"available": "Preuve du pont disponible", "unavailable": "Preuve du pont indisponible"}
    guard_states = {"idle": "Au repos", "awaiting_start": "Confirmation de départ attendue", "active": "En cours",
                    "return_pending": "Restitution due", "awaiting_return": "Relecture du retour attendue",
                    "restored": "Retour relu par le pont", "restored_history": "Relecture antérieure conservée",
                    "unverified": "Propriété à vérifier", "cancelled": "Ticket annulé avant écriture"}
    def descriptions(items):
        return "".join(f'<div><dt>{label}</dt><dd>{value}</dd></div>' for label, value in items)

    rows = [("Autorisation opérateur", modes.get(trial.get("enabled_mode"), "Inconnue")),
            ("État du coordinateur", states.get(trial.get("state"), "Inconnu")),
            ("Pont Diematic", bridges.get(trial.get("bridge"), "Preuve inconnue")),
            ("Garde d’échéance du pont", {True: "Annoncée", False: "Non annoncée"}.get(trial.get("guard_capable"), "Inconnue"))]
    stop_states = {"requested": "Demandé", "accepted": "Accepté par le pont",
                   "confirmed": "Accepté, restitution attribuée et relue"}
    if trial.get("operator_stop") in stop_states:
        rows.append(("Arrêt opérateur", stop_states[trial["operator_stop"]]))
        rows.append(("Persistance de cet arrêt au pont",
                     {True:"Confirmée",False:"Non confirmée"}.get(trial.get("stop_durable"),"Inconnue")))
    if trial.get("guard_state") in guard_states:
        rows.append(("État rapporté par le pont", guard_states[trial["guard_state"]]))
    guard_sources = {"controller_return":"Demande du coordinateur", "operator_stop":"Arrêt opérateur",
                     "bridge_deadline":"Échéance locale du pont"}
    source = trial.get("return_source")
    if source in guard_sources:
        rows.append(("Origine de la restitution attribuée", guard_sources[source]))
    elif trial.get("guard_state") in ("restored","restored_history") and trial.get("guard_source") in guard_sources:
        rows.append(("Origine du retour rapporté par le pont", guard_sources[trial["guard_source"]]))
    for key, label in (("armed_at", "Autorisation enregistrée"), ("arm_expires_at", "Expiration de l’autorisation"),
                       ("started_at", "Début de l’essai"), ("deadline", "Échéance de restitution"),
                       ("returned_at", "Retour confirmé"), ("bridge_changed_at", "Dernier changement de disponibilité du pont")):
        if trial.get(key):
            rows.append((label, _time(trial[key])))
    if trial.get("return_reason"):
        rows.append(("Motif de restitution", _reason(trial["return_reason"])))
    return (f'<section id="essai" class="card"><h2>Essai supervisé du circuit C</h2>'
            f'<dl class="facts">{descriptions(rows)}</dl><small>Observation du {_time(trial.get("observed_at"))}</small></section>')


def page(snapshot):
    """Render a complete static page. The caller selects and projects the journal."""
    snapshot = _mapping(snapshot)
    mode = snapshot.get("mode")
    banner = {'local': 'Journal local', 'replay': 'REJEU · Données synthétiques'}.get(mode, "Mode inconnu") if isinstance(mode, str) else "Mode inconnu"
    mode_class = "mode replay" if mode == "replay" else "mode"
    links = ""
    if mode in ("local", "replay"):
        other, label = ("replay", "Ouvrir le rejeu synthétique") if mode == "local" else ("local", "Ouvrir le journal local")
        links = (f'<p class="switch"><a href="?mode={mode}">Dernier état disponible</a> · '
                 f'<a href="?mode={other}">{label}</a></p>')
    charts = _charts(snapshot)
    content = (
        '<!doctype html><html lang="fr"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
        f'<title>Journal du chauffage · IA Maison</title><style>{CSS}</style></head><body>'
        '<a class="skip" href="#decision">Aller à la décision</a><header><div>'
        f'<span class="{mode_class}">{banner}</span><h1>Journal du chauffage</h1><p>État au {_time(snapshot.get("as_of"))}</p>{links}'
        '</div></header><nav aria-label="Sections du journal"><div><a href="#decision">Décision</a><a href="#pieces">Pièces</a>'
        '<a href="#meteo">Météo</a><a href="#energie">Énergie</a><a href="#courbes">Courbes</a><a href="#journal">Journal</a></div></nav><main>'
        + _supervised_trial(snapshot) + _decision(snapshot.get("decision")) + _rooms(snapshot) + _context(snapshot)
        + f'<section id="courbes" class="card"><h2>Évolution des valeurs</h2>{charts}</section>'
        + _timeline(snapshot) + '</main></body></html>')
    return content.encode("utf-8")
